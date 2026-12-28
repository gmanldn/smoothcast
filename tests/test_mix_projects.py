"""Revisioned named mix project store (#6851, slice 1). No UI, network or playback."""
import errno

import pytest

import mix_projects as mp
import store as store_module


@pytest.fixture
def projects(tmp_path):
    return mp.MixProjects(tmp_path / "mix_projects.json")


def test_create_switch_and_reopen_round_trips_two_projects_across_restart(tmp_path):
    path = tmp_path / "p.json"
    a = mp.MixProjects(path).create("Episode 1", ["m1", "m2"], mix={"trim": -3}, subtitle={"track": 2})
    b = mp.MixProjects(path).create("Épisode 2 — 日本語", ["m3"], presentation={"fit": "fill"})
    assert a["status"] == b["status"] == "saved"
    reopened = mp.MixProjects(path)
    assert [p["name"] for p in reopened.list()] == ["Episode 1", "Épisode 2 — 日本語"]
    got = reopened.get(a["project"]["id"])
    assert got["media"] == ["m1", "m2"] and got["mix"] == {"trim": -3} and got["subtitle"] == {"track": 2}
    assert reopened.get(b["project"]["id"])["presentation"] == {"fit": "fill"}
    assert reopened.current_id() == b["project"]["id"]
    assert reopened.switch(a["project"]["id"], a["project"]["revision"])["status"] == "saved"
    assert mp.MixProjects(path).current_id() == a["project"]["id"]


@pytest.mark.parametrize("name,code", [("", "name_empty"), ("   ", "name_empty"),
                                       ("x" * 81, "name_too_long"), ("a\x00b", "name_invalid"),
                                       ("a\x07b", "name_invalid"), (None, "name_invalid")])
def test_invalid_names_are_rejected(projects, name, code):
    with pytest.raises(mp.ProjectError) as err:
        projects.create(name)
    assert err.value.code == code
    assert projects.list() == []


def test_long_unicode_name_at_the_limit_is_kept_and_normalised(projects):
    name = "é" * 80
    out = projects.create("  " + name.replace("é", "é") + " ")
    assert out["project"]["name"] == name


def test_duplicate_names_refused_case_insensitively(projects):
    assert projects.create("Mix")["status"] == "saved"
    assert projects.create("MIX") == {"status": "refused", "reason": "name_taken"}
    assert len(projects.list()) == 1


def test_saved_requires_current_revision_and_bumps_it(projects):
    created = projects.create("Mix", ["a"])["project"]
    first = projects.save(created["id"], 1, ["a", "b"], mix={"trim": 1})
    assert first == {"status": "saved", "revision": 2}
    assert projects.get(created["id"])["media"] == ["a", "b"]


def test_save_media_replaces_only_media_at_the_current_revision(projects):
    project = projects.create("Mix", ["old"], mix={"trim": -2}, subtitle={"track": 1})["project"]
    assert projects.save_media(project["id"], 1, ["m1", "m2"]) == {"status": "saved", "revision": 2}
    saved = projects.get(project["id"])
    assert saved["media"] == ["m1", "m2"]
    assert saved["mix"] == {"trim": -2} and saved["subtitle"] == {"track": 1}
    assert projects.save_media(project["id"], 1, ["late"]) == {"status": "conflict", "revision": 2}
    assert projects.get(project["id"])["media"] == ["m1", "m2"]


def test_conflicting_and_late_saves_change_nothing(projects):
    pid = projects.create("Mix", ["a"])["project"]["id"]
    projects.save(pid, 1, ["a", "b"])  # client A
    stale = projects.save(pid, 1, ["zzz"], mix={"trim": 9})  # client B, old revision
    assert stale == {"status": "conflict", "revision": 2}
    got = projects.get(pid)
    assert got["media"] == ["a", "b"] and got["mix"] == {} and got["revision"] == 2
    assert projects.rename(pid, 1, "Other")["status"] == "conflict"


def test_stale_project_switch_does_not_change_selection(projects):
    first = projects.create("First")["project"]
    second = projects.create("Second")["project"]
    projects.save(first["id"], 1, ["new-media"])

    assert projects.switch(first["id"], 1) == {"status": "conflict", "revision": 2}
    assert projects.current_id() == second["id"]
    assert projects.switch(first["id"], 2) == {"status": "saved"}
    assert projects.current_id() == first["id"]


def test_unknown_project_is_missing(projects):
    assert projects.save("nope", 1, [])["status"] == "missing"
    assert projects.switch("nope", 1)["status"] == "missing"
    assert projects.rename("nope", 1, "x")["status"] == "missing"
    assert projects.get("nope") is None


def test_storage_failure_is_failed_not_saved_and_memory_state_is_untouched(tmp_path, monkeypatch):
    p = mp.MixProjects(tmp_path / "p.json")
    pid = p.create("Mix", ["a"])["project"]["id"]

    def boom(*a, **k):
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(store_module, "_replace", boom)
    out = p.save(pid, 1, ["a", "b"])
    assert out["status"] == "failed" and out["reason"] == "disk_full"
    monkeypatch.undo()
    assert p.get(pid)["revision"] == 1 and p.get(pid)["media"] == ["a"]
    assert p.save(pid, 1, ["a", "b"]) == {"status": "saved", "revision": 2}  # retry succeeds


def test_corrupt_file_reads_as_empty_and_never_raises(tmp_path):
    path = tmp_path / "p.json"
    path.write_text("{not json")
    p = mp.MixProjects(path)
    assert p.list() == [] and p.current_id() == ""
    assert p.create("Fresh")["status"] == "saved"


@pytest.mark.parametrize("media", ["abc", [1], [""], ["x" * 257], ["a"] * 501 + ["b"], None])
def test_media_must_be_a_bounded_list_of_ids(projects, media):
    with pytest.raises(mp.ProjectError) as err:
        projects.create("Mix", media)
    assert err.value.code == "media_invalid"


def test_sections_must_be_objects(projects):
    with pytest.raises(mp.ProjectError) as err:
        projects.create("Mix", [], mix=[1])
    assert err.value.code == "section_invalid"


def test_missing_media_is_reported_never_substituted(projects):
    project = projects.create("Mix", ["a", "gone", "b"])["project"]
    assert mp.resolve_media(project, ["b", "a", "other"]) == {"present": ["a", "b"], "missing": ["gone"]}


def test_returned_projects_are_copies(projects):
    pid = projects.create("Mix", ["a"], mix={"k": 1})["project"]["id"]
    got = projects.get(pid)
    got["media"].append("x")
    got["mix"]["k"] = 2
    assert projects.get(pid)["media"] == ["a"] and projects.get(pid)["mix"] == {"k": 1}


def test_project_count_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(mp, "MAX_PROJECTS", 2)
    p = mp.MixProjects(tmp_path / "p.json")
    p.create("a"), p.create("b")
    assert p.create("c") == {"status": "refused", "reason": "too_many_projects"}
