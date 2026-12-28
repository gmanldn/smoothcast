"""#5558: background-job failures carry a closed, fixed-vocabulary job label."""
from __future__ import annotations

from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import diagnostics
import error_log

CODE = "runtime.background_job_failed"
SRC = Path(__file__).resolve().parents[1] / "src"


def _entry(site_message: str) -> str:
    return f"2026-01-02T03:04:05  [code:{CODE}] {site_message}"


def test_site_tag_known_label_is_kept_and_unknown_falls_back_to_fixed_bucket():
    assert error_log.site_tag("update_admission") == "[site:update_admission] "
    for hostile in ("/home/alice/film.mkv", "x" * 500, "", None, "Update_Admission"):
        assert error_log.site_tag(hostile) == "[site:other] "


def test_label_set_is_closed_and_shaped_for_counting():
    sites = error_log.BACKGROUND_SITES
    assert error_log.SITE_OTHER in sites
    assert all(re.fullmatch(r"[a-z][a-z0-9_]{1,31}", s) for s in sites)
    assert len(sites) <= 32


def test_group_by_site_counts_only_background_failures_and_buckets_the_rest():
    lines = [
        _entry("[site:ui_async] a"),
        _entry("[site:ui_async] b"),
        _entry("[site:made_up_by_hand] c"),
        _entry("no label here"),
        "2026-01-02T03:04:05  [code:cast.backend_failure] [site:ui_async] other code",
    ]
    assert error_log.group_by_site(lines) == {"ui_async": 2, "other": 1, "unlabelled": 1}


def test_aggregate_code_count_is_unchanged_by_the_label():
    lines = [_entry(error_log.site_tag("ui_async") + "a"), _entry("legacy")]
    assert error_log.group_by_code(lines) == {CODE: 2}


def test_diagnostics_export_adds_per_site_counts_and_keeps_error_groups():
    lines = [_entry("[site:queue_crawl_sync] a"), _entry("[site:queue_crawl_sync] b")]
    payload = diagnostics.collect(error_log=lines)
    assert payload["error_groups"] == {CODE: 2}
    assert payload["background_job_sites"] == {"queue_crawl_sync": 2}


def test_every_emit_site_uses_a_known_label_and_none_is_unlabelled():
    used = set()
    for path in SRC.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"code=\"runtime\.background_job_failed\"", text):
            window = text[max(0, match.start() - 400):match.end()]
            tags = re.findall(r"(?:site_tag\(|site=)\"([a-z0-9_]+)\"", window)
            assert tags, f"{path.name}: background_job_failed emitted without site_tag"
            used.add(tags[-1])
    assert used <= error_log.BACKGROUND_SITES
    assert len(used) >= 15


def test_log_entry_with_tag_counts_once_in_the_real_log(tmp_path):
    log = error_log.ErrorLog(tmp_path / "errors.log")
    log.add(error_log.site_tag("host_subscriber") + "Host view subscriber failed", code=CODE)
    lines = log.read()
    assert error_log.group_by_code(lines) == {CODE: 1}
    assert error_log.group_by_site(lines) == {"host_subscriber": 1}
