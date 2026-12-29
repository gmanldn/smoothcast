"""#9223: skips with no checkable reason (flaky, other) may only shrink."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import textwrap

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("skip_audit", ROOT / "scripts/ci/skip_audit.py")
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)

# Skip text is built from this so the audit does not count its own examples.
S = "sk" + "ip"


def test_flaky_and_other_skips_have_not_grown():
    baseline = json.loads(audit.BASELINE.read_text(encoding="utf-8"))
    assert set(baseline) == set(audit.GROUPS)
    problems = audit.growth(audit.counts(audit.audit()), baseline)
    assert not problems, (
        f"{problems} (list them: scripts/ci/skip_audit.py --sites other). Give the new {S} a "
        "reason naming the platform, tool, display or hardware it needs. Clearly marked opt-in "
        "gates are reported separately; vague skips remain ratcheted (#9223).")


def test_each_site_is_found_with_its_line_reason_and_group(tmp_path):
    source = textwrap.dedent(f'''\
        import os, pytest
        WHY = "POSIX modes"
        TEXT = """
        def not_code():
            pytest.{S}("inside a string")
        """

        @pytest.mark.{S}if(os.name == "nt", reason=WHY)
        def test_a():
            pass

        class TestB:
            def test_b(self):
                if not shutil.which("node"):
                    pytest.{S}("no engine")
                try:
                    pass
                except OSError:
                    pytest.{S}("flaky on the runner")
        if True:
            pytest.{S}("later")
        else:
            pytest.import{"or" + S}("segno")
        pytestmark = pytest.mark.{S}
        player.{S}("intro")
        ''')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(source, encoding="utf-8")
    found = [(site.line, site.group, site.reason) for site in audit.audit(tmp_path)]
    assert found == [(8, "platform", "POSIX modes"), (15, "missing tool", "no engine"),
                     (19, "flaky", "flaky on the runner"), (21, "other", "later"),
                     (23, "missing tool", "segno"), (24, "other", "")]


def test_quotes_and_decorators_do_not_hide_or_invent_a_site(tmp_path):
    """The audit reads only the statements around each mention; these are the hard cases."""
    source = textwrap.dedent(f'''\
        import pytest
        # a comment with """ in it
        QUOTE = \'"""\'
        WHY = "no engine"

        @pytest.mark.parametrize("x", [
            1,
        ])
        @pytest.mark.{S}if(True, reason=WHY)
        def test_a(x):
            pass

        def test_b():
            text = """
        def looks_like_code():
            pytest.{S}("inside a string")
        """
            pytest.{S}("no engine")

        def test_c():
            reason = "explicit opt-in: set SMOOTHCAST_BROWSER_SMOKE=1"
            pytest.{S}(reason)
        ''')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(source, encoding="utf-8")
    found = [(site.line, site.reason) for site in audit.audit(tmp_path)]
    assert found == [(9, "no engine"), (18, "no engine"),
                     (22, "explicit opt-in: set SMOOTHCAST_BROWSER_SMOKE=1")]


def test_only_the_vague_groups_are_ratcheted():
    base = dict.fromkeys(audit.GROUPS, 1)
    assert audit.growth({**base, "platform": 9, "missing tool": 9}, base) == []
    assert len(audit.growth({**base, "flaky": 2, "other": 2}, base)) == 2


def test_explicit_opt_in_is_separate_but_unclear_skips_stay_vague():
    assert audit.classify("skip", "", "explicit owner opt-in") == "opt-in"
    assert audit.classify("skipif", "", "SMOOTHCAST_BROWSER_SMOKE=1") == "opt-in"
    assert audit.classify("skip", "", "optional thing") == "other"
    assert audit.classify("skip", "", "optional tool unavailable") == "missing tool"
