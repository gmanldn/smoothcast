import pytest

import source_scan


def _tree(tmp_path, **files):
    for name, text in files.items():
        (tmp_path / f"{name}.py").write_text(text, encoding="utf-8")
    return tmp_path


def test_finds_a_function_and_assignment_wherever_they_live(tmp_path):
    root = _tree(tmp_path, a="def build():\n    return {'k': 1}\n", b="COMMANDS = ('x',)\n")
    assert source_scan.function("build", root=root).path.name == "a.py"
    assert "return" in source_scan.function("build", root=root).segment()
    assert source_scan.assignment("COMMANDS", root=root).path.name == "b.py"


def test_string_lookup_and_containing_filter(tmp_path):
    root = _tree(tmp_path, a="def build():\n    return 'alpha'\n", b="def build():\n    return 'beta'\n")
    assert source_scan.function("build", containing="beta", root=root).path.name == "b.py"
    assert source_scan.module_with_string("alp", root=root).path.name == "a.py"


def test_zero_and_ambiguous_matches_fail_loudly(tmp_path):
    root = _tree(tmp_path, a="def build():\n    pass\n", b="def build():\n    pass\n")
    with pytest.raises(AssertionError, match="ambiguous"):
        source_scan.function("build", root=root)
    with pytest.raises(AssertionError, match="not found"):
        source_scan.function("missing", root=root)
    with pytest.raises(AssertionError, match="not found"):
        source_scan.assignment("MISSING", root=root)
    with pytest.raises(AssertionError, match="not found"):
        source_scan.module_with_string("nowhere", root=root)


def test_owner_filter_separates_same_named_methods(tmp_path):
    root = _tree(tmp_path, a="class A:\n    def run(self):\n        pass\n",
                 b="class B:\n    def run(self):\n        pass\n")
    assert source_scan.function("run", owner="B", root=root).path.name == "b.py"


def test_assignment_containing_filter_separates_same_named_constants(tmp_path):
    root = _tree(tmp_path, a="COMMANDS = ('cast',)\n", b="COMMANDS = {'play'}\n")
    assert source_scan.assignment("COMMANDS", containing="cast", root=root).path.name == "a.py"


def test_real_tree_symbols_resolve_uniquely():
    assert source_scan.function("_portal_handle", owner="PortalController").path.name
    assert source_scan.assignment("COMMANDS", containing="clear-history").path.name
