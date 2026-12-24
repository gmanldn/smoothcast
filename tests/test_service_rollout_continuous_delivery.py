"""Synthetic continuous delivery during real isolated service process changes.

A separate consumer receives and timestamps every frame, including while the
updater is blocked in a manager call. This is not physical Cast qualification.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from test_service_rollout import Worker, OLD, NEW, NEXT, BAD
import service_rollout as sr
from service_rollout_journal import Intent, Journal
from upgrade_service_plan import ServiceStep

PRODUCER = """
import os, sys, time, uuid
from pathlib import Path
stop = Path(sys.argv[1]); instance = uuid.uuid4().hex; seq = 0
while not stop.exists():
    print(instance, seq, (str(seq) + ':media-frame').encode().hex(), flush=True)
    seq += 1
    time.sleep(0.02)
"""
CONSUMER = """
import hashlib, json, sys, time
with open(sys.argv[1], 'w', buffering=1) as output:
    for line in sys.stdin:
        instance, seq, payload = line.split()
        output.write(json.dumps([instance, int(seq), time.monotonic(),
                                 hashlib.sha256(bytes.fromhex(payload)).hexdigest()]) + '\\n')
"""
MAX_GAP_S = 1.0  # deliberately tolerant of synthetic CI scheduling, not a playback SLA


def verify(records, windows):
    assert len(records) >= 5
    instance = records[0][0]
    for seq, (identity, index, stamp, digest) in enumerate(records):
        assert identity == instance and index == seq
        assert digest == hashlib.sha256(f"{seq}:media-frame".encode()).hexdigest()
        if seq:
            assert 0 <= stamp - records[seq - 1][2] <= MAX_GAP_S
    for start, end in windows:
        assert records[0][2] < start < end < records[-1][2]
        assert any(start <= row[2] <= end for row in records), "no delivery during operation"


def _read(path):
    try:
        # Ignore a partial final line while the receiver is still writing.
        return [json.loads(line) for line in path.read_text().splitlines(keepends=True)
                if line.endswith("\n")]
    except FileNotFoundError:
        return []


def _wait(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            pytest.fail("synthetic delivery did not reach checkpoint")
        time.sleep(0.02)


class Owner:
    def __init__(self, journal, worker):
        self.journal, self.worker = journal, worker
        self.current, _ = worker.sample()
        self.request = None

    @contextmanager
    def reserve(self, request):
        assert self.request is None
        self.request = request
        try:
            yield self
        finally:
            self.request = None

    def observe(self):
        self.current, _ = self.worker.sample()
        return sr.Observation(self.current, self.current.sha != BAD, True)

    def evidence(self):
        return ServiceStep(self.request.candidate, "control", True, True, True,
                           False, True, False, service="mesh")

    def record(self, phase):
        r = self.request
        return self.journal.record(Intent("mesh", int(r.operation), r.previous.sha,
                                          r.previous.instance, r.candidate), phase)

    def replace(self):
        assert self.worker.sample()[0] == self.request.previous
        self.worker.close()
        time.sleep(0.10)  # receiver must keep consuming while control service is absent
        self.worker = Worker("mesh", self.request.candidate)

    def restore(self):
        assert self.worker.sample()[0].sha == self.request.candidate
        self.worker.close()
        time.sleep(0.10)
        self.worker = Worker("mesh", self.request.previous.sha)


@pytest.mark.skipif(os.name == "nt", reason="POSIX pipe readiness in service worker fixture")
def test_continuous_frames_through_successive_updates_and_failed_candidate(tmp_path):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    journal = Journal(private / "mesh.sqlite", "mesh")
    journal.initialise()
    stop = tmp_path / "stop"
    output = tmp_path / "delivery.jsonl"
    producer = subprocess.Popen([sys.executable, "-u", "-c", PRODUCER, str(stop)],
                                stdout=subprocess.PIPE)
    consumer = None
    owner = None
    worker = None
    windows = []
    try:
        consumer = subprocess.Popen([sys.executable, "-u", "-c", CONSUMER, str(output)],
                                    stdin=producer.stdout)
        producer.stdout.close()
        _wait(lambda: len(_read(output)) >= 5)
        worker = Worker("mesh", OLD)
        owner = Owner(journal, worker)
        for serial, candidate in enumerate((NEW, NEXT, BAD), 1):
            previous = owner.current
            start = time.monotonic()
            outcome = sr.execute(owner, sr.Request(previous, candidate, str(serial)))
            end = time.monotonic()
            windows.append((start, end))
            assert outcome.state == ("rolled_back" if candidate == BAD else "committed")
            assert owner.current.sha == (NEXT if candidate == BAD else candidate)
            assert owner.current.instance != previous.instance
            assert journal.read().phase == outcome.state
            assert producer.poll() is None and consumer.poll() is None
        _wait(lambda: bool(_read(output)) and _read(output)[-1][2] > windows[-1][1])
        stop.touch()
        assert producer.wait(timeout=5) == 0
        assert consumer.wait(timeout=5) == 0
        verify(_read(output), windows)
    finally:
        stop.touch()
        if owner is not None:
            owner.worker.close()
        elif worker is not None:
            worker.close()
        for child in (producer, consumer):
            if child is not None and child.poll() is None:
                child.kill()
                child.wait(timeout=5)
        if producer.stdout is not None and not producer.stdout.closed:
            producer.stdout.close()


@pytest.mark.parametrize("fault", ["missing", "corrupt", "gap", "identity", "no-overlap"])
def test_continuity_verifier_detects_disruption(fault):
    records = [["worker", i, i * 0.02, hashlib.sha256(f"{i}:media-frame".encode()).hexdigest()]
               for i in range(8)]
    windows = [(0.03, 0.09)]
    verify(records, windows)
    if fault == "missing":
        del records[3]
    elif fault == "corrupt":
        records[3][3] = "bad"
    elif fault == "gap":
        for row in records[3:]:
            row[2] += 2.0
    elif fault == "identity":
        records[3][0] = "replacement"
    else:
        windows = [(0.021, 0.039)]
    with pytest.raises(AssertionError):
        verify(records, windows)
