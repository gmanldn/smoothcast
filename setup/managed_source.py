"""Trusted acquisition of one candidate source generation (#580).

Pins the exact selected ``refs/heads/<channel>`` commit, requires signed
provenance through the user's own Git keyring (``git verify-commit`` or a signed
tag on the commit), materialises that commit through the validated archive gate
and returns the complete SHA-256 manifest that
``managed_generations.stage_local_snapshot`` consumes.

It never switches ``current``/``previous``, never runs pip/GTK and leaves the
installation unchanged on any failure. The only network operation is one bounded
fetch of the selected branch (and tags when provenance is verified).
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
import re
import subprocess
import shutil
import tempfile
from pathlib import Path

import managed_archive

CHANNELS = ("develop", "main")
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
GIT_TIMEOUT = 30
MAX_TAGS = 20


class SourceError(ValueError):
    """Candidate cannot be trusted or acquired; nothing was staged."""


class SourceBusy(SourceError):
    """Git timed out on a loaded machine; provenance is unknown, not invalid."""


class GitTimeout(Exception):
    """A git subprocess exceeded its time budget."""


DATE_RETRY_TIMEOUTS = (30, 90, 180)


def _git_env() -> dict[str, str]:
    """Do not allow an invoking checkout to redirect candidate Git operations."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true", LC_ALL="C")
    return env


def _git(repo: Path, args: list[str], timeout: int, *, raise_timeout: bool = False) -> str | None:
    """Return stdout on success, or None on failure unless timeout propagation is enabled."""
    try:
        return _git_timed(repo, args, timeout)
    except GitTimeout:
        return None


def _git_timed(repo: Path, args: list[str], timeout: int) -> str | None:
    """Like :func:`_git` but raises :class:`GitTimeout` so callers can retry."""
    try:
        result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=timeout,
                                stdin=subprocess.DEVNULL, env=_git_env(), check=False)
    except subprocess.TimeoutExpired:
        if raise_timeout:
            raise
        return None
    except subprocess.TimeoutExpired as exc:
        raise GitTimeout(str(exc)) from exc
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def pin_channel_commit(repo: Path, channel: str, timeout: int = GIT_TIMEOUT) -> str:
    """Fetch exactly ``refs/heads/<channel>`` and return its immutable commit SHA.

    A refspec pins the intended origin branch; ``FETCH_HEAD`` and tags are never
    trusted as the selected ref.
    """
    if channel not in CHANNELS:
        raise SourceError("Unknown update channel")
    ref = f"refs/remotes/origin/{channel}"
    if _git(repo, ["fetch", "--quiet", "--no-tags", "origin",
                   f"+refs/heads/{channel}:{ref}"], timeout) is None:
        raise SourceError("Could not fetch the selected channel")
    sha = _git(repo, ["rev-parse", "--verify", f"{ref}^{{commit}}"], timeout)
    if not sha or not _SHA.fullmatch(sha):
        raise SourceError("Selected channel did not resolve to an immutable commit")
    return sha


def signed_provenance(repo: Path, commit: str, timeout: int = GIT_TIMEOUT) -> bool:
    """True only when the commit, or a signed tag on it, passes the user's keyring."""
    if not _SHA.fullmatch(commit or ""):
        return False
    if _git(repo, ["verify-commit", commit], timeout) is not None:
        return True
    _git(repo, ["fetch", "--quiet", "--tags", "origin"], timeout)
    tags = (_git(repo, ["tag", "--points-at", commit], timeout) or "").splitlines()
    return any(_git(repo, ["verify-tag", "--", tag], timeout) is not None for tag in tags[:MAX_TAGS])


def export_manifest(repo: Path, commit: str, scratch: Path,
                    timeout: int = GIT_TIMEOUT) -> dict[str, dict]:
    """Export *commit* into a new private *scratch* tree and return its manifest.

    The archive gate validates every entry; a rejected entry or a failed export
    leaves no tree behind and stages nothing.
    """
    archive = Path(scratch) / "candidate.tar"
    try:
        with archive.open("wb") as sink:
            result = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", "-C", str(repo),
                                     "archive", "--format=tar", commit],
                                    stdout=sink, stderr=subprocess.PIPE, timeout=timeout,
                                    stdin=subprocess.DEVNULL, env=_git_env(), check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SourceError(f"Could not export the candidate: {exc}") from exc
    if result.returncode or not archive.stat().st_size:
        raise SourceError("Candidate archive export failed")
    return managed_archive.unpack_archive(archive, Path(scratch) / "tree")


def candidate_manifest(repo: Path, commit: str, *, timeout: int = GIT_TIMEOUT,
                       verify=signed_provenance) -> dict[str, dict]:
    """Verify signed provenance and return the complete SHA-256 manifest."""
    if not _SHA.fullmatch(commit or ""):
        raise SourceError("Candidate commit must be an immutable lowercase SHA")
    if not verify(repo, commit, timeout):
        raise SourceError("Candidate signature could not be verified against a trusted key")
    with tempfile.TemporaryDirectory(prefix="smoothcast-candidate-") as scratch:
        return export_manifest(repo, commit, Path(scratch), timeout)


def commit_display_date(repo: Path, commit: str, timeout: int = GIT_TIMEOUT) -> str | None:
    """Return the UTC committer date, or None for invalid provenance.

    A busy Git process gets three attempts before update preparation defers.
    """
    if not _SHA.fullmatch(commit or ""):
        return None
    args = ["show", "-s", "--format=%cI", commit]
    for limit in (timeout, 3 * timeout, 6 * timeout):
        try:
            value = _git(repo, args, limit, raise_timeout=True)
        except subprocess.TimeoutExpired:
            continue
        break
    else:
        raise SourceError("machine busy: Git timed out reading the candidate commit date; retry later")
    value = None
    # A CPU-starved git is not invalid provenance: retry with longer budgets (#2442).
    budgets = sorted({timeout, *(t for t in DATE_RETRY_TIMEOUTS if t > timeout)})
    for budget in budgets:
        try:
            value = _git_timed(repo, ["show", "-s", "--format=%cI", commit], budget)
            break
        except GitTimeout:
            continue
    else:
        raise SourceBusy("machine busy: git did not answer in time; will retry later")
    if value is None or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})", value
    ):
        return None
    try:
        moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H%M%S")
    except (ValueError, OverflowError):
        return None


def require_free_space(root: Path, entries: object, generations: int = 2) -> None:
    """Refuse to stage unless ``generations`` copies of the candidate fit (#580)."""
    need = 0
    if isinstance(entries, dict):
        for attributes in entries.values():
            size = attributes.get("size") if isinstance(attributes, dict) else None
            if isinstance(size, int) and size > 0:
                need += size
    probe = Path(root)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if shutil.disk_usage(probe).free < need * generations:
        raise SourceError("Not enough free space to stage the update safely")


def stage_trusted_candidate(root: Path, repo: Path, *, channel: str,
                            timeout: int = GIT_TIMEOUT, verify=signed_provenance) -> Path:
    """Pin, verify, export and stage one trusted candidate; never activate it.

    Returns the checksum-verified ``releases/<commit>`` directory. Any failure
    raises :class:`SourceError` (or ``StageError``) leaving the installation,
    ``current``, ``previous`` and user data untouched.
    """
    import managed_generations

    commit = pin_channel_commit(repo, channel, timeout)
    if not verify(repo, commit, timeout):
        raise SourceError("Candidate signature could not be verified against a trusted key")
    stamp = commit_display_date(repo, commit, timeout)
    if stamp is None:
        raise SourceError("Candidate committer date and time could not be verified; update not staged")
    with tempfile.TemporaryDirectory(prefix="smoothcast-candidate-") as scratch:
        entries = export_manifest(repo, commit, Path(scratch), timeout)
        require_free_space(root, entries)
        return managed_generations.stage_local_snapshot(
            root, Path(scratch) / "tree", commit, entries,
            commit_date=stamp)
