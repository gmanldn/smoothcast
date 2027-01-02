"""Self-update core for an installed node: check every ~30 s, stage, then flip when safe (#626/#579).

Everything here is independent of any working directory: the installed revision comes from the
install's own marker, the latest from ``git ls-remote`` and the candidate from a fresh clone, so a
dirty or missing source checkout never blocks an update. Nothing in this module writes the live
install. ``stage_candidate`` only fills ``<stage_root>/<sha12>``; the flip itself is done by
``bounce.py`` through the existing cooperative handoff.

Trust rule (owner decision, 2026-11-28): a candidate is accepted when it is the exact SHA that
``ls-remote`` returned from the official HTTPS origin and the clone's HEAD equals it. A signature,
when present, is still checked and a *bad* one rejects; an unsigned one is accepted under this rule.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ORIGIN = "https://github.com/gmanldn/smoothcast.git"
BRANCH = "refs/heads/develop"
INTERVAL_S = 30.0
JITTER_S = 3.0
MAX_BACKOFF_S = 3600.0
QUIET_S = 120.0          # an upload/transfer file touched this recently means "in flight"
KEEP_STAGED = 2
MAX_STAGE_BYTES = 1 << 30        # unreferenced stages beyond this total are pruned oldest first (#3002)
MAX_STAGE_AGE_S = 7 * 86400.0    # an unreferenced stage older than this is pruned (#3002)
ORPHAN_SCRATCH_AGE_S = 3600.0    # a .fetch-*/.stage-* scratch directory older than this is abandoned
PRUNE_MAX_ENTRIES = 2000         # bound on directory entries and files one prune will look at
PRECHECK_FILE = "precheck.json"   # last passing probe+validation of one candidate (#6926)
PRECHECK_TTL_S = 900.0           # a deferred candidate is re-proven at most this often
PRUNE_BUDGET_S = 10.0            # wall-clock bound on one prune
_SHA = re.compile(r"[0-9a-f]{40}")
_TRANSFER_GLOBS = ("*.partial", ".*.upload.tmp")
REGRESSION_WORKFLOW = "develop-regressions.yml"
BATCH_WORKFLOW = "qualify-test.yml"
BATCH_JOB_NAMES = frozenset({
    "Regressions / Regression suite (ubuntu-24.04)",
    "Regressions / Regression suite (macos-15)",
    "Regressions / Regression suite (windows-2025)",
    "Regressions / Exact-SHA regression verdict",
    "Regressions / Classify release bump",
    "Verify / Test lane",
    "Verify / Fast syntax",
    "Promote test or record red",
})
MAX_JOB_BYTES = 2 * 1024 * 1024
API_ROOT = "https://api.github.com/repos/gmanldn/smoothcast"
VERDICT_TIMEOUT = 8.0
MAX_VERDICT_BYTES = 65536
MAX_VERDICT_RUNS = 20
MAX_CANDIDATE_HISTORY = 100
MAX_RECENT_GREEN_RUNS = 8


class StageError(RuntimeError):
    pass


MAX_JSON_BYTES = 1024 * 1024


def _read_json_object(path: Path) -> dict | None:
    """A small local JSON object, or None for anything hostile or unreadable.

    Only an ordinary file is used (a FIFO or device would block or never end;
    a symlink to a regular file, as dotfile managers create, is fine),
    at most ``MAX_JSON_BYTES`` are read, and bad UTF-8, bad syntax or nesting deep
    enough to raise ``RecursionError`` all read as "absent" instead of aborting a
    timer cycle that has not yet reached its own error handling.
    """
    import json
    import stat as stat_module
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as handle:
            if not stat_module.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            raw = handle.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            return None
        value = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _stage_state(stage_root: Path) -> dict:
    return _read_json_object(Path(stage_root) / "staged.json") or {}


def _write_stage_state(stage_root: Path, state: dict) -> None:
    """Best-effort owner-only display metadata; never an activation credential."""
    import json
    path = Path(stage_root) / "staged.json"
    tmp = path.with_name(path.name + ".tmp")
    try:
        Path(stage_root).mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
        if os.name != "nt":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        pass


def record_verdict(stage_root: Path, sha: str, qualified: bool, *, now: float | None = None) -> None:
    """Remember the last verdict for the current stage so Preferences can stay honest offline."""
    state = _stage_state(stage_root)
    if state.get("commit") != sha:
        return
    state.update({"qualified": bool(qualified), "checked_at": int(time.time() if now is None else now)})
    _write_stage_state(stage_root, state)


def _tree_manifest(root: Path, *, flat_install: bool = False) -> tuple[dict, str | None]:
    """Manifest of ordinary files under ``root`` for restart-scope comparison.

    Reuses ``install_location.IGNORED`` (bytecode caches, the venv/runtime, Git
    metadata, the build/source markers and tool caches) so a clone and an install
    compare on loaded source only. A symlink, special file, unreadable file or any
    staging bound fails safe with a reason. Mirrors ``managed_generations`` bounds.
    """
    import hashlib
    import install_location
    import managed_generations as mg
    import stat as stat_module

    # A flat installation can coexist with many immutable historical releases.
    # Those generations and the supervisor's bookkeeping are not loaded source.
    # Never exclude them from candidate/export or managed-generation validation.
    flat_files = set()
    if flat_install:
        import managed_activation as ma
        flat_files = {ma.ACTIVE, ma.JOURNAL, ma.LEASE, ma.MARKER,
                      install_location.BOOT_SERVICE_MARKER}

    def excluded(name: str) -> bool:
        return name in install_location.IGNORED or name.endswith(".pyc")

    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        return {}, "unreadable"
    manifest: dict[str, dict] = {}
    total = 0
    def traversal_failed(exc: OSError) -> None:
        raise exc  # os.walk otherwise silently omits unreadable directories

    try:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=traversal_failed):
            rel_dir = os.path.relpath(dirpath, root)
            rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")
            kept = []
            for name in dirnames:
                if excluded(name) or (flat_install and not rel_dir and name == "releases"):
                    continue
                if (Path(dirpath) / name).is_symlink():
                    return {}, "unreadable"
                kept.append(name)
            dirnames[:] = kept
            for name in filenames:
                if excluded(name) or (not rel_dir and name in flat_files):
                    continue
                relative = f"{rel_dir}/{name}" if rel_dir else name
                path = Path(dirpath) / name
                info = path.lstat()
                if stat_module.S_ISLNK(info.st_mode) or not stat_module.S_ISREG(info.st_mode):
                    return {}, "unreadable"
                if info.st_size > mg.MAX_FILE_BYTES or len(manifest) + 1 > mg.MAX_FILES:
                    return {}, "oversized"
                digest = hashlib.sha256()
                size = 0
                with path.open("rb") as handle:
                    while block := handle.read(mg.BUFFER):
                        size += len(block)
                        if size > mg.MAX_FILE_BYTES:
                            return {}, "oversized"
                        digest.update(block)
                total += size
                if total > mg.MAX_TOTAL_BYTES:
                    return {}, "oversized"
                if size != info.st_size:
                    return {}, "unreadable"
                manifest[relative] = {"size": size, "sha256": digest.hexdigest()}
    except OSError:
        return {}, "unreadable"
    return manifest, None



def _running_tree(installed: Path) -> tuple[Path | None, str | None]:
    """Use the same verified generation selection as the update baseline."""
    installed = Path(installed)
    # An existing current directory is not proof of a launchable generation.
    # Match the selector's verified current/previous/flat fallback (#4862).
    commit = managed_running_commit(installed)
    if isinstance(commit, str) and _SHA.fullmatch(commit):
        return installed / "releases" / commit, commit
    try:
        import checkout_refresh
        revision = checkout_refresh.installed_revision(installed)
    except Exception:  # noqa: BLE001 - a missing marker means no baseline, not a crash
        revision = None
    if isinstance(revision, str) and _SHA.fullmatch(revision):
        return installed, revision
    return None, None


def _stage_reader(root: Path):
    def read(relative: str) -> bytes | None:
        import restart_scope
        try:
            with (Path(root) / relative).open("rb") as handle:
                raw = handle.read(restart_scope.MAX_VERSION_BYTES + 1)
        except OSError:
            return None
        return raw if len(raw) <= restart_scope.MAX_VERSION_BYTES else None
    return read


def _stage_commit(stage: Path) -> str | None:
    commit = _stage_state(Path(stage).parent).get("commit")
    if isinstance(commit, str) and _SHA.fullmatch(commit):
        return commit
    try:
        import version
        revision = version.read_checkout_revision(stage)
    except Exception:  # noqa: BLE001 - an unreadable candidate has no identity
        revision = None
    return revision if isinstance(revision, str) and _SHA.fullmatch(revision) else None


def scope_for_stage(installed: Path, stage: Path, *, loaded_commit: str | None = None) -> dict:
    """Advisory restart-scope verdict for a staged candidate against the running build.

    Pure display/decision data from the #1971 classifier: it reads the two trees'
    manifests plus ``src/version.py`` only, changes no activation behaviour, and
    never raises. Unknown or unreadable input fails safe to ``core``.
    """
    import restart_scope
    if loaded_commit is None:
        running_root, running_commit = _running_tree(Path(installed))
    else:
        # Only an independently verified immutable live generation may
        # override the selected on-disk tree as the comparison baseline.
        import managed_activation
        running_root, running_commit = None, None
        if _SHA.fullmatch(loaded_commit):
            try:
                managed_activation.verify_release(installed, loaded_commit)
                running_root = Path(installed) / "releases" / loaded_commit
                running_commit = loaded_commit
            except (OSError, ValueError, RuntimeError):
                pass
    result = {"scope": restart_scope.SCOPE_CORE, "reason": "no_baseline", "total_changed": 0,
              "core_paths": [], "scope_for": _stage_commit(Path(stage)),
              "scope_against": running_commit}
    if running_root is None or running_commit is None:
        return result
    old_manifest, old_error = _tree_manifest(
        running_root, flat_install=running_root == Path(installed))
    if old_error is not None:
        result["reason"] = "oversized" if old_error == "oversized" else "unreadable_running_tree"
        return result
    if running_root.parent.name == "releases":
        old_manifest.pop("stage-manifest.json", None)  # generated, not candidate source
    new_manifest, new_error = _tree_manifest(Path(stage))
    if new_error is not None:
        result["reason"] = "oversized" if new_error == "oversized" else "unreadable_stage"
        return result
    verdict = restart_scope.classify(old_manifest, new_manifest,
                                     read_old=_stage_reader(running_root),
                                     read_new=_stage_reader(Path(stage)))
    return {"scope": verdict.scope, "reason": verdict.reason,
            "total_changed": verdict.total_changed, "core_paths": list(verdict.core_paths),
            "scope_for": result["scope_for"], "scope_against": running_commit}


def _bounded_scope(verdict: dict) -> dict:
    core = verdict.get("core_paths")
    core_paths = [str(path)[:200] for path in core if isinstance(path, str)][:20] \
        if isinstance(core, (list, tuple)) else []
    scope = verdict.get("scope")
    total = verdict.get("total_changed")
    return {"scope": scope if scope in ("none", "core") else "core",
            "reason": str(verdict.get("reason") or "")[:64],
            "total_changed": total if type(total) is int and total >= 0 else 0,
            "core_paths": core_paths, "truncated": bool(isinstance(core, (list, tuple)) and len(core) > 20),
            "scope_for": verdict.get("scope_for"), "scope_against": verdict.get("scope_against")}


def record_scope(stage_root: Path, sha: str, verdict: dict) -> None:
    """Merge an advisory restart scope into the current stage only; never an activation credential."""
    state = _stage_state(stage_root)
    if state.get("commit") != sha:
        return
    state["restart_scope"] = _bounded_scope(verdict)
    _write_stage_state(stage_root, state)


# A staged identity is a human label, never control data. Bound its length and
# reject anything outside the display charset so a hostile stage cannot inject
# markup or multi-line text into a widget.
_IDENTITY_LIMIT = 100
_IDENTITY_ALLOWED = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ._:+-")


def candidate_identity(stage: Path, revision: str) -> str | None:
    """Version, commit datetime and release name for a staged checkout; offline, never executes it."""
    import commit_identity
    import version
    semantic = version.read_checkout_version(Path(stage) / "src" / "version.py")
    if not semantic:
        return None
    label = commit_identity.display_label(
        f"v{semantic}", revision, commit_identity.read_checkout_commit_date(Path(stage), revision))
    if not label or len(label) > _IDENTITY_LIMIT or not set(label) <= _IDENTITY_ALLOWED:
        return None
    return label


def record_candidate_identity(stage_root: Path, sha: str, stage: Path) -> None:
    """Merge the staged candidate's display identity into the current stage only."""
    label = candidate_identity(Path(stage), sha)
    if label is None:
        return
    state = _stage_state(stage_root)
    if state.get("commit") != sha:
        return
    if state.get("candidate_identity") == label:
        return
    state["candidate_identity"] = label
    _write_stage_state(stage_root, state)


PANES_TIMEOUT_S = 10.0
PANES_MAX_BYTES = 4096
_PANE_NAME = re.compile(r"\*|[A-Za-z0-9_]{1,32}")  # core "*" or a camelCase pane id
_PANE_BUILD = re.compile(r"[0-9a-f]{12}")


def candidate_panes(stage: Path, *, run=subprocess.run) -> dict | None:
    """Per-pane build ids of a staged tree for the silent-update splash, or None.

    Advisory display data only: it never gates activation, and any failure
    (timeout, non-zero exit, oversize or malformed output) means "show the splash".
    """
    import json
    src = str(Path(stage) / "src")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON"))}
    env["PYTHONPATH"] = src
    try:
        done = run([sys.executable, "-m", "portal_pane_builds"], cwd=src, env=env,
                   capture_output=True, text=True, timeout=PANES_TIMEOUT_S, check=False,
                   stdin=subprocess.DEVNULL)
        text = done.stdout
        if done.returncode != 0 or not isinstance(text, str) or len(text) > PANES_MAX_BYTES:
            return None
        data = json.loads(text)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return None
    if not isinstance(data, dict) or set(data) != {"schema", "panes"}:
        return None
    schema, panes = data["schema"], data["panes"]
    if (type(schema) is not int or not isinstance(panes, dict) or len(panes) > 6
            or not all(isinstance(k, str) and _PANE_NAME.fullmatch(k) and isinstance(v, str)
                       and _PANE_BUILD.fullmatch(v) for k, v in panes.items())):
        return None
    return {"schema": schema, "panes": dict(panes)}


def record_candidate_panes(stage_root: Path, sha: str, stage: Path, *, run=subprocess.run) -> None:
    """Store ``candidate_panes`` on the current stage state; omit it on any failure."""
    state = _stage_state(stage_root)
    if state.get("commit") != sha:
        return
    panes = candidate_panes(stage, run=run)
    if panes is None:
        if "candidate_panes" not in state:
            return
        state.pop("candidate_panes")
    else:
        state["candidate_panes"] = panes
    _write_stage_state(stage_root, state)


def _record_stage_scope(stage_root: Path, sha: str, stage: Path, installed: Path) -> None:
    """Compute and persist the scope and identity once per newly staged candidate."""
    record_candidate_identity(stage_root, sha, stage)
    state = _stage_state(stage_root)
    if state.get("commit") != sha:
        return
    if "candidate_panes" not in state:
        record_candidate_panes(stage_root, sha, stage)
        state = _stage_state(stage_root)
    _, running_commit = _running_tree(Path(installed))
    existing = state.get("restart_scope")
    if (isinstance(existing, dict) and existing.get("scope_for") == sha
            and existing.get("scope_against") == running_commit):
        return
    record_scope(stage_root, sha, scope_for_stage(Path(installed), Path(stage)))




def next_delay(failures: int = 0, rng=random.random) -> float:
    """Seconds until the next check: 30 s plus jitter, doubling per consecutive failure (capped)."""
    base = min(INTERVAL_S * (2 ** min(max(failures, 0), 7)), MAX_BACKOFF_S)
    return base + rng() * JITTER_S


def _git(*args: str, cwd: Path | None = None, timeout: float = 30.0, run=subprocess.run) -> str:
    # Discovery and clone must not read repository-local Git configuration
    # from the directory that launched the installed application.
    if cwd is None:
        with tempfile.TemporaryDirectory(prefix="smoothcast-git-") as isolated:
            return _git(*args, cwd=Path(isolated), timeout=timeout, run=run)
    cwd = Path(cwd).absolute()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    # Ignore user/system Git config so url.insteadOf cannot redirect origin (#3057).
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true", LC_ALL="C",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
               GIT_CONFIG_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1",
               GIT_CEILING_DIRECTORIES=str(cwd.parent))
    cmd, extra = _lower(["git", *(("-C", str(cwd)) if cwd else ()), *args])
    try:
        done = run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env,
                   stdin=subprocess.DEVNULL, check=True, **extra)
    except subprocess.CalledProcessError as exc:
        # POSIX nice reports a missing executable with status 127. macOS can
        # also find the Git shim but lack the developer tools it delegates to.
        if ((cmd[0] != "git" and exc.returncode == 127)
                or (sys.platform == "darwin" and (exc.stderr or "").startswith("xcode-select:"))):
            raise FileNotFoundError("Git is unavailable") from exc
        raise
    return done.stdout.strip()


def latest_tip(*, origin: str = ORIGIN, run=subprocess.run) -> str | None:
    """Exact develop tip from the official origin, or None (offline, odd answer, timeout)."""
    try:
        line = _git("ls-remote", "--exit-code", origin, BRANCH, timeout=10.0, run=run)
    except FileNotFoundError:
        if origin != ORIGIN:
            return None
        import managed_fetch               # no git on this machine: ask GitHub over HTTPS (#1695)
        return managed_fetch.latest_tip()
    except (OSError, subprocess.SubprocessError):
        return None
    tip, sep, ref = line.partition("\t")
    return tip if sep and ref == BRANCH and _SHA.fullmatch(tip) else None


def _verdict_payload(url: str) -> object:
    """One bounded anonymous GET of the public Actions API; never sends credentials."""
    import json
    import urllib.request
    import managed_fetch                   # official-host check + redirect re-check (#2890)
    if not managed_fetch.official_url(url):
        raise ValueError("verdict endpoint is not an official host")
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "smoothcast-updater",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with managed_fetch.default_open(request, VERDICT_TIMEOUT) as response:
        if getattr(response, "status", 200) != 200:
            raise ValueError("verdict endpoint refused the request")
        # Job metadata includes step lists; bound that endpoint separately.
        limit = MAX_JOB_BYTES if "/jobs?" in url else MAX_VERDICT_BYTES
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("verdict response is too large")
    return json.loads(raw.decode("utf-8"))


def _batch_qualified(sha: str, fetch) -> bool:
    """Exact completed batch, not a green idle/cooldown plan or a red report."""
    url = (f"{API_ROOT}/actions/workflows/{BATCH_WORKFLOW}/runs"
           f"?head_sha={sha}&branch=develop&status=success&per_page=5")
    try:
        payload = fetch(url)
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        if not isinstance(runs, list) or len(runs) > 5:
            return False
        for row in runs:
            if (not isinstance(row, dict) or row.get("head_sha") != sha
                    or row.get("head_branch") != "develop"
                    or row.get("event") not in ("schedule", "workflow_dispatch", "push")
                    or row.get("status") != "completed" or row.get("conclusion") != "success"
                    or type(row.get("id")) is not int or row["id"] <= 0):
                continue
            jobs_payload = fetch(f"{API_ROOT}/actions/runs/{row['id']}/jobs?per_page=100")
            jobs = jobs_payload.get("jobs") if isinstance(jobs_payload, dict) else None
            if (not isinstance(jobs, list) or not 0 < len(jobs) < 100
                    or jobs_payload.get("total_count") != len(jobs)
                    or any(not isinstance(job, dict) or not isinstance(job.get("name"), str)
                           for job in jobs)):
                continue
            results = {job["name"]: job.get("conclusion") for job in jobs}
            if len(results) != len(jobs):
                continue
            if not all(results.get(name) == "success" for name in BATCH_JOB_NAMES):
                continue
            advisory = {"Close verified tickets (advisory)", "Mark covered tickets tested",
                        "Browser journeys (advisory evidence)"}
            if any(result in ("failure", "cancelled", "timed_out", "action_required")
                   for name, result in results.items() if name not in advisory):
                continue
            return True
    except Exception:  # noqa: BLE001 - unavailable evidence never qualifies
        return False
    return False


def qualified_regression(sha: str, *, fetch=_verdict_payload) -> bool:
    """Accept a legacy green deployment gate or an exact fully green batch.

    Deferred MINOR/MAJOR pushes are deliberately non-green for old clients.
    A later full qualification of that identical SHA supplies independent
    evidence; a green planning-only run cannot authorise activation.
    """
    if not _SHA.fullmatch(sha or ""):
        return False
    url = (f"{API_ROOT}/actions/workflows/{REGRESSION_WORKFLOW}/runs"
           f"?head_sha={sha}&per_page={MAX_VERDICT_RUNS}")
    try:
        payload = fetch(url)
    except Exception:  # noqa: BLE001 - legacy evidence unavailable; check independent batch evidence
        payload = None
    runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
    if isinstance(runs, list) and 0 < len(runs) <= MAX_VERDICT_RUNS:
        exact = [row for row in runs if isinstance(row, dict) and row.get("head_sha") == sha]
        if exact and all(row.get("status") == "completed" and row.get("conclusion") == "success"
                         for row in exact):
            return True
    return _batch_qualified(sha, fetch)


def _first_parent_history(repo: Path, ref: str, run=subprocess.run) -> list[str]:
    """Bound the release lineage; never select a side-branch commit."""
    raw = _git("rev-list", "--first-parent", f"--max-count={MAX_CANDIDATE_HISTORY}",
               ref, cwd=repo, timeout=15.0, run=run)
    commits = raw.splitlines()
    if not commits or len(commits) > MAX_CANDIDATE_HISTORY or any(
            not _SHA.fullmatch(commit) for commit in commits):
        raise StageError("could not prove develop release history")
    return commits


def latest_qualified_tip(stage_root: Path, installed_rev: str | None, *,
                         tip_fn=latest_tip, verdict_fn=qualified_regression,
                         fetch=_verdict_payload, run=subprocess.run) -> str | None:
    """Prefer a newer green release even while the moving branch tip is pending.

    The recent-success API is only a hint. Git first-parent history determines
    ordering and membership; the exact-SHA verdict is independently rechecked.
    If no older candidate is proven, retain the existing tip/wait behavior.
    """
    tip = tip_fn()
    if not tip or tip == installed_rev or not _SHA.fullmatch(installed_rev or ""):
        return tip
    if verdict_fn(tip):
        return tip
    try:
        green = set()
        try:
            url = (f"{API_ROOT}/actions/workflows/{REGRESSION_WORKFLOW}/runs"
                   f"?branch=develop&status=success&per_page={MAX_RECENT_GREEN_RUNS}")
            payload = fetch(url)
            runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
            if isinstance(runs, list) and len(runs) <= MAX_RECENT_GREEN_RUNS:
                green.update(item["head_sha"] for item in runs if isinstance(item, dict)
                             and isinstance(item.get("head_sha"), str) and _SHA.fullmatch(item["head_sha"])
                             and item.get("status") == "completed" and item.get("conclusion") == "success")
        except Exception:  # noqa: BLE001 - independently try batch discovery
            pass
        # Batch runs are discovery hints only; every candidate still needs
        # its exact job-level verdict and forward develop lineage.
        try:
            batch_url = (f"{API_ROOT}/actions/workflows/{BATCH_WORKFLOW}/runs"
                         f"?branch=develop&status=success&per_page={MAX_RECENT_GREEN_RUNS}")
            batch = fetch(batch_url)
            batch_runs = batch.get("workflow_runs") if isinstance(batch, dict) else None
            if isinstance(batch_runs, list) and len(batch_runs) <= MAX_RECENT_GREEN_RUNS:
                green.update(item["head_sha"] for item in batch_runs if isinstance(item, dict)
                             and isinstance(item.get("head_sha"), str) and _SHA.fullmatch(item["head_sha"])
                             and item.get("status") == "completed" and item.get("conclusion") == "success")
        except Exception:  # noqa: BLE001 - legacy hints remain usable if batch lookup fails
            pass
        if not green:
            return tip
        Path(stage_root).mkdir(parents=True, exist_ok=True)
        try:
            cache = _sync_cache(Path(stage_root), ORIGIN, run)
            history = _first_parent_history(cache, BRANCH, run)
            forward = lambda base, cand: is_forward(cache, base, cand, run=run)  # noqa: E731
        except FileNotFoundError:            # no git on this machine: same walk over HTTPS (#1695)
            import managed_fetch
            history = managed_fetch.recent_history(MAX_CANDIDATE_HISTORY)
            forward = managed_fetch.is_forward
        # Require the selected tip to still be on the fetched branch and
        # inspect only revisions at or before that snapshot.
        if tip not in history:
            return tip
        for candidate in history[history.index(tip):]:
            if candidate == installed_rev:
                break
            if candidate in green and forward(installed_rev, candidate):
                if verdict_fn(candidate):
                    return candidate
    except (OSError, ValueError, StageError, subprocess.SubprocessError):
        pass
    except Exception as exc:  # noqa: BLE001 - an HTTP history failure only means: keep the plain tip
        import managed_fetch
        if not isinstance(exc, managed_fetch.FetchError):
            raise
    return tip


_SYNTAX_CHECK = (
    "import ast,pathlib;"
    "paths=[*pathlib.Path('src').rglob('*.py'),*pathlib.Path('setup').rglob('*.py')];"
    "[ast.parse(p.read_text(encoding='utf-8')) for p in paths];"
    "ast.parse(pathlib.Path('sc.py').read_text(encoding='utf-8'))")


def health_probe(stage: Path, *, installed: Path | None = None, env_ok=None, run=subprocess.run) -> bool:
    """GUI-free pre-activation check: every staged source parses and the runtime is usable.

    Parsing catches a candidate that could never start without executing it or
    writing bytecode into the verified checkout. ``managed_probe`` then checks the
    interpreter, GTK/cast imports and media tools. Anything unverifiable is False.
    """
    import sys
    stage = Path(stage)
    import managed_probe
    if not managed_probe.entry_present(stage):
        return False
    try:
        cmd, extra = _lower([sys.executable, "-c", _SYNTAX_CHECK])
        done = run(cmd, cwd=str(stage), capture_output=True, timeout=120, check=False, **extra)
        if done.returncode != 0:
            return False
        if env_ok is None:
            import managed_probe
            # The systemd timer may run under system Python, which has no
            # SmoothCast dependencies. A source stage has no venv yet; check
            # it against the existing installed runtime, without changing it.
            root = Path(installed) if installed is not None else Path(__file__).resolve().parents[1]
            runtime = next((root / part for part in managed_probe.VENV_PYTHONS
                            if (root / part).is_file()), None)
            def env_ok(candidate):
                return managed_probe.default_probe(candidate, fallback_python=runtime)
        return bool(env_ok(stage))
    except Exception:  # noqa: BLE001 - an unverifiable stage must never be activated
        return False


def stage_candidate(stage_root: Path, tip: str, *, origin: str = ORIGIN, run=subprocess.run) -> Path:
    """Clone develop at exactly ``tip`` into ``stage_root/<sha12>`` (reused when already staged).

    Raises StageError on any mismatch; the live install and earlier stages are never touched.
    """
    if origin != ORIGIN or not _SHA.fullmatch(tip or ""):
        raise StageError("candidate is not an exact commit from the official origin")
    final = Path(stage_root) / tip[:12]
    if final.exists() or final.is_symlink():
        # Never remove a stage another installer may already be reading.
        # A reused checkout must still match the pinned revision and be clean.
        _verify_stage(final, tip, run)
        return final
    Path(stage_root).mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=".stage-", dir=stage_root))
    try:
        cache = _sync_cache(Path(stage_root), origin, run)
        if tip not in _first_parent_history(cache, BRANCH, run):
            raise StageError("candidate is not on recent develop release history")
        work = scratch / "src"
        # A normal local clone owns its object references. Unlike --shared,
        # deleting/rebuilding the download cache cannot invalidate this stage.
        _git("clone", "--quiet", "--branch", "develop", str(cache.absolute()), str(work.absolute()),
             timeout=120.0, run=run)
        if tip not in _first_parent_history(work, BRANCH, run):
            raise StageError("candidate is not on cloned develop release history")
        _verify_signature_if_present(work, tip, run)
        _git("-c", "core.hooksPath=/dev/null", "reset", "--hard", tip, cwd=work, timeout=60.0, run=run)
        _verify_stage(work, tip, run)
        if final.exists() or final.is_symlink():
            _verify_stage(final, tip, run)
        else:
            os.replace(work, final)
    except (OSError, subprocess.SubprocessError) as exc:
        raise StageError(f"staging failed: {type(exc).__name__}") from exc
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    state = _stage_state(stage_root)
    if state.get("commit") != tip:
        state = {"commit": tip, "staged_at": int(time.time())}
    _write_stage_state(stage_root, state)
    prune(stage_root)
    return final


def stage_installed(stage_root: Path, tip: str) -> Path:
    """Installed-copy staging: the pinned HTTPS archive, no git needed; a clone only as a fallback (#1695)."""
    import managed_fetch
    try:
        stage = managed_fetch.fetch_stage(stage_root, tip)
    except managed_fetch.FetchError:
        return stage_candidate(stage_root, tip)
    try:
        os.utime(stage)     # a reused stage is the newest, never the one pruned
    except OSError:
        pass
    state = _stage_state(stage_root)
    if state.get("commit") != tip:      # the archive path never recorded the candidate (#3002)
        _write_stage_state(stage_root, {"commit": tip, "staged_at": int(time.time())})
    prune(stage_root)    # archive stages were never pruned: one directory per tip, forever
    return stage


def _verify_stage(work: Path, tip: str, run) -> None:
    """Recheck a staged checkout before reuse; never execute its bootstrap to verify it."""
    import managed_fetch
    if managed_fetch.is_archive_stage(work):
        try:
            managed_fetch.verify_stage(work, tip)
        except managed_fetch.FetchError as exc:
            raise StageError(str(exc)) from exc
        return
    try:
        if work.is_symlink() or not work.is_dir():
            raise StageError("staged path is not a private checkout directory")
        if _git("rev-parse", "HEAD", cwd=work, timeout=10.0, run=run) != tip:
            raise StageError("staged revision does not match pinned candidate")
        if _git("status", "--porcelain", "--untracked-files=all", cwd=work,
                timeout=30.0, run=run):
            raise StageError("staged checkout has local changes; refusing activation")
        _verify_signature_if_present(work, tip, run)
    except (OSError, subprocess.SubprocessError) as exc:
        raise StageError("staged checkout could not be verified") from exc


def _sync_cache(stage_root: Path, origin: str, run) -> Path:
    """One persistent bare repo of develop: first run clones, later runs fetch only the new commits."""
    cache = Path(stage_root) / ".cache.git"
    previous = cache.with_name(".cache-previous.git")
    for path in (cache, previous):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise StageError("download cache must be a real directory")
    # Recover a process interrupted between the two same-filesystem renames.
    # If both directories exist, publication completed; retain the previous
    # directory until a successful fetch confirms the published cache is usable.
    if previous.exists() and not cache.exists():
        os.replace(previous, cache)
    if (cache / "HEAD").is_file():
        try:
            _git("fetch", "--quiet", "--no-tags", origin, "+refs/heads/develop:refs/heads/develop",
                 cwd=cache, timeout=120.0, run=run)
            if previous.exists():
                shutil.rmtree(previous, ignore_errors=True)
            return cache
        except FileNotFoundError:
            raise                          # missing Git does not invalidate the cache
        except (OSError, subprocess.SubprocessError):
            pass                               # damaged cache: rebuild it once below
    if previous.exists():
        # Two existing caches with failed validation are ambiguous. Never
        # overwrite the only remaining recovery copy.
        raise StageError("download cache recovery pending; previous cache retained")
    # Rebuild beside the old cache: a failed clone (the network that broke the fetch
    # is usually still down) must not also destroy the cache we already have.
    fresh = Path(tempfile.mkdtemp(prefix=".cache-rebuild-", dir=stage_root))
    try:
        _git("clone", "--quiet", "--bare", "--no-tags", "--single-branch", "--branch", "develop", origin,
             str((fresh / "repo").absolute()), timeout=600.0, run=run)
        if cache.exists():
            os.replace(cache, previous)
        try:
            os.replace(fresh / "repo", cache)
        except OSError:
            # If the rollback also fails, leave the recovery copy outside
            # scratch cleanup; the next sync restores it before any fetch.
            if previous.exists() and not cache.exists():
                os.replace(previous, cache)
            raise
        if previous.exists():
            shutil.rmtree(previous, ignore_errors=True)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    return cache


def _verify_signature_if_present(work: Path, tip: str, run) -> None:
    """Unsigned is accepted by the pinned-SHA rule; a signature that is present and BAD is not."""
    status = _git("log", "-1", "--format=%G?", tip, cwd=work, timeout=10.0, run=run)
    if status in ("B", "R"):    # B bad signature, R revoked key
        raise StageError("candidate has a bad signature; refusing")


def _referenced_stages(stage_root: Path, installed: Path | None) -> set[str]:
    """sha12 names the staged/running/active state points at; unreadable state protects nothing extra."""
    names: set[str] = set()

    def add(value: object) -> None:
        if isinstance(value, str) and _SHA.fullmatch(value):
            names.add(value[:12])

    add(_stage_state(stage_root).get("commit"))
    add((_read_json_object(Path(stage_root).parent / "running-build.json") or {}).get("revision"))
    if installed is not None:
        active = _read_json_object(Path(installed) / "active.json") or {}
        add(active.get("current"))
        add(active.get("previous"))
    return names


def _tree_bytes(path: Path, deadline: float, budget: list[int]) -> int:
    """Apparent size without following symlinks; bounded by entry count and time."""
    total = 0
    pending = [path]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    budget[0] -= 1
                    if budget[0] <= 0 or time.monotonic() > deadline:
                        return total
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _remove_child(root: Path, child: Path) -> None:
    """Delete one direct child of ``root``; a symlink or anything resolving elsewhere is refused."""
    try:
        if child.is_symlink() or child.resolve().parent != root:
            return
        shutil.rmtree(child, ignore_errors=True)
    except (OSError, RuntimeError):
        pass


def prune(stage_root: Path, keep: int = KEEP_STAGED, *, installed: Path | None = None,
          max_bytes: int = MAX_STAGE_BYTES, max_age: float = MAX_STAGE_AGE_S,
          now: float | None = None) -> None:
    """Bound the staging cache (#3002); best-effort, bounded in time and entries, never raises.

    Always kept: every stage ``staged.json``, ``running-build.json`` or ``active.json`` (current/previous)
    names, plus the newest two. Any further stage inside ``keep`` is kept unless older than ``max_age``
    or the total exceeds ``max_bytes`` (oldest first); every other stage is removed. Abandoned ``.fetch-*``/``.stage-*``/``.cache-rebuild-*`` scratch directories
    older than an hour are removed; a younger one may be a fetch in progress and is never touched.
    """
    try:
        root = Path(stage_root).resolve()
        now = time.time() if now is None else now
        deadline = time.monotonic() + PRUNE_BUDGET_S
        entries = []
        with os.scandir(root) as it:
            for index, entry in enumerate(it):
                if index >= PRUNE_MAX_ENTRIES:
                    break
                entries.append(entry)
        stages: list[tuple[float, Path]] = []
        for entry in entries:
            try:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
                mtime = entry.stat(follow_symlinks=False).st_mtime
            except OSError:
                continue
            path = root / entry.name
            if entry.name.startswith((".fetch-", ".stage-", ".cache-rebuild-")):
                if abs(now - mtime) > ORPHAN_SCRATCH_AGE_S:   # a future stamp is as untrustworthy as an old one
                    _remove_child(root, path)
            elif not entry.name.startswith("."):
                stages.append((mtime, path))
        stages.sort(key=lambda item: item[0], reverse=True)
        referenced = _referenced_stages(root, installed)
        hard = {p.name for _, p in stages[:min(max(0, keep), KEEP_STAGED)]}   # never aged out
        soft = {p.name for _, p in stages[KEEP_STAGED:max(0, keep)]}          # only when ``keep`` > 2
        budget = [PRUNE_MAX_ENTRIES * 50]
        sizes = {p: _tree_bytes(p, deadline, budget) for _, p in stages}
        total = sum(sizes.values())
        for mtime, path in reversed(stages):          # oldest first
            if path.name in referenced or path.name in hard or time.monotonic() > deadline:
                continue
            # outside the newest ``keep``: always; inside it: only when too old or over the byte bound
            if path.name not in soft or now - mtime > max_age or total > max_bytes:
                _remove_child(root, path)
                total -= sizes.get(path, 0)
    except Exception:  # noqa: BLE001 - housekeeping never affects an update cycle
        return


def retire_old_releases(installed: Path) -> list[str]:
    """Best-effort retirement of superseded managed generations from the daemon cycle (#3002).

    The launcher retires after an acknowledged activation; this covers a launcher that never got to
    (killed, crashed, activation settled by recovery). ``retire_generations`` refuses during an open
    transaction, a live lease or an unknowable live set, so it is safe to call every cycle.
    """
    try:
        import managed_retire
        import managed_startup
        if not managed_startup.activated(Path(installed)):
            return []
        return managed_retire.retire_generations(Path(installed))
    except Exception:  # noqa: BLE001
        return []


def transfers_busy(roots, *, now: float | None = None, quiet_s: float = QUIET_S) -> bool | None:
    """True when an upload/transfer file was touched within ``quiet_s``; None when unreadable (treat as busy)."""
    now = time.time() if now is None else now
    try:
        for root in roots:
            root = Path(root)
            if not root.is_dir():
                continue
            for pattern in _TRANSFER_GLOBS:
                for path in root.glob(pattern):
                    # a stamp far in the future is as untrustworthy as an old one (clock step)
                    if abs(now - path.stat().st_mtime) < quiet_s:
                        return True
    except OSError:
        return None
    return False


def playback_handoff_blocks(facts: dict) -> bool:
    """True when live playback has a bound update handoff (#8233) that is not COMMITTED.

    Facts without a ``handoff`` are unchanged (legacy path). A present handoff of any other
    type, or one not in the committed state, blocks; this never authorises anything itself.
    """
    if "handoff" not in facts or not facts.get("playback"):
        return False
    import update_handoff
    h = facts["handoff"]
    return not (isinstance(h, update_handoff.Handoff) and h.state == update_handoff.COMMITTED)


def decide_flip(*, installed: bool, enabled: bool, running_commit: str | None, staged_commit: str | None,
                primaries: int, playback: bool | None, handoff_ok: bool,
                transfers: bool | None, qualified: bool = False, restart_scope: object = None,
                scope_against: str | None = None, pending_transaction: bool = False,
                install_lock_held: bool = False) -> tuple[str, str]:
    """Pure gate: (action, message). Actions: none | wait | start | settle. Unknown facts fail closed.

    ``settle`` (#1976) activates a qualified candidate whose restart scope is exactly ``"none"`` against
    the build that is running now, without any process action; it needs no primaries/playback facts.
    Anything missing, malformed or contradictory falls through to the pre-existing decision unchanged.

    ``flip`` (automatic handoff of a running GUI) is no longer returned (#2438);
    ``run_once`` keeps handling it for the manual path and older callers.
    """
    if not installed:
        return "none", "Not an installed build; it updates through its checkout."
    if not enabled:
        return "none", "Automatic updates are off."
    if not staged_commit:
        return "none", "No newer build is staged."
    if staged_commit == running_commit:
        return "none", "Already running the staged build."
    if qualified is not True:
        return "wait", "Update staged; exact-SHA regression verdict is not green yet."
    if transfers is not False:
        return "wait", "Update staged; waiting for uploads or mesh transfers to finish."
    if (restart_scope == "none" and running_commit and scope_against == running_commit
            and pending_transaction is False and install_lock_held is False):
        return "settle", f"Applying {staged_commit[:12]}; no restart is needed."
    if type(primaries) is not int or primaries < 0:
        return "wait", "Update staged; running process count is unknown."
    if primaries == 0:
        return ("wait", "Update staged; playback state is unknown.") if playback is not False else (
            "start", f"Installing {staged_commit[:12]}; nothing is running.")
    if primaries != 1:
        return "wait", "Update staged; more than one SmoothCast is running."
    # Owner ruling (#1973, #2438): the automatic cycle never bounces a running
    # GUI. The user's Update press restarts into the staged build (manual path).
    return "wait", f"Update {staged_commit[:12]} staged; press Update in SmoothCast to restart into it."


# ---- one automatic cycle -------------------------------------------------------------------

def automatic_retry_blocked(installed: Path, tip: str) -> bool:
    """Do not repeatedly restart into the exact generation that rolled back.

    The activation journal is local, durable and scoped to this installation.
    Explicit manual apply is unaffected; a different commit is not blocked.
    Unreadable activation state must not trigger an unattended restart.
    """
    import managed_activation

    try:
        journal = managed_activation._load_journal(Path(installed))
    except (managed_activation.ActivationError, OSError):
        return True
    return bool(journal and journal["state"] == "rolled_back" and journal["to"] == tip)


def _precheck_key(tip: str, f: dict) -> list:
    return [tip, f.get("running_commit"), f.get("applied_commit")]


def _precheck_fresh(stage_root: Path, key: list, now: float) -> bool:
    """True when this exact candidate and baseline passed probe+validation moments ago.

    The staged tree is still re-verified each cycle by ``stage_fn``, activation
    re-validates, and only a local, size-bounded, private file is read; anything odd is a miss.
    """
    record = _read_json_object(Path(stage_root) / PRECHECK_FILE) or {}
    at = record.get("at")
    return (record.get("key") == key and isinstance(at, (int, float)) and not isinstance(at, bool)
            and 0 <= now - at <= PRECHECK_TTL_S)


def _precheck_record(stage_root: Path, key: list, now: float) -> None:
    import json
    path = Path(stage_root) / PRECHECK_FILE
    tmp = path.with_name(path.name + ".tmp")
    try:
        Path(stage_root).mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"key": key, "at": now}) + "\n", encoding="utf-8")
        if os.name != "nt":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        pass


def _source_update_allowed(installed: Path) -> bool:
    """False only when dpkg says a package owns ``installed`` or ownership is unknowable (#5165)."""
    import package_ownership               # hard import: a missing module fails the cycle closed (#6988)
    return package_ownership.source_update_allowed(Path(installed))


def run_once(installed: Path, *, stage_root: Path, facts, flip, apply, enabled: bool = True,
             tip_fn=latest_tip, stage_fn=stage_installed, verdict_fn=None,
             probe_fn=health_probe, validate_fn=None, require_ci: bool = True,
             resume_launch=None, refresh_units=None, scope_fn=None, settle_fn=None, ownership_fn=None, log=print, clock=time.time) -> str:
    """Check, stage and (only when the gate allows) switch. Returns the action taken.

    ``facts(installed)`` -> dict(running_commit, primaries, playback, handoff_ok, transfers);
    ``verdict_fn(sha)`` -> True only for an exact-SHA green regression verdict;
    ``probe_fn(stage)`` -> True only when the staged tree and runtime pass the GUI-free probe;
    ``flip(stage, tip)`` hands the running primary off and installs; ``apply(stage, tip)`` installs
    when nothing is running. Every failure is a quiet "none": the running node is never touched.
    """
    if (Path(installed) / ".git").exists():
        log("SmoothCast update: this is a source checkout, not an installed node; skipped.")
        return "none"
    if type(require_ci) is not bool:
        log("SmoothCast update: qualification policy is unknown; current build kept.")
        return "wait"
    if refresh_units is not None:
        refresh_units()               # idempotent: rewrite timer units only if the text changed
    if not enabled:
        log("SmoothCast update: automatic updates are disabled; enable them in Preferences.")
        return "none"                      # consent covers checks and staging, not only activation
    if not (ownership_fn or _source_update_allowed)(Path(installed)):
        log("SmoothCast update: this install is managed by apt, so the source updater leaves it "
            "alone. To update, run: sudo apt update && sudo apt install smoothcast")
        return "none"                      # package-owned trees are never self-replaced (#5165)
    retire_old_releases(Path(installed))   # every cycle, not only after staging: old generations were piling up (9 GB)
    f = facts(Path(installed))
    # A selected idle generation is not yet a running build. Complete the
    # outstanding activation before fetching or stacking another candidate.
    if (resume_launch is not None and f.get("activation_state") == "awaiting_launch"
            and type(f.get("primaries")) is int and f["primaries"] == 0
            and f.get("activation_target") == f.get("running_commit")
            and _SHA.fullmatch(f.get("activation_target") or "")):
        return "start" if resume_launch(Path(installed), f["activation_target"]) else "wait"
    tip = tip_fn()
    if tip is None:
        log("SmoothCast update: could not resolve develop; will retry next cycle.")
        return "none"
    if (f.get("activation_state") == "rolled_back"
            and f.get("activation_target") == tip):
        log("SmoothCast update: this build was rolled back; waiting for a newer revision.")
        return "none"
    if tip == f.get("running_commit") or tip == f.get("applied_commit"):
        log(f"SmoothCast update: build {tip[:12]} is current.")
        return "none"
    if automatic_retry_blocked(installed, tip):
        log(f"SmoothCast update: automatic activation of {tip[:12]} deferred after rollback "
            "or unreadable activation state; check manually or wait for another build.")
        return "wait"
    try:
        stage = stage_fn(Path(stage_root), tip)
    except StageError as exc:
        log(f"SmoothCast update: {exc}")
        return "none"
    prune(Path(stage_root), installed=Path(installed))   # now that active.json is known (#3002)
    if scope_fn is not None:
        try:
            scope_fn(stage, tip)     # advisory restart scope; never affects the cycle
        except Exception:  # noqa: BLE001 - display metadata must not change activation
            pass
    now = clock()
    key = _precheck_key(tip, f)
    proven = require_ci is False and validate_fn is not None and _precheck_fresh(stage_root, key, now)
    if proven:
        log(f"SmoothCast update: {tip[:12]} already passed health and ancestry checks; re-verified stage only.")
        qualified = True
    else:
        try:
            healthy = probe_fn(stage) is True
        except Exception:  # noqa: BLE001 - an unverifiable stage must not be activated
            healthy = False
        if not healthy:
            log("SmoothCast update: staged build failed the GUI-free health probe; current build kept.")
            return "wait"
        if require_ci:
            try:
                qualified = verdict_fn(tip) is True if verdict_fn is not None else False
            except Exception:  # noqa: BLE001 - an unavailable verdict must defer activation
                qualified = False
        else:
            # Local policy skips hosted latency only; the exact source SHA, local
            # health probe and staged integrity/ancestry validation remain required.
            qualified = True
            log("SmoothCast update: following official develop; local integrity and health checks remain required.")
        record_verdict(Path(stage_root), tip, qualified)
        if qualified and validate_fn is not None:
            try:
                valid = validate_fn(stage, tip) is True
            except Exception:  # noqa: BLE001 - an unverifiable stage must not be activated
                valid = False
            if not valid:
                log("SmoothCast update: staged revision or forward ancestry could not be verified; current build kept.")
                return "wait"
            if not require_ci:
                _precheck_record(stage_root, key, now)
    # Network verdict and Git validation can also take time. Sample live state
    # only after all potentially slow checks, immediately before the gate.
    try:
        f = facts(Path(installed))
    except Exception as exc:  # noqa: BLE001 - unknown live state must defer activation
        log(f"SmoothCast update: staged; live safety check failed ({type(exc).__name__}).")
        return "wait"
    if (f.get("activation_state") == "rolled_back"
            and f.get("activation_target") == tip):
        log("SmoothCast update: this build was rolled back; waiting for a newer revision.")
        return "none"
    # A different updater may finish while this cycle is staging or validating.
    # Do not repeat an already confirmed activation, or carry an ancestry
    # precheck across a change of the live/applied generation pair.
    if tip == f.get("running_commit") or tip == f.get("applied_commit"):
        log(f"SmoothCast update: build {tip[:12]} is current.")
        return "none"
    if _precheck_key(tip, f) != key:
        log("SmoothCast update: generation changed during preparation; rechecking next cycle.")
        return "wait"
    if playback_handoff_blocks(f):
        log("SmoothCast update: staged; playback handoff is not committed, current build kept.")
        return "wait"
    if (settle_fn is not None and qualified and validate_fn is not None
            and type(f.get("primaries")) is int and f["primaries"] == 1
            and f.get("transfers") is False):
        # The callback independently proves exact loaded and selected identities.
        # A failed/unknown silent path never authorises a disruptive update.
        try:
            if settle_fn(stage, tip) is True:
                log(f"SmoothCast update: {tip[:12]} applied without restarting.")
                return "settle"
        except Exception as exc:  # noqa: BLE001 - fail closed at the update boundary
            log(f"SmoothCast update: silent activation deferred ({type(exc).__name__}).")
    action, message = decide_flip(
        installed=True, enabled=enabled, staged_commit=tip, running_commit=f.get("running_commit"),
        primaries=f.get("primaries"), playback=f.get("playback"),
        handoff_ok=bool(f.get("handoff_ok", False)), transfers=f.get("transfers"),
        qualified=qualified)
    blocker = f.get("blocker") or {}
    if blocker and "more than one SmoothCast" in message:  # name who blocks, locally and in telemetry (#3765)
        import boot_telemetry
        message = message.rstrip(".") + boot_telemetry.blocker_suffix(blocker) + "."
        boot_telemetry.record("update_deferred", blocker)
    log(f"SmoothCast update: {message}")
    if action == "flip":
        return "flip" if flip(stage, tip) else "wait"
    if action == "start":
        return "start" if apply(stage, tip) else "wait"
    return action


# ---- real wiring (Linux): facts, cooperative handoff, install, relaunch ----------------------

SETTING = "auto_update_installed"      # config.json; requires explicit user consent
CI_POLICY_FILE = "auto_update_policy.json"  # legacy policy filename; no longer a deployment gate
DEVELOP_UPDATE_POLICY = "official-develop-local-validation-v1"
CI_POLICY_SETTING = "require_hosted_ci"
UNIT = "smoothcast-update"


def setting_enabled(installed: Path) -> bool:
    try:
        import paths
        cfg = _read_json_object(paths.config_dir() / "config.json")
    except (OSError, ValueError, ImportError):
        return False
    return (cfg is not None and cfg.get(SETTING) is True
            and cfg.get("update_channel", "develop") == "develop")


def setting_requires_ci(installed: Path) -> bool:
    """Compatibility API: hosted qualification is release-only (owner #3829).

    Automatic consent is independently checked by setting_enabled. Old policy
    files must not restore a dependency on test or hosted release qualification.
    """
    return False


def update_tip(installed: Path, stage_root: Path, running: str | None) -> str | None:
    """Always select the official remote develop tip, not a qualified ancestor."""
    return latest_tip()


def update_eligible(installed: Path, tip: str) -> bool:
    """Candidate identity only; mandatory local stage validation follows separately."""
    return bool(_SHA.fullmatch(tip or ""))


def service_stage_root() -> Path:
    """Separate service-owned staging from the ordinary updater's cache."""
    import paths
    return paths.cache_dir() / "pnode-staged-develop"


def _restart_proof_refusal(reason: str) -> bool:
    """Report fixed local proof failures; never turn a diagnostic into authority."""
    try:
        import error_log
        error_log.log_throttled("update.restart_proof." + reason,
                                "Update restart proof unavailable: reason=" + reason,
                                code="app.update_scope_failed")
    except Exception:  # noqa: BLE001 - diagnostics cannot change a refusal
        pass
    return False


def service_restart_proof(installed: Path, stage: Path, tip: str) -> bool:
    """Positive code-change proof against the actual live service, not its selection.

    The selected revision remains the forward-activation baseline. A divergent
    live generation needs its own verified immutable tree and process receipt.
    """
    import version

    baseline = selected_revision(installed)
    loaded = version.RUNNING_REVISION
    if not baseline or not loaded:
        return _restart_proof_refusal("missing_baseline")
    if loaded == tip:
        return False
    if baseline == loaded:
        scope = scope_for_stage(installed, stage)
    else:
        identity = _silent_primary(installed, include_self=True)
        if identity is None or identity[0] != os.getpid() or identity[2] != loaded:
            return _restart_proof_refusal("primary_unverified")
        scope = scope_for_stage(installed, stage, loaded_commit=loaded)
        if _silent_primary(installed, include_self=True) != identity:
            return _restart_proof_refusal("primary_changed")
    if (scope.get("scope_for") != tip or scope.get("scope_against") != loaded
            or selected_revision(installed) != baseline):
        return _restart_proof_refusal("candidate_changed")
    reason = scope.get("reason")
    if scope.get("scope") == "core" and reason == "loaded_path_changed":
        return True
    if scope.get("scope") == "none" and reason in ("identical", "non_loaded_only"):
        return False  # a verified equivalent candidate is not a failed restart proof
    return _restart_proof_refusal(reason if reason in (
        "no_baseline", "unreadable_running_tree", "unreadable_stage", "oversized",
        "invalid_manifest", "unreadable_version") else "unknown_scope")


def _selected_restart_recovery(installed: Path, stage_root: Path, tip: str) -> bool:
    """Already selected is not already running. Recover only a verified live mismatch."""
    import managed_activation

    if (managed_running_commit(installed) != tip
            or managed_activation.pending_transaction(installed) is not None):
        return False
    return service_restart_proof(installed, Path(stage_root) / tip[:12], tip)


AUTOMATIC_INSTALL_INTERVAL_S = 1800    # waiting updates restart SmoothCast together (owner, #10845)


def _last_automatic_install(receipt: dict, running: str | None) -> dict | None:
    """When an update last installed itself, or None when unknown or when it did not take effect.

    After a refused or rolled back update one of the builds in ``from`` runs again."""
    last = receipt.get("automatic")
    if not isinstance(last, dict):
        return None
    at, before = last.get("at"), last.get("from")
    if type(at) is not int or not isinstance(before, list) or not running or running in before:
        return None
    return {"at": at, "from": before}


def automatic_install_waits(installed: Path, stage_root: Path, tip: str) -> bool:
    """True while the last automatic installation is under 30 minutes old (#10845).

    The bounce receipt carries it across restarts. A stamp from the future is a
    clock step and never waits; neither does a repair of the selected build."""
    import version

    last = _last_automatic_install(_read_json_object(stage_root / "service-bounce.json") or {},
                                   version.RUNNING_REVISION)
    return (last is not None and 0 <= int(time.time()) - last["at"] < AUTOMATIC_INSTALL_INTERVAL_S
            and selected_revision(installed) != tip)


def claim_service_bounce(installed: Path, stage_root: Path, tip: str, *, asked: bool = False) -> bool:
    """Record a bounded restart attempt, not permission to activate anything.

    The caller has already verified the stage and reserved idle admission.
    The supervisor independently verifies the official tip and local health.
    An ``asked`` restart keeps the time of the last automatic one (#10845).
    """
    from cache_privacy import write_private_json_atomic

    import managed_activation
    import version

    running = selected_revision(installed)
    if (not _SHA.fullmatch(tip or "") or not setting_enabled(installed)
            or not running
            or (running == tip and not _selected_restart_recovery(installed, stage_root, tip))
            or managed_activation.pending_transaction(installed) is not None
            or _stage_state(stage_root).get("commit") != tip
            or automatic_retry_blocked(installed, tip)):
        return False
    receipt = stage_root / "service-bounce.json"
    previous = _read_json_object(receipt) or {}
    now = int(time.time())
    stamp = previous.get("at")
    if type(stamp) is int:
        elapsed = now - stamp
        if 0 <= elapsed < (600 if previous.get("commit") == tip else 120):
            return False
    # An update without a restart can have selected a newer build than the loaded one.
    loaded = version.RUNNING_REVISION
    automatic = _last_automatic_install(previous, loaded) if asked else {
        "at": now, "from": [build for build in (loaded, running) if build != tip]}
    write_private_json_atomic(receipt, {"commit": tip, "at": now, "pid": os.getpid(), "automatic": automatic})
    return True


def release_unused_service_bounce(stage_root: Path, tip: str) -> None:
    """Drop a claim only when this daemon could not request exit."""
    from cache_privacy import write_private_json_atomic

    import version

    receipt = stage_root / "service-bounce.json"
    claimed = _read_json_object(receipt) or {}
    if claimed.get("commit") == tip and claimed.get("pid") == os.getpid():
        earlier = _last_automatic_install(claimed, version.RUNNING_REVISION)
        if earlier is None:
            receipt.unlink(missing_ok=True)
        else:
            write_private_json_atomic(receipt, {"automatic": earlier})


def claimed_restart(since: float) -> str | None:
    """The update a daemon started at *since* or later left for, or None (#10731).

    Explains an exit in the log only; it authorises nothing."""
    try:
        claim = _read_json_object(service_stage_root() / "service-bounce.json") or {}
    except (ImportError, OSError, RuntimeError, ValueError):
        return None
    commit, at = claim.get("commit"), claim.get("at")
    known = isinstance(commit, str) and _SHA.fullmatch(commit) and type(at) is int and int(since) <= at <= time.time()
    return commit if known else None


PREPARED_RECEIPT = "service-prepared.json"


def prepare_service_candidate(installed: Path, stage_root: Path, tip: str, *, log=print) -> bool:
    """Do all staging and verification work while the previous generation still serves (#4070).

    Called by the running persistent daemon before it asks for a bounce, so the
    restart window only switches generations. Validates the exact staged
    revision and forward ancestry, runs the stage health probe and exports the
    immutable release. It never touches ``active.json``, the live process or
    any cast; a newer unactivated release is retained by generation retirement.
    Returns True only when a receipt binding this tip to the running baseline
    was written; False means "do not bounce for this candidate".
    """
    import update_admission
    refuse = update_admission.prepare_refusal  # stable reason, throttled log, kept for status (#4081)
    try:
        import managed_activation
        from cache_privacy import write_private_json_atomic

        if not _SHA.fullmatch(tip or ""):
            return refuse("bad_candidate")
        if not setting_enabled(installed):
            return refuse("disabled")
        if _stage_state(stage_root).get("commit") != tip:
            return refuse("stage_mismatch")
        previous = selected_revision(installed)
        if not previous:
            return refuse("no_baseline")
        recovering_selected = previous == tip
        if recovering_selected and not _selected_restart_recovery(installed, stage_root, tip):
            return refuse("already_installed")
        if automatic_retry_blocked(installed, tip):
            return refuse("retry_blocked")
        if managed_activation.pending_transaction(installed) is not None:
            return refuse("pending_transaction")
        stage = Path(stage_root) / tip[:12]
        if not validate_staged(stage, tip, previous):
            return refuse("stage_invalid")
        if not health_probe(stage, installed=installed):
            return refuse("health_probe")
        if not recovering_selected and not prepare_generation(installed, stage, tip, log=log):
            return refuse("generation_failed")
        managed_activation.verify_release(installed, tip)
        write_private_json_atomic(Path(stage_root) / PREPARED_RECEIPT,
                                  {"commit": tip, "from": previous, "at": int(time.time())})
        refuse.reason = None
        return True
    except (OSError, RuntimeError, ValueError, ImportError, subprocess.SubprocessError):
        return refuse("prepare_error")


def _prepared_for_window(installed: Path, stage_root: Path, tip: str, previous: str) -> bool:
    """True when the pre-bounce work for exactly this tip and baseline is still intact.

    The immutable release must still verify (hash manifest); anything else
    falls back to the full in-window validation.
    """
    try:
        import managed_activation
        receipt = _read_json_object(Path(stage_root) / PREPARED_RECEIPT) or {}
        if receipt.get("commit") != tip or receipt.get("from") != previous:
            return False
        managed_activation.verify_release(installed, tip)
        return True
    except Exception:  # noqa: BLE001 - unproven preparation means do the full work
        return False


def official_ancestor(stage_root: Path, stage: Path, tip: str, current: str, *, run=subprocess.run) -> bool:
    """``tip`` equals or is an ancestor of ``current``, proven against the official develop (#4081).

    ``current`` is the independently discovered official remote tip. Git stages refresh the
    private mirror; archive stages may reuse immutable ancestry evidence or fetch official history.
    Unknown or rewritten history without positive proof fails closed.
    """
    if not (_SHA.fullmatch(tip or "") and _SHA.fullmatch(current or "")):
        return False
    if tip == current:
        return True
    import managed_fetch
    try:
        if not managed_fetch.is_archive_stage(stage):
            try:
                cache = _sync_cache(Path(stage_root), ORIGIN, run)
            except FileNotFoundError:
                return managed_fetch.is_forward(tip, current)       # no Git on this machine (#1695)
            _git("merge-base", "--is-ancestor", tip, current, cwd=cache, timeout=15.0, run=run)
            return True
        return _archive_forward(Path(stage_root), tip, current, run=run)
    except (OSError, subprocess.SubprocessError, StageError):
        return False


ACTIVATION_REFUSAL_INTERVAL_S = 60.0
_activation_refused: dict[str, float] = {}


def _refuse_activation(log, reason: str) -> bool:
    """Say why the supervisor did not activate, once per reason per interval (#4081). Returns False."""
    now = time.monotonic()
    last = _activation_refused.get(reason)
    if last is None or now - last >= ACTIVATION_REFUSAL_INTERVAL_S:
        _activation_refused[reason] = now
        try:
            log(f"SmoothCast update: service activation refused: reason={reason}")
        except Exception:  # noqa: BLE001 - diagnostics never change the decision
            pass
    return False


def activate_service_stage(installed: Path, *, log=print) -> bool:
    """Called only by the boot supervisor under both lifetime locks.

    No live primary is stopped. Never fall back to replacing flat sources;
    the existing managed launch receipt remains the final activation gate.
    Every refusal logs a stable reason code (throttled), never a path.
    """
    try:
        import launch
        import managed_activation

        if not setting_enabled(installed):
            return _refuse_activation(log, "disabled")
        stage_root = service_stage_root()
        tip = _stage_state(stage_root).get("commit")
        if not isinstance(tip, str) or not _SHA.fullmatch(tip):
            return _refuse_activation(log, "no_staged_candidate")
        if launch.gui_instances(all_installations=True):
            return _refuse_activation(log, "primary_running")
        if managed_activation.pending_transaction(installed) is not None:
            return _refuse_activation(log, "transaction_pending")
        previous = selected_revision(installed)
        if not previous:
            return _refuse_activation(log, "no_baseline")
        if previous == tip:
            return _refuse_activation(log, "already_current")
        if automatic_retry_blocked(installed, tip):
            return _refuse_activation(log, "retry_blocked")
        stage = stage_root / tip[:12]
        current = latest_tip()
        if current is None:
            return _refuse_activation(log, "official_tip_unknown")
        if current != tip:
            # Develop can advance faster than prepare plus the bounce window; demanding the exact
            # latest tip would chase it forever (#4081). The prepared, verified candidate is still
            # a forward step when it is an ancestor of the official tip; the next cycle follows.
            if not official_ancestor(stage_root, stage, tip, current):
                return _refuse_activation(log, "not_official_ancestor")
            log("SmoothCast update: official develop advanced; activating the prepared ancestor.")
        # The running daemon already validated, probed and exported this exact
        # candidate (#4070); the window then only verifies and switches.
        if not _prepared_for_window(installed, stage_root, tip, previous) and (
                not validate_staged(stage, tip, previous) or not health_probe(stage, installed=installed)):
            return _refuse_activation(log, "stage_unverified")
        if not setting_enabled(installed) or launch.gui_instances(all_installations=True):
            return _refuse_activation(log, "state_changed")
        # Either mutation boundary may raise after changing the active reference
        # or its journal. Reconcile that exact candidate before returning to boot.
        try:
            installed_ok = install_generation(installed, stage, tip, log=log)
            deferred = installed_ok and defer_managed_switch(installed, tip, log=log) is True
        except (OSError, RuntimeError, ValueError, ImportError, subprocess.SubprocessError):
            rollback_managed_switch(installed, tip, log=log)
            raise
        if not deferred:
            rollback_managed_switch(installed, tip, log=log)
            return _refuse_activation(log, "switch_deferred" if installed_ok else "install_failed")
        log("SmoothCast update: service candidate selected; awaiting exact daemon readiness.")
        return True
    except (OSError, RuntimeError, ValueError, ImportError, subprocess.SubprocessError):
        log("SmoothCast update: service candidate deferred; continuing normal boot.")
        return _refuse_activation(log, "error")


def qualified_handoff(installed: Path) -> bool:
    """A saved direct cast, or an HLS cast whose server/encoder run outside the primary's service cgroup."""
    import json
    try:
        import paths
        state = json.loads((paths.cache_dir() / "session.json").read_text(encoding="utf-8"))
        if state.get("mode") == "direct":
            return True
        if state.get("mode") != "transcode":
            return False
        import launch
        import startup_cleanup
        kinds = {p.pid: p.kind for p in startup_cleanup.discover()}
        return all(kinds.get(pid) == kind and launch.systemd_service_cgroup(pid) is None
                   for pid, kind in ((state.get("server_pid"), "server"), (state.get("ffmpeg_pid"), "encoder")))
    except Exception:  # noqa: BLE001 - unknown means no handoff
        return False


def _daemon_primary(launch) -> bool:
    try:
        return bool(launch.gui_instances(all_installations=True, daemon_only=True))
    except Exception:  # noqa: BLE001 - unknown must not authorize a handoff
        return True


def gather_facts(installed: Path) -> dict:
    out = {"running_commit": None, "primaries": 1, "playback": True,
           "handoff_ok": False, "transfers": None,
           "activation_state": None, "activation_target": None}
    try:
        import managed_activation
        out["activation_state"], out["activation_target"] = (
            managed_activation.activation_outcome(installed))
    except Exception:  # noqa: BLE001 - unreadable journal must not authorize suppression or activation
        pass
    try:
        import boot_telemetry
        import checkout_refresh
        import launch
        import paths
        import version
        pids = launch.gui_instances(all_installations=True)
        selected = installation_primaries(installed)
        out["primaries"] = len(pids)
        out["blocker"] = boot_telemetry.blocker(pids) if len(pids) > 1 else {}
        # On-disk provenance is not the identity of imported Python code.
        if not pids:
            out["running_commit"] = managed_running_commit(installed) or checkout_refresh.installed_revision(installed)
        elif len(pids) == 1 and pids == selected:
            out["running_commit"] = version.live_revision(paths.cache_dir(), pids[0], installed)
        elif len(pids) == 1:
            # A silent switch can leave the live primary more than one generation behind.
            identity = _silent_primary(installed)
            if identity is not None and identity[0] == pids[0]:
                out["running_commit"] = identity[2]
            else:
                out["primaries"] = 2
        else:
            # Never request a restart of an unrelated installation.
            out["primaries"] = max(2, len(pids))
        out["playback"] = (paths.cache_dir() / "session.json").exists()
        out["handoff_ok"] = out["playback"] and qualified_handoff(installed)
        if out["handoff_ok"] and _daemon_primary(launch):
            # The daemon stops a live cast on SIGTERM (headless_lifecycle, #3284): never a handoff.
            out["handoff_ok"] = False
        import portal_uploads
        out["transfers"] = transfers_busy([portal_uploads.default_upload_root()])
        if len(pids) == 1 and out["running_commit"] and out["primaries"] == 1:
            out["applied_commit"] = _silent_applied_commit(installed, pids[0])
    except Exception:  # noqa: BLE001 - unreadable facts stay conservative (busy)
        pass
    return out


def _silent_primary(installed: Path, *, include_self: bool = False) -> tuple[int, str, str] | None:
    """Identify exactly one live primary of an immutable managed generation."""
    # The receipt protocol uses Linux boot identity and POSIX ownership/mode.
    # An unsupported host must not infer an equivalent generation from disk.
    if target_name() != "linux":
        return None
    import launch
    import paths
    import version

    flags = {"include_self": True} if include_self else {}
    pids = launch.gui_instances(all_installations=True, **flags)
    if len(pids) != 1:
        return None
    pid = pids[0]
    birth = version._linux_birth(pid, Path("/proc"))
    loaded = version.live_revision(paths.cache_dir(), pid, installed)
    if not birth or not isinstance(loaded, str) or not _SHA.fullmatch(loaded):
        return None
    target = installed / "releases" / loaded / "src" / "cast_control.py"
    if (launch.gui_instances(target=target, **flags) != [pid]
            or version._linux_birth(pid, Path("/proc")) != birth
            or version.live_revision(paths.cache_dir(), pid, installed) != loaded):
        return None
    return pid, birth, loaded


def _silent_applied_commit(installed: Path, pid: int) -> str | None:
    """A settled journal plus a process-bound receipt, never merely staged bytes."""
    import applied_identity
    import managed_activation
    import paths

    try:
        active = managed_activation.read_active(installed)["current"]
        state, target = managed_activation.activation_outcome(installed)
        if not active or not ((state == "settled" and target == active)
                              or (state in ("aborted", "rolled_back") and target != active)):
            return None
        receipt = applied_identity._read(paths.cache_dir() / applied_identity.RECEIPT,
                                         pid, installed, Path("/proc"))
        return active if receipt == active else None
    except (OSError, ValueError, managed_activation.ActivationError):
        return None


def settle_generation(installed: Path, stage: Path, tip: str, *, service_owner=False, log=print) -> bool:
    """Apply equivalent code under the timer or persistent supervisor lifetime locks.

    No process is killed, signalled, replaced or reloaded. The active managed
    pointer and displayed receipt may advance only after verified equivalence.
    """
    import applied_identity
    import managed_activation as ma
    import managed_probe
    import paths

    installed = Path(installed)
    if not _SHA.fullmatch(tip or "") or not setting_enabled(installed):
        return False
    if service_owner:
        import install_location
        if (os.environ.get("SMOOTHCAST_PNODE_STAGE_OWNER") != "1"
                or not install_location.boot_service_registered(installed)):
            return False

    def primary():
        return _silent_primary(installed, include_self=True) if service_owner else _silent_primary(installed)

    identity = primary()
    if identity is None or (service_owner and identity[0] != os.getpid()):
        return False
    pid, _birth, loaded = identity
    try:
        active = ma.read_active(installed)
        baseline = active["current"]
        runtime = managed_probe.install_runtime(installed)
        if (not baseline or runtime is None or not ma.runtime_matches(installed, active["runtime"])
                or ma.runtime_reference(installed, runtime) != active["runtime"]
                or ma.generation_shadowed(installed) or ma.pending_transaction(installed) is not None):
            return False
        if baseline != loaded:
            # For successive silent switches prove the original loaded release,
            # not just the last selected release. Do not trust a display receipt.
            state, target = ma.activation_outcome(installed)
            confirmed = state == "settled" and target == baseline
            if not confirmed and _silent_applied_commit(installed, pid) != baseline:
                return False
            if not ma._equivalent_release(installed, loaded, baseline):
                return False
        if tip == baseline:
            if baseline == loaded or primary() != identity:
                return False
            # Recover a receipt lost after the durable pointer switch.
            return applied_identity.record(paths.cache_dir(), root=installed, applied=tip, pid=pid)
        scope = scope_for_stage(installed, stage)
        if (scope.get("scope") != "none" or scope.get("scope_for") != tip
                or scope.get("scope_against") != baseline):
            return False
        if not validate_staged(stage, tip, baseline) or not prepare_generation(installed, stage, tip, log=log):
            return False

        def probe(release):
            if not managed_probe.default_probe(release, fallback_python=runtime):
                return False
            if not ma._equivalent_release(installed, loaded, tip):
                return False
            if service_owner:
                import portal_uploads
                return (setting_enabled(installed)
                        and transfers_busy([portal_uploads.default_upload_root()]) is False
                        and primary() == identity)
            fresh = gather_facts(installed)
            return (setting_enabled(installed) and fresh.get("transfers") is False
                    and fresh.get("primaries") == 1 and fresh.get("running_commit") == loaded
                    and _silent_primary(installed) == identity)

        ma.activate(installed, tip, probe=probe, runtime=runtime, equivalent_to=baseline)
        if ma.activation_outcome(installed) != ("settled", tip) or primary() != identity:
            return False
        return applied_identity.record(paths.cache_dir(), root=installed, applied=tip, pid=pid)
    except (OSError, ValueError, RuntimeError) as exc:
        log(f"SmoothCast update: equivalent generation not applied ({type(exc).__name__}).")
        return False


def target_name() -> str | None:
    import sys
    return {"linux": "linux", "darwin": "macos", "win32": "windows"}.get(
        "linux" if sys.platform.startswith("linux") else sys.platform)


def _lower(cmd: list[str]) -> tuple[list[str], dict]:
    """Run below the cast: ``nice -n 10`` on POSIX (no preexec_fn: the GUI is threaded), BELOW_NORMAL on Windows."""
    if os.name == "nt":
        return cmd, {"creationflags": 0x00004000}
    nice = shutil.which("nice")
    return ([nice, "-n", "10", *cmd] if nice else cmd), {}


def _cache_forward(cache: Path, installed_rev: str, tip: str, run) -> bool:
    """Positive object-graph proof in the updater's private develop mirror."""
    if cache.is_symlink() or not (cache / "HEAD").is_file():
        return False
    try:
        if _git("rev-parse", "--is-bare-repository", cwd=cache, run=run) != "true":
            return False
        _git("merge-base", "--is-ancestor", tip, BRANCH, cwd=cache, timeout=15.0, run=run)
        _git("merge-base", "--is-ancestor", installed_rev, tip, cwd=cache, timeout=15.0, run=run)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


_FORWARD_PROVEN: set[tuple[str, str]] = set()   # exact-commit ancestry never changes (#6947)
_FORWARD_PROVEN_MAX = 32


def _archive_forward(stage_root: Path, installed_rev: str, tip: str, *, run) -> bool:
    """Recover bounded REST ancestry failures without touching a user's checkout.

    Exact commit ancestry is immutable. A previously fetched private mirror can
    prove it without more API calls; an insufficient mirror is refreshed only
    from the official origin. Failure of both mechanisms is still a refusal.
    """
    import managed_fetch

    if not (_SHA.fullmatch(installed_rev or "") and _SHA.fullmatch(tip or "")):
        return False
    if installed_rev == tip:
        return True
    pair = (installed_rev, tip)
    if pair in _FORWARD_PROVEN:     # run_once validation and settle_generation both ask per cycle
        return True
    cache = stage_root / ".cache.git"
    proven = _cache_forward(cache, installed_rev, tip, run) or managed_fetch.is_forward(installed_rev, tip)
    if not proven:
        try:
            cache = _sync_cache(stage_root, ORIGIN, run)
            proven = _cache_forward(cache, installed_rev, tip, run)
        except (OSError, subprocess.SubprocessError, StageError):
            return False
    if proven:                       # only positive proofs are kept, and the set is bounded
        if len(_FORWARD_PROVEN) >= _FORWARD_PROVEN_MAX:
            _FORWARD_PROVEN.clear()
        _FORWARD_PROVEN.add(pair)
    return proven


def is_forward(stage: Path, installed_rev: str | None, tip: str, run=subprocess.run) -> bool:
    """Never downgrade: use the isolated stage or official private history only."""
    if not installed_rev:
        return True
    if not (_SHA.fullmatch(installed_rev) and _SHA.fullmatch(tip or "")):
        return False
    import managed_fetch
    if managed_fetch.is_archive_stage(stage):
        return _archive_forward(Path(stage).parent, installed_rev, tip, run=run)
    try:
        _git("merge-base", "--is-ancestor", installed_rev, tip,
             cwd=Path(stage), timeout=15.0, run=run)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def revision_version(stage: Path, revision: str, *, run=subprocess.run) -> tuple[int, int, int] | None:
    """Read canonical version metadata from an exact Git object, never execute it."""
    import version

    if not _SHA.fullmatch(revision or ""):
        return None
    try:
        source = _git("show", f"{revision}:src/version.py", cwd=stage, timeout=10.0, run=run)
        parsed = version.parse_version_text(source)
        if parsed is None:
            return None
        major, minor, patch = map(int, parsed.split("."))
        return major, minor, patch
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def validate_staged(stage: Path, tip: str, installed_rev: str | None, *, run=subprocess.run) -> bool:
    """Re-prove the exact clean staged revision and forward ancestry before any quit."""
    if not _SHA.fullmatch(tip or "") or not _SHA.fullmatch(installed_rev or ""):
        return False
    try:
        _verify_stage(Path(stage), tip, run)
        if not is_forward(Path(stage), installed_rev, tip, run=run):
            return False
        import managed_fetch
        if managed_fetch.is_archive_stage(stage):
            # Forward ancestry came from GitHub's compare; only the staged tree is on disk.
            import version
            text = (Path(stage) / "src" / "version.py").read_text(encoding="utf-8")
            return version.parse_version_text(text) is not None
        before = revision_version(Path(stage), installed_rev, run=run)
        after = revision_version(Path(stage), tip, run=run)
        return before is not None and after is not None and after >= before
    except (StageError, OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return False


def managed_running_commit(installed: Path) -> str | None:
    """Probe-free estimate of the launcher's current/previous selection.

    This is not proof of a running process; the live first-paint receipt
    remains authoritative. Never prefer the flat tree over a verifiable
    managed fallback just because the current release is damaged.
    """
    try:
        import managed_activation
        import managed_startup
        import managed_probe
        installed = Path(installed)
        if not managed_startup.activated(installed) or managed_activation.generation_shadowed(installed):
            return None  # a newer manual install runs instead of the generation (#3106)
        active = managed_activation.read_active(installed)
        runtime = active["runtime"]
        for commit in (active["current"], active["previous"]):
            if commit is None:
                continue
            release = installed / "releases" / commit
            try:
                managed_activation.verify_release(installed, commit)
                if not managed_probe.entry_present(release):  # GTK app or the web daemon (#2007)
                    continue
                if (any((release / part).is_file() for part in managed_probe.VENV_PYTHONS)
                        or (runtime is not None and managed_activation.runtime_matches(installed, runtime))):
                    return commit
            except (OSError, managed_activation.ActivationError):
                continue
        return None
    except Exception:  # noqa: BLE001 - unreadable managed state is not a verified release
        return None


def selected_revision(installed: Path) -> str | None:
    """Forward-update baseline is the selected managed release, not its flat fallback."""
    import checkout_refresh

    return managed_running_commit(installed) or checkout_refresh.installed_revision(installed)


def launched_app(installed: Path) -> Path:
    """The ``cast_control.py`` the launcher will run: the activated generation or the flat tree."""
    commit = managed_running_commit(installed)
    if commit is not None:
        return Path(installed) / "releases" / commit / "src" / "cast_control.py"
    return Path(installed) / "src" / "cast_control.py"


def installation_primaries(installed: Path) -> list[int]:
    """Recognise exact current, previous and flat paths for this installation.

    Selection can change before a primary exits, or the launcher can fall
    back after a failed health probe. Do not confuse a selected path with
    the identity of the process that is actually running.
    """
    import launch
    import managed_activation
    installed = Path(installed)
    targets = {launched_app(installed), installed / "src" / "cast_control.py"}
    try:
        active = managed_activation.read_active(installed)
        for commit in (active["current"], active["previous"]):
            if commit is not None:
                targets.add(installed / "releases" / commit / "src" / "cast_control.py")
    except (OSError, managed_activation.ActivationError):
        pass
    found = set()
    for target in targets:
        found.update(launch.gui_instances(target=target))
    if not found:
        # Silent updates can advance selected/previous beyond the live release.
        # The original process must remain discoverable for manual maintenance.
        try:
            identity = _silent_primary(installed)
            if identity is not None:
                found.add(identity[0])
        except (AttributeError, ImportError, OSError, ValueError):
            pass
    return sorted(found)


def warm_bytecode(installed: Path, tip: str, *, cache_root: Path | None = None,
                  spawn=subprocess.Popen) -> bool:
    """Precompile a generation's ``src`` into the shared bytecode prefix, detached (#2426).

    The app runs releases with ``sys.pycache_prefix=<cache>/bytecode`` (#2352),
    which mirrors each source's resolved path, so compiling the resolved
    ``releases/<tip>/src`` with the install's own runtime yields exactly the
    files its first launch would otherwise compile. Nothing is written into the
    release (#1883). Lowest priority and never awaited, so preparation,
    activation and relaunch never wait for it; any failure is ignored.
    """
    import managed_probe
    try:
        runtime = managed_probe.install_runtime(Path(installed))
        source = (Path(installed) / "releases" / tip / "src").resolve()
        if runtime is None or not source.is_dir():
            return False
        if cache_root is None:
            import paths
            cache_root = paths.cache_dir()
        prefix = Path(cache_root) / "bytecode"
        prefix.mkdir(parents=True, exist_ok=True)
        cmd = [str(runtime), "-I", "-X", f"pycache_prefix={prefix}",
               "-m", "compileall", "-q", str(source)]
        if os.name == "nt":
            options = {"creationflags": 0x00000040 | 0x00000008 | 0x00000200}   # idle, detached, own group
        else:
            wrap = [t for t in (["nice", "-n", "19"], ["ionice", "-c", "3"]) if shutil.which(t[0])]
            cmd = [*(part for tool in wrap for part in tool), *cmd]
            options = {"start_new_session": True}
        spawn(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL, close_fds=True, **options)
        return True
    except Exception:  # noqa: BLE001 - a warm cache is an optimisation; never fail an update for it
        return False


def prepare_generation(installed: Path, stage: Path, tip: str, *, log=print) -> bool:
    """Export the immutable release without changing the active reference."""
    import managed_activation
    import managed_fetch
    import managed_generations
    import managed_source

    installed = Path(installed)
    release = installed / "releases" / tip
    try:
        if release.exists() or release.is_symlink():
            managed_activation.verify_release(installed, tip)
        elif managed_fetch.is_archive_stage(Path(stage)):
            # An HTTPS archive stage has no Git history: its marker names the commit
            # and GitHub's committer date, and the tree was already unpacked through
            # the bounded archive gate (#1695), so stage it directly (#2834).
            managed_fetch.verify_stage(Path(stage), tip)
            lines = (Path(stage) / managed_fetch.MARKER).read_text(encoding="utf-8").splitlines()
            entries, reason = _tree_manifest(Path(stage))
            if reason or not entries:
                raise managed_source.SourceError(f"archive stage is {reason or 'empty'}")
            managed_source.require_free_space(installed, entries)
            managed_generations.stage_local_snapshot(
                installed, Path(stage), tip, entries,
                commit_date=lines[1] if len(lines) > 1 else None)
        else:
            stamp = managed_source.commit_display_date(Path(stage), tip)
            if stamp is None:
                raise managed_source.SourceError("candidate commit date could not be verified")
            with tempfile.TemporaryDirectory(prefix="smoothcast-generation-") as scratch:
                entries = managed_source.export_manifest(Path(stage), tip, Path(scratch))
                managed_source.require_free_space(installed, entries)
                managed_generations.stage_local_snapshot(
                    installed, Path(scratch) / "tree", tip, entries, commit_date=stamp)
        warm_bytecode(installed, tip)
        return True
    except (managed_activation.ActivationError, managed_source.SourceError,
            managed_generations.StageError, managed_fetch.FetchError, OSError) as exc:
        log(f"SmoothCast update: could not prepare the managed generation ({exc}).")
        return False


def install_generation(installed: Path, stage: Path, tip: str, *, log=print) -> bool:
    """Stage the candidate as a managed generation and activate it on the shared runtime.

    Only ``active.json`` changes: the flat tree, user data and the running
    primary are untouched, and the journal rolls the switch back if the
    relaunched primary never acknowledges. Returns True once the switch is in
    place (new or already-current); False means the caller should keep the
    current build (``install_update`` then uses the bootstrap installer).
    """
    import managed_activation
    import managed_probe
    installed = Path(installed)
    runtime = managed_probe.install_runtime(installed)
    if runtime is None:
        log("SmoothCast update: no install-owned runtime; managed activation unavailable.")
        return False
    release = installed / "releases" / tip
    if release.is_dir():
        try:  # re-activation after a runtime repair, or a pending acknowledgement
            active = managed_activation.read_active(installed)
            if (active["current"] == tip and active["runtime"] is not None
                    and managed_activation.runtime_matches(installed, active["runtime"])):
                return True
        except managed_activation.ActivationError:
            return False
    if not prepare_generation(installed, stage, tip, log=log):
        return False
    try:
        managed_activation.activate(
            installed, tip,
            probe=lambda release: managed_probe.default_probe(release, fallback_python=runtime),
            runtime=runtime)
    except managed_activation.ActivationError as exc:
        log(f"SmoothCast update: managed activation refused ({exc}).")
        return False
    log(f"SmoothCast update: {tip[:12]} staged and activated as a managed generation.")
    return True


def rollback_managed_switch(installed: Path, tip: str, *, log=print) -> bool:
    """Explicitly roll back a switched managed generation whose primary never confirmed.

    The updater that activated ``tip`` still holds the activation lease, so the
    rollback happens now instead of waiting for the next launch to settle it.
    Returns True only when this call rolled the switch back.
    """
    try:
        import managed_activation
        journal = managed_activation.pending_transaction(installed)
        if journal is None or journal.get("to") != tip:
            return False
        managed_activation.rollback(installed, journal["txn"])
        return True
    except managed_activation.ActivationError as exc:
        log(f"SmoothCast update: managed rollback deferred ({exc}).")
        return False


def defer_managed_switch(installed: Path, tip: str, *, log=print) -> bool | None:
    """Defer an idle managed switch until its exact new primary acknowledges."""
    try:
        import managed_activation
        journal = managed_activation.pending_transaction(installed)
        if journal is None:
            return None  # compatibility installation was updated in place
        if journal.get("to") != tip:
            return False
        managed_activation.defer_for_launch(installed, journal["txn"], tip)
        return True
    except managed_activation.ActivationError as exc:
        log(f"SmoothCast update: managed launch acknowledgement deferred ({exc}).")
        return False


def serving_generation(installed: Path) -> str | None:
    """The managed generation the launcher would actually run, if any.

    ``active.json`` can name a generation that no longer verifies — a dirty or
    partially written release, or a runtime that was replaced. The launcher
    ignores any such reference and falls back to the flat tree, so the flat tree
    is then the live build and the only truthful repair target. Judging
    "selected" by the launcher's own criterion keeps the two from disagreeing.
    """
    return managed_running_commit(installed)


def install_update(installed: Path, stage: Path, tip: str, *, log=print) -> bool:
    """Activate a qualified generation; only flat installs may use bootstrap fallback.

    A managed install must never report a successful flat copy while its
    launcher still selects a different active generation. Runtime repairs for
    managed installs require an explicit compatible activation transaction.

    "Selected" means a generation the launcher itself would run: a reference
    that fails verification or runtime matching is ignored by the launcher, so a
    flat install is the correct repair instead of deadlocking on a stale
    ``active.json`` that names an unusable generation (#1805).
    """
    import checkout_refresh
    import managed_activation
    installed = Path(installed)
    try:
        managed_activation.read_active(installed)
    except (managed_activation.ActivationError, OSError):
        log("SmoothCast update: unreadable activation reference; refusing flat fallback.")
        return False
    if serving_generation(installed) is None and checkout_refresh.installed_revision(installed) == tip:
        return install_build(installed, stage, tip, log=log)
    try:
        if install_generation(installed, stage, tip, log=log):
            return True
    except Exception as exc:  # noqa: BLE001 - an activation failure must preserve the current build
        log(f"SmoothCast update: managed activation failed ({type(exc).__name__}).")
    # Activation may have changed the reference before returning or raising.
    # Do not copy underneath a generation the launcher will run, or while an
    # activation transaction is still unresolved.
    try:
        pending = managed_activation.pending_transaction(installed)
    except (managed_activation.ActivationError, OSError):
        return False
    if pending is not None or serving_generation(installed) is not None:
        log("SmoothCast update: managed switch refused; keeping the existing generation.")
        return False
    return install_build(installed, stage, tip, log=log)


def install_build(installed: Path, stage: Path, tip: str, *, run=subprocess.run, log=print) -> bool:
    """Install the staged build with the platform's own bootstrap (primary not running). True when verified."""
    import checkout_refresh
    target = target_name()
    if target is None:
        return False
    previous = checkout_refresh.installed_revision(Path(installed))
    if previous == tip:
        log("SmoothCast update: candidate already installed; restarting loaded code only.")
        return True
    if not is_forward(Path(stage), previous, tip):
        log("SmoothCast update: candidate is not a forward update of the installed build; refusing.")
        return False
    # Bootstrap may repair/replace the shared Python runtime, unlike an
    # immutable managed switch. A surviving or pending playback worker may
    # still import from that runtime even after the core has exited.
    import managed_activation
    import managed_retire
    try:
        pinned = managed_retire.pinned_generations(Path(installed))
    except (OSError, managed_activation.ActivationError):
        log("SmoothCast update: playback runtime protection is unreadable; bootstrap deferred.")
        return False
    if pinned:
        log("SmoothCast update: playback generation is pinned; shared runtime repair deferred.")
        return False
    import sys
    try:
        cmd, extra = _lower([sys.executable, str(Path(stage) / "setup" / "bootstrap.py"), "--target", target,
                             "--yes", "--no-shortcuts", "--install-dir", str(installed)])
        done = run(cmd, timeout=1800, check=False, **extra)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and checkout_refresh.installed_revision(Path(installed)) == tip


_ROLLBACK_SKIP = {".git", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
                  ".tox", "build", "dist", ".coverage", ".DS_Store"}


def _rollback_ignore(_directory, names):
    return {name for name in names if name in _ROLLBACK_SKIP or name.endswith(".pyc")}


MAX_MARKER_BYTES = 4096
MAX_SNAPSHOT_DIGEST_BYTES = 128


def _read_bounded_regular_file(path: Path, max_bytes: int) -> bytes | None:
    """Read a small regular file without blocking on special files or following sizes."""
    import stat as stat_module
    try:
        fd = os.open(Path(path), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as handle:
            if not stat_module.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            raw = handle.read(max_bytes + 1)
        return raw if len(raw) <= max_bytes else None
    except (OSError, ValueError):
        return None


def _read_build_marker(root: Path) -> str | None:
    """The ``src/.smoothcast-build`` text, or None when absent, hostile or oversized.

    Same discipline as ``_read_json_object``: non-blocking open, regular file
    only (a symlink to one is fine), capped read; a FIFO or device reads as absent.
    """
    raw = _read_bounded_regular_file(
        Path(root) / "src" / ".smoothcast-build", MAX_MARKER_BYTES)
    if raw is None:
        return None
    try:
        return raw.decode("ascii")
    except UnicodeError:
        return None


def _snapshot_revision(path: Path) -> str | None:
    text = _read_build_marker(path)
    if text is None:
        return None
    lines = text.splitlines()
    value = lines[0].strip().lower() if lines else ""
    return value if _SHA.fullmatch(value) else None


SNAPSHOT_DIGEST = ".snapshot-digest"
STALE_SNAPSHOT_TEMP_S = 3600.0


def _read_snapshot_digest(root: Path) -> str | None:
    raw = _read_bounded_regular_file(
        Path(root) / SNAPSHOT_DIGEST, MAX_SNAPSHOT_DIGEST_BYTES)
    if raw is None:
        return None
    try:
        return raw.decode("ascii").strip()
    except UnicodeError:
        return None


def _snapshot_digest(root: Path) -> str | None:
    """sha256 over every managed file's path and bytes; None if anything is not a plain file."""
    import hashlib
    import install_location
    digest = hashlib.sha256()
    try:
        for name in install_location.APP_DIRS + install_location.APP_FILES:
            top = Path(root) / name
            if top.is_symlink():
                return None
            if top.is_file():
                files = [top]
            elif top.is_dir():
                files = []
                for base, dirs, names in os.walk(top, followlinks=False):
                    dirs.sort()
                    for entry in dirs:
                        if (Path(base) / entry).is_symlink():
                            return None
                    files.extend(Path(base) / entry for entry in sorted(names))
            else:
                continue
            for path in files:
                if path.is_symlink() or not path.is_file():
                    return None
                digest.update(path.relative_to(root).as_posix().encode("utf-8", "surrogateescape") + b"\0")
                with open(path, "rb") as handle:
                    for chunk in iter(lambda: handle.read(1 << 20), b""):
                        digest.update(chunk)
                digest.update(b"\0")
    except OSError:
        return None
    return digest.hexdigest()


def _snapshot_intact(path: Path, previous: str) -> bool:
    """The copy proves ``previous`` AND still hashes to what was copied (#5568).

    A marker alone says nothing about the other sources, so a truncated or edited copy
    would otherwise be restored over a good install. A copy without a digest (older
    builds) is not trusted either: the caller rebuilds it from the running install.
    """
    if _snapshot_revision(path) != previous:
        return False
    recorded = _read_snapshot_digest(path)
    return bool(recorded) and recorded == _snapshot_digest(path)


def _prune_snapshots(root: Path, *, keep: int = 2, now: float | None = None,
                     protect: Path | None = None) -> None:
    """Keep the ``keep`` newest real snapshots. ``.snapshot-*`` temp dirs (a crashed copy)
    are never ranked as snapshots, so they cannot evict one; stale ones are removed.
    ``protect`` (the copy just made for the running revision) always survives, whatever the
    clock stamped on older copies; a temp dir stale by absolute age goes even if stamped ahead."""
    now = time.time() if now is None else now
    try:
        found = [p for p in root.iterdir() if p.is_dir() and not p.is_symlink()]
        real = sorted((p for p in found if not p.name.startswith(".snapshot-")),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        leaked = [p for p in found if p.name.startswith(".snapshot-")
                  and abs(now - p.stat().st_mtime) > STALE_SNAPSHOT_TEMP_S]
    except OSError:
        return
    if protect is not None and protect in real:
        real = [protect] + [p for p in real if p != protect]
    for stale in real[keep:] + leaked:
        shutil.rmtree(stale, ignore_errors=True)


def snapshot_install(installed: Path, cache_root: Path, *, log=print) -> Path | None:
    """Copy the current app-managed sources for rollback. Never touches .venv or user data."""
    import checkout_refresh
    import install_location
    import shutil
    import tempfile
    installed = Path(installed)
    previous = checkout_refresh.installed_revision(installed)
    if previous is None:
        return None
    root = Path(cache_root) / "rollback"
    destination = root / previous
    if _snapshot_intact(destination, previous):
        return destination
    try:
        root.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".snapshot-", dir=root))
    except OSError as exc:
        log(f"SmoothCast update: could not prepare a rollback copy ({type(exc).__name__}).")
        return None
    try:
        for name in install_location.APP_DIRS + install_location.APP_FILES:
            source = installed / name
            if source.is_dir() and not source.is_symlink():
                shutil.copytree(source, temporary / name, symlinks=False, ignore=_rollback_ignore)
            elif source.is_file() and not source.is_symlink():
                shutil.copy2(source, temporary / name)
        if _snapshot_revision(temporary) != previous:
            raise OSError("rollback copy does not prove the running revision")
        digest = _snapshot_digest(temporary)
        if digest is None:
            raise OSError("rollback copy is not plain files")
        (temporary / SNAPSHOT_DIGEST).write_text(digest + "\n", encoding="ascii")
        if destination.exists() or destination.is_symlink():
            if _snapshot_intact(destination, previous):   # a concurrent updater won the race
                shutil.rmtree(temporary, ignore_errors=True)
                return destination
            # Replace, never delete first: rename the old copy aside, move the new one in,
            # then drop the old one, so a crash leaves a rollback copy at every moment.
            log("SmoothCast update: replacing an unverified rollback copy.")
            aside = root / f".snapshot-old-{os.getpid()}-{previous[:12]}"
            shutil.rmtree(aside, ignore_errors=True)
            destination.rename(aside)
            try:
                temporary.rename(destination)
            except OSError:
                aside.rename(destination)
                raise
            _prune_snapshots(root, protect=destination)
            shutil.rmtree(aside, ignore_errors=True)
            return destination
        temporary.rename(destination)
        _prune_snapshots(root, protect=destination)
        return destination
    except (OSError, shutil.Error) as exc:
        shutil.rmtree(temporary, ignore_errors=True)
        log(f"SmoothCast update: rollback copy failed ({type(exc).__name__}).")
        return None


def restore_install(installed: Path, snapshot: Path, previous: str, *, log=print) -> bool:
    """Restore the pre-update sources from the snapshot and re-prove the exact revision."""
    import checkout_refresh
    import install_location
    installed, snapshot = Path(installed), Path(snapshot)
    if not _snapshot_intact(snapshot, previous):
        log("SmoothCast update: rollback copy does not match the previous build; not restored.")
        return False
    marker = _read_build_marker(snapshot)
    if marker is None:
        log("SmoothCast update: rollback marker unreadable; not restored.")
        return False
    try:
        with install_location.installed_sources(snapshot, installed):
            (installed / "src" / ".smoothcast-build").write_text(marker, encoding="ascii")
    except (OSError, ValueError) as exc:
        log(f"SmoothCast update: could not restore the previous sources ({type(exc).__name__}).")
        return False
    return checkout_refresh.installed_revision(installed) == previous


def _spawn_app(installed: Path, quiet: bool) -> None:
    """Relaunch quietly by default; only a user-requested update asks for a visible window."""
    if quiet:
        relaunch(installed)
    else:
        relaunch(installed, quiet=False)


def _verify_or_rollback(installed: Path, tip: str, previous: str | None, snapshot: Path | None, *,
                        log=print, quiet: bool = True) -> bool:
    if await_live_build(installed, tip, log=log):
        return True
    import launch
    if launch.gui_instances(all_installations=True):
        # Never replace sources underneath a live process; it may still confirm late.
        log("SmoothCast update: a running node has not confirmed; leaving sources untouched.")
        return False
    if rollback_managed_switch(installed, tip, log=log):
        # The switch (and its lease) belong to this updater: undo it now instead
        # of leaving the journal for the next launch to settle.
        log(f"SmoothCast update: {tip[:12]} did not confirm; managed switch rolled back.")
        fallback = managed_running_commit(installed) or previous
        try:
            _spawn_app(installed, quiet)
        except OSError as exc:
            log(f"SmoothCast update: previous build selected, but relaunch failed ({type(exc).__name__}).")
            return False
        if fallback:
            await_live_build(installed, fallback, log=log)
        return False
    if previous and snapshot is not None:
        log(f"SmoothCast update: {tip[:12]} did not confirm; rolling back to {previous[:12]}.")
        if restore_install(installed, snapshot, previous, log=log):
            try:
                _spawn_app(installed, quiet)
            except OSError as exc:
                log(f"SmoothCast update: previous sources restored, but relaunch failed ({type(exc).__name__}).")
                return False
            await_live_build(installed, previous, log=log)
    return False


def install_idle(installed: Path, stage: Path, tip: str, *, log=print) -> bool:
    """Update a closed application, relaunch it, and restore on failure.

    A node that was idle when its update was activated must come back on the new
    generation by itself: otherwise the activation sits in ``awaiting_launch``
    forever and the update never takes effect (#1863).
    """
    import checkout_refresh
    import launch
    import paths
    if launch.gui_instances(all_installations=True):
        return False
    previous = checkout_refresh.installed_revision(installed)
    snapshot = snapshot_install(installed, paths.cache_dir(), log=log) if previous else None
    if previous and snapshot is None:
        log("SmoothCast update: rollback copy unavailable; idle installation deferred.")
        return False
    if launch.gui_instances(all_installations=True):
        return False
    if install_update(installed, stage, tip, log=log):
        deferred = defer_managed_switch(installed, tip, log=log)
        if deferred is None or deferred:
            # A daemon started during the switch is the old build and the successor
            # launcher would only attach to it (#9351). The switch stays pending: the
            # next start adopts it, so there is nothing to launch or roll back now.
            if launch.gui_instances(all_installations=True):
                log("SmoothCast update: installed, but SmoothCast started meanwhile on the "
                    "previous build; restart it to apply the update.")
            else:
                relaunch_after_update(installed, log=log)
            return True
        rollback_managed_switch(installed, tip, log=log)
    if previous and snapshot is not None and not launch.gui_instances(all_installations=True):
        if not restore_install(installed, snapshot, previous, log=log):
            log("SmoothCast update: idle installation rollback failed.")
    return False


def _launcher_pids(installed: Path, *, proc_root: Path = Path("/proc")) -> list[int]:
    """Same-user resident launchers for *this* installation, by exact script path.

    The launcher is the same user's process whose script argument is this
    installation's ``sc.py`` (or its ``setup/launch.py`` fallback). Never match
    by executable name alone, and never another installation's launcher.
    """
    installed = Path(installed).resolve()
    targets = {str(installed / "sc.py"), str(installed / "setup" / "launch.py")}
    if os.name == "nt" or not proc_root.is_dir():
        return []
    found: list[int] = []
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.name.isdecimal():
            continue
        pid = int(entry.name)
        if pid <= 1 or pid == os.getpid():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            argv = [part.decode("utf-8", "replace")
                    for part in (entry / "cmdline").read_bytes().split(b"\0") if part]
        except OSError:
            continue
        if len(argv) > 1 and argv[1] in targets:
            found.append(pid)
    return found


def reap_stale_launchers(installed: Path, *, log=print, proc_root: Path = Path("/proc"),
                         grace: float = 2.0, sleep=time.sleep) -> list[int]:
    """Terminate leftover launchers for this installation while no primary runs.

    A resident launcher exists only to supervise its primary. With no primary at
    all it is a leftover from a killed one, and it can hold the single-instance
    name that the relaunch needs. The no-primary precondition is checked here as
    well as by the caller, so a live node is never disturbed.
    """
    import launch
    if launch.gui_instances(all_installations=True):
        return []
    cleared: list[int] = []
    for pid in _launcher_pids(installed, proc_root=proc_root):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            continue
        deadline = time.monotonic() + max(0.0, grace)
        while pid_alive(pid) and time.monotonic() < deadline:
            sleep(0.05)
        if pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        cleared.append(pid)
    if cleared:
        log("SmoothCast update: cleared " + ", ".join(str(pid) for pid in cleared)
            + " stale launcher process(es) before relaunching.")
    return cleared


def can_relaunch() -> bool:
    """Always true: the headless daemon is the only launch since the GTK cutover (#2007)."""
    return True


def relaunch_after_update(installed: Path, *, log=print) -> bool:
    """Bring an idle node back on its activated generation (#1863)."""
    if not can_relaunch():
        log("SmoothCast update: activated, but no desktop session is visible to relaunch it; "
            "start SmoothCast to apply it.")
        return False
    reap_stale_launchers(installed, log=log)
    try:
        relaunch(installed)
    except OSError as exc:
        log(f"SmoothCast update: activated, but relaunch failed ({type(exc).__name__}); "
            "start SmoothCast to apply it.")
        return False
    log("SmoothCast update: activated a new generation and requested a relaunch of the installed app.")
    return True


def resume_pending_launch(installed: Path, tip: str, *, log=print) -> bool:
    """Retry an already-selected idle switch, never disturb an existing launcher.

    The initial idle activation already passed qualification. This only
    relaunches that exact local generation; the launcher's own verification
    and first-paint acknowledgement remain authoritative.
    """
    import launch
    import managed_activation

    try:
        if not can_relaunch() or launch.gui_instances(all_installations=True):
            return False
        journal = managed_activation.pending_transaction(installed)
        if (journal is None or journal.get("state") != "awaiting_launch"
                or journal.get("to") != tip or managed_running_commit(installed) != tip):
            return False
        # An adopted lease means a launcher may still be preparing the GUI.
        # Do not reap it or spawn a competing launcher.
        if managed_activation._lease_live(installed, time.time()) or _launcher_pids(installed):
            return False
        if launch.gui_instances(all_installations=True):
            return False
        relaunch(installed)
    except (OSError, managed_activation.ActivationError):
        log("SmoothCast update: pending activation relaunch deferred; will retry.")
        return False
    log("SmoothCast update: pending activation relaunch requested; awaiting first paint.")
    return True


def _launch_after_install(installed: Path, tip: str, previous: str | None,
                          snapshot: Path | None, ok: bool, launch_app, *, log=print,
                          quiet: bool = True) -> bool:
    """Recover even when installation or spawning the control plane fails."""
    if not ok and previous and snapshot is not None:
        import launch
        if launch.gui_instances(all_installations=True):
            log("SmoothCast update: a node is running; refusing failed-install restoration.")
            return False
        # A nonzero bootstrap exit does not prove that the old sources survived.
        try:
            restored = restore_install(installed, snapshot, previous, log=log)
        except Exception as exc:  # noqa: BLE001 - never let a restore fault escape the update cycle (#5559)
            log(f"SmoothCast update: restoration failed unexpectedly ({type(exc).__name__}).")
            restored = False
        if not restored:
            log("SmoothCast update: failed installation could not be restored; refusing to launch.")
            return False
    try:
        if launch_app is not None:
            launch_app(installed)
        else:
            _spawn_app(installed, quiet)
    except Exception as exc:  # noqa: BLE001 - a failed relaunch must be reported, not crash the cycle (#5559)
        log(f"SmoothCast update: could not launch the control plane ({type(exc).__name__}).")
        if launch_app is None and target_name() == "linux" and ok:
            return _verify_or_rollback(installed, tip, previous, snapshot, log=log, quiet=quiet)
        return False
    if ok and launch_app is None and target_name() == "linux":
        return _verify_or_rollback(installed, tip, previous, snapshot, log=log, quiet=quiet)
    return ok


def relaunch(installed: Path, *, quiet: bool = True) -> None:
    """Start the installed app. Never raises a browser tab (#3841): an update or restart
    bounce reloads the page already open (its roll-over splash reconnects); only an explicit
    interactive launch opens one. ``quiet`` is kept for callers and no longer changes that."""
    import sys
    import launch
    detach = ({"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True})
    # Move the entire successor launcher, not just its GUI, out of the
    # updater's service cgroup. It must survive to settle the activation
    # journal even if the helper exits immediately after first paint.
    # An automated relaunch must not raise or focus a window over the user's work (#2100).
    # The successor is always the daemon (explicit for a pre-cutover launcher too); the
    # browser-free env also suppresses the browser in the successor launcher.
    direct = [sys.executable, str(Path(installed) / "sc.py"), "--web-daemon",
              "--minimised"]
    command = launch.desktop_command(direct)
    if command == direct and sys.platform.startswith("linux") and os.environ.get("NOTIFY_SOCKET"):
        raise OSError("cannot isolate successor from the notifying update service")
    # The updater may itself run from an older managed release. Never let
    # its import paths, service notification socket or one-use activation
    # receipt leak into the successor.
    env = dict(os.environ)
    for name in ("PYTHONPATH", "PYTHONHOME", "SMOOTHCAST_ACTIVATION_READY",
                 "SMOOTHCAST_LAUNCH_SOURCE", "SMOOTHCAST_HANDOFF",
                 "SMOOTHCAST_LATEST_DEVELOP_TIP", "NOTIFY_SOCKET",
                 "WATCHDOG_PID", "WATCHDOG_USEC", "INVOCATION_ID"):
        env.pop(name, None)
    env["SMOOTHCAST_UPDATE_APPLIED"] = "1"
    env["SMOOTHCAST_NO_BROWSER"] = "1"
    subprocess.Popen(command, cwd=str(installed),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     env=env, **detach)


def _verified_daemon_pid(pid: int, *, read_endpoint=None, cmdline=None) -> bool:
    """True only when ``pid`` is this user's own live SmoothCast daemon (#2007).

    The daemon publishes ``core.json`` (pid + URL) only after binding its portal and
    removes it on exit, so the endpoint must name this pid. Where ``/proc`` exists the
    process must also be owned by this user and run ``sc_core_daemon.py``, which makes a
    recycled pid or a forged endpoint file fail closed. Off Linux the endpoint alone
    decides (UNVERIFIED: no Windows/macOS host).
    """
    import core_process
    import daemon_launch
    try:
        endpoint = (read_endpoint or daemon_launch.read_endpoint)()
    except OSError:
        return False
    if not endpoint or endpoint.get("pid") != pid:
        return False
    return core_process.is_core_process(pid, cmdline=cmdline)


def request_primary_quit(pid: int, *, run=subprocess.run, kill=None, daemon_check=None) -> bool:
    """Ask the exact primary to quit: SIGTERM for the verified headless daemon, else the session bus.

    The daemon traps SIGTERM and shuts down in order (endpoint cleared, owner detached).
    A GTK primary is addressed over D-Bus, never by signal, never through the launcher.
    """
    import launch
    if (daemon_check or _verified_daemon_pid)(pid):
        try:
            (kill or os.kill)(pid, signal.SIGTERM)
        except OSError:
            return False
        return True
    base = ["gdbus", "call", "--session"]
    bus = ["--dest", "org.freedesktop.DBus", "--object-path", "/org/freedesktop/DBus"]
    try:
        app_id, object_path = launch.app_identity()
        owner = run([*base, *bus, "--method", "org.freedesktop.DBus.GetNameOwner", app_id],
                    capture_output=True, text=True, timeout=5, check=True).stdout
        match = re.fullmatch(r"\('(:[0-9.]+)',\)\s*", owner)
        if not match:
            return False
        name = match.group(1)
        actual = run([*base, *bus, "--method",
                      "org.freedesktop.DBus.GetConnectionUnixProcessID", name],
                     capture_output=True, text=True, timeout=5, check=True).stdout
        if not re.fullmatch(r"\(uint32 " + str(pid) + r",\)\s*", actual):
            return False
        run([*base, "--dest", name, "--object-path", object_path, "--method",
             "org.gtk.Actions.Activate", "quit", "[]", "{}"],
            capture_output=True, text=True, timeout=5, check=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


SLOW_START_CAP_FACTOR = 5          # hard cap = 5 x timeout = 300 s, the ack-lease length (derived, not measured)
SLOW_START_STALL_S = 60.0          # an extension ends after this long without CPU progress


def _process_progress(pid: int, proc: Path = Path("/proc")):
    """A token that changes while ``pid`` is doing work (utime+stime ticks), or None where unreadable."""
    try:
        fields = (Path(proc) / str(pid) / "stat").read_text(encoding="ascii", errors="replace")
        rest = fields[fields.rindex(")") + 2:].split()
        return int(rest[11]) + int(rest[12])
    except (OSError, ValueError, IndexError):
        return None


def await_live_build(installed: Path, tip: str, *, timeout: float = 60.0,
                     sleep=time.sleep, log=print, clock=time.monotonic, progress=_process_progress) -> bool:
    """Require a matching first-paint receipt, not just a successful Popen.

    A slow but healthy start is not rolled back (#5571): after ``timeout`` the wait continues
    only while the one selected primary is alive AND still making progress (its CPU time
    advanced within SLOW_START_STALL_S; where that is unreadable, alive is enough), up to
    SLOW_START_CAP_FACTOR x ``timeout``. No primary, a different set of primaries, or a stalled
    one ends the wait at the base deadline or the stall, as before.
    """
    import launch
    import paths
    import version
    started = clock()
    deadline = started + timeout
    cap = started + timeout * SLOW_START_CAP_FACTOR
    last_token, last_moved = None, started
    # Re-resolve each poll: the launcher may still be settling the switch.
    while True:
        pids = launch.gui_instances(all_installations=True)
        selected = installation_primaries(installed)
        now = clock()
        if len(pids) == 1 and pids == selected:
            if version.live_revision(paths.cache_dir(), pids[0], installed) == tip:
                log(f"SmoothCast update: running build {tip[:12]} acknowledged first paint.")
                return True
            token = progress(pids[0])
            if token is None or token != last_token:
                last_token, last_moved = token, now
            if now >= deadline and now < cap and now - last_moved < SLOW_START_STALL_S:
                sleep(0.5)
                continue
        if now >= deadline:
            log(f"SmoothCast update: build {tip[:12]} installed but live activation is unverified.")
            return False
        sleep(0.5)


def handoff_and_install(installed: Path, stage: Path, tip: str, *, log=print, timeout: float = 20.0,
                        sleep=time.sleep, quit_app=None, install=None, launch_app=None) -> bool:
    """Ask the one primary to quit cooperatively (its stream keeps running), install, relaunch.

    If it does not hand off, nothing is changed. If the install fails, the previous build is relaunched.
    """
    import checkout_refresh
    import launch
    import paths
    import restart_intent
    pids = launch.gui_instances(all_installations=True)
    if len(pids) != 1 or pids != installation_primaries(installed):
        log("SmoothCast update: cannot identify the single selected primary; restart deferred.")
        return False
    cache = paths.cache_dir()
    previous = checkout_refresh.installed_revision(Path(installed))
    try:
        snapshot = snapshot_install(Path(installed), cache, log=log) if previous else None
    except Exception as exc:  # noqa: BLE001 - nothing has changed yet: keep the running node (#5559)
        log(f"SmoothCast update: rollback copy failed unexpectedly ({type(exc).__name__}).")
        snapshot = None
    if previous and snapshot is None:
        log("SmoothCast update: rollback copy unavailable; leaving the running node untouched.")
        return False
    try:
        if install is None and not prepare_generation(installed, stage, tip, log=log):
            return False
    except Exception as exc:  # noqa: BLE001 - nothing has changed yet: keep the running node (#5559)
        log(f"SmoothCast update: generation prepare failed unexpectedly ({type(exc).__name__}).")
        return False
    # Preparing may take time. Do not ask a replacement primary to quit.
    if install is None and pids != launch.gui_instances(all_installations=True):
        log("SmoothCast update: primary changed while preparing; restart deferred.")
        return False
    restart_intent.write(cache, pids[0])
    if quit_app is None:
        def quit_app():
            return request_primary_quit(pids[0])
    gone = False
    try:
        if not quit_app():
            log("SmoothCast update: quit request was not acknowledged; checking for exit.")
    except Exception as exc:  # noqa: BLE001 - a delivered quit may still take effect: observe the exit (#5559)
        log(f"SmoothCast update: quit request failed ({type(exc).__name__}); checking for exit.")
    # Start the exit budget after the bounded request; a failed reply can
    # still have been delivered, so observe whether the primary actually exits.
    deadline = time.monotonic() + timeout
    while True:
        if not launch.gui_instances(all_installations=True):
            gone = True
            break
        if time.monotonic() >= deadline:
            break
        sleep(0.2)
    if not gone:
        restart_intent.clear(cache)        # the old primary keeps running, untouched
        log("SmoothCast update: the running node did not hand off; it is untouched.")
        return False
    try:
        ok = (install or install_update)(installed, stage, tip)
    except Exception as exc:  # noqa: BLE001 - the old primary is gone: always recover the previous build (#5559)
        log(f"SmoothCast update: install failed unexpectedly ({type(exc).__name__}).")
        ok = False
    if not ok:
        log("SmoothCast update: could not verify the new build; restarting the previous one.")
    return _launch_after_install(Path(installed), tip, previous, snapshot, ok, launch_app, log=log)


# ---- systemd user timer ---------------------------------------------------------------------

def unit_files(installed: Path, python: str) -> dict[str, str]:
    installed = Path(installed).resolve()
    runner = installed / "setup" / "auto_update.py"
    # Anchor runtime imports to this checkout through the service environment.
    # Do not restore the removed sys.path mutation inside setup code.
    service = (
        "[Unit]\nDescription=SmoothCast self-update check (stage, then switch only when safe)\n\n"
        f"[Service]\nType=oneshot\nWorkingDirectory={_unit_path(installed)}\n"
        "Environment=PYTHONPATH=setup:src\n"
        f"ExecStart={_unit_quote(python)} {_unit_quote(runner)} --run\n"
        "KillMode=process\nNice=10\nIOSchedulingClass=idle\nTimeoutStartSec=3600\n")
    timer = (
        "[Unit]\nDescription=Check for a newer SmoothCast develop build every 30 seconds\n\n"
        "[Timer]\nOnBootSec=30s\nOnUnitInactiveSec=30s\nRandomizedDelaySec=3s\nAccuracySec=1s\nPersistent=false\n\n"
        "[Install]\nWantedBy=timers.target\n")
    return {f"{UNIT}.service": service, f"{UNIT}.timer": timer}


def _unit_quote(value: str | Path) -> str:
    """Quote a systemd argument and prevent specifier expansion in paths."""
    value = str(value)
    if any(char in value for char in "\0\r\n"):
        raise ValueError("systemd unit arguments cannot contain control line breaks")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def _unit_path(value: str | Path) -> str:
    """Encode a systemd path value; quotes are not delimiters for this setting."""
    value = str(value)
    if any(char in value for char in "\0\r\n"):
        raise ValueError("systemd unit paths cannot contain control line breaks")
    return (value.replace("\\", r"\x5c").replace('"', r"\x22")
            .replace(" ", r"\x20").replace("\t", r"\x09").replace("%", "%%"))


def install_timer(installed: Path, *, home: Path | None = None, python: str | None = None,
                  enable=True, run=subprocess.run) -> list[Path]:
    """Write user units unless the persistent boot service owns this installation."""
    import install_location
    import sys
    if install_location.boot_service_registered(installed):
        return []  # boot owner stages and activates; never arm a second scheduler
    base = Path(home) if home else Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    unit_dir = base / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in unit_files(installed, python or sys.executable).items():
        target = unit_dir / name
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
        written.append(target)
    if enable:
        for cmd in (["systemctl", "--user", "daemon-reload"],
                    ["systemctl", "--user", "enable", "--now", f"{UNIT}.timer"],
                    ["systemctl", "--user", "is-enabled", "--quiet", f"{UNIT}.timer"],
                    ["systemctl", "--user", "is-active", "--quiet", f"{UNIT}.timer"]):
            try:
                run(cmd, capture_output=True, timeout=30, check=True)
            except (OSError, subprocess.SubprocessError) as exc:
                # Units may exist on disk without a usable user manager. Never
                # let bootstrap advertise scheduling success in that case.
                status = f"exit {exc.returncode}" if isinstance(exc, subprocess.CalledProcessError) else type(exc).__name__
                raise OSError(f"systemctl --user {cmd[2]} failed ({status})") from exc
    return written


def maybe_refresh_timer(installed: Path, *, home: Path | None = None, python: str | None = None,
                        run=subprocess.run, log=print) -> bool:
    """Rewrite the user timer units only when their text differs (existing installs).

    Units are written by the installer, so an already-installed node keeps its old
    on-disk text until something rewrites it. This idempotent refresh runs from
    the existing periodic updater so a cadence change reaches existing installs
    exactly once. Linux only; never raises and never enables or schedules.
    """
    import sys
    if not sys.platform.startswith("linux"):
        return False
    try:
        base = Path(home) if home else Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        unit_dir = base / "systemd" / "user"
        desired = unit_files(installed, python or sys.executable)
        stale = []
        for name, text in desired.items():
            try:
                current = (unit_dir / name).read_text(encoding="utf-8")
            except OSError:
                current = None
            if current != text:
                stale.append((unit_dir / name, text))
        if not stale:
            return False
        unit_dir.mkdir(parents=True, exist_ok=True)
        for target, text in stale:
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, target)
        try:
            run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=30, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            # Units on disk may outlive a usable user manager; never fail the
            # update cycle for a reload we cannot perform here.
            log(f"SmoothCast update: refreshed timer units; systemd reload unavailable "
                f"({type(exc).__name__}).")
        return True
    except OSError as exc:
        log(f"SmoothCast update: could not refresh timer units ({type(exc).__name__}); continuing.")
        return False


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
        if not handle:
            return False
        alive = ctypes.windll.kernel32.WaitForSingleObject(handle, 0) == 0x102   # WAIT_TIMEOUT
        ctypes.windll.kernel32.CloseHandle(handle)
        return alive
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def record_apply_outcome(tip: str, phase: str, previous: str | None = None) -> None:
    """Private, bounded latest manual attempt; display evidence, never authority.

    ``previous`` is the build running when the attempt began (#2417); the reader
    only treats a later activation as "moved on" when it differs from it.
    """
    if not _SHA.fullmatch(tip or ""):
        return
    try:
        import paths
        from cache_privacy import write_private_json_atomic
        # One latest outcome per user, not an ever-growing history.
        # No paths or raw logs stored.
        root = paths.state_dir()
        record = {"schema": 1, "target": tip, "phase": phase, "at": int(time.time())}
        if isinstance(previous, str) and _SHA.fullmatch(previous):
            record["from"] = previous
        write_private_json_atomic(root / "last-manual-update.json", record)
    except (OSError, ValueError, ImportError):
        # A diagnostic write must not alter installation or recovery.
        return


def apply_staged(installed: Path, tip: str, *, wait_pid: int | None = None, stage_root: Path | None = None,
                 wait_s: float = 45.0, alive=pid_alive, sleep=time.sleep, install=None,
                 launch_app=None, verdict_fn=None, probe_fn=health_probe, validate_fn=None,
                 ready=None, primaries=None, require_ci: bool = True, log=print, outcome=None) -> bool:
    """Detached helper: wait for the GUI that asked, install the staged build, relaunch. Never kills anything.

    A failed install still relaunches the previous build (the installer rolls itself back).
    """
    if not _SHA.fullmatch(tip or ""):
        return False
    report = outcome or (lambda _phase: None)
    report("checking")
    if type(require_ci) is not bool:
        report("qualification_refused")
        log("SmoothCast update: qualification policy is unknown; nothing changed.")
        return False
    if stage_root is None:
        import paths
        stage_root = paths.cache_dir() / "staged-develop"
    stage = Path(stage_root) / tip[:12]
    if require_ci:
        try:
            qualified = verdict_fn(tip) is True if verdict_fn is not None else False
        except Exception:  # noqa: BLE001 - an unavailable verdict must not install
            qualified = False
        record_verdict(Path(stage_root), tip, qualified)
        if not qualified:
            report("qualification_refused")
            log("SmoothCast update: exact-SHA regression verdict is not green; nothing changed.")
            return False
    else:
        record_verdict(Path(stage_root), tip, True)
    if not stage.is_dir():
        report("missing_stage")
        log("SmoothCast update: the staged build is missing; nothing changed.")
        return False
    try:
        healthy = probe_fn(stage) is True
    except Exception:  # noqa: BLE001 - an unverifiable stage must not be installed
        healthy = False
    if not healthy:
        report("health_refused")
        log("SmoothCast update: staged build failed the GUI-free health probe; nothing changed.")
        return False
    try:
        valid = validate_fn is None or validate_fn(stage, tip) is True
    except Exception:  # noqa: BLE001 - an unverifiable stage must not be installed
        valid = False
    if not valid:
        report("revision_refused")
        log("SmoothCast update: staged revision or forward ancestry could not be verified; nothing changed.")
        return False
    import checkout_refresh
    import paths
    previous = checkout_refresh.installed_revision(Path(installed))
    snapshot = snapshot_install(Path(installed), paths.cache_dir(), log=log) if previous else None
    if previous and snapshot is None:
        report("snapshot_failed")
        log("SmoothCast update: rollback copy unavailable; current build kept.")
        return False
    if install is None and not prepare_generation(installed, stage, tip, log=log):
        report("generation_prepare_failed")
        return False
    report("ready")
    if ready is not None:
        try:
            ready()
        except OSError:
            report("readiness_failed")
            return False
    if wait_pid:
        deadline = time.monotonic() + wait_s
        while alive(wait_pid):
            if time.monotonic() >= deadline:
                report("quit_timeout")
                log("SmoothCast update: the running node did not exit; it is untouched.")
                return False
            sleep(0.1)
    if primaries is not None:
        try:
            pids = primaries()
            clear = type(pids) is list and not pids
        except Exception:  # noqa: BLE001 - unknown process state must defer installation
            clear = False
        if not clear:
            report("primary_present")
            log("SmoothCast update: another primary is running or process state is unknown; installation deferred.")
            return False
    report("installing")
    ok = install(installed, stage, tip) if install is not None else install_update(installed, stage, tip, log=log)
    if not ok:
        log("SmoothCast update: could not verify the new build; restarting the previous one.")
    report("relaunching" if ok else "install_failed")
    # The user pressed Upgrade & Restart: the new build must come up in front, not minimised.
    result = _launch_after_install(Path(installed), tip, previous, snapshot, ok, launch_app,
                                   log=log, quiet=False)
    report("confirmed" if result else "not_confirmed" if ok else "install_failed")
    return result


def dispatch_managed_timer(installed: Path, *, execve=os.execve) -> None:
    """Delegate a timer cycle to the verified active generation, before locking.

    The stable flat launcher remains the systemd entry point. The child uses
    the active release's modules but the original installation's update lock
    and state. An already-delegated process must not dispatch again.
    """
    import sys

    installed = Path(installed).resolve()
    if Path(__file__).resolve() != installed / "setup" / "auto_update.py":
        return
    commit = managed_running_commit(installed)
    if not commit:
        return
    release = installed / "releases" / commit
    runner = release / "setup" / "auto_update.py"
    if not runner.is_file() or runner.is_symlink():
        raise OSError("verified managed updater entry point unavailable")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join((str(release / "setup"), str(release / "src")))
    env.pop("PYTHONHOME", None)
    execve(sys.executable, [sys.executable, str(runner), "--run", "--installed",
                            str(installed)], env)


def managed_updater_supports_local_policy(installed: Path) -> bool:
    """Do not delegate develop updates to a generation with pre-#3829 policy."""
    commit = managed_running_commit(Path(installed))
    if not commit:
        return False
    runner = Path(installed) / "releases" / commit / "setup" / "auto_update.py"
    try:
        source = runner.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return ('DEVELOP_UPDATE_POLICY = "official-develop-local-validation-v1"' in source
            and "require_ci=require_ci" in source)


def signal_systemd_ready() -> None:
    """Notify only from the actual helper, after locked preflight succeeds."""
    import socket

    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        raise OSError("systemd readiness socket unavailable")
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notifier:
        notifier.settimeout(5)
        notifier.connect(address)
        notifier.sendall(b"READY=1")


@contextmanager
def manual_update_lock(installed: Path, *, timeout: float = 20.0,
                       clock=time.monotonic, sleep=time.sleep):
    """Wait briefly for a timer/boot check, without retrying the transaction body."""
    import install_location
    deadline = clock() + timeout
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(install_location.update_lock(installed))
            except install_location.InstallBusy:
                remaining = deadline - clock()
                if remaining <= 0:
                    raise
                sleep(min(0.25, remaining))
            else:
                break
        yield


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys
    parser = argparse.ArgumentParser(description="SmoothCast installed-node self-update")
    parser.add_argument("--run", action="store_true", help="one check/stage/switch cycle")
    parser.add_argument("--apply", metavar="SHA", help="install this staged build (detached helper)")
    parser.add_argument("--wait-pid", type=int, help="wait for this GUI process to exit first")
    # Exclusive by hand: a mutually exclusive group of only SUPPRESSed options makes
    # argparse <= 3.11 assert while wrapping the usage line (--help on Python 3.10).
    parser.add_argument("--ready-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--ready-notify", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--install-timer", action="store_true", help="enable the 30-second systemd user timer")
    parser.add_argument("--installed", default=str(Path(__file__).resolve().parents[1]))
    args = parser.parse_args(argv)
    if args.ready_fd is not None and args.ready_notify:
        parser.error("argument --ready-notify: not allowed with argument --ready-fd")
    installed = Path(args.installed).resolve()
    # Owner branch policy: release-candidate CI never gates installed updates.
    require_ci = False
    if not sys.platform.startswith("linux"):
        print("SmoothCast update: automatic updates are Linux-only for now (UNVERIFIED elsewhere).")
        return 0
    if args.install_timer:
        try:
            written = install_timer(installed)
        except OSError as exc:
            print(f"SmoothCast update: timer not verified ({exc}).", file=sys.stderr)
            return 1
        if not written:
            print("SmoothCast update: boot service owns automatic updates; legacy timer not installed.")
            return 0
        for path in written:
            print(f"SmoothCast update: wrote {path}")
        print("SmoothCast update: timer enabled and active; automatic installation requires consent.")
        return 0
    if args.run or args.apply:
        import install_location
        if install_location.boot_service_registered(installed):
            if args.apply:
                record_apply_outcome(args.apply, "boot_service_maintenance_required",
                                     selected_revision(installed))
            print("SmoothCast update: boot service owns restart authority; "
                  "disable it for maintenance. No update applied.")
            return 1 if args.apply else 0
    if args.run and not args.apply:
        # A local no-CI policy must not be lost in an older managed generation.
        # Once the selected generation contains this policy, it can own later cycles.
        if managed_updater_supports_local_policy(installed):
            try:
                dispatch_managed_timer(installed)
            except OSError as exc:
                print(f"SmoothCast update: managed updater unavailable ({exc}); current build kept.")
                return 1
    if args.run or args.apply:
        import install_location

        def signal_ready():
            # A private inherited pipe acknowledges lock ownership and preflight.
            # No marker file or PID-only readiness guess.
            try:
                os.write(args.ready_fd, b"R")
            finally:
                os.close(args.ready_fd)

        try:
            lock = manual_update_lock(installed) if args.apply else install_location.update_lock(installed)
            with lock:
                if args.apply:
                    import launch
                    pre_attempt = selected_revision(installed)   # before the install moves it
                    return 0 if apply_staged(installed, args.apply, wait_pid=args.wait_pid,
                                             ready=(signal_ready if args.ready_fd is not None else
                                                    signal_systemd_ready if args.ready_notify else None),
                                             primaries=lambda: launch.gui_instances(all_installations=True),
                                             require_ci=require_ci,
                                             outcome=lambda phase: record_apply_outcome(args.apply, phase, pre_attempt),
                                             probe_fn=lambda stage: health_probe(stage, installed=installed),
                                             validate_fn=lambda stage, tip: validate_staged(
                                                 stage, tip, selected_revision(installed))) else 1
                if args.run:
                    import paths
                    stage_root = paths.cache_dir() / "staged-develop"
                    tip_fn = latest_tip
                    run_once(installed, stage_root=stage_root, facts=gather_facts,
                             tip_fn=tip_fn,
                             flip=lambda s, t: handoff_and_install(installed, s, t),
                             apply=lambda s, t: install_idle(installed, s, t), enabled=setting_enabled(installed),
                             probe_fn=lambda stage: health_probe(stage, installed=installed),
                             validate_fn=lambda stage, tip: validate_staged(
                                 stage, tip, selected_revision(installed)),
                             require_ci=require_ci,
                             refresh_units=lambda: maybe_refresh_timer(installed, log=print),
                             scope_fn=lambda stage, tip: _record_stage_scope(
                                 stage_root, tip, stage, installed),
                             resume_launch=resume_pending_launch,
                             settle_fn=lambda s, t: settle_generation(installed, s, t))
                    return 0
        except OSError as exc:
            if args.apply:
                record_apply_outcome(args.apply, "transaction_unavailable",
                                     selected_revision(installed))
            print(f"SmoothCast update: transaction unavailable ({exc}); current build kept.")
            return 1 if args.apply else 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
