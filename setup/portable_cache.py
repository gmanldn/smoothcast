"""Portable route: run the latest develop from a private cache; the checkout is never touched (#3020).

When SmoothCast is not installed, ``sc.py`` resolves the develop tip with a bounded, fail-open
check, fetches that exact commit as an archive into a cache directory keyed by commit
(``managed_fetch.fetch_stage``), verifies it, and runs *that* tree. The checkout that started the
launcher is never read for code, written, locked or waited on: it is only the last resort when no
cached tree exists, and then it is run exactly as it is.

Order of choice: fresh tip, else the last good cached tree, else the checkout read-only (with one
concise reason). A tree older than the last one run is never chosen (forward-only), so a stale
mirror or a rolled-back answer cannot downgrade the user. Stdlib only.
"""
from __future__ import annotations

import http.client
import json
import os
import threading
import urllib.error
from dataclasses import dataclass
from pathlib import Path

import managed_fetch as mf

BUDGET_S = 20.0
INSTALL_BUDGET_S = 180.0  # explicit maintenance, not a responsive portable launch
BUDGET_ENV = "SMOOTHCAST_PORTABLE_BUDGET_S"
DISABLE_ENV = "SMOOTHCAST_PORTABLE_LATEST"       # "0" runs the checkout as before
IN_CACHE_ENV = "SMOOTHCAST_PORTABLE_TREE"        # set in the child so it never re-resolves
STATE_NAME = "last-run.json"
RUNNING_NAME = "running-build.json"              # the file auto_update.prune protects from
TREES = "trees"
KEEP = 2
MAX_BYTES = 1 << 30
MAX_AGE_S = 7 * 86400.0
MAX_REASON = 160


@dataclass(frozen=True)
class Choice:
    tree: Path
    source: str            # "fresh" | "cached" | "checkout"
    sha: str | None = None
    reason: str = ""


def default_cache_root(target: str, *, home: Path | None = None, env=None) -> Path:
    # Rebuilds the XDG fallback on purpose: sc.py imports this module with only setup/ on
    # sys.path, before src/paths.py is importable. It is counted in XDG_ALLOWLIST in
    # tests/test_paths_lint.py; do not add more XDG/home fallbacks here.
    home = Path.home() if home is None else Path(home)
    env = os.environ if env is None else env
    if target == "windows":
        return Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local") / "SmoothCast" / "portable"
    if target == "macos":
        return home / "Library" / "Caches" / "SmoothCast" / "portable"
    return Path(env.get("XDG_CACHE_HOME") or home / ".cache") / "smoothcast" / "portable"


def budget_seconds(environ=None) -> float:
    raw = (os.environ if environ is None else environ).get(BUDGET_ENV)
    try:
        value = float(raw) if raw else BUDGET_S
    except ValueError:
        return BUDGET_S
    return value if 0.0 < value <= 600.0 else BUDGET_S


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return env.get(DISABLE_ENV) != "0" and not env.get(IN_CACHE_ENV)


def _short(text: object) -> str:
    return " ".join(str(text).split())[:MAX_REASON]


def _read_state(root: Path) -> dict:
    try:
        data = json.loads((root / STATE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def _marker(tree: Path) -> tuple[str, str] | None:
    """(sha, commit date) from the build marker, or None when it is not a sound archive tree."""
    try:
        lines = (tree / mf.MARKER).read_text(encoding="utf-8").splitlines()
        sha, date = lines[0], lines[1]
        mf.verify_stage(tree, sha)
    except (OSError, ValueError, IndexError, mf.FetchError):
        return None
    if not mf._SHA.fullmatch(sha) or tree.name != sha[:12] or not (tree / "sc.py").is_file():
        return None
    return sha, date


def _bounded_tip(trees: Path, state: dict, opener, budget: float, *,
                 strict: bool = False) -> tuple[Path | None, str]:
    """Resolve and fetch the tip within ``budget`` seconds; (tree, "") or (None, reason).

    The work runs on a daemon thread: when the budget expires the launch simply moves on, and a
    download that finishes later still lands atomically (``os.replace``) as a normal cache entry.
    """
    out: dict = {}

    def work() -> None:
        for attempt in range(2 if strict else 1):
            try:
                tip = mf.latest_tip_checked(opener) if strict else mf.latest_tip(opener)
                if tip is None:
                    out["reason"] = "could not reach GitHub"
                    return
                last = state.get("sha") if isinstance(state.get("sha"), str) else None
                if not mf.is_forward(last, tip, opener):
                    out["reason"] = "latest develop is not newer than the last run"
                    return
                tree = mf.fetch_stage(trees, tip, opener)
                if _marker(tree) is None:
                    out["reason"] = "fetched tree failed verification"
                    return
                out["tree"] = tree
                return
            except mf.FetchError as exc:
                out["reason"] = _short(exc)
                if strict:
                    out["error"] = exc
                cause = exc.__cause__
                # Retry a transient transport failure once, never a signature,
                # archive validation, disk, rate-limit or permission refusal.
                transient = (
                    isinstance(cause, (TimeoutError, http.client.HTTPException))
                    or isinstance(cause, urllib.error.HTTPError) and 500 <= cause.code < 600
                    or isinstance(cause, urllib.error.URLError)
                    and isinstance(cause.reason, TimeoutError)
                )
                if not (strict and attempt == 0 and transient):
                    return
            except Exception as exc:  # noqa: BLE001 - a launch never dies on the update check
                out["reason"] = type(exc).__name__
                return

    thread = threading.Thread(target=work, name="portable-fetch", daemon=True)
    thread.start()
    thread.join(budget)
    if thread.is_alive():
        return None, f"update check exceeded {budget:g}s"
    if strict and not out.get("tree") and "error" in out:
        raise out["error"]
    return out.get("tree"), out.get("reason", "update check failed")


def _last_good(trees: Path, state: dict) -> Path | None:
    """The last tree run when it is still sound, else the newest sound tree not older than it."""
    last, floor = state.get("sha"), state.get("date")
    if isinstance(last, str) and mf._SHA.fullmatch(last):
        tree = trees / last[:12]
        if _marker(tree) is not None:
            return tree
    best: tuple[str, Path] | None = None
    try:
        names = sorted(p for p in trees.iterdir() if not p.name.startswith("."))[:200]
    except OSError:
        return None
    for path in names:
        found = _marker(path) if path.is_dir() and not path.is_symlink() else None
        if found is None or (isinstance(floor, str) and found[1] < floor):
            continue
        if best is None or found[1] > best[0]:
            best = (found[1], path)
    return best[1] if best else None


def _record_run(root: Path, trees: Path, tree: Path, state: dict, *, prune=None) -> None:
    """Remember what runs now, shield it (and the previous tree) from pruning, then prune."""
    found = _marker(tree)
    if found is None:
        return
    sha, date = found
    previous = state.get("sha") if state.get("sha") != sha else state.get("previous")
    for name in (previous,):
        if isinstance(name, str) and mf._SHA.fullmatch(name):
            try:
                os.utime(trees / name[:12])
            except OSError:
                pass
    try:
        os.utime(tree)                      # newest = running
    except OSError:
        pass
    _write_json(root / STATE_NAME, {"sha": sha, "date": date, "previous": previous})
    _write_json(root / RUNNING_NAME, {"revision": sha})
    if prune is None:
        try:
            import auto_update
            prune = auto_update.prune
        except Exception:  # noqa: BLE001
            return
    prune(trees, KEEP, max_bytes=MAX_BYTES, max_age=MAX_AGE_S)


def resolve(cache_root: Path, checkout: Path, *, opener=None, budget_s: float | None = None,
            prune=None) -> Choice:
    """Choose the tree to run. Never raises, never writes under ``checkout``."""
    root = Path(cache_root)
    trees = root / TREES
    budget = budget_seconds() if budget_s is None else budget_s
    state = _read_state(root)
    reason = ""
    try:
        tree, reason = _bounded_tip(trees, state, opener, budget)
        source = "fresh"
        if tree is None:
            tree, source = _last_good(trees, state), "cached"
        if tree is not None:
            _record_run(root, trees, tree, state, prune=prune)
            sha = (_marker(tree) or (None,))[0]
            return Choice(tree, source, sha, "" if source == "fresh" else _short(reason))
    except Exception as exc:  # noqa: BLE001 - fail open to the checkout
        reason = reason or type(exc).__name__
    return Choice(Path(checkout), "checkout", None, _short(reason or "no cached build"))


def resolve_install(cache_root: Path, *, opener=None, budget_s: float | None = None) -> Choice:
    """Strict installer acquisition; no portable fallback, floor, state writes or pruning.

    The operator installer independently proves ancestry of the actual installed
    revision before any process is stopped. A previous portable run is not that
    authority. The maintenance budget is independent of interactive launch knobs.
    """
    budget = INSTALL_BUDGET_S if budget_s is None else budget_s
    tree, reason = _bounded_tip(Path(cache_root) / TREES, {}, opener, budget, strict=True)
    if tree is None:
        raise mf.FetchError(reason or "official develop acquisition failed")
    marker = _marker(tree)
    if marker is None:
        raise mf.FetchError("official develop stage failed verification")
    return Choice(tree, "fresh", marker[0])
