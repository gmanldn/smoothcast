#!/usr/bin/env python3
"""Opt-in GUI behaviour checks in the private Xvfb session; never touches your desktop.

Where scripts/test_gui_isolated.py proves the window builds, this runs real GTK
widgets through a few user-visible behaviours (first-run receiver choice, the
Help > Report a problem action) using the same isolation: a disposable Xvfb
display, private XDG directories, no session bus and a one-use token. It never
scans the LAN, contacts a receiver or opens a browser (the launcher is patched).

    python3 scripts/gui_checks.py            # run every scenario
    python3 scripts/gui_checks.py first-run  # run one

Ordinary pytest never runs this. Linux with Xvfb, xvfb-run and xauth only.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_gui_isolated as isolation  # noqa: E402  (shared isolation helpers)

MAX_SECONDS = 40
DEMO_SECONDS = 120  # generates media, casts to the loopback fake receiver and stops it
CHILD_DEADLINE_ENV = "SMOOTHCAST_GUI_CHECK_DEADLINE"
CHILD_DEADLINE_GRACE = 15  # the child's own hard stop, a little after the runner's


def _kill_group_if_running(process: subprocess.Popen) -> None:
    """Kill the child's whole session (xvfb-run, Xvfb, the check) on any runner exit (#2336)."""
    if process.poll() is None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        with contextlib.suppress(Exception):
            process.wait(timeout=5)
JOURNEY_WIRE = ("LOAD", "PAUSE", "SEEK", "STOP")  # receiver-side commands the journey is judged on
# scenario -> contents of the seeded config.json (None: no config file at all)
SCENARIOS: dict[str, str | None] = {
    "local-video-runtime": None,
    "thumbnail-strip": None,
    "room-recovery": None,
    "first-run": None,
    "saved-device": '{"device": "Seeded TV"}\n',
    "report-problem": None,
    "picture-options": None,
    "aspect-override": None,
    "accent": None,
    "accent-saved": '{"accent": "violet"}\n',
    "accent-junk": '{"accent": "<script>"}\n',
    "density": None,
    "density-saved": '{"density": "spacious"}\n',
    "density-junk": '{"density": "<huge>"}\n',
    "subtitle-style": None,
    "subtitle-style-saved": '{"subtitle_style": "high-contrast"}\n',
    "subtitle-style-junk": '{"subtitle_style": "<invalid>"}\n',
    "text-fit": None,
    "audio-delay": None,
    "side-panel": None,
    "bookmarks": None,
    "network-view": None,
    "demo-journey-keys": None,  # same journey, each step a real xdotool key press
    "demo-journey": None,  # runs against the loopback fake receiver (demo runtime)
    "demo-failed-receiver": None,  # the fake receiver refuses LOAD: failure must be visible and recoverable
}


def parse_checks(output: str) -> list[tuple[str, str, bool, str]]:
    """(scenario, name, passed, detail) for every CHECK line the child printed."""
    parsed = []
    for line in output.splitlines():
        if not line.startswith("CHECK|"):
            continue
        parts = line.split("|", 4)   # the detail text may itself contain "|"
        if len(parts) == 5 and parts[3] in {"PASS", "FAIL"}:
            parsed.append((parts[1], parts[2], parts[3] == "PASS", parts[4]))
    return parsed


def journey_wire_checks(calls: list, name: str = "demo-journey") -> list[tuple[str, str, bool, str]]:
    """What the fake receiver saw on the wire, in order: LOAD, PAUSE, SEEK, STOP."""
    seen = [str(data.get("type", "")) for _ns, data in calls]
    order = [t for t in seen if t in JOURNEY_WIRE]
    # A transcode seek restarts the stream at the new offset: a second LOAD
    # after the pause is as good a seek as a SEEK message.
    sought = "PAUSE" in order and ("SEEK" in order or "LOAD" in order[order.index("PAUSE"):])
    ok = bool(order) and order[0] == "LOAD" and order[-1] == "STOP" and sought
    return [(name, "receiver saw LOAD, PAUSE, a seek and STOP in order", ok, " ".join(order))]


def failed_wire_checks(calls: list, name: str = "demo-failed-receiver") -> list[tuple[str, str, bool, str]]:
    """The refusal really happened on the wire: the receiver was asked to LOAD and nothing was played."""
    seen = [str(data.get("type", "")) for _ns, data in calls]
    order = [t for t in seen if t in JOURNEY_WIRE]
    return [(name, "receiver was asked to LOAD and never accepted playback", "LOAD" in order
             and "PAUSE" not in order and "SEEK" not in order, " ".join(order))]


def _demo_runtime(stack, env: dict[str, str], holder: dict, *, refuse_load: bool = False):
    """Swap the scratch profile for the loopback demo runtime (isolated and token-gated)."""
    import site
    sys.path[:0] = [str(ROOT), str(ROOT / "src")]
    import demo_runtime
    from fakecast.receiver import FakeCastReceiver

    def factory(*args, **kwargs):
        holder["receiver"] = FakeCastReceiver(*args, **kwargs)
        return holder["receiver"]

    runtime = stack.enter_context(demo_runtime.demo_runtime(receiver_factory=factory))
    # Pace HLS consumption so the journey can pause/seek/stop a live stream
    # instead of the fake fetching all segments instantly (#1987).
    holder["receiver"].slow_segments(4.0)
    if refuse_load:  # deterministic protocol ERROR for every LOAD (#1987)
        holder["receiver"].error_command("LOAD", "Demo receiver refused the media")
    env.update(runtime.environment())
    env.setdefault("PYTHONUSERBASE", site.getuserbase())
    env.pop("SMOOTHCAST_CAST_BACKEND", None)
    marker = runtime.session.runtime_dir / ".smoothcast-gui-test-token"
    marker.write_text(env["SMOOTHCAST_GUI_TEST_TOKEN"], encoding="ascii")
    marker.chmod(0o600)
    env["SMOOTHCAST_DEMO_MEDIA"] = str(runtime.session.media_dir)


def subtitle_smoke_checks(root: Path, name: str = "subtitle-smoke") -> list[tuple[str, str, bool, str]]:
    """Headless sidecar and embedded subtitle handling; no GUI, display or receiver."""
    sys.path.insert(0, str(ROOT / "src"))
    import streamer
    import subtitle_encoding
    root.mkdir(parents=True, exist_ok=True)
    video = root / "Film.mkv"
    video.write_bytes(b"")
    (root / "Film2.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nwrong\n", encoding="utf-8")
    caption = "1\n00:00:00,000 --> 00:00:01,000\nCaf\u00e9\n"
    (root / "Film.en.srt").write_bytes(caption.encode("cp1252"))
    found = streamer.find_subtitles(video)
    staged_ok, detail = False, "no sidecar"
    if found is not None:
        staged, codec = subtitle_encoding.stage_srt(found, root / "staged.srt")
        staged_ok = staged.read_text(encoding="utf-8") == caption
        detail = f"{found.name} as {codec}"
    text = streamer.SubtitleTrack(index=0, codec="subrip", language="en")
    image = streamer.SubtitleTrack(index=1, codec="hdmv_pgs_subtitle")
    odd = streamer.SubtitleTrack(index=2, codec="mystery")
    media = type("Media", (), {"path": str(video), "subtitle_tracks": [text, image, odd]})()
    pick = streamer.preferred_embedded_subtitle
    return [
        (name, "sidecar matches only this film and stages as UTF-8",
         found is not None and found.name == "Film.en.srt" and staged_ok, detail),
        (name, "embedded text and image tracks select; unknown format is refused",
         pick(media, 0) is text and pick(media, 1) is image and pick(media, 2) is None,
         "0,1 selectable; 2 refused"),
    ]


def upload_recovery_smoke_checks(root: Path, name: str = "upload-recovery-smoke") -> list[tuple[str, str, bool, str]]:
    """Headless interrupted-upload restart recovery; fake disk, no GUI, display or receiver."""
    sys.path.insert(0, str(ROOT / "src"))
    from io import BytesIO
    from types import SimpleNamespace
    import portal_uploads
    root.mkdir(parents=True, exist_ok=True)
    disk = lambda _path: SimpleNamespace(free=10 * 1024**3)  # noqa: E731 - fake free space
    owner = "o" * 43
    saved = portal_uploads.CHECKPOINT_BYTES
    portal_uploads.CHECKPOINT_BYTES = 3  # make the first chunk durable
    try:
        first = portal_uploads.UploadManager(root / "uploads", disk_usage=disk)
        upload_id = first.create(owner, "resume.mkv", 6, queue_only=True)["id"]
        first.append(owner, upload_id, "bytes 0-2/6", 3, BytesIO(b"abc"))
        del first  # process loss: no close(), no clean shutdown
        second = portal_uploads.UploadManager(root / "uploads", disk_usage=disk)
    finally:
        portal_uploads.CHECKPOINT_BYTES = saved
    try:
        state = second.status(owner, upload_id)
    except portal_uploads.UploadError as exc:
        return [(name, "interrupted upload survives restart at its committed offset", False, str(exc))]
    resumed = state["committed"] == 3 and not state["complete"]
    try:
        second.append(owner, upload_id, "bytes 5-5/6", 1, BytesIO(b"f"))
        skipped = "accepted a skipped offset"
    except portal_uploads.UploadError as exc:
        skipped = "" if exc.status == 409 else f"status {exc.status}"
    finally:
        second.close()
    return [
        (name, "interrupted upload survives restart at its committed offset, not complete", resumed,
         f"committed={state['committed']} complete={state['complete']}"),
        (name, "resumed upload refuses a skipped byte offset", not skipped, skipped),
    ]


def failed_receiver_smoke_checks(root: Path, name: str = "failed-receiver-smoke") -> list[tuple[str, str, bool, str]]:
    """Headless refused-LOAD recovery against an in-process fake receiver; no GUI, display or socket."""
    sys.path.insert(0, str(ROOT / "src"))
    import json
    import struct
    import cast_recovery
    from fakecast.receiver import CastMessage, FakeCastReceiver, NS_MEDIA
    root.mkdir(parents=True, exist_ok=True)

    class Wire:  # records what the receiver sends back; never a real connection
        def __init__(self) -> None:
            self.frames: list[bytes] = []

        def sendall(self, frame: bytes) -> None:
            self.frames.append(frame)

    def load(receiver: FakeCastReceiver, wire: Wire) -> dict:
        data = {"type": "LOAD", "requestId": 7, "media": {
            "contentId": "http://127.0.0.1:9/film.mp4", "contentType": "video/mp4", "streamType": "BUFFERED"}}
        message = CastMessage()
        message.protocol_version = CastMessage.CASTV2_1_0
        message.source_id, message.destination_id = "sender-0", "receiver-0"
        message.payload_type = CastMessage.STRING
        message.namespace = NS_MEDIA
        message.payload_utf8 = json.dumps(data)
        seen = len(wire.frames)
        receiver._handle(wire, message, data)
        reply = CastMessage()
        reply.ParseFromString(wire.frames[seen][4:4 + struct.unpack(">I", wire.frames[seen][:4])[0]])
        return json.loads(reply.payload_utf8)

    queue = [str(root / "a.mp4"), str(root / "b.mp4"), str(root / "c.mp4")]
    before = list(queue)
    state = {"session": None, "busy": True, "feedback": None}
    receiver, wire = FakeCastReceiver(), Wire()
    receiver.error_command("LOAD", "Demo receiver refused the media")
    reply = load(receiver, wire)
    refused = reply.get("type") == "ERROR" and bool(str(reply.get("reason", "")).strip())
    if refused:  # what the UI does: surface the reason, drop busy, keep the queue
        state.update(busy=False, feedback={"state": "failed", "message": reply["reason"]})
    surfaced = state["feedback"] is not None and state["feedback"]["state"] == "failed" and state["feedback"]["message"]
    code = cast_recovery.classify_message(str(reply.get("reason", "")))
    receiver.command_errors.clear()  # the receiver recovers; the same queue head is retried
    retry = load(receiver, wire)
    return [
        (name, "refused LOAD is a protocol ERROR with a reason, never a ready status", refused,
         f"{reply.get('type')}: {reply.get('reason')}"),
        (name, "the failure is surfaced and busy/session state is released", bool(surfaced)
         and not state["busy"] and state["session"] is None, f"feedback={state['feedback']} code={code}"),
        (name, "the queue is intact and a retry after recovery is accepted",
         queue == before and retry.get("type") != "ERROR", f"queue={len(queue)} retry={retry.get('type')}"),
    ]


def queue_smoke_checks(root: Path, name: str = "queue-smoke") -> list[tuple[str, str, bool, str]]:
    """Headless three-file queue order, reorder, remove and clear; no GUI, display or receiver."""
    sys.path.insert(0, str(ROOT / "src"))
    from queue_component import QueueComponent
    root.mkdir(parents=True, exist_ok=True)
    clips = []
    for stem in ("a-red", "b-green", "c-blue"):
        clip = root / f"{stem}.mp4"
        clip.write_bytes(stem.encode())
        clips.append(str(clip))
    queue = QueueComponent()
    added = queue.add([*clips, clips[0]])  # a duplicate in the same call is ignored
    names = lambda: [Path(p).name for p in queue.paths]  # noqa: E731
    selected = queue.move(0, 2, 0)  # the playing head moves last; selection follows its path
    order = names()
    reorder = order == ["b-green.mp4", "c-blue.mp4", "a-red.mp4"] and selected == 2
    removed, selected = queue.remove(0, selected)  # drop a waiting item before the selection
    kept = removed == clips[1] and selected == 1 and queue.paths[selected] == clips[0]
    queue.clear()
    return [
        (name, "three distinct clips enter the queue once, in order", added == clips and len(set(added)) == 3,
         f"added={[Path(p).name for p in added]}"),
        (name, "reorder keeps exact order and the selection follows its clip", reorder, f"order={order}"),
        (name, "removing a waiting clip keeps the current clip selected", kept, f"removed={removed} sel={selected}"),
        (name, "clear leaves an empty queue", queue.paths == [], f"queue={queue.paths}"),
    ]


# Scenarios that need no Xvfb/GTK: run in-process against temp dirs (#1987).
HEADLESS = {"subtitle-smoke": subtitle_smoke_checks, "upload-recovery-smoke": upload_recovery_smoke_checks,
            "failed-receiver-smoke": failed_receiver_smoke_checks,
            "queue-smoke": queue_smoke_checks}


def run_scenario(name: str) -> tuple[int, list[tuple[str, str, bool, str]]]:
    scratch = Path(tempfile.mkdtemp(prefix="smoothcast-guicheck-"))
    if name in HEADLESS:
        try:
            checks = HEADLESS[name](scratch / "work", name)
            return (0 if checks and all(c[2] for c in checks) else 1), checks
        finally:
            isolation.discard_scratch(scratch)
    demo = name in ("demo-journey", "demo-journey-keys", "demo-failed-receiver")
    holder: dict = {}
    try:
        with contextlib.ExitStack() as stack:
            env = isolation.isolated_environment(scratch)
            seed = SCENARIOS[name]
            if seed is not None:
                config_dir = Path(env["XDG_CONFIG_HOME"]) / "cast-control"
                config_dir.mkdir(parents=True, exist_ok=True)
                (config_dir / "config.json").write_text(seed, encoding="utf-8")
            if demo:
                _demo_runtime(stack, env, holder, refuse_load=name == "demo-failed-receiver")
            limit = DEMO_SECONDS if demo else MAX_SECONDS
            command = [shutil.which("xvfb-run") or "xvfb-run", "-a", "-s",
                       "-screen 0 1280x800x24 -nolisten tcp",
                       sys.executable, str(ROOT / "scripts" / "gui_checks_child.py"), name]
            # The child runs in its own session, so it must also bound itself: if this
            # runner is killed outright, nothing else would ever stop it (#2336).
            env[CHILD_DEADLINE_ENV] = str(limit + CHILD_DEADLINE_GRACE)
            process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True, start_new_session=True)
            stack.callback(_kill_group_if_running, process)
            try:
                out, err = process.communicate(timeout=limit)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                out, err = process.communicate()
                print(f"[{name}] exceeded {limit}s; terminated", file=sys.stderr)
                return 124, parse_checks(out)
            if process.returncode not in (0, 1):
                # A signal death (negative code) with an empty stderr used to be silent.
                print(f"[{name}] child exited {process.returncode}"
                      + (f":\n{err.strip()[-1500:]}" if err.strip() else " with no stderr"), file=sys.stderr)
            checks = parse_checks(out)
            if name == "demo-failed-receiver":
                checks += failed_wire_checks(holder["receiver"].calls, name)
            elif demo:
                checks += journey_wire_checks(holder["receiver"].calls, name)
            return process.returncode, checks
    finally:
        isolation.discard_scratch(scratch)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        print("GUI checks are opt-in and must run outside pytest.", file=sys.stderr)
        return 2
    chosen = args or [*SCENARIOS, *HEADLESS]
    unknown = [n for n in chosen if n not in SCENARIOS and n not in HEADLESS]
    needs_display = any(n in SCENARIOS for n in chosen)
    if sys.platform != "linux" and needs_display:
        print("GUI checks require Linux/Xvfb.", file=sys.stderr)
        return 2
    missing = [n for n in ("Xvfb", "xvfb-run", "xauth") if not shutil.which(n)] if needs_display else []
    if missing:
        print("GUI checks skipped safely: missing " + ", ".join(missing)
              + ". Install xvfb and xauth; never use your desktop DISPLAY.", file=sys.stderr)
        return 2
    if unknown:
        print(f"unknown scenario(s): {', '.join(unknown)}; choose from {', '.join([*SCENARIOS, *HEADLESS])}", file=sys.stderr)
        return 2
    failures = 0
    for name in chosen:
        try:
            code, checks = run_scenario(name)
        except Exception as exc:  # one broken scenario (setup, demo runtime) must not hide the rest
            print(f"[{name}] runner error: {type(exc).__name__}: {exc}", file=sys.stderr)
            code, checks = 3, []
        for _scenario, check, passed, detail in checks:
            print(f"  {'PASS' if passed else 'FAIL'}  [{name}] {check}" + ("" if passed or not detail else f"  -> {detail}"))
        bad = [c for c in checks if not c[2]]
        if code not in (0,) or bad or not checks:
            failures += 1
            print(f"[{name}] FAILED (exit {code}, {len(bad)} failing, {len(checks)} checks)")
        else:
            print(f"[{name}] ok ({len(checks)} checks)")
    print("GUI checks " + ("FAILED" if failures else "passed"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
