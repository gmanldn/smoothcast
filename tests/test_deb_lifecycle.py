"""The DEB lifecycle check passes a sound package and names each broken invariant (#8400)."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest
import yaml

from scripts.ci import deb_lifecycle as dl

COMMIT, VERSION = "c" * 40, "2.8.1437"
WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


class FakeHost:
    """Just enough dpkg and apt, over a temporary root, to exercise the checks.

    A "package" is a JSON file of its control text and contents. ``fault`` breaks one
    behaviour so the check that guards it can be seen to fail.
    """

    def __init__(self, tmp_path, fault=""):
        self.root, self.fault = tmp_path / "root", fault
        self.live = None  # (version, {path: text})
        (self.root / dl.FOREIGN).parent.mkdir(parents=True)
        (self.root / dl.FOREIGN).write_text("dpkg's own")
        self.settings = tmp_path / "work/home/config/smoothcast/config.json"
        self.package = tmp_path / "candidate.deb"
        control = (f"Package: smoothcast\nVersion: {VERSION}\nArchitecture: amd64\n"
                   f"Build-Target: ubuntu-26.04\nSource-Sha: {COMMIT}\n")
        files = {"usr/bin/smoothcast": "launcher", "usr/lib/smoothcast/SmoothCast": "gui",
                 "usr/lib/smoothcast/SmoothCastCLI": "cli", dl.HELPER: "helper"}
        self.rights, self.override, self.calls = "", "", []
        self.package.write_text(json.dumps({"control": control, "files": files}))

    def unpack(self, version, files):
        for name in (self.live or ("", {}))[1]:
            if name not in files and self.fault != "stale-file":
                (self.root / name).unlink(missing_ok=True)
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)
        self.live = (version, files)
        self.rights = self.override or "0:0 4755"

    def install(self, args):
        spec = json.loads(Path(args[-1]).read_text())
        version = re.search(r"Version: (.*)", spec["control"]).group(1)
        older = bool(self.live) and dl.neighbours(VERSION)[0] == version != self.live[0]
        if older and "--allow-downgrades" not in args and self.fault != "silent-downgrade":
            return 100
        if dl.FOREIGN in spec["files"]:
            if self.fault == "broken-installs":
                self.unpack(version, spec["files"])
                return 0
            if self.fault == "half-installed":
                (self.root / "usr/lib/smoothcast/SmoothCastCLI").write_text("half")
            if self.fault == "unregistered":
                self.live = None
            if self.fault == "rollback-drops-rights":
                self.rights = "0:0 755"
            return 100
        if self.live and "--reinstall" in args and self.fault == "repair-does-nothing":
            return 0
        upgrade = bool(self.live) and self.live[0] != version == VERSION
        self.unpack(version, spec["files"])
        if (self.fault == "upgrade-drops-rights" and upgrade) or (
                self.fault == "repair-drops-rights" and "--reinstall" in args):
            self.rights = "0:0 755"
        if self.fault == "upgrade-changes-owner" and upgrade:
            self.rights = "1000:0 4755"
        if self.fault == "override-forgotten" and upgrade:
            self.rights = "0:0 4755"
        if self.fault == "settings-lost" and version == VERSION:
            self.settings.write_text("{}")
        return 0

    def __call__(self, args, *, env=None):
        def done(code=0, out=""):
            return subprocess.CompletedProcess(args, code, out, "")
        text = " ".join(args)
        self.calls.append(args)
        if args[0] == "find":
            assert args[1:] == [str(self.root / dl.HELPER), "-printf", "%U:%G %m"]
            return done(0, self.rights)
        if args[0] == "dpkg-statoverride":
            assert args[-1] == str(self.root / dl.HELPER) and ("--remove" in args or "--update" in args)
            self.override = "" if "--remove" in args else f"0:0 {args[-2].lstrip('0')}"
            self.rights = self.override or self.rights  # as dpkg: removing a rule changes no file
            return done()
        if args[:2] == ["dpkg-deb", "-f"]:
            control = json.loads(Path(args[2]).read_text())["control"]
            return done(0, re.search(rf"(?m)^{args[3]}: (.*)$", control).group(1) + "\n")
        if args[:2] == ["dpkg-deb", "-R"]:
            spec, tree = json.loads(Path(args[2]).read_text()), Path(args[3])
            for name, data in {"DEBIAN/control": spec["control"], **spec["files"]}.items():
                (tree / name).parent.mkdir(parents=True, exist_ok=True)
                (tree / name).write_text(data)
            return done()
        if args[0] == "dpkg-deb":
            tree = Path(args[-2])
            files = {p.relative_to(tree).as_posix(): p.read_text() for p in tree.rglob("*")
                     if p.is_file() and p.parent.name != "DEBIAN"}
            Path(args[-1]).write_text(json.dumps(
                {"control": (tree / "DEBIAN/control").read_text(), "files": files}))
            return done()
        if args[0] == "dpkg-query":
            return done(0, f"install ok installed|{self.live[0]}") if self.live else done(1)
        if args[0] == "dpkg":
            drift = [f"??5??????   /{name}" for name, data in self.live[1].items()
                     if not (self.root / name).is_file() or (self.root / name).read_text() != data]
            return done(1 if drift else 0, "\n".join(drift))
        if "apt-get purge" in text:
            for name in self.live[1]:
                (self.root / name).unlink(missing_ok=True)
            if self.fault != "leftovers":
                shutil.rmtree(self.root / dl.LIBRARY)
            self.live = None
            return done()
        if "apt-get install" in text:
            return done(self.install(args))
        if args[0] == "truncate":
            Path(args[-1]).write_text("")
            return done()
        if args[0] == "rm":
            Path(args[-1]).unlink()
            return done()
        if args[1:2] == [str(dl.PACKAGED_CAST)]:
            assert args[2] == str(self.root / "usr/lib/smoothcast/SmoothCast")
            return done(1 if self.fault == "cannot-cast" else 0)
        if args[-1] == "--version":
            commit = "0" * 12 if self.fault == "wrong-commit" else COMMIT[:12]
            return done(0, f"SmoothCast v{self.live[0]}+g{commit}\n")
        if args[0].endswith("SmoothCastCLI"):
            return done(1 if self.fault == "headless-fails" else 0)
        raise AssertionError(f"unexpected command {args}")


def check(tmp_path, fault="", **kwargs):
    host = FakeHost(tmp_path, fault)
    options = {"target": "ubuntu-26.04", "commit": COMMIT, **kwargs}
    return dl.Lifecycle(host.package, options["target"], options["commit"], tmp_path / "work",
                        run=host, root=host.root).execute()


def test_sound_package_passes_every_step(tmp_path):
    report = check(tmp_path)
    assert report["detail"] == ""
    assert report["ok"] is True
    assert report["steps"] == dict.fromkeys(dl.STEPS, "pass")
    assert (report["version"], report["commit"]) == (VERSION, COMMIT)


@pytest.mark.parametrize("fault, step", [
    ("settings-lost", "install"),
    ("headless-fails", "headless"),
    ("wrong-commit", "headless"),
    ("cannot-cast", "cast"),
    ("stale-file", "upgrade"),
    ("upgrade-drops-rights", "upgrade"),
    ("upgrade-changes-owner", "upgrade"),
    ("override-forgotten", "upgrade"),
    ("rollback-drops-rights", "failed_upgrade_keeps_previous"),
    ("repair-drops-rights", "repair"),
    ("silent-downgrade", "downgrade_refused"),
    ("broken-installs", "failed_upgrade_keeps_previous"),
    ("half-installed", "failed_upgrade_keeps_previous"),
    ("unregistered", "failed_upgrade_keeps_previous"),
    ("repair-does-nothing", "repair"),
    ("leftovers", "remove"),
])
def test_each_broken_invariant_fails_its_own_step(tmp_path, fault, step):
    report = check(tmp_path, fault)
    assert report["ok"] is False
    assert report["steps"][step] == "fail"
    assert report["detail"].startswith(step)
    later = dl.STEPS[dl.STEPS.index(step) + 1:]
    assert all(report["steps"][name] == "pending" for name in later)


@pytest.mark.parametrize("wrong", [{"target": "ubuntu-24.04"}, {"commit": "d" * 40}])
def test_package_for_another_target_or_commit_is_never_installed(tmp_path, wrong):
    report = check(tmp_path, **wrong)
    assert report["ok"] is False
    assert set(report["steps"].values()) == {"pending"}


def test_the_check_leaves_no_override_behind_even_when_it_fails(tmp_path):
    host = FakeHost(tmp_path, "override-forgotten")
    dl.Lifecycle(host.package, "ubuntu-26.04", COMMIT, tmp_path / "work", run=host, root=host.root).execute()
    assert [call[1] for call in host.calls if call[0] == "dpkg-statoverride"] == ["--update", "--remove"]


def test_debian_has_no_helper_to_check(tmp_path):
    host = FakeHost(tmp_path)
    host.package.write_text(host.package.read_text().replace("ubuntu-26.04", "debian-13"))
    report = dl.Lifecycle(host.package, "debian-13", COMMIT, tmp_path / "work", run=host, root=host.root).execute()
    assert report["ok"] and not any(call[0] in ("find", "dpkg-statoverride") for call in host.calls)


def test_real_machines_are_refused(tmp_path, monkeypatch):
    hosted = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
              "RUNNER_OS": "Linux", "SMOOTHCAST_TEST_CONTEXT": "1"}
    dl.require_disposable(hosted)
    for key in hosted:
        with pytest.raises(dl.LifecycleError):
            dl.require_disposable({**hosted, key: "self-hosted"})
    monkeypatch.setattr(dl, "run_command", lambda *a, **k: pytest.fail("ran a command"))
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    assert dl.main(["--package", str(tmp_path / "x.deb"), "--target", "debian-13",
                    "--commit", COMMIT, "--report", str(tmp_path / "r.json")]) == 2


@pytest.mark.parametrize("name", ["debian-test-deb.yml", "ubuntu-test-deb.yml"])
def test_every_deb_lane_uploads_the_lifecycle_report(name):
    config = yaml.load((WORKFLOWS / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    steps = next(iter(config["jobs"].values()))["steps"]
    index = next(i for i, step in enumerate(steps) if "deb_lifecycle.py" in step.get("run", ""))
    upload = next(i for i, step in enumerate(steps)
                  if step.get("uses", "").startswith("actions/upload-artifact@"))
    assert index < upload
    assert "continue-on-error" not in steps[index] and "if" not in steps[index]
    folder = steps[upload]["with"]["path"].rstrip("/")
    assert f"--report {folder}/deb-lifecycle.json" in steps[index]["run"]
    assert '--commit "$EXPECTED_SHA"' in steps[index]["run"]


def test_a_command_that_hangs_still_says_what_it_wrote():
    """An install once hung twice for its whole ten minutes, and nobody could see at which step."""
    code = "import sys, time; print('Setting up fixture', flush=True); print('waiting for a lock', file=sys.stderr, flush=True); time.sleep(60)"
    with pytest.raises(subprocess.TimeoutExpired) as hung:
        dl.run_command([sys.executable, "-c", code], seconds=5)
    assert "Setting up fixture" in str(hung.value) and "waiting for a lock" in str(hung.value)
    assert "timed out after 5" in str(hung.value)
