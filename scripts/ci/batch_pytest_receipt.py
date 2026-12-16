"""Local pytest batch launcher: positive per-file receipts from actual case reports.

No network, cross-platform promotion authority, or implicit test selection.
The caller supplies a fresh private receipt path for each subprocess.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys


class PositiveReceipt:
    def __init__(self, path: Path):
        self.path = path
        self.collected = None
        self.deselected = False
        self.collection_failed = False
        self.reports = {}

    def pytest_deselected(self, items):
        if items:
            self.deselected = True

    def pytest_collectreport(self, report):
        if report.failed:
            self.collection_failed = True

    def pytest_collection_finish(self, session):
        # Under pytest-xdist the controller collects nothing: its session.items
        # is empty and the workers report their collection instead.
        if session.items:
            self.collected = [item.nodeid for item in session.items]

    def pytest_xdist_node_collection_finished(self, node, ids):
        """Every worker must collect the identical ordered list, or no receipt.

        Optional: without xdist the hook is unknown and pluggy would reject it.
        """
        ids = list(ids)
        if self.collected is None:
            self.collected = ids
        elif self.collected != ids:
            self.collection_failed = True

    def pytest_runtest_logreport(self, report):
        outcome = "xfail-or-xpass" if hasattr(report, "wasxfail") else report.outcome
        self.reports.setdefault(report.nodeid, []).append((report.when, outcome))

    def pytest_sessionfinish(self, session, exitstatus):
        # A red ordinary test invocation may still have complete passing files.
        # Collection errors, interruption, internal errors and explicit deselection
        # cannot establish a reusable result.
        if (int(exitstatus) not in (0, 1) or self.deselected
                or self.collection_failed or not self.collected
                or len(self.collected) != session.testscollected
                or len(set(self.collected)) != len(self.collected)
                or set(self.reports) - set(self.collected)):
            return
        by_file = {}
        for node in self.collected:
            file = node.split("::", 1)[0]
            by_file.setdefault(file, []).append(node)
        passed = {}
        for file, nodes in by_file.items():
            if all(self.reports.get(node) ==
                   [("setup", "passed"), ("call", "passed"), ("teardown", "passed")]
                   for node in nodes):
                passed[file] = len(nodes)
        # Preserve the legacy per-file receipt while carrying the exact
        # collection and phase evidence needed for future hosted ingestion.
        # Missing phases remain visible; never synthesize a successful case.
        cases = {node: self.reports.get(node, []) for node in self.collected}
        self.path.write_text(json.dumps({"version": 1, "passed": passed,
                                         "case_receipt": {"version": 1,
                                                          "exitstatus": int(exitstatus),
                                                          "collected": self.collected,
                                                          "phases": cases}}),
                             encoding="utf-8")


# Same marker as pytest.hookimpl(optionalhook=True), without importing pytest here.
PositiveReceipt.pytest_xdist_node_collection_finished.pytest_impl = {"optionalhook": True}


def main():
    import pytest

    # Match python -m pytest's checkout import precedence, even for a historical
    # worktree that does not contain this launcher.
    sys.path.insert(0, str(Path.cwd()))
    return pytest.main(sys.argv[2:], plugins=[PositiveReceipt(Path(sys.argv[1]))])


if __name__ == "__main__":
    raise SystemExit(main())
