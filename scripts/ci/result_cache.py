"""Pass cache keyed by (test blob SHA, dependency blob SHAs) (#2314).

A test file is rerun only when it or any file it can import changed. Only
passes are stored: a red result is never reused, and any edit anywhere in the
test's import closure (or the interpreter version / conftest) changes the key.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys

import impact_select as imp

VERSION = 1


def key_for(test: str, idx: imp.Index) -> str:
    h = hashlib.sha256(f"{VERSION}|py{sys.version_info[:2]}".encode())
    shared = sorted(r for r in idx.records if Path(r).name == "conftest.py")
    for rel in (test, *sorted(idx.dependencies(test)), *shared):
        h.update(f"|{rel}={idx.blob_of(rel)}".encode())
    return h.hexdigest()


class ResultCache:
    def __init__(self, path: Path | None):
        self.path = path
        self.passed: dict[str, str] = {}  # test -> key at its last pass
        if path is not None:
            try:
                data = json.loads(path.read_text())
                if data.get("version") == VERSION:
                    self.passed = dict(data["passed"])
            except (OSError, ValueError, KeyError, TypeError):
                pass

    def hit(self, test: str, idx: imp.Index) -> bool:
        return self.passed.get(test) == key_for(test, idx)

    def record(self, test: str, idx: imp.Index, passed: bool) -> None:
        if passed:
            self.passed[test] = key_for(test, idx)
        else:
            self.passed.pop(test, None)

    def save(self) -> None:
        if self.path is None:
            return
        try:
            tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"version": VERSION, "passed": self.passed}))
            os.replace(tmp, self.path)
        except OSError:
            pass
