"""Offline Flatpak package shape/security checks; not a native build qualification."""
from __future__ import annotations

from configparser import ConfigParser
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP = "io.github.gmanldn.SmoothCast"
MANIFEST = ROOT / "packaging/flatpak" / f"{APP}.json"
DESKTOP = ROOT / "packaging/flatpak" / f"{APP}.desktop"
LAUNCHER = ROOT / "packaging/flatpak/smoothcast-flatpak-launcher"


class FlatpakManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def app_module(self) -> dict:
        return next(m for m in self.manifest["modules"]
                    if isinstance(m, dict) and m["name"] == "smoothcast")

    def test_freedesktop_runtime_and_real_installed_command(self):
        m = self.manifest
        self.assertEqual(m["id"], APP)
        self.assertEqual(m["runtime"], "org.freedesktop.Platform")
        self.assertEqual(m["sdk"], "org.freedesktop.Sdk")
        self.assertRegex(m["runtime-version"], r"^\d\d\.08$")
        self.assertEqual(m["command"], "smoothcast-flatpak")
        build = "\n".join(self.app_module()["build-commands"])
        self.assertIn("--no-index", build)
        self.assertIn("--no-build-isolation", build)
        self.assertIn("--prefix=${FLATPAK_DEST}", build)
        self.assertIn("command -v ffmpeg", build)
        self.assertIn("command -v ffprobe", build)
        self.assertIn("libx264", build)
        # GTK-free build smoke (#3128): the daemon imports, `gi` is never required.
        self.assertIn("sc_core_daemon", build)
        self.assertNotIn("gi.require_version", build)
        self.assertNotIn("gi.repository", build)

    def test_no_gnome_or_gtk_left_in_packaging_inputs(self):
        for path in (MANIFEST, MANIFEST.parent / "python3-deps.json", DESKTOP, LAUNCHER,
                     MANIFEST.parent / "requirements.lock.txt",
                     ROOT / ".github/workflows/flatpak.yml"):
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"org\.gnome\.|libadwaita|PyGObject|gir1\.2|Gtk|\bgi\b", path.name)

    def test_cpython_module_is_built_from_a_hashed_source_before_the_deps(self):
        modules = self.manifest["modules"]
        python = modules[0]
        self.assertEqual(python["name"], "python3")
        self.assertEqual(modules[1], "python3-deps.json")
        self.assertIn("--with-ensurepip=install", python["config-opts"])
        self.assertIn("--enable-shared", python["config-opts"])
        (source,) = python["sources"]
        self.assertEqual(source["type"], "archive")
        self.assertRegex(source["url"], r"^https://www\.python\.org/ftp/python/3\.\d+\.\d+/Python-3\.\d+\.\d+\.tar\.xz$")
        self.assertRegex(source["sha256"], r"^[0-9a-f]{64}$")

    def test_locked_wheels_match_the_built_python_and_cover_daemon_dependencies(self):
        version = re.search(r"Python-(3\.\d+)\.\d+\.tar", self.manifest["modules"][0]["sources"][0]["url"]).group(1)
        lock_script = (MANIFEST.parent / "lock_python_deps.py").read_text(encoding="utf-8")
        self.assertIn(f'PYTHON = "{version}"', lock_script)
        deps = json.loads((MANIFEST.parent / "python3-deps.json").read_text(encoding="utf-8"))
        urls = [s["url"] for s in deps["sources"]]
        abi = "cp" + version.replace(".", "")
        for url in urls:
            name = url.rsplit("/", 1)[1]
            self.assertTrue(name.endswith(".whl"), name)
            tags = name[:-4].split("-")
            self.assertTrue(tags[-3] in ("py3", "py2.py3", abi) or tags[-3].startswith("cp3") and tags[-2] == "abi3", name)
        for needed in ("dbus_fast", "catt", "pychromecast", "zeroconf", "psutil", "segno"):
            self.assertTrue(any(needed in u.lower().replace("-", "_") for u in urls), needed)

    def test_installed_portal_and_artwork_are_checked_outside_checkout(self):
        commands = self.app_module()["build-commands"]
        probe = next(c for c in commands if c.startswith("cd /tmp && python3 -I"))
        for name in ("portal", "portal_room", "portal_screen_page", "portal_uploads",
                     "portal_mesh_panel", "smoothcast_assets", "icon_path"):
            self.assertIn(name, probe)
        self.assertIn('is_relative_to("/app")', probe)
        self.assertIn("find_spec", probe)

    def test_permissions_are_lan_focused_without_broad_host_control(self):
        args = self.manifest["finish-args"]
        self.assertEqual(len(args), len(set(args)))
        for required in ("--share=network", "--share=ipc", "--device=dri",
                         "--filesystem=xdg-music:ro", "--filesystem=xdg-videos:ro",
                         "--own-name=org.mpris.MediaPlayer2.smoothcast"):
            self.assertIn(required, args)
        for prohibited in ("--socket=wayland", "--socket=fallback-x11", "--socket=x11",
                           "--filesystem=home:ro", "--filesystem=host", "--filesystem=home",
                           "--socket=system-bus", "--device=all",
                           "--talk-name=org.freedesktop.Flatpak"):
            self.assertNotIn(prohibited, args)
        self.assertFalse(any("home:rw" in arg for arg in args))

    def test_app_comes_from_this_checkout_and_cannot_download_during_build(self):
        modules = self.manifest["modules"]
        self.assertEqual(modules[1], "python3-deps.json")  # Pinned wheels right after CPython
        self.assertEqual(self.app_module()["sources"], [{"type": "dir", "path": "../.."}])
        deps = json.loads((MANIFEST.parent / "python3-deps.json").read_text(encoding="utf-8"))
        everything = [m for m in modules if isinstance(m, dict)] + [deps]
        for module in everything:
            commands = "\n".join(module.get("build-commands", []))
            for fetch in ("curl ", "wget ", "pip install -U", "pip3 install -U"):
                self.assertNotIn(fetch, commands, module["name"])
            if "pip3 install" in commands:
                self.assertIn("--no-index", commands, module["name"])
            for source in module["sources"]:
                if source["type"] in ("file", "archive"):
                    self.assertRegex(source.get("sha256", ""), r"^[0-9a-f]{64}$", source)
                elif source["type"] == "git":
                    self.assertRegex(source.get("commit", ""), r"^[0-9a-f]{40}$", source)
                else:
                    self.assertEqual(source, {"type": "dir", "path": "../.."})

    def test_ffmpeg_is_built_with_the_encoders_smoothcast_uses(self):
        ffmpeg = next(m for m in self.manifest["modules"]
                      if isinstance(m, dict) and m["name"] == "ffmpeg")
        for flag in ("--enable-gpl", "--enable-libx264", "--enable-vaapi"):
            self.assertIn(flag, ffmpeg["config-opts"])

    def test_ci_builds_the_manifest(self):
        workflow = (ROOT / ".github/workflows/flatpak.yml").read_text(encoding="utf-8")
        self.assertIn(f"packaging/flatpak/{APP}.json", workflow)
        self.assertIn("--command=smoothcast", workflow)
        self.assertIn("org.freedesktop.Platform", workflow)
        self.assertIn("upload-artifact", workflow)
        self.assertIn("flatpak build-bundle", workflow)
        self.assertIn("continue-on-error: true", workflow)

    def test_desktop_identity_and_icon_are_included(self):
        config = ConfigParser(interpolation=None)
        config.read(DESKTOP, encoding="utf-8")
        desk = config["Desktop Entry"]
        self.assertEqual(desk["Exec"], "smoothcast-flatpak")
        self.assertEqual(desk["Icon"], APP)
        self.assertNotIn("StartupWMClass", desk)  # no native window any more
        self.assertEqual(desk["Terminal"], "false")
        commands = "\n".join(self.app_module()["build-commands"])
        self.assertIn(f"/app/share/applications/{APP}.desktop", commands)
        self.assertIn(f"/app/share/icons/hicolor/128x128/apps/{APP}.png", commands)


def load_launcher():
    loader = importlib.machinery.SourceFileLoader("smoothcast_flatpak_launcher", str(LAUNCHER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ in packaging/
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


class LauncherTests(unittest.TestCase):
    def run_launcher(self, argv, env, xdg_open):
        launcher, calls = load_launcher(), []

        def which(name, path=None):
            return "/usr/bin/xdg-open" if xdg_open else None

        code = launcher.main(argv, env=env, which=which,
                             execvpe=lambda f, a, e: calls.append((f, a, e)))
        return code, calls

    def test_starts_the_web_daemon_command_with_args_and_app_bin_first(self):
        _, ((file, argv, env),) = self.run_launcher(["--version"], {"PATH": "/usr/bin"}, True)
        self.assertEqual((file, argv), ("smoothcast", ["smoothcast", "--version"]))
        self.assertEqual(env["PATH"], "/app/bin:/usr/bin")
        self.assertNotIn("SMOOTHCAST_NO_BROWSER", env)  # browser_open's single-tab marker decides

    def test_app_bin_is_first_and_unique_when_already_present(self):
        launcher = load_launcher()
        seen = []

        def which(name, path=None):
            seen.append((name, path))
            return "/usr/bin/xdg-open"

        env = launcher.build_environment({"PATH": "/usr/bin:/app/bin:/bin:/app/bin"}, which)
        self.assertEqual(env["PATH"], "/app/bin:/usr/bin:/bin")
        self.assertEqual(seen, [("xdg-open", env["PATH"])])

    def test_without_a_browser_portal_the_url_is_announced_not_opened(self):
        _, ((_, _, env),) = self.run_launcher([], {"PATH": "/app/bin"}, False)
        self.assertEqual(env["SMOOTHCAST_NO_BROWSER"], "1")
        self.assertEqual(env["PATH"], "/app/bin")

    def test_launcher_uses_the_daemon_entry_point_and_marker_module_exist(self):
        project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('smoothcast = "cli:main"', project)
        marker = (ROOT / "src/browser_single_open.py").read_text(encoding="utf-8")
        self.assertIn(load_launcher().BROWSER_FREE_ENV, marker)


if __name__ == "__main__":
    unittest.main()
