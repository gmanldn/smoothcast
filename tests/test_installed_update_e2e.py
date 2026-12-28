"""Hermetic end-to-end installed update: check, download, stage, qualify, activate, roll back (#1695).

Everything lives in tmp dirs. The "web" is an in-process fake of the two GitHub hosts the
installed updater may talk to (API + codeload); the real network is blocked by an audit hook.
A decoy develop checkout is booby-trapped: any open/listdir/scandir/exec/spawn that mentions it,
and any process spawned with it in cwd/argv/env, is recorded and fails the test. The installed
updater must never consult it (#1695).

Known-red assertions are ``xfail(strict=True)`` with ticket references so a fix flips them to
XPASS (a failure) and forces the marker to be removed. Nothing in production code is edited here.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import auto_update  # noqa: E402
import installed_update  # noqa: E402
import managed_activation  # noqa: E402
import managed_fetch  # noqa: E402
import managed_generations  # noqa: E402
import managed_probe  # noqa: E402

_REAL_PROBE = managed_probe.default_probe   # the fixture stubs the module attribute

TIP1 = "1" * 39 + "a"       # running build
TIP2 = "2" * 39 + "b"       # new develop tip on the fake web
DATE = "2026-12-03T09:00:00Z"
FILES = {
    "sc.py": b"print('smoothcast')\n",
    "setup/bootstrap.py": b"# bootstrap\n",
    "src/cast_control.py": b"print('app')\n",
    "src/version.py": b"VERSION = '1.2.3'\n",
}


# Linux-only path: installed_update.refresh runs the updater only where /proc exists.
LINUX_PROC = pytest.mark.skipif(not Path("/proc/self/cmdline").is_file(),
                                reason="Linux-only /proc update path")


# ---- booby trap -------------------------------------------------------------------------------

class _Trap:
    def __init__(self):
        self.decoys: list[str] = []
        self.hits: list[str] = []
        self.spawns: list[list[str]] = []
        self.sockets: list[str] = []
        self.active = False


_TRAP = _Trap()
_FS_EVENTS = {"open", "os.listdir", "os.scandir", "os.chdir", "os.exec", "os.system",
              "os.chmod", "shutil.copytree", "glob.glob", "os.rename", "os.remove"}


def _mentions(value: object) -> bool:
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if isinstance(value, str):
        return any(d in value for d in _TRAP.decoys)
    if isinstance(value, dict):
        return any(_mentions(k) or _mentions(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_mentions(v) for v in value)
    return False


def _reject(reason: str) -> None:
    """Record a forbidden decoy touch, then refuse it.

    Recording first keeps ``assert_decoy_untouched`` and the post-mortem happy;
    raising afterwards makes the trap fire on every host. On Windows a zeroed
    mode is not an access-denial mechanism, so an audit hook that only records
    lets a decoy touch through unnoticed (#4723).
    """
    _TRAP.hits.append(reason)
    raise PermissionError(f"decoy checkout was touched: {reason}")


def _audit(event: str, args: tuple) -> None:
    if not _TRAP.active:
        return
    if event == "socket.connect":
        _TRAP.sockets.append(str(args[1:]))
    elif event == "subprocess.Popen":
        executable, argv, cwd, env = args
        _TRAP.spawns.append([str(a) for a in argv])
        if _mentions(executable) or _mentions(argv) or _mentions(cwd) or _mentions(env):
            _reject(f"spawn {argv!r} cwd={cwd!r}")
    elif event in _FS_EVENTS and _mentions(args):
        _reject(f"{event} {args[:1]!r}")


sys.addaudithook(_audit)


@pytest.fixture
def decoy(tmp_path, monkeypatch):
    """A develop checkout that explodes if touched; injected through every launcher channel."""
    root = tmp_path / "DECOY-develop-checkout"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/develop\n", encoding="utf-8")
    (root / "setup").mkdir()
    (root / "src").mkdir()
    for name in ("setup/auto_update.py", "setup/managed_fetch.py", "src/version.py", "sc.py"):
        (root / name).write_text("raise RuntimeError('decoy checkout was imported')\n", encoding="utf-8")
    monkeypatch.setenv("SMOOTHCAST_LAUNCH_SOURCE", str(root))
    monkeypatch.setenv("SMOOTHCAST_LATEST_DEVELOP_TIP", TIP2)
    monkeypatch.setenv("PYTHONPATH", str(root))
    monkeypatch.setenv("GIT_DIR", str(root / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(root))
    _TRAP.decoys, _TRAP.hits, _TRAP.spawns, _TRAP.sockets = [str(root), root.name], [], [], []
    modes = {p: p.stat().st_mode for p in (root, root / ".git", root / "setup", root / "src")}
    for path in reversed(list(modes)):     # children first; also fail at the OS level, not only in the audit hook
        path.chmod(0)
    _TRAP.active = True
    yield root
    _TRAP.active = False
    for path, mode in modes.items():
        path.chmod(stat.S_IMODE(mode))


def assert_decoy_untouched():
    assert _TRAP.hits == [], f"decoy checkout was touched: {_TRAP.hits}"
    assert _TRAP.sockets == [], f"real network used: {_TRAP.sockets}"


# ---- fake web (GitHub API + codeload) ---------------------------------------------------------

def _tarball(sha: str, files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"smoothcast-{sha}/{name}")
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class _Response(io.BytesIO):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.headers: dict[str, str] = {}
        self.status = 200


class FakeWeb:
    """Serves only the official hosts; records every URL requested."""

    def __init__(self):
        self.tip = TIP2
        self.green: set[str] = set()
        self.requests: list[str] = []
        self.files = {TIP1: FILES, TIP2: {**FILES, "src/version.py": b"VERSION = '1.2.4'\n"}}

    def verdict(self, url: str):
        self.requests.append(url)
        sha = url.split("head_sha=")[1].split("&")[0]
        runs = [{"head_sha": sha, "status": "completed", "conclusion": "success"}] if sha in self.green else []
        return {"workflow_runs": runs}

    def __call__(self, request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else request
        self.requests.append(url)
        host = url.split("/")[2]
        assert host in managed_fetch.HOSTS, f"unexpected host {host}"
        tail = url.split(f"{managed_fetch.REPO}/", 1)[1]
        if tail == "commits/develop":
            return _Response(json.dumps({"sha": self.tip}).encode())
        if tail.startswith("commits/"):
            sha = tail.split("/")[1]
            return _Response(json.dumps({"sha": sha, "commit": {"committer": {"date": DATE}}}).encode())
        if tail.startswith("tar.gz/"):
            return _Response(_tarball(tail.split("/")[1], self.files[tail.split("/")[1]]))
        raise AssertionError(f"fake web has no route for {url}")


def _no_git(*_args, **_kwargs):
    raise FileNotFoundError("git")      # a machine without git: the web path is the only path


# ---- installed layout -------------------------------------------------------------------------

def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest(tree_files: dict[str, bytes]) -> dict[str, dict]:
    return {n: {"size": len(d), "sha256": _digest(d)} for n, d in tree_files.items()}


def _write_tree(dest: Path, files: dict[str, bytes]) -> Path:
    for name, data in files.items():
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return dest


def _stage_generation(root: Path, sha: str, files: dict[str, bytes], tmp: Path) -> Path:
    """Build a managed generation from known-good bytes (independent of the updater under test)."""
    source = _write_tree(tmp / f"gen-src-{sha[:4]}", files)
    return managed_generations.stage_local_snapshot(
        root, source, sha, _manifest(files), commit_date="2026-12-03 090000")


@pytest.fixture
def world(tmp_path, monkeypatch, decoy):
    web = FakeWeb()
    monkeypatch.setattr(managed_fetch, "default_open", web)    # the only network door
    monkeypatch.setattr(managed_probe, "default_probe", lambda *a, **k: True)  # no GTK/ffmpeg
    root = tmp_path / "installed"
    root.mkdir(mode=0o700)
    (root / ".venv/bin").mkdir(parents=True)
    runtime = root / ".venv/bin/python"
    runtime.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    runtime.chmod(0o755)
    (root / "setup").mkdir()
    (root / "setup/auto_update.py").write_text("# installed updater\n", encoding="utf-8")
    (root / "src").mkdir()
    _stage_generation(root, TIP1, FILES, tmp_path)
    txn = managed_activation.activate(root, TIP1, probe=lambda _r: True, runtime=runtime)
    managed_activation.acknowledge(root, txn, TIP1)
    assert managed_activation.read_active(root)["current"] == TIP1
    return type("World", (), {"web": web, "root": root, "stage_root": tmp_path / "stage",
                              "tmp": tmp_path, "runtime": runtime})


def _facts(_installed):
    return {"running_commit": TIP1, "primaries": 0, "playback": False, "handoff_ok": False,
            "transfers": False, "activation_state": None, "activation_target": None}


# ---- the pipeline, one step per test ----------------------------------------------------------

def test_1_check_resolves_tip_from_web_only(world):
    assert auto_update.latest_tip(run=_no_git) == TIP2
    assert all(u.startswith("https://api.github.com/repos/gmanldn/smoothcast/") for u in world.web.requests)
    assert_decoy_untouched()


def test_2_download_stages_exact_archive_without_git(world):
    stage = auto_update.stage_installed(world.stage_root, TIP2)
    assert stage == world.stage_root / TIP2[:12]
    assert managed_fetch.is_archive_stage(stage)
    assert (stage / "src/version.py").read_bytes() == world.web.files[TIP2]["src/version.py"]
    assert (stage / managed_fetch.MARKER).read_bytes() == f"{TIP2}\n2026-12-03 090000\n".encode("ascii")
    assert any("codeload.github.com" in u for u in world.web.requests)
    assert not any(s and Path(s[0]).name == "git" for s in _TRAP.spawns), _TRAP.spawns
    assert_decoy_untouched()


def test_3_stage_generation_from_downloaded_archive(world):
    stage = auto_update.stage_installed(world.stage_root, TIP2)
    logs: list[str] = []
    assert auto_update.prepare_generation(world.root, stage, TIP2, log=logs.append), logs
    managed_activation.verify_release(world.root, TIP2)
    assert managed_activation.read_active(world.root)["current"] == TIP1   # preparing never switches


def test_3b_downloaded_stage_tree_is_stageable_as_generation(world):
    stage = auto_update.stage_installed(world.stage_root, TIP2)
    files = {p.relative_to(stage).as_posix(): p.read_bytes() for p in stage.rglob("*") if p.is_file()}
    managed_generations.stage_local_snapshot(world.root, stage, TIP2, _manifest(files),
                                             commit_date="2026-12-03 090000")


def test_4_qualify_gate_requires_exact_green_verdict(world):
    verdict = lambda sha: auto_update.qualified_regression(sha, fetch=world.web.verdict)  # noqa: E731
    assert verdict(TIP2) is False                       # pending/missing never qualifies
    outcome = auto_update.run_once(
        world.root, stage_root=world.stage_root, facts=_facts, flip=lambda s, t: False,
        apply=lambda s, t: pytest.fail("unqualified build must not be applied"),
        tip_fn=lambda: auto_update.latest_tip(run=_no_git), verdict_fn=verdict,
        probe_fn=lambda stage: True, log=lambda *_: None)
    assert outcome in ("wait", "none")
    assert managed_activation.read_active(world.root)["current"] == TIP1
    world.web.green.add(TIP2)
    assert verdict(TIP2) is True
    assert_decoy_untouched()


def test_5_activate_switches_and_rollback_restores_previous(world):
    _stage_generation(world.root, TIP2, world.web.files[TIP2], world.tmp)
    txn = managed_activation.activate(world.root, TIP2, probe=lambda _r: True, runtime=world.runtime)
    active = managed_activation.read_active(world.root)
    assert (active["current"], active["previous"]) == (TIP2, TIP1)
    assert auto_update.managed_running_commit(world.root) == TIP2
    assert managed_activation.pending_transaction(world.root)["txn"] == txn

    assert auto_update.rollback_managed_switch(world.root, TIP2, log=lambda *_: None) is True
    active = managed_activation.read_active(world.root)
    assert active["current"] == TIP1
    assert auto_update.managed_running_commit(world.root) == TIP1
    assert managed_activation.activation_outcome(world.root) == ("rolled_back", TIP2)
    assert (world.root / "releases" / TIP1).is_dir()
    assert_decoy_untouched()


def test_5b_rolled_back_tip_is_not_retried(world):
    _stage_generation(world.root, TIP2, world.web.files[TIP2], world.tmp)
    managed_activation.activate(world.root, TIP2, probe=lambda _r: True, runtime=world.runtime)
    auto_update.rollback_managed_switch(world.root, TIP2, log=lambda *_: None)
    logs: list[str] = []
    f = lambda _i: {**_facts(_i), "activation_state": "rolled_back", "activation_target": TIP2}  # noqa: E731
    out = auto_update.run_once(world.root, stage_root=world.stage_root, facts=f,
                               flip=lambda *_: pytest.fail("flip"), apply=lambda *_: pytest.fail("apply"),
                               tip_fn=lambda: TIP2, log=logs.append)
    assert out == "none" and any("rolled back" in m for m in logs)
    assert not world.stage_root.exists()                 # nothing was even downloaded again


def test_6_full_cycle_check_to_activate(world):
    world.web.green.add(TIP2)
    logs: list[str] = []
    out = auto_update.run_once(
        world.root, stage_root=world.stage_root, facts=_facts, flip=lambda s, t: False,
        apply=lambda stage, tip: auto_update.install_update(world.root, stage, tip, log=logs.append),
        tip_fn=lambda: auto_update.latest_tip(run=_no_git),
        verdict_fn=lambda sha: auto_update.qualified_regression(sha, fetch=world.web.verdict),
        probe_fn=lambda stage: True,
        validate_fn=lambda stage, tip: True,   # forward-ancestry needs the compare API; not under test here
        log=logs.append)
    assert out == "start", logs
    assert managed_activation.read_active(world.root)["current"] == TIP2
    assert_decoy_untouched()


def test_6b_gtk_era_install_migrates_to_daemon_only_generation_with_real_probe(world, monkeypatch):
    """GTK-era install plus a retained SMOOTHCAST_REQUIRE_GTK=1 migrates to a daemon-only release (#3761, #3756).

    The real ``managed_probe.default_probe`` runs (the fixture's stub is undone); only host
    facts (interpreter, cast deps, media tools, daemon import) are stubbed, and any GTK
    probe fails the test because the candidate has no native entry.
    """
    import bootstrap
    daemon_only = {k: v for k, v in world.web.files[TIP2].items() if k != "src/cast_control.py"}
    daemon_only["src/sc_core_daemon.py"] = b"print('daemon')\n"
    world.web.files[TIP2] = daemon_only
    world.web.green.add(TIP2)
    monkeypatch.setattr(managed_probe, "default_probe", _REAL_PROBE)
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")
    monkeypatch.setattr(bootstrap, "gui_ok", lambda *a, **k: pytest.fail("GTK probed for a daemon-only release"))
    monkeypatch.setattr(bootstrap, "python_ok", lambda *a, **k: True)
    monkeypatch.setattr(bootstrap, "works", lambda *a, **k: True)
    monkeypatch.setattr(bootstrap, "check_tools", lambda *a, **k: [])
    monkeypatch.setattr(managed_probe, "daemon_importable", lambda *a, **k: True)
    logs: list[str] = []
    out = auto_update.run_once(
        world.root, stage_root=world.stage_root, facts=_facts, flip=lambda s, t: False,
        apply=lambda stage, tip: auto_update.install_update(world.root, stage, tip, log=logs.append),
        tip_fn=lambda: auto_update.latest_tip(run=_no_git),
        verdict_fn=lambda sha: auto_update.qualified_regression(sha, fetch=world.web.verdict),
        probe_fn=lambda stage: auto_update.health_probe(stage, installed=world.root),
        validate_fn=lambda stage, tip: True, log=logs.append)
    assert out == "start", logs
    assert managed_activation.read_active(world.root)["current"] == TIP2
    assert not (world.root / "releases" / TIP2 / "src" / "cast_control.py").exists()
    assert (world.root / "releases" / TIP1 / "src" / "cast_control.py").is_file()   # rollback target intact
    assert_decoy_untouched()


@LINUX_PROC
def test_7_refresh_dispatch_never_forwards_checkout_state(world, tmp_path, monkeypatch):
    """The cold-start dispatcher spawns only the installed updater, with no decoy in argv/env/cwd."""
    seen = {}

    class _Done:
        def wait(self, timeout=None):
            return 0

    def fake_spawn(argv, env, *, installed):
        seen.update(argv=argv, env=env, cwd=str(installed))
        return _Done()

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "boot-cache"))
    monkeypatch.setattr(installed_update, "_spawn", fake_spawn)
    assert installed_update.refresh(world.root, "linux", lambda: []) == 0
    assert seen["argv"][1:] == [str(world.root / "setup/auto_update.py"), "--run",
                                "--installed", str(world.root)]
    assert seen["cwd"] == str(world.root)
    assert not _mentions(seen["argv"]) and not _mentions(seen["env"]) and not _mentions(seen["cwd"])
    assert "SMOOTHCAST_LAUNCH_SOURCE" not in os.environ
    assert not any(k.startswith("GIT_") for k in seen["env"])
    assert_decoy_untouched()


def test_8_trap_is_live(decoy):
    """Guard the guard: the trap must fire for list, open and spawn on every host (#4723).

    A zeroed POSIX mode is not access denial on Windows, so the audit hook must
    itself raise; assert each forbidden channel is refused and recorded.
    """
    with pytest.raises(PermissionError):
        (decoy / "setup").iterdir().__next__()
    assert any("os.listdir" in h or "os.scandir" in h for h in _TRAP.hits), _TRAP.hits
    _TRAP.hits.clear()
    with pytest.raises(PermissionError):
        (decoy / "setup" / "auto_update.py").read_bytes()
    assert any(h.startswith("open") for h in _TRAP.hits), _TRAP.hits
    _TRAP.hits.clear()
    with pytest.raises(PermissionError):
        subprocess.Popen([sys.executable, "-c", "pass"], cwd=str(decoy))
    assert any(h.startswith("spawn") for h in _TRAP.hits), _TRAP.hits
    _TRAP.hits.clear()


def test_9_git_ignores_user_and_system_config(monkeypatch):
    """#3057: url.insteadOf in ~/.gitconfig must not be able to redirect origin."""
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(env=kw["env"])
        return type("Done", (), {"stdout": "x\n"})()

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/somewhere/else")
    auto_update._git("--version", run=fake_run)
    env = seen["env"]
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_CONFIG_SYSTEM"] == os.devnull
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"


def test_10_installer_records_no_checkout_path_in_installed_src(tmp_path):
    """#3057: the installed src/ never carries the path of the checkout it was copied from."""
    import shutil
    import subprocess

    import install_location  # noqa: E402

    if not shutil.which("git"):
        pytest.skip("requires local Git")
    source = tmp_path / "DECOY-source-checkout"
    (source / "src").mkdir(parents=True)
    (source / "src" / "player.py").write_text("x\n")
    for args in (("init", "-q"), ("config", "user.email", "t@example.invalid"),
                 ("config", "user.name", "t"), ("add", "."), ("commit", "-qm", "i")):
        subprocess.run(["git", "-C", str(source), *args], check=True)
    target = tmp_path / "installed"
    with install_location.installed_sources(source, target):
        pass
    assert (target / "src" / ".smoothcast-build").is_file()   # revision is still recorded
    assert not (target / "src" / install_location.SOURCE_MARKER).exists()
    for path in target.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert str(source).encode() not in data and source.name.encode() not in data, path
