"""Prove critical regression tests kill deliberately broken safety checks.

Run python scripts/ci/reliability_mutations.py from a Git checkout with the
test dependencies installed. Only a disposable detached worktree is mutated.
This is a bounded diagnostic, not a substitute for exact-SHA qualification.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


@dataclass(frozen=True)
class Mutation:
    name: str
    path: str
    before: str
    after: str
    test: str


MUTATIONS = (
    Mutation("queue-stale-revision", "src/room_store.py",
             "if key in self._seen or (expected_revision is not None and expected_revision != self.revision):",
             "if key in self._seen:",
             "tests/test_room_store.py::test_headless_bulk_queue_edits_preserve_order_and_revision_fence"),
    Mutation("mesh-stale-generation", "src/mesh_acquisition_assignment.py",
             "if assignment is not None and assignment != (job.node, job.generation):",
             "if False:",
             "tests/test_mesh_acquisition_transfer.py::test_superseded_transfer_cannot_enqueue_or_revoke_new_worker"),
    Mutation("metadata-same-runtime-remake", "src/media_knowledge.py",
             "if len(releases) > 1 or len(candidates) > 1:",
             "if len(candidates) > 1:",
             "tests/test_media_knowledge.py::test_bare_title_success_is_persisted_and_remakes_rejected"),
    Mutation("artwork-conflicting-cut", "src/portal_catalogue_art.py",
             "if len(runtimes) != 1 or any(r.get(\"trackTimeMillis\") not in runtimes for r in matches):",
             "if not runtimes:",
             "tests/test_portal_catalogue_art.py::test_almost_famous_bare_title_art_and_runtime_use_unique_release"),
)


def mutated(source: str, mutation: Mutation) -> str:
    if mutation.before == mutation.after or source.count(mutation.before) != 1:
        raise ValueError(f"{mutation.name}: mutation anchor absent, ambiguous or unchanged")
    result = source.replace(mutation.before, mutation.after, 1)
    compile(result, mutation.path, "exec")
    return result


def evidence(report: Path) -> dict[tuple[str, str], str]:
    """Only complete, distinct test cases count. A broken test is not a kill."""
    root = ET.parse(report).getroot()
    cases = {}
    for case in root.iter("testcase"):
        key = (case.attrib["classname"], case.attrib["name"])
        if key in cases:
            raise ValueError("duplicate case")
        outcomes = [child for child in case if child.tag in {"failure", "error", "skipped"}]
        if not outcomes:
            cases[key] = "passed"
        elif len(outcomes) == 1 and outcomes[0].tag == "failure":
            message = outcomes[0].get("message", "")
            cases[key] = ("assertion" if message.startswith(("assert ", "AssertionError", "Failed: DID NOT RAISE"))
                          else "invalid")
        else:
            cases[key] = "invalid"
    if not cases:
        raise ValueError("no executed cases")
    return cases


def verdict(baseline_code, baseline, mutant_code, mutant):
    if (baseline_code != 0 or not baseline or set(baseline.values()) != {"passed"}
            or set(baseline) != set(mutant) or "invalid" in mutant.values()):
        return "invalid"
    if mutant_code == 1 and "assertion" in mutant.values() and set(mutant.values()) <= {"passed", "assertion"}:
        return "killed"
    if mutant_code == 0 and set(mutant.values()) == {"passed"}:
        return "survived"
    return "invalid"


def _pytest(tree, test, report):
    env = os.environ.copy()
    for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONPATH"):
        env.pop(key, None)
    env.update(SMOOTHCAST_TEST_CONTEXT="1", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join(str(tree / path) for path in ("src", "tests")))
    # Avoid inherited xdist/last-failed options and cached bytecode.
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", test,
         "--junitxml", str(report)], cwd=tree, env=env, timeout=180, check=False)
    return proc.returncode, evidence(report)


def run(root: Path) -> int:
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    print(f"Mutation source: {sha}", flush=True)
    with tempfile.TemporaryDirectory(prefix="smoothcast-mutation-") as tmp:
        scratch = Path(tmp)
        tree = scratch / "tree"
        subprocess.run(["git", "worktree", "add", "--detach", str(tree), sha],
                       cwd=root, check=True, timeout=120)
        results = {}
        try:
            for mutation in MUTATIONS:
                path = tree / mutation.path
                original = path.read_bytes()
                try:
                    source = mutated(original.decode("utf-8"), mutation)
                    baseline_code, baseline = _pytest(tree, mutation.test, scratch / "baseline.xml")
                    if baseline_code != 0 or set(baseline.values()) != {"passed"}:
                        results[mutation.name] = "invalid"
                        continue
                    path.write_bytes(source.encode("utf-8"))
                    mutant_code, mutant = _pytest(tree, mutation.test, scratch / "mutant.xml")
                    results[mutation.name] = verdict(baseline_code, baseline, mutant_code, mutant)
                except (OSError, ValueError, KeyError, ET.ParseError, SyntaxError, subprocess.SubprocessError) as exc:
                    print(f"{mutation.name}: invalid evidence: {exc}", flush=True)
                    results[mutation.name] = "invalid"
                finally:
                    path.write_bytes(original)
                    for report in ("baseline.xml", "mutant.xml"):
                        (scratch / report).unlink(missing_ok=True)
            for name, result in results.items():
                print(f"{name}: {result}")
            print(f"Mutation score: {sum(v == 'killed' for v in results.values())}/{len(MUTATIONS)}")
            return 0 if len(results) == len(MUTATIONS) and all(v == "killed" for v in results.values()) else 1
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(tree)],
                           cwd=root, check=True, timeout=120)


if __name__ == "__main__":
    raise SystemExit(run(Path(__file__).resolve().parents[2]))
