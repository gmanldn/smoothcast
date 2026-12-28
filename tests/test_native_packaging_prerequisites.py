"""Catch missing system Python shared libraries before native freezing."""
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


@pytest.mark.parametrize("filename", ["debian-test-deb.yml", "ubuntu-test-deb.yml"])
def test_native_freezer_requires_matching_system_python_library(filename):
    workflow = yaml.load((WORKFLOWS / filename).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    job = next(iter(workflow["jobs"].values()))
    step = next(step for step in job["steps"] if step.get("name") == "Native build prerequisites")
    commands = step["run"]
    assert "python3-venv libpython3-dev" in commands
    assert 'ctypes.CDLL(sysconfig.get_config_var("INSTSONAME"))' in commands
    assert commands.index("libpython3-dev") < commands.index("ctypes.CDLL") < commands.index("-m venv")
