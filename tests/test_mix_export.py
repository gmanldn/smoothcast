"""Project export plan and jobs (#6855)."""
import pytest

from mix_export import MAX_ACTIVE, Jobs, plan
from mix_projects import ProjectError

PROJECT = {"id": "p", "revision": 2}
SRC = {"id": "m1", "available": True, "has_video": True}


def code(fn, *a, **k):
    with pytest.raises(ProjectError) as e:
        fn(*a, **k)
    return e.value.code


def mk(**o):
    args = dict(project=PROJECT, base_revision=2, source=SRC, master="A", fmt="mp4", subtitles="sidecar",
                filename="night", originals={"film"})
    args.update(o)
    return plan(args.pop("project"), args.pop("base_revision"), args.pop("source"), args.pop("master"),
                args.pop("fmt"), args.pop("subtitles"), args.pop("filename"), args.pop("originals"))


def test_plan_shows_every_choice_before_start():
    assert mk() == {"project": "p", "revision": 2, "source": "m1", "master": "A", "format": "mp4",
                    "subtitles": "sidecar", "destination": "night.mp4"}


@pytest.mark.parametrize("kw,expected", [
    ({"base_revision": 1}, "stale_revision"), ({"source": None}, "source_unavailable"),
    ({"source": {"id": "m", "available": False}}, "source_unavailable"),
    ({"fmt": "exe"}, "format_invalid"), ({"master": "C"}, "master_invalid"),
    ({"subtitles": "x"}, "subtitles_invalid"), ({"fmt": "mp3", "subtitles": "burn_in"}, "route_incompatible"),
    ({"source": {"id": "m", "available": True, "has_video": False}}, "route_incompatible"),
    ({"filename": "film", "originals": {"film"}}, "destination_invalid"),
    ({"filename": "../etc/passwd"}, "destination_invalid"), ({"filename": ".hidden"}, "destination_invalid"),
])
def test_incompatible_or_unsafe_choices_are_refused_before_writing(kw, expected):
    assert code(mk, **kw) == expected


def test_duplicate_submission_returns_the_running_job_and_jobs_are_bounded():
    jobs, p = Jobs(), mk()
    first = jobs.submit("room1", True, p)
    assert jobs.submit("room1", True, p) == {**first, "duplicate": True}
    jobs.submit("room1", True, mk(fmt="mkv"))
    assert code(jobs.submit, "room1", True, mk(fmt="mp3", subtitles="none")) == "too_many_jobs"
    assert MAX_ACTIVE == 2 and code(jobs.submit, "room1", False, p) == "host_only"


def test_progress_is_monotonic_and_finish_makes_the_download_available():
    jobs = Jobs()
    j = jobs.submit("r", True, mk())["id"]
    assert code(jobs.download, "r", j) == "not_ready"
    for fraction in (0.6, 0.2, 7):
        jobs.progress("r", j, fraction)
    assert jobs.view("r", j)["progress"] == 0.6
    assert jobs.finish("r", j)["state"] == "done" and jobs.download("r", j) == "night.mp4"


def test_failure_and_cancel_discard_partial_output_and_failure_can_be_retried():
    jobs, p = Jobs(), mk()
    j = jobs.submit("r", True, p)["id"]
    out = jobs.finish("r", j, "ffmpeg_failed")
    assert out["state"] == "failed" and out["partial"] is True and out["error"] == "ffmpeg_failed"
    again = jobs.submit("r", True, p)                     # failed jobs do not block a retry
    assert again["id"] != j and "duplicate" not in again
    assert code(jobs.cancel, "r", False, again["id"]) == "host_only"
    assert jobs.cancel("r", True, again["id"]) == {**jobs.view("r", again["id"]), "state": "cancelled", "partial": False}
    assert code(jobs.download, "r", again["id"]) == "not_ready"


def test_a_foreign_room_cannot_see_or_download_a_job():
    jobs = Jobs()
    j = jobs.submit("r1", True, mk())["id"]
    jobs.finish("r1", j)
    for call in (lambda: jobs.download("r2", j), lambda: jobs.view("r2", j), lambda: jobs.cancel("r2", True, j)):
        assert code(call) == "job_missing"
