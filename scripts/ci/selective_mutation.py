"""Hand-rolled mutation check for ``selective_tree`` (#4696).

Each mutant swaps one guard in ``selective_tree.py`` for a weaker one and re-runs the real tests
in-process against the mutated module (no pytest session, no checkout change). A mutant that the
tests do not fail is *surviving*: the guard it removed has no test. Run directly for a report::

    python3 scripts/ci/selective_mutation.py
"""
from __future__ import annotations

import importlib.util
import inspect
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "scripts" / "ci" / "selective_tree.py"
TEST_FILES = ("test_selective_tree.py", "test_candidate_repair_tree.py")

# (name, exact old text, replacement). Old text must occur exactly once.
MUTANTS = [
    ("stale-preimage-ignored", "!= before:", "== before:"),
    ("outside-delta-ignored", "path.decode(\"utf-8\") for path in changed.split(b\"\\0\") if path} != paths:",
     "path.decode(\"utf-8\") for path in changed.split(b\"\\0\") if path} == paths:"),
    ("postimage-ignored", "_tree_entries(repo, updated, names) != after", "_tree_entries(repo, updated, names) == after"),
    ("short-sha-accepted",
     "for sha in (candidate, source, reviewed_develop):\n        if not isinstance(sha, str) or not re.fullmatch(r\"[0-9a-f]{40}\", sha):",
     "for sha in (candidate, source, reviewed_develop):\n        if not isinstance(sha, str) or not re.fullmatch(r\"[0-9a-f]{4}\", sha):"),
    ("non-commit-accepted",
     "if _git(repo, \"cat-file\", \"-t\", sha).strip() != b\"commit\":\n            raise CandidateError(\"repair identity is not a commit\")",
     "if _git(repo, \"cat-file\", \"-t\", sha).strip() == b\"zzz\":\n            raise CandidateError(\"repair identity is not a commit\")"),
    ("unintegrated-source-accepted", ".strip() != source:\n        raise CandidateError(\"repair source",
     ".strip() == source:\n        raise CandidateError(\"repair source"),
    ("merge-source-accepted",
     "if len(parents) != 2 or parents[0] != source:\n        raise CandidateError(\"repair requires a single-parent source commit\")",
     "if len(parents) != 3 or parents[0] != source:\n        raise CandidateError(\"repair requires a single-parent source commit\")"),
    ("repair-paths-unchecked",
     "if actual != paths:\n        raise CandidateError(\"repair declared paths differ from Git delta\")",
     "if actual == paths:\n        raise CandidateError(\"repair declared paths differ from Git delta\")"),
    ("repair-version-edit-accepted",
     "if actual & {\"src/version.py\", \"docs/CHANGELOG.md\"}:\n        raise CandidateError(\"repair edits canonical release metadata\")",
     "if not actual & {\"src/version.py\", \"docs/CHANGELOG.md\"}:\n        raise CandidateError(\"repair edits canonical release metadata\")"),
    ("stale-plan-accepted", "if actual != proposed:", "if False:"),
    ("incomplete-inventory-accepted", "if history != [item.source for item in inventory]:", "if False:"),
    ("selected-version-edit-accepted", "elif item.issue in selected:", "elif False:"),
    ("false-path-scope-accepted", "if paths != item.paths:", "if False:"),
    ("unselected-applied-instead", "if item.issue in selected:\n                _apply_delta",
     "if item.issue not in selected:\n                _apply_delta"),
    ("repair-series-conflict-skipped-without-disposition",
     "if directive is None or \"selected delta has stale preimages\" not in str(exc):",
     "if False:"),
    ("repair-series-unapplied-replacement-accepted",
     "if any(replacement not in applied for _, replacement, _ in dispositions):", "if False:"),
    ("repair-series-blocker-reference-ignored",
     "if not re.search(rf\"(?im)^.*\\b(?:refs|closes|fixes|resolves)\\b[^\\r\\n]*#{blocker}\\b\", message):",
     "if False:"),
    ("repair-series-source-order-ignored",
     "if prior is not None and _git(repo, \"merge-base\", prior, source).decode().strip() != prior:",
     "if False:"),
    ("repair-series-version-source-accepted", "if not version_stamp_only(stamp):", "if False:"),
    ("repair-series-path-scope-ignored",
     "if actual != paths:\n        raise CandidateError(\"repair series declared paths differ from Git delta\")",
     "if actual == paths:\n        raise CandidateError(\"repair series declared paths differ from Git delta\")"),
]


def _load(path: Path, name: str, source: str | None = None) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    if source is None:
        spec.loader.exec_module(module)
    else:
        exec(compile(source, str(path), "exec"), module.__dict__)
    return module


def _fixture(obj):
    return getattr(obj, "__wrapped__", None) or obj._get_wrapped_function()


def _cases(module):
    """Yield (name, callable) for every test function and parametrised case, no pytest session."""
    for name, fn in sorted(vars(module).items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        params = [m for m in getattr(fn, "pytestmark", []) if m.name == "parametrize"]
        grid = [{}]
        for mark in params:
            argname = mark.args[0]
            grid = [{**g, argname: v} for g in grid for v in mark.args[1]]
        for i, extra in enumerate(grid):
            yield f"{name}[{i}]", fn, extra


def run_tests(source: str | None, *, first_failure: bool = False) -> list[str]:
    """Names of failing test cases against the real module (None) or a mutated source.

    ``first_failure`` stops once one case fails: that already kills a mutant, and running the
    rest of the git-backed cases for it pushed the gate past the per-test timeout on macOS (#8686).
    """
    saved = {k: sys.modules.get(k) for k in ("selective_tree", "selective_plan")}
    sys.path.insert(0, str(SOURCE.parent))
    failures: list[str] = []
    try:
        _load(SOURCE.parent / "selective_plan.py", "selective_plan")
        _load(SOURCE, "selective_tree", source)
        for file in TEST_FILES:
            module = _load(ROOT / "tests" / file, f"_mut_{file[:-3]}")
            history = _fixture(module.history)
            for label, fn, extra in _cases(module):
                with tempfile.TemporaryDirectory(prefix="sc-mut-") as tmp:
                    try:
                        kwargs = dict(extra)
                        if "history" in inspect.signature(fn).parameters:
                            kwargs["history"] = history(Path(tmp))
                        elif "tmp_path" in inspect.signature(fn).parameters:
                            kwargs["tmp_path"] = Path(tmp)
                        fn(**kwargs)
                    except BaseException:  # noqa: BLE001 - any failure kills the mutant
                        failures.append(f"{file}::{label}")
                        if first_failure:
                            return failures
    finally:
        sys.path.remove(str(SOURCE.parent))
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return failures


def mutate(original: str, old: str, new: str) -> str:
    if original.count(old) != 1:
        raise ValueError(f"mutant anchor not unique ({original.count(old)}x): {old!r}")
    return original.replace(old, new)


def survivors() -> list[str]:
    original = SOURCE.read_text(encoding="utf-8")
    return [name for name, old, new in MUTANTS if not run_tests(mutate(original, old, new), first_failure=True)]


if __name__ == "__main__":
    base = run_tests(None)
    print(f"baseline failures: {base or 'none'}")
    alive = survivors()
    print(f"{len(MUTANTS) - len(alive)}/{len(MUTANTS)} mutants killed; surviving: {alive or 'none'}")
    sys.exit(1 if base or alive else 0)
