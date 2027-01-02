#!/usr/bin/env python3
"""YouTube search and a pasted link in a freshly installed MSI, with nothing set up (#10727).

    packaged_youtube_windows.py --app FOLDER --fixture DIR --report OUT.json

Runs only on a disposable hosted Windows worker, as an ordinary user, after ``windows_link_check.ps1``
has installed the package for that user and pointed YouTube's names at this machine. The steps are
those of ``packaged_youtube.py``. Real YouTube is never contacted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "scripts"), str(ROOT / "src")]
import fixture_youtube as fixture
import headless_e2e as e2e
import packaged_youtube
from packaged_youtube import need, wait

STEPS = ("plain_install_brings_everything", "ready_without_setup", "search_finds_the_film", "cancel_ends_everything",
         "pasted_link_reaches_up_next", "magnets_are_not_offered", "another_account_reads_nothing")


class Room(packaged_youtube.Room):
    app = Path()

    def __init__(self) -> None:
        self.torrents, self.e2e, self.sandbox, self.process = False, e2e, e2e.Sandbox(), None
        self.errors = self.sandbox.root / "service.err"

    def __enter__(self) -> "Room":
        config = next((self.sandbox.root / "config").glob("*/config.json"))
        config.write_text(json.dumps({**json.loads(config.read_text(encoding="utf-8")), "survey_scan": False}), encoding="utf-8")
        system = os.environ["SystemRoot"]
        env = {**self.sandbox.service_env(e2e.free_port()), "PATH": f"{system}\\System32;{system}"}
        del env["SMOOTHCAST_TEST_CONTEXT"], env["SMOOTHCAST_RECEIVER"]  # with the first, nothing prepares itself
        try:
            with self.errors.open("wb") as log:
                self.process = subprocess.Popen([str(self.app / "SmoothCastCLI.exe"), "--core"], cwd=self.sandbox.root, env=env,
                                                stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            need(e2e.wait_for_socket(self.sandbox, self.process, 120), f"the app did not start ({self.process.poll()}): {self.log()}")
            self.client = e2e.PortalClient(self.sandbox.portal_port)
            self.client.login()
        except BaseException:
            self.__exit__()
            raise
        return self


class Check(packaged_youtube.Check):
    def __init__(self, app: Path):
        self.app, self.steps, self.facts = app, STEPS, {}

    def app_files(self) -> set[Path]:
        return {path for path in self.app.rglob("*") if path.is_file()}

    def plain_install_brings_everything(self) -> None:
        self.installed = self.app_files()
        sizes = {name: (self.app / name).stat().st_size for name in ("link-sandbox.exe", "yt-dlp.exe", "qjs.exe", "ffmpeg/ffprobe.exe")}
        self.facts["bytes"] = sizes
        done = subprocess.run([str(self.app / "yt-dlp.exe"), "--ignore-config", "-v", "--js-runtimes", f"quickjs:{self.app / 'qjs.exe'}"],
                              capture_output=True, text=True, errors="replace", timeout=90, check=False)
        header = [line for line in (done.stdout + done.stderr).splitlines() if line.startswith("[debug] ")]
        self.facts["ytdlp_header"] = header
        need(any("JS runtimes: quickjs-" in line for line in header), f"yt-dlp has no JavaScript: {header}")
        need(any("yt_dlp_ejs-" in line for line in header), f"yt-dlp has no solver scripts: {header}")

    def ready_without_setup(self) -> None:
        super().ready_without_setup()
        self.facts["qualification"] = [json.loads(path.read_text(encoding="utf-8")).get("checks")
                                       for path in self.room.sandbox.root.rglob("link-qualification.json")]

    def pasted_link_reaches_up_next(self) -> None:
        began = time.monotonic()
        packaged_youtube.command = self.command
        super().pasted_link_reaches_up_next()
        self.facts["link_seconds"] = round(time.monotonic() - began, 1)

    def command(self, program: str, *args: str) -> str:
        done = subprocess.run([str(self.app / "ffmpeg" / f"{program}.exe"), *args], capture_output=True, text=True, timeout=60, check=False)
        need(done.returncode == 0, done.stderr[-400:])
        return done.stdout

    def images(self) -> list[str]:
        done = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=60, check=False)
        return [line.split('","')[0].strip('"') for line in done.stdout.splitlines()
                if line.split('","')[0].strip('"').casefold() in ("yt-dlp.exe", "qjs.exe", "link-sandbox.exe", "ffprobe.exe")]

    def cancel_ends_everything(self) -> None:
        """Cancel a real download while the stand-in holds its answer back."""
        (self.fixture / "hold").write_text("1", encoding="ascii")
        try:
            job = self.room.post("/api/link-jobs", {"url": f"https://www.youtube.com/watch?v={fixture.VIDEO}",
                                                    "request_id": "packaged-youtube-cancel"})["id"]
            need(wait(lambda: "yt-dlp.exe" in self.images(), 60), f"no download ran: {self.room.client.state().get('link_jobs')}")
            self.room.post("/api/link-jobs/cancel", {"id": job})
            began = time.monotonic()
            need(wait(lambda: not self.images(), 20), f"still running after the cancel: {self.images()}")
            self.facts["cancel_seconds"] = round(time.monotonic() - began, 1)
        finally:
            (self.fixture / "hold").unlink(missing_ok=True)

    def magnets_are_not_offered(self) -> None:
        state = self.room.client.state()
        found = {key: state.get(key) for key in ("link_worker_unsupported", "link_magnet_unsupported", "link_capabilities",
                                                 "magnet_search_available")}
        self.facts["state"] = found
        need(not found["link_worker_unsupported"] and found["link_magnet_unsupported"] == "Windows"
             and not found["link_capabilities"].get("magnet") and not found["magnet_search_available"], str(found))

    def another_account_reads_nothing(self) -> None:
        """A second ordinary account asks for everything this one has, while the app runs.

        The app of this check keeps its data in a temporary folder that only this user can open, so a
        file is placed in each of its usual folders as well, made the way the app makes them.
        """
        import paths
        import link_sandbox_windows as launcher
        import portal_uploads
        from windows_other_account import account, reads
        used = [path for path in self.room.sandbox.root.rglob("*") if path.is_file()]
        for name in ("config.json", ".mp4", "link-qualification.json"):
            need(any(path.name.endswith(name) for path in used), f"the app made no {name}, so this proves nothing")
        film = next(path for path in used if path.suffix == ".mp4")
        for path in (film, film.parent):
            rows = launcher.access_list(path)
            need(launcher.CONTAINER not in rows and launcher.SESSION not in rows, f"{path} is still open to the worker: {rows}")
        uploads = portal_uploads.default_upload_root()
        usual = {"settings": paths.config_dir(), "state": paths.state_dir(), "data": paths.data_dir(), "cache": paths.cache_dir(),
                 "runtime": paths.runtime_dir(), "streams": paths.hls_cache_dir(), "uploads": uploads,
                 "downloads": uploads / "link-acquisitions"}
        placed = []
        for folder in usual.values():
            placed += [paths.ensure_private(folder) / "sc-private", folder]
            placed[-2].write_text("private", encoding="ascii")
        app = self.app_files()
        need(app == self.installed, f"the app wrote into its own folder: {sorted(map(str, app ^ self.installed))[:10]}")
        control = Path(r"C:\sc-shared\sc-control")
        control.write_text("open", encoding="ascii")
        # What not even this account can open just now would prove nothing.
        asked = [path for path in (control, *placed, *used, self.room.sandbox.root, *app, self.app) if reads(str(path))]
        need(set(placed) | {control, self.app} <= set(asked) and len(asked) > len(placed) + len(app), "this account cannot read its own files")
        question, answer = self.fixture / "look.json", self.fixture / "looked.json"
        question.with_suffix(".tmp").write_text(json.dumps([str(path) for path in asked]), encoding="ascii")
        question.with_suffix(".tmp").replace(question)
        need(wait(answer.exists, 120), "the other account did not answer")
        seen = json.loads(answer.read_text(encoding="utf-8-sig"))
        self.facts["other account"] = {"asked": seen["asked"], "read": seen["read"][:20], "app files": len(app), "used": len(used),
                                       "usual folders": {name: str(folder) for name, folder in usual.items()}, "app folder": str(self.app)}
        need("" != seen["user"] != account() and not seen["administrator"] and seen["asked"] == len(asked),
             f"not a second ordinary account: {seen['user']} {seen['administrator']}")
        need(str(control) in seen["read"], "the other account cannot read anything at all, so this proves nothing")
        need(seen["read"] == [str(control)], f"the other account can read {len(seen['read']) - 1}: {seen['read'][1:20]}")

    def execute(self) -> dict:
        steps, details = dict.fromkeys(self.steps, "not_run"), {}

        def step(name: str) -> None:
            try:
                getattr(self, name)()
                steps[name] = "pass"
            except Exception as exc:  # noqa: BLE001 - every step reports for itself
                steps[name], details[name] = "fail", f"{type(exc).__name__}: {exc}"
        step(self.steps[0])
        try:
            with Room() as self.room:
                for name in self.steps[1:]:
                    step(name)
                if details:
                    self.facts["log"] = self.room.log()
        except Exception as exc:  # noqa: BLE001
            details["start"] = f"{type(exc).__name__}: {exc}"
        log = self.fixture / "requests.jsonl"
        self.facts["asked"] = [json.loads(line)[2] for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        return {"ok": not details and set(steps.values()) == {"pass"}, "steps": steps, "details": details, **self.facts}


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if os.environ.get("SC_DISPOSABLE") != "1":
        print("refused: only on a disposable hosted worker", file=sys.stderr)
        return 2
    for name in fixture.HOSTS:  # nothing may run before this holds: otherwise the app would ask the real YouTube
        answers = {row[4][0] for row in socket.getaddrinfo(name, 443)}
        if answers != {"192.31.196.20"}:
            print(f"refused: {name} leads to {answers}", file=sys.stderr)
            return 2
    certificates = args.app / "_internal" / "certifi" / "cacert.pem"
    saved = certificates.read_bytes()
    Room.app, check = args.app, Check(args.app)
    check.fixture = args.fixture
    try:
        certificates.write_bytes(saved + b"\n" + (args.fixture / "cert.pem").read_bytes())
        report = {"sha256": hashlib.sha256((args.app / "link-sandbox.exe").read_bytes()).hexdigest(), **check.execute()}
    finally:
        certificates.write_bytes(saved)
    text = json.dumps(report, indent=1, sort_keys=True)
    args.report.write_text(text, encoding="utf-8")
    print(text, flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    os._exit(main())
