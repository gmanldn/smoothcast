"""Regression for the exact architectural budget offenders identified by #5392."""
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parents[1]


def test_three_modules_fit_existing_complexity_budgets():
    baseline = json.loads((ROOT / "docs/complexity-baseline.json").read_text(encoding="utf-8"))
    for name in ("portal_pool_panel.py", "portal_toasts.py", "transfer_metrics.py"):
        count = len((ROOT / "src" / name).read_text(encoding="utf-8").splitlines())
        assert count <= baseline["modules"][name] * 1.25, (name, count)


def test_extracted_media_style_is_used_once_in_served_panel():
    import portal_pool_panel
    import portal_pool_style

    panel = portal_pool_panel.panel_html()
    assert panel.startswith(portal_pool_style.STYLE)
    assert panel.count(portal_pool_style.STYLE) == 1
    assert panel.count("<style>") == panel.count("</style>") == 1
    assert panel.index("</style>") < panel.index('<section id="mediaPanel"')
    assert "#mediaPanel .media-item" in portal_pool_style.STYLE
    assert "#smartUploadBox" in portal_pool_style.STYLE


def test_extracted_toast_assets_compose_the_served_panel_byte_identically():
    """The toast CSS/script live in their own module and are used exactly once."""
    import portal_toast_assets as assets
    import portal_toasts

    panel = portal_toasts.panel_html()
    assert panel.startswith(f"<style>{assets.CSS}</style>")
    assert panel.count(assets.CSS) == 1
    assert panel.count("<style>") == panel.count("</style>") == 1
    assert panel.count('<script type="text/javascript">') == 1
    assert "__LABELS__" not in panel and "__ERR__" not in panel
    assert f"MAX={portal_toasts.MAX_TOASTS}" in panel.replace(" ", "")
    # The public contract stays on portal_toasts and delegates to the assets.
    for name in ("panel_html", "transition", "_labels", "MAX_TOASTS", "HIDE_MS"):
        assert hasattr(portal_toasts, name), name
    labels = portal_toasts._labels()
    assert assets.style_and_script(labels=labels, max_toasts=portal_toasts.MAX_TOASTS,
                                   hide_ms=portal_toasts.HIDE_MS,
                                   titles=assets.messages()) == panel


def test_extracted_transfer_policy_preserves_public_contract():
    import transfer_metrics as metrics
    import transfer_gate as gate

    for name in ("absolute_gate", "gate_coverage", "trend_line"):
        assert getattr(metrics, name) is getattr(gate, name)
    assert metrics.FAIRNESS_MIN == gate.FAIRNESS_MIN == 0.8
    assert metrics.LATENCY_P95_MS == gate.LATENCY_P95_MS
    summary = {"fairness": 0.79, "operation_ms": {"p95": 751}, "mib_s": 1.0}
    assert len(metrics.absolute_gate(summary, "64k")) == 2
    assert metrics.gate_coverage(summary, "64k") == []
    assert metrics.gate_coverage({}, "64k") == ["fairness", "p95 operation latency"]
    assert metrics.trend_line("fixture", "64k", summary)["p95_ms"] == 751
