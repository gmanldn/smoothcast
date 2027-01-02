"""The packaged-cast check really casts, opens and quits the app, and fails when any of it breaks (#10484)."""
from pathlib import Path
import shutil
import sys
import tarfile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import packaged_cast
from daemon_isolation import guarded

pytestmark = pytest.mark.integration
needs_tools = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("ffmpeg"), reason="needs POSIX and FFmpeg")

needs_proc = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")

# A stand-in app with the same outward behaviour: it starts a service, publishes it and opens the browser.
APP = """#!{python}
import http.server, json, os, signal, subprocess, sys, time, webbrowser
from pathlib import Path
FAULT = {fault!r}
port = int(os.environ["SMOOTHCAST_PORTAL_PORT"])
record = Path(os.environ["XDG_RUNTIME_DIR"], "smoothcast", "core.json")

class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(500 if FAULT == "broken page" else 200)
        self.end_headers()
        self.wfile.write(b"SmoothCast")

def leave(*_):
    if FAULT == "leaves a helper":
        subprocess.Popen(["sleep", "60"], start_new_session=True)
    if FAULT != "leaves its address":
        record.unlink()
    os._exit(0)

if sys.argv[1:] == ["--core"]:
    signal.signal(signal.SIGTERM, signal.SIG_IGN if FAULT == "ignores quit" else leave)
    record.parent.mkdir(exist_ok=True)
    server = http.server.HTTPServer(("127.0.0.1", 0 if record.exists() else port), Page)
    record.write_text(json.dumps(dict(pid=os.getpid())))
    server.serve_forever()
if FAULT == "exits with an error":
    raise SystemExit(1)
first = not record.exists()
if first or FAULT == "second service":
    child = subprocess.Popen([sys.executable, __file__, "--core"], start_new_session=True)
    while not (record.exists() and str(child.pid) in record.read_text()):
        time.sleep(0.02)
if FAULT == "leaks libraries":
    os.environ["LD_LIBRARY_PATH"] = str(Path(__file__).parent)
if FAULT != "no browser" and (first or FAULT == "second tab"):
    webbrowser.open(f"http://127.0.0.1:{{port + (FAULT == 'wrong address')}}/#sc-launch=x")
"""


def app(folder: Path, fault: str = "") -> Path:
    folder = folder / "sm\u00f8oth cast"
    folder.mkdir()
    path = folder / "SmoothCast"
    path.write_text(APP.format(python=sys.executable, fault=fault), encoding="utf-8")
    path.chmod(0o755)
    return path


@needs_proc
def test_opening_twice_and_quitting_passes_for_a_working_app(tmp_path):
    assert packaged_cast.open_twice_and_quit(app(tmp_path)).endswith("/#sc-launch=x")


@needs_proc
@pytest.mark.parametrize("fault, problem", [
    ("exits with an error", r"first start did not finish properly \(exit 1\)"),
    ("no browser", "opened 0 times"),
    ("wrong address", "wrong address"),
    ("broken page", "page does not answer"),
    ("leaks libraries", "app's own libraries"),
    ("second service", "second start replaced"),
    ("second tab", "opened another tab"),
    ("ignores quit", "still running after it was quit"),
    ("leaves a helper", "still running after it was quit"),
    ("leaves its address", "left its address behind"),
])
def test_each_fault_in_opening_or_quitting_fails_the_check(tmp_path, monkeypatch, fault, problem):
    monkeypatch.setattr(packaged_cast, "QUIT_WAIT", 1.0)
    boxes, sandbox = [], packaged_cast.e2e.Sandbox
    monkeypatch.setattr(packaged_cast.e2e, "Sandbox", lambda: boxes.append(sandbox()) or boxes[-1])
    with pytest.raises(packaged_cast.CastFailed, match=problem):
        packaged_cast.open_twice_and_quit(app(tmp_path, fault))
    assert packaged_cast.e2e.live_processes(boxes[0].root) == []  # a failed check cleans up too


@needs_proc
def test_the_real_service_opens_once_is_reused_and_quits(tmp_path, monkeypatch):
    sandbox = packaged_cast.e2e.Sandbox
    monkeypatch.setattr(packaged_cast.e2e, "Sandbox", lambda: guarded(sandbox()))
    # The start itself carries no test flag, as in a package; the service gets it back, so it scans nothing.
    hermetic = ("import daemon_launch\nreal = daemon_launch.launch_environment\n"
                "daemon_launch.launch_environment = lambda *a, **k: {**real(*a, **k), 'SMOOTHCAST_TEST_CONTEXT': '1'}")
    assert "/#sc-launch=" in packaged_cast.open_twice_and_quit(program(tmp_path, hermetic))


def test_the_app_is_opened_only_on_a_hosted_machine(tmp_path, monkeypatch, capsys):
    done = []
    monkeypatch.setattr(packaged_cast, "cast", lambda program, subtitles=False: done.append("words" if subtitles else "cast"))
    monkeypatch.setattr(packaged_cast, "open_twice_and_quit", lambda program: done.append("open"))
    for name in ("GITHUB_ACTIONS", "RUNNER_ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    target = str(program(tmp_path))
    assert packaged_cast.main([target]) == 1 and done == []
    assert "use --cast-only here" in capsys.readouterr().err
    assert packaged_cast.main([target, "--cast-only"]) == 0 and done == ["cast"]
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    assert packaged_cast.main([target]) == 0 and done == ["cast", "cast", "open"]
    done.clear()
    assert packaged_cast.main([target, "--cast-only", "--subtitles"]) == 0 and done == ["cast", "words"]


def program(folder: Path, extra: str = "") -> Path:
    """A stand-in for the packaged program: the source service behind the same command."""
    path = folder / "SmoothCast"
    path.write_text(f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(ROOT / 'src')!r})\n{extra}\n"
                    "import cli\nraise SystemExit(cli.main())\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@needs_tools
@pytest.mark.parametrize("subtitles", [False, True])
def test_the_check_plays_a_film_to_the_fake_receiver(tmp_path, subtitles):
    assert ".m3u8" in packaged_cast.cast(program(tmp_path), subtitles=subtitles)


@needs_proc
def test_a_helper_started_while_the_first_look_was_under_way_is_found(tmp_path, monkeypatch):
    monkeypatch.setattr(packaged_cast, "QUIT_WAIT", 1.0)
    real, looks = packaged_cast.running, []

    def running(*args):  # the first look listed the programs just before the helper started
        looks.append(args)
        if len(looks) > 1:
            return real(*args)
        assert packaged_cast.wait(lambda: args[2] not in real(*args), 10)  # it ends with the service gone
        return {}

    monkeypatch.setattr(packaged_cast, "running", running)
    with pytest.raises(packaged_cast.CastFailed, match="still running after it was quit"):
        packaged_cast.open_twice_and_quit(app(tmp_path, "leaves a helper"))


@needs_tools
def test_a_missing_cast_helper_fails_the_check(tmp_path, monkeypatch):
    monkeypatch.setattr(packaged_cast, "CAST_WAIT", 20.0)
    broken = ("import frozen_runtime\n"
              "frozen_runtime.cast_helper_command = lambda script, args: [sys.executable, '/missing.py', *args]")
    with pytest.raises(packaged_cast.CastFailed, match="never offered the film"):
        packaged_cast.cast(program(tmp_path, broken))


def test_only_a_macos_app_is_started_with_finders_path():
    env = {"PATH": "/opt/homebrew/bin:/usr/bin", "HOME": "/x"}
    app = Path("/w/SmoothCast.app/Contents/MacOS/SmoothCast")
    assert packaged_cast.start_env(app, env) == {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/x"}
    assert packaged_cast.start_env(Path("/usr/lib/smoothcast/SmoothCast"), env) == env


def test_archives_are_unpacked_and_an_empty_one_is_refused(tmp_path, capsys):
    (tmp_path / "SmoothCast").mkdir()
    (tmp_path / "SmoothCast" / "SmoothCast").write_bytes(b"x")
    archive, empty = tmp_path / "a.tar.gz", tmp_path / "b.tar.gz"
    with tarfile.open(archive, "w:gz") as handle:
        handle.add(tmp_path / "SmoothCast", arcname="SmoothCast")
    with tarfile.open(empty, "w:gz"):
        pass
    assert packaged_cast.executable(archive, tmp_path / "out").read_bytes() == b"x"
    assert packaged_cast.main([str(empty)]) == 1
    assert "no SmoothCast program" in capsys.readouterr().err


@pytest.mark.parametrize("job, archive", [("linux", "smoothcast-linux.tar.gz"), ("macos", "smoothcast-darwin.tar.gz")])
def test_each_archive_must_cast_before_it_is_uploaded(job, archive):
    steps = yaml.safe_load((ROOT / ".github/workflows/package.yml").read_text(encoding="utf-8"))["jobs"][job]["steps"]
    index = next(i for i, step in enumerate(steps) if f"packaged_cast.py dist/{archive}" in step.get("run", ""))
    run = steps[index]["run"]
    assert run.index("archive_frozen_artifact.py") < run.index("packaged_cast.py")
    assert "if" not in steps[index] and "continue-on-error" not in steps[index]
    assert index < next(i for i, step in enumerate(steps) if "upload-artifact" in step.get("uses", ""))
