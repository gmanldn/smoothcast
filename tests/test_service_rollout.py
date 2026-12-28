"""Independent replacement transaction and real, isolated subprocess evidence."""
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import select
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import service_rollout as sr
from upgrade_service_plan import ServiceStep

OLD, NEW, NEXT, BAD = (c * 40 for c in "abcd")


class Owner:
    def __init__(self, service="mesh"):
        self.current = sr.LoadedService(service, OLD, "old-instance")
        self.step = ServiceStep(NEW, "casting" if service == "cast-agent" else "control",
                                True, True, True, False, True, False, service=service)
        self.events = []
        self.busy = False
        self.fail_replace = False
        self.fail_restore = False
        self.commit_unknown = False
        self.change_after_intent = False

    @contextmanager
    def reserve(self, request):
        if self.busy:
            yield None
            return
        self.busy = True
        self.request = request
        try:
            yield self
        finally:
            self.busy = False

    def observe(self):
        return sr.Observation(self.current, True, True)

    def evidence(self):
        return self.step

    def record(self, phase):
        self.events.append(phase)
        if phase == "intent" and self.change_after_intent:
            self.step = replace(self.step, continuity=False)
        return not (phase == "committed" and self.commit_unknown)

    def replace(self):
        assert self.busy and self.events[-1] == "intent"
        self.events.append("replace")
        self.current = sr.LoadedService(self.current.service, self.request.candidate, "new-instance")
        if self.fail_replace:
            raise OSError("manager response lost after switch")

    def restore(self):
        assert self.busy
        self.events.append("restore")
        if self.fail_restore:
            raise OSError("ownership unavailable")
        self.current = sr.LoadedService(self.current.service, self.request.previous.sha, "restored-instance")

    def run(self):
        return sr.execute(self, sr.Request(self.current, NEW, "operation-1"))


@pytest.mark.parametrize("field,value,reason", [
    ("changed", False, "service_unchanged"),
    ("isolated", False, "service_not_isolated"),
    ("compatible", False, "service_incompatible"),
    ("continuity", False, "continuity_unproven"),
    ("candidate_sha", NEXT, "sha_not_verified"),
    ("service", "portal", "scope_unverified"),
])
def test_unproven_steps_never_mutate(field, value, reason):
    owner = Owner()
    owner.step = replace(owner.step, **{field: value})
    assert owner.run() == sr.Outcome("deferred", reason)
    assert owner.events == []


def test_busy_cast_and_buffer_dependent_control_defer():
    cast = Owner("cast-agent")
    assert cast.run().reason == "casting_not_idle"
    owner = Owner()
    owner.step = replace(owner.step, requires_buffer=True, buffered_s=60,
                         buffer_age_s=0, handoff_budget_s=5)
    assert owner.run().reason == "media_reservation_required"
    assert cast.events == owner.events == []


def test_rechecks_admission_after_durable_intent():
    owner = Owner()
    owner.change_after_intent = True
    assert owner.run() == sr.Outcome("deferred", "continuity_unproven")
    assert owner.events == ["intent", "cancelled"]


def test_exact_previous_identity_and_reservation_required():
    owner = Owner()
    stale = replace(owner.current, instance="stale")
    assert sr.execute(owner, sr.Request(stale, NEW, "op")).reason == "loaded_identity_changed"
    owner.busy = True
    assert owner.run().reason == "reservation_refused"
    assert owner.events == []


def test_replacement_failure_restores_only_target():
    owner = Owner()
    owner.fail_replace = True
    assert owner.run() == sr.Outcome("rolled_back", "replacement_failed")
    assert owner.current.sha == OLD
    assert owner.events == ["intent", "replace", "restore", "rolled_back"]


def test_ambiguous_restore_or_commit_leaves_recovery_obligation():
    owner = Owner()
    owner.fail_replace = owner.fail_restore = True
    assert owner.run().state == "recovery"
    assert owner.events == ["intent", "replace", "restore"]
    owner = Owner()
    owner.commit_unknown = True
    assert owner.run() == sr.Outcome("recovery", "commit_unconfirmed")
    assert owner.current.sha == NEW  # never undo an ambiguously committed switch
    assert owner.events == ["intent", "replace", "committed"]


@pytest.mark.parametrize("phase,setup,reason,events", [
    ("intent", {}, "intent_unconfirmed", ["intent"]),
    ("cancelled", {"change_after_intent": True}, "cancel_unconfirmed", ["intent", "cancelled"]),
    ("rolled_back", {"fail_replace": True}, "rollback_journal_unconfirmed",
     ["intent", "replace", "restore", "rolled_back"]),
])
@pytest.mark.parametrize("answer", [False, None, 1])
def test_unconfirmed_journal_write_leaves_recovery_obligation(phase, setup, reason, events, answer):
    """Only a literal True proves a durable write; nothing further may run (#8921)."""
    owner = Owner()
    vars(owner).update(setup)
    record = owner.record
    owner.record = lambda name: record(name) if name != phase else (record(name), answer)[1]
    assert owner.run() == sr.Outcome("recovery", reason)
    assert owner.events == events
    assert owner.current.sha == OLD


@pytest.mark.parametrize("wrong", [
    {"sha": NEXT}, {"service": "portal"}, {"healthy": False}, {"continuity": False}])
def test_unproven_restored_service_is_never_reported_as_rolled_back(wrong):
    owner = Owner()
    owner.fail_replace = True

    def observe():
        if "restore" not in owner.events:
            return sr.Observation(owner.current, True, True)
        identity = {k: v for k, v in wrong.items() if k in ("sha", "service")}
        return sr.Observation(replace(owner.current, **identity),
                              wrong.get("healthy", True), wrong.get("continuity", True))

    owner.observe = observe
    assert owner.run() == sr.Outcome("recovery", "rollback_unconfirmed")
    assert owner.events == ["intent", "replace", "restore"]  # no rolled_back receipt


def test_candidate_label_on_same_process_is_not_activation():
    owner = Owner()
    old_instance = owner.current.instance
    def relabel():
        owner.current = replace(owner.current, sha=NEW, instance=old_instance)
    owner.replace = relabel
    assert owner.run().state == "rolled_back"
    assert owner.current.sha == OLD


WORKER = """
import os, sys, uuid
instance = uuid.uuid4().hex
for seq, line in enumerate(sys.stdin, 1):
    print(sys.argv[1], os.getpid(), instance, seq, flush=True)
"""


class Worker:
    def __init__(self, service, sha):
        self.service = service
        self.proc = subprocess.Popen([sys.executable, "-u", "-c", WORKER, sha],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True)

    def sample(self):
        assert self.proc.poll() is None
        self.proc.stdin.write("sample\n")
        self.proc.stdin.flush()
        assert select.select([self.proc.stdout], [], [], 5)[0], "worker receipt timed out"
        sha, pid, instance, seq = self.proc.stdout.readline().split()
        assert int(pid) == self.proc.pid
        return sr.LoadedService(self.service, sha, f"{pid}:{instance}"), int(seq)

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.stdin.close()
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
        finally:
            self.proc.stdout.close()
            if not self.proc.stdin.closed:
                self.proc.stdin.close()


class ProcessOwner(Owner):
    def __init__(self, journal, worker, media):
        super().__init__()
        self.journal, self.worker, self.media = journal, worker, media
        self.media_identity, self.sequence = media.sample()
        self.current, _ = worker.sample()
        self.fail_candidate = False

    def checkpoint(self):
        identity, seq = self.media.sample()
        assert identity == self.media_identity and seq == self.sequence + 1
        self.sequence = seq

    def record(self, phase):
        with self.journal.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"phase": phase, "operation": self.request.operation,
                                     "previous": self.request.previous.sha,
                                     "candidate": self.request.candidate}) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self.checkpoint()
        return super().record(phase)

    def observe(self):
        self.checkpoint()
        loaded, _ = self.worker.sample()
        self.current = loaded
        return sr.Observation(loaded, not (self.fail_candidate and loaded.sha == BAD), True)

    def replace(self):
        assert self.worker.sample()[0] == self.request.previous
        self.worker.close()
        self.checkpoint()
        self.worker = Worker("mesh", self.request.candidate)
        self.checkpoint()

    def restore(self):
        assert self.worker.sample()[0].sha == self.request.candidate
        self.worker.close()
        self.checkpoint()
        self.worker = Worker("mesh", self.request.previous.sha)
        self.checkpoint()


@pytest.mark.skipif(os.name == "nt", reason="POSIX pipe readiness in synthetic subprocess fixture")
def test_two_independent_replacements_and_rollback_preserve_media_worker(tmp_path):
    media, worker = Worker("cast-agent", OLD), Worker("mesh", OLD)
    owner = None
    try:
        owner = ProcessOwner(tmp_path / "journal.jsonl", worker, media)
        for index, candidate in enumerate((NEW, NEXT, BAD)):
            previous = owner.current
            owner.step = replace(owner.step, candidate_sha=candidate)
            owner.fail_candidate = candidate == BAD
            result = sr.execute(owner, sr.Request(previous, candidate, str(index)))
            assert result.state == ("rolled_back" if candidate == BAD else "committed")
            assert owner.current.sha == (NEXT if candidate == BAD else candidate)
            assert owner.current.instance != previous.instance
            owner.checkpoint()
        records = [json.loads(line) for line in owner.journal.read_text().splitlines()]
        assert [entry["phase"] for entry in records] == [
            "intent", "committed", "intent", "committed", "intent", "rolled_back"]
        assert media.proc.poll() is None
        assert owner.sequence >= 20
    finally:
        (owner.worker if owner else worker).close()
        media.close()
