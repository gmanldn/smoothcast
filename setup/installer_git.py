"""Explicit installer fallback when GitHub REST quota is exhausted.

Fetch only official HTTPS develop into a private temporary bare repository.
No checkout, local refs, hooks, user Git configuration or authentication
prompts are used. Git content addressing and exact pinned ancestry are the
source authority; an explicit REST signature refusal never enters this route.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import managed_fetch as mf

REMOTE = "https://github.com/gmanldn/smoothcast.git"
REF = "refs/heads/develop"
BUDGET_S = 240.0
DEPTHS = (64, 256, 1024, 3000)


def _environment() -> dict:
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith("GIT_") and key.upper() not in
           {"SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "CURL_SSL_BACKEND"}}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https",
               GIT_PROTOCOL_FROM_USER="0")
    return env


def acquire(stage_root: Path, previous: str | None, *, report=print,
            budget_s: float = BUDGET_S) -> tuple[Path, str]:
    """Return a freshly authenticated official tip and safe archive stage.

    The previous revision must be proven reachable, not merely present.
    GitHub's REST signature verdict cannot be queried during quota exhaustion;
    the owner's official HTTPS/exact-SHA trust rule still applies. No fallback
    is permitted for a known invalid signature or archive refusal.
    """
    import managed_archive
    import managed_generations

    executable = shutil.which("git")
    if not executable:
        raise mf.FetchError("Git is not installed or is not on PATH")
    if previous and not mf._SHA.fullmatch(previous):
        raise mf.FetchError("installed revision is not an exact SHA")
    deadline = time.monotonic() + budget_s
    env = _environment()
    stage_root = Path(stage_root)
    try:
        stage_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".git-install-", dir=stage_root) as temp:
            scratch = Path(temp)
            repo = scratch / "objects.git"

            def run(*args, check=True):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise mf.FetchError("official Git acquisition deadline exceeded")
                cmd = [executable, "-c", "http.sslVerify=true",
                       "-c", "http.followRedirects=false",
                       "-c", "credential.helper=", "-c", "fetch.fsckObjects=true",
                       "-c", "core.hooksPath=" + str(scratch / "no-hooks"), *args]
                try:
                    result = subprocess.run(
                        cmd, cwd=scratch, env=env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        timeout=remaining, check=False,
                    )
                except subprocess.TimeoutExpired as exc:
                    raise mf.FetchError("official Git acquisition deadline exceeded") from exc
                except OSError as exc:
                    raise mf.FetchError("could not execute Git") from exc
                if check and result.returncode:
                    operation = args[0] if args[0] == "init" else args[2]
                    raise mf.FetchError(f"official Git {operation} failed (exit {result.returncode})")
                return result

            def git(*args, check=True):
                return run("-C", str(repo), *args, check=check)

            run("init", "--bare", "--template=", str(repo))
            report("Fetching the official develop ref (private Git object store).")
            git("fetch", "--no-tags", "--no-recurse-submodules", "--depth=1",
                REMOTE, f"+{REF}:{REF}")
            tip = git("rev-parse", "--verify", REF + "^{commit}").stdout.decode("ascii").strip()
            if not mf._SHA.fullmatch(tip):
                raise mf.FetchError("Git returned an invalid official commit SHA")
            report(f"Official develop selected: {tip[:12]}.")
            if previous and previous != tip:
                report(f"Verifying installed revision {previous[:12]} is an ancestor.")
                for depth in DEPTHS:
                    if git("merge-base", "--is-ancestor", previous, tip, check=False).returncode == 0:
                        break
                    # Always deepen the pinned object, never a moving branch.
                    git("fetch", "--no-tags", "--no-recurse-submodules", "--filter=blob:none",
                        f"--depth={depth}", REMOTE, tip)
                if git("merge-base", "--is-ancestor", previous, tip, check=False).returncode:
                    raise mf.FetchError("installed revision is not a proven ancestor of official develop")
            final = stage_root / tip[:12]
            if final.exists() or final.is_symlink():
                mf.verify_stage(final, tip)
                report("Reusing the verified exact-revision source stage.")
                return final, tip
            stamp = git("show", "-s", "--format=%ct", tip).stdout.decode("ascii").strip()
            try:
                date = datetime.fromtimestamp(int(stamp), timezone.utc).strftime("%Y-%m-%d %H%M%S")
            except (ValueError, OverflowError, OSError) as exc:
                raise mf.FetchError("official commit timestamp is invalid") from exc
            archive = scratch / "source.tar.gz"
            report("Creating and validating the pinned source archive.")
            git("archive", "--format=tar.gz", f"--prefix=smoothcast-{tip}/",
                f"--output={archive}", tip)
            if archive.stat().st_size > mf.MAX_BYTES:
                raise mf.FetchError("Git source archive exceeds the size limit")
            tree = scratch / "tree"
            managed_archive.unpack_archive(archive, tree, strip_prefix=f"smoothcast-{tip}")
            (tree / mf.MARKER).write_text(f"{tip}\n{date}\n", encoding="utf-8")
            if final.exists() or final.is_symlink():
                mf.verify_stage(final, tip)
            else:
                os.replace(tree, final)
            mf.verify_stage(final, tip)
            return final, tip
    except (OSError, UnicodeError, managed_generations.StageError) as exc:
        raise mf.FetchError(f"Git source staging failed ({type(exc).__name__})") from exc
