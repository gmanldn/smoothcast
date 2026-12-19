"""Static validation of qualify-test.yml where actionlint is unavailable.

Catches the reference mistakes that otherwise only fail on a real run: a
``needs`` target that does not exist, a ``steps.X.outcome`` naming a missing
step, an undeclared ``needs.X.outputs.Y`` and over-broad job permissions.
"""
import re
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "qualify-test.yml"
DOC = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
JOBS = DOC["jobs"]
STEP_REF = re.compile(r"\bsteps\.([A-Za-z0-9_-]+)\.(?:outcome|conclusion|outputs)\b")
NEEDS_OUT = re.compile(r"\bneeds\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)")
NEEDS_RES = re.compile(r"\bneeds\.([A-Za-z0-9_-]+)\.result\b")
# Jobs allowed to write, and exactly what (contents: write is never allowed).
WRITE_ALLOWED = {"plan": {"issues"}, "promote": {"issues"}, "gatekeeper": {"issues"}}


def needs(job):
    n = job.get("needs") or []
    return [n] if isinstance(n, str) else list(n)


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from strings(v)


def test_every_needs_target_exists_and_there_is_no_cycle():
    for name, job in JOBS.items():
        for dep in needs(job):
            assert dep in JOBS, f"{name} needs missing job {dep}"
    seen, stack = set(), set()

    def visit(n):
        assert n not in stack, f"needs cycle through {n}"
        if n in seen:
            return
        stack.add(n)
        for d in needs(JOBS[n]):
            visit(d)
        stack.discard(n)
        seen.add(n)
    for n in JOBS:
        visit(n)


def test_step_references_name_a_step_in_the_same_job():
    for name, job in JOBS.items():
        ids = {s["id"] for s in job.get("steps", []) if "id" in s}
        for text in strings({"steps": job.get("steps", []), "outputs": job.get("outputs", {})}):
            for ref in STEP_REF.findall(text):
                assert ref in ids, f"{name}: steps.{ref} has no step with that id"


def test_needs_references_target_a_declared_needed_job_output():
    for name, job in JOBS.items():
        deps = set(needs(job))
        for text in strings({k: v for k, v in job.items() if k != "needs"}):
            for dep, out in NEEDS_OUT.findall(text):
                assert dep in deps, f"{name}: needs.{dep}.outputs.{out} but {dep} is not in needs"
                assert out in (JOBS[dep].get("outputs") or {}), f"{name}: {dep} declares no output {out}"
            for dep in NEEDS_RES.findall(text):
                assert dep in deps, f"{name}: needs.{dep}.result but {dep} is not in needs"


def test_job_outputs_come_from_steps_that_exist():
    for name, job in JOBS.items():
        for out, expr in (job.get("outputs") or {}).items():
            for ref in STEP_REF.findall(str(expr)):
                assert ref in {s.get("id") for s in job["steps"]}, f"{name}.{out} reads missing step {ref}"


def test_permissions_are_minimal_per_job():
    top = DOC.get("permissions") or {}
    assert top == {"contents": "read", "actions": "read"}
    for name, job in JOBS.items():
        perms = job.get("permissions")
        if perms is None:
            continue
        assert isinstance(perms, dict), f"{name}: no blanket permissions"
        for scope, level in perms.items():
            if level == "write":
                assert scope in WRITE_ALLOWED.get(name, set()), f"{name} must not have {scope}: write"
        assert perms.get("contents", "read") != "write", name
    # A job that never needed to write must not widen the read-only default.
    for name in ("regressions", "verify", "browser-shards", "browser-journeys", "strict-release"):
        if name in JOBS:
            assert "write" not in (JOBS[name].get("permissions") or {}).values(), name


def test_chromium_deps_step_survives_an_unrelated_apt_source_failing():
    """A 403 from the image's unused Microsoft apt source failed whole browser shards (#7250)."""
    steps = [step for job in JOBS.values() for step in job.get("steps", [])
             if "playwright install" in str(step.get("run", ""))]
    assert steps, "no Chromium install step found"
    for step in steps:
        run = step["run"]
        assert "install --with-deps chromium" in run
        assert "microsoft-prod" in run and "rm -f" in run, "the unused Microsoft apt source must be dropped"
        assert "for attempt in" in run and run.rstrip().endswith("exit 1"), "the install must retry, then fail"
