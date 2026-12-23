"""The identify box shows passive context (service, length) before asking (#7969)."""
import headless_external
import portal_identify_panel


def test_hint_names_known_service_and_length():
    hint = headless_external._identity_hint({"display_name": "Netflix", "duration": 7140})
    assert hint == {"provider": "Netflix", "length": "1:59:00"}


def test_hint_omits_unknown_service_and_unknown_length():
    assert headless_external._identity_hint({"display_name": "Mystery App"}) is None


def test_panel_renders_hint_element():
    assert 'id="identifyHint"' in portal_identify_panel.HTML
    assert "identity_hint" in portal_identify_panel.JS


def test_candidates_nearest_the_observed_length_rank_first():
    import external_rank as pei
    rows = [{"title": "A", "runtime": 5400}, {"title": "B", "runtime": 7080}, {"title": "C", "runtime": None}]
    assert [r["title"] for r in pei.rank_by_runtime(rows, 7140)] == ["B", "A", "C"]


def test_ranking_is_unchanged_without_a_usable_observed_length():
    import external_rank as pei
    rows = [{"title": "A", "runtime": 5400}, {"title": "B", "runtime": 7080}]
    for observed in (None, 0, -5, "x", 10**9):
        assert pei.rank_by_runtime(rows, observed) is rows


def test_begin_reports_the_observed_runtime():
    import portal_external_identify as pei

    class Ext:
        def identity_session(self): return "s"
        def observed_runtime(self): return 7140.0
    out = pei.apply(Ext(), {}, "external_identify_begin", {})
    assert out == {"session": "s", "observed_runtime": 7140.0}


def test_panel_guesses_once_per_stream_from_the_reported_title():
    import portal_identify_panel as panel
    js = panel.JS
    assert "identifyAutoSession" in js
    assert js.count("requestSubmit()") == 1
    assert "identifyAutoSession!==session" in js and "reported.length>=2" in js
