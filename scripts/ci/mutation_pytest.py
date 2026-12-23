"""Run mutation-selected tests without allowing XPASS to masquerade as PASS."""
from __future__ import annotations

import sys

import pytest


class _Evidence:
    def __init__(self) -> None:
        self.xpassed = False

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.passed and hasattr(report, "wasxfail"):
            self.xpassed = True


def main(argv: list[str] | None = None) -> int:
    evidence = _Evidence()
    code = pytest.main(sys.argv[1:] if argv is None else argv, plugins=[evidence])
    if evidence.xpassed:
        print("Mutation evidence invalid: unexpected pass of an xfail test", file=sys.stderr)
        return int(pytest.ExitCode.INTERNAL_ERROR)
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
