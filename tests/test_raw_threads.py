"""Ratchet (ARCH-08, #696): no new raw ``threading.Thread(`` outside the task runtime.

New background work goes through ``task_runtime.Runtime``. Counts only go down;
lower or delete an entry when you migrate that module.
"""
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
ALLOWED = {
    "async_jobs.py": 0,
    "cast_av.py": 0,
    "cast_control.py": 0,
    "cast_lifecycle.py": 0,
    "cast_mesh.py": 0,
    "cast_portal.py": 0,
    "config_control.py": 0,
    "dlna.py": 0,
    "link_sandbox_probe.py": 0,
    "mesh_acquisition_bridge.py": 0,
    "mesh_acquisition_executor.py": 0,
    "mesh_acquisition_transfer.py": 0,
    "mesh_http.py": 0,
    "portal.py": 0,
    "portal_dispatch.py": 1,  # the single room-owner thread; deliberate, not a task pool
    "shutdown_plan.py": 0,
    "streamer.py": 0,
    "supervisor.py": 1,  # _spawn fallback only: stop() must run after the runtime is shut down
}


def _counts() -> dict[str, int]:
    return {p.name: p.read_text(encoding="utf-8").count("threading.Thread(")
            for p in sorted(SRC.glob("*.py")) if p.name != "task_runtime.py"}


def test_no_new_raw_threads():
    worse = {n: (c, ALLOWED.get(n, 0)) for n, c in _counts().items() if c > ALLOWED.get(n, 0)}
    assert not worse, f"use task_runtime.Runtime instead of a new raw thread (found, allowed): {worse}"


def test_allowlist_only_shrinks():
    found = _counts()
    fixed = {n: a for n, a in ALLOWED.items() if found.get(n, 0) < a}
    assert not fixed, f"lower or delete these entries; the raw threads are gone: {fixed}"


# setup/ (installer/updater helpers) is deliberately outside the task runtime:
# it must run before/without the app. Any new raw thread there must be listed.
SETUP = Path(__file__).resolve().parents[1] / "setup"
SETUP_ALLOWED = {
    "managed_startup.py": 1,  # best-effort "managed-retire" housekeeping daemon (#2353)
    "portable_cache.py": 1,   # bounded launch-time update check: daemon thread, joined with a budget, runs before the task runtime exists (#3020)
}


def test_setup_raw_threads_are_allowlisted():
    found = {p.name: p.read_text(encoding="utf-8").count("threading.Thread(")
             for p in sorted(SETUP.rglob("*.py"))}
    found = {n: c for n, c in found.items() if c}
    assert found == SETUP_ALLOWED, (
        f"setup/ raw threading.Thread must match SETUP_ALLOWED (found, allowed): {found} vs {SETUP_ALLOWED}")


def test_thread_pools_are_created_only_by_the_task_runtime():
    offenders = {
        path.name: path.read_text(encoding="utf-8").count("ThreadPoolExecutor(")
        for path in sorted(SRC.glob("*.py"))
        if path.name != "task_runtime.py"
        and "ThreadPoolExecutor(" in path.read_text(encoding="utf-8")
    }
    assert not offenders, f"use task_runtime.Runtime pools instead of private executors: {offenders}"


# One-shot pool work must carry a deadline (#696 acceptance). Remaining
# exceptions have a documented reason; remove an entry when it gains a deadline.
NO_DEADLINE_SUBMIT = {
}


def test_one_shot_submit_scopes_carry_a_deadline():
    import re
    pat = re.compile(r"\.submit\(\s*\"\w+\",\s*[\w.()]*?scope\(\)")
    found = {p.name: len(pat.findall(p.read_text(encoding="utf-8"))) for p in SRC.glob("*.py")}
    worse = {n: (c, NO_DEADLINE_SUBMIT.get(n, 0)) for n, c in found.items() if c > NO_DEADLINE_SUBMIT.get(n, 0)}
    assert not worse, f"give submit() a scope(deadline=...) (found, allowed): {worse}"
