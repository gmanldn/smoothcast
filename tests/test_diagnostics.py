"""GTK-free tests for bounded, redacted diagnostic bundle export."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import diagnostics
import reliability_metrics
import version


class RedactionTests(unittest.TestCase):
    def test_masks_ipv4_addresses(self):
        text = diagnostics.redact("cast to 192.168.1.50 on http://10.0.0.9:8767/x")
        self.assertNotIn("192.168.1.50", text)
        self.assertNotIn("10.0.0.9", text)
        self.assertIn("[ip]", text)

    def test_collapses_absolute_paths_to_basenames(self):
        self.assertEqual(
            diagnostics.redact("/home/alice/Movies/My Film.mkv", home="/home/alice"),
            "My Film.mkv",
        )
        self.assertEqual(
            diagnostics.redact(r"C:\Users\alice\Movies\Film.mkv"),
            "Film.mkv",
        )

    def test_removes_home_directory(self):
        text = diagnostics.redact("log at /home/alice/.config/x.log", home="/home/alice")
        self.assertNotIn("/home/alice", text)

    def test_leaves_plain_prose_untouched(self):
        self.assertEqual(diagnostics.redact("HLS buffer starved"), "HLS buffer starved")

    def test_bounds_long_values(self):
        text = diagnostics.redact("x" * (diagnostics.MAX_STRING + 200))
        self.assertLessEqual(len(text), diagnostics.MAX_STRING + 1)

    def test_redact_config_masks_credentials_and_paths(self):
        result = diagnostics.redact_config(
            {"api_token": "abc", "resume": {"a.mkv": "/home/bob/Movies/a.mkv"}},
            home="/home/bob",
        )
        self.assertEqual(result["api_token"], "[redacted]")
        self.assertEqual(result["resume"]["a.mkv"], "a.mkv")


class CollectTests(unittest.TestCase):
    def test_tails_and_redacts_the_error_log(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "errors.log"
            lines = [f"error {n} at /home/alice/Movies/film-{n}.mkv 10.0.0.{n}" for n in range(500)]
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")
            with mock.patch.object(diagnostics, "tool_version", return_value=""):
                payload = diagnostics.collect(error_log=log, home="/home/alice")
        self.assertEqual(len(payload["errors"]), diagnostics.MAX_ERROR_LINES)
        blob = json.dumps(payload)
        self.assertNotIn("/home/alice", blob)
        self.assertNotIn("10.0.0.", blob)
        self.assertIn("[ip]", blob)  # addresses were masked, not left raw

    def test_groups_error_log_entries_by_code(self):
        lines = ["2026-01-02T03:04:05  [code:E_A] boom", "Traceback (most recent call last):",
                 "2026-01-02T03:04:06  [code:E_A] again", "2026-01-02T03:04:07  plain"]
        with mock.patch.object(diagnostics, "tool_version", return_value=""):
            payload = diagnostics.collect(error_log=lines)
        self.assertEqual(payload["error_groups"], {"E_A": 2, "uncoded": 1})

    def test_reports_missing_error_log_without_failing(self):
        with mock.patch.object(diagnostics, "tool_version", return_value=""):
            payload = diagnostics.collect(error_log=Path("/does/not/exist/errors.log"))
        self.assertEqual(payload["errors"], [])

    def test_includes_version_and_tools(self):
        payload = diagnostics.collect()
        self.assertEqual(payload["smoothcast"]["label"], version.label())
        self.assertIn("ffmpeg", payload["tools"])

    def test_includes_unclean_shutdown_ratio(self):
        with mock.patch("shutdown_plan.ShutdownLedger.summary", return_value={
                "clean_exits": 7, "unclean_exits": 1, "unclean_exit_ratio": 0.125,
                "last_shutdown_ms": 80, "last_overruns": []}), \
                mock.patch.object(diagnostics, "tool_version", return_value=""):
            payload = diagnostics.collect()
        self.assertEqual(payload["shutdown"]["unclean_exit_ratio"], 0.125)

    def test_includes_only_recent_allowlisted_reliability_summaries(self):
        import time

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reliability.json"
            session = reliability_metrics.SessionMetrics(
                "cast", wall_time=time.time(),
            )
            summary = session.finish("completed")
            summary["title"] = "Private Film Name"
            reliability_metrics.append(summary, path)
            with mock.patch.object(diagnostics, "tool_version", return_value=""):
                payload = diagnostics.collect(reliability=path)
        self.assertEqual(len(payload["reliability"]), 1)
        self.assertNotIn("title", payload["reliability"][0])
        self.assertNotIn("Private Film Name", json.dumps(payload))


class WriteBundleTests(unittest.TestCase):
    def test_writes_owner_only_json_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "nested" / "diagnostics.json"
            path = diagnostics.write_bundle(destination, {"a": 1})
            self.assertEqual(path, destination)
            self.assertEqual(json.loads(destination.read_text(encoding="utf-8")), {"a": 1})
            if os.name != "nt":
                self.assertEqual(destination.stat().st_mode & 0o777, 0o600)

    def test_refuses_oversized_payloads(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "diagnostics.json"
            with self.assertRaises(diagnostics.DiagnosticError):
                diagnostics.write_bundle(destination, {"blob": "x" * 1000}, max_bytes=128)
            self.assertFalse(destination.exists())

    def test_export_produces_a_bounded_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "out.json"
            with mock.patch.object(diagnostics, "tool_version", return_value=""):
                path = diagnostics.export(destination=destination, error_log=destination)
            self.assertTrue(path.is_file())
            self.assertLessEqual(path.stat().st_size, diagnostics.MAX_BUNDLE_BYTES)
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn("platform", payload)


if __name__ == "__main__":
    unittest.main()


def test_redact_masks_ipv6_addresses_but_not_clock_times():
    import diagnostics
    text = ("connect to fe80::1ff:fe23:4567:890a%eth0 failed; peer [fd12:3456:789a::1]:8009 "
            "and 2001:db8:0:0:0:0:0:1 at 12:30:45 error:: ::1")
    out = diagnostics.redact(text)
    for leaked in ("fe80", "fd12", "2001:db8", "890a"):
        assert leaked not in out
    assert "12:30:45" in out and "error::" in out
    assert out.count("[ip]") == 4


def test_redact_masks_url_credentials_and_bearer_tokens():
    text = diagnostics.redact(
        "GET https://user:hunter2@example.test/a?token=abc123&x=1 Authorization: Bearer abcdef123456 "
        "password=swordfish api_key: k9")
    for leaked in ("hunter2", "abc123", "abcdef123456", "swordfish", "k9"):
        assert leaked not in text
    assert "x=1" in text


def test_redact_masks_quoted_and_json_style_secret_values():
    cases = ['password="hunter2 and more"', '{"token": "abc123secret"}',
             "api_key='k1k2k3'", "token: 'abc123secret'",
             '{"client_secret":"abc123secret","ok":1}']
    for line in cases:
        out = diagnostics.redact(line)
        for leaked in ("hunter2", "and more", "abc123secret", "k1k2k3"):
            assert leaked not in out, (line, out)
        assert "[redacted]" in out
    assert diagnostics.redact('{"ok": "fine", "n": 1}') == '{"ok": "fine", "n": 1}'


def test_redact_bounds_huge_input_without_leaking_cut_word():
    text = diagnostics.redact("word " * 200000 + "token=secretvalue")
    assert len(text) <= diagnostics.MAX_STRING + 1
    assert "secretvalue" not in text
    assert diagnostics.redact("a" * (diagnostics.MAX_REDACT_INPUT * 3)).endswith("…")


def test_redact_config_survives_cycles_depth_and_odd_types():
    loop: dict = {"name": "x"}
    loop["self"] = loop
    nested: object = "leaf"
    for _ in range(5000):
        nested = [nested]
    result = diagnostics.redact_config(
        {"loop": loop, "deep": nested, ("a", "b"): 1, "obj": object(), "n": float("nan")})
    assert result["loop"]["self"] == "[truncated]"
    json.dumps(result)


def test_redact_config_bounds_items_and_redacts_keys():
    config = {f"k{i}": i for i in range(diagnostics.MAX_CONFIG_ITEMS + 50)}
    config["/home/bob/Movies/secret-film.mkv"] = 1
    config["x" * 5000] = 1
    result = diagnostics.redact_config(config, home="/home/bob")
    assert len(result) <= diagnostics.MAX_CONFIG_ITEMS + 1
    assert all(len(key) <= diagnostics.MAX_STRING + 1 for key in result)
    assert "/home/bob" not in json.dumps(result)
    assert len(diagnostics.redact_config(list(range(10_000)))) == diagnostics.MAX_CONFIG_ITEMS + 1


def test_tail_bounds_unbounded_iterables_and_survives_bad_sources():
    def endless():
        for index in range(1_000_000):
            yield "line %d" % index
    assert diagnostics._tail(endless(), 3) == ["line 999997", "line 999998", "line 999999"]
    assert diagnostics._tail(12345, 5) == []
    assert diagnostics._tail(["", "  ", "a"], 5) == ["a"]


def test_sqlite_storage_reports_real_pages_without_mutating_database(tmp_path):
    import sqlite3

    path = tmp_path / "private # % catalogue.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA auto_vacuum=NONE")
        db.execute("PRAGMA user_version=7")
        db.execute("CREATE TABLE media (title TEXT)")
        db.executemany("INSERT INTO media VALUES (?)", [("PRIVATE-MEDIA-" + "x" * 4000,)] * 30)
        db.execute("DELETE FROM media")
    db.close()
    before = path.read_bytes()
    names = sorted(p.name for p in tmp_path.iterdir())
    result = diagnostics.sqlite_storage(path)
    assert result["status"] == "available"
    assert result["main_bytes"] == len(before)
    assert result["schema_version"] == 7
    assert result["journal_mode"] == "delete"
    assert result["free_pages"] > 0
    assert result["free_bytes"] == result["free_pages"] * result["page_size"]
    assert result["wal_bytes"] == 0
    assert "PRIVATE" not in json.dumps(result)
    assert str(tmp_path) not in json.dumps(result)
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == names


def test_sqlite_storage_missing_busy_and_corrupt_are_not_zero(tmp_path):
    import sqlite3

    missing = tmp_path / "absent.sqlite3"
    result = diagnostics.sqlite_storage(missing)
    assert result["status"] == "missing"
    assert result["page_count"] is None
    assert not missing.exists()
    damaged = tmp_path / "damaged.sqlite3"
    damaged.write_bytes(b"not a database" * 100)
    result = diagnostics.sqlite_storage(damaged)
    assert result["status"] == "corrupt"
    assert result["page_count"] is None
    assert damaged.read_bytes() == b"not a database" * 100
    busy = tmp_path / "busy.sqlite3"
    db = sqlite3.connect(busy)
    try:
        db.execute("CREATE TABLE media (title TEXT)")
        db.commit()
        db.execute("BEGIN EXCLUSIVE")
        result = diagnostics.sqlite_storage(busy)
        assert result["status"] == "busy"
        assert result["free_pages"] is None
    finally:
        db.close()


def test_sqlite_inventory_is_fixed_and_integrated_into_bundle(tmp_path, monkeypatch):
    import sqlite3
    import paths

    monkeypatch.setattr(paths, "legacy_cache_dir", lambda home=None: tmp_path / "cache")
    monkeypatch.setattr(paths, "data_dir", lambda home=None: tmp_path / "data")
    with mock.patch.object(diagnostics, "tool_version", return_value=""):
        result = diagnostics.collect(home=tmp_path)["sqlite"]
    assert result["runtime_version"] == sqlite3.sqlite_version
    assert set(result["capabilities"]) == {"fts5", "trigram"}
    assert set(result["databases"]) == {"library", "replicas", "media_knowledge"}
    assert all(row["status"] == "missing" for row in result["databases"].values())
    assert not (tmp_path / "cache").exists()
    assert not (tmp_path / "data").exists()
    assert str(tmp_path) not in json.dumps(result)


def test_diagnostic_export_includes_only_coarse_owned_flow_aggregates(monkeypatch):
    import media_activity

    activity = media_activity.StreamActivity()
    peer = "private-peer-192.168.1.9"
    with activity.serving(peer) as sent:
        sent.add(150_000)
    monkeypatch.setattr(media_activity, "shared", activity)
    with mock.patch.object(diagnostics, "tool_version", return_value=""):
        summary = diagnostics.collect()["network_flows"]
    assert summary["coverage"] == "smoothcast_owned_flows"
    assert summary["sample_count"] == 3
    assert summary["data_64kib_blocks"]["media"] == 2
    assert summary["event_counts"]["media"]["close"] == 1
    assert peer not in json.dumps(summary)
    assert "flows" not in summary


@pytest.mark.parametrize("home", [r"C:\Users\John Smith", r"\\server\homes\John Smith"])
def test_a_windows_home_folder_is_hidden_in_every_spelling(home, tmp_path):
    film = home + r"\Videos\a.mkv"
    log = tmp_path / "errors.log"
    log.write_text("\n".join([
        film, str(FileNotFoundError(2, "No such file", film)),  # an error doubles the backslashes
        film.replace("\\", "/"), film.lower(), json.dumps(film), home.replace("\\", "/")]), encoding="utf-8")
    shown = json.dumps(diagnostics.collect(error_log=log, home=home)["errors"])
    assert "smith" not in shown.lower() and "john" not in shown.lower(), shown
    assert "a.mkv" in shown


def test_a_root_home_folder_leaves_ordinary_text_alone():
    assert diagnostics.redact("read and/or write", home="/") == "read and/or write"


@pytest.mark.parametrize("home, sibling", [
    (r"C:\Users\John", r"C:\Users\Johnny"), (r"C:\Users\John", r"C:\Users\John.Smith"),
    (r"C:\Users\John", r"C:\Users\John-Smith"), ("/home/john", "/home/johnny"),
])
def test_a_longer_account_name_does_not_leave_its_folders_showing(home, sibling):
    film = ("\\" if "\\" in home else "/").join((sibling, "Diary", "a.mkv"))
    for path in {film, film.replace("\\", "\\\\")}:
        assert diagnostics.redact(f"open ({path} failed", home=home) == "open (a.mkv failed"


def test_a_home_folder_with_an_escaped_drive_colon_is_hidden():
    shown = diagnostics.redact(r"subtitles=filename=C\\:/Users/John Smith/Videos/a.mkv", home=r"C:\Users\John Smith")
    assert shown == "subtitles=filename=a.mkv"


def test_a_home_folder_at_the_end_of_a_sentence_is_hidden():
    assert diagnostics.redact(r"cannot open C:\Users\John.", home=r"C:\Users\John") == "cannot open ~."


@pytest.mark.parametrize("unit", ["a-", "token-", "-token", "token", "a=", 'token "', "key-"])
@pytest.mark.parametrize("end", ["", "="])
def test_a_long_run_of_secret_like_names_is_redacted_quickly(unit, end):
    began = time.process_time()
    diagnostics.redact(unit * (2048 // len(unit)) + end)
    assert time.process_time() - began < 0.25


@pytest.mark.parametrize("name", [
    "token", "--auth-token", "x-api-key", "a-sig", "my-secret-name", "client_secret", "-key", "x.password"])
def test_a_secret_is_hidden_whatever_its_name_starts_with(name):
    for pair in (f"{name}=hunter2", f'"{name}": "hunter2 x"', f"{name} = bearer hunter2"):
        shown = diagnostics.redact(f"open {pair} failed")
        assert "hunter2" not in shown and name in shown and shown.endswith("[redacted] failed"), shown
