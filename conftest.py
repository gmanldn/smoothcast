"""Root hook: only registers the host permit plugin (logic lives in scripts/ci/pytest_permit.py).

Kept deliberately tiny and static so that plugin changes never look like a conftest change
to ``impact_select`` (which forces full selection). See docs/agents/testing.md.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts" / "ci"))
pytest_plugins = ["pytest_permit"]
