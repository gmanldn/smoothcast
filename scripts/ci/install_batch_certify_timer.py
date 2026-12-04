#!/usr/bin/env python3
"""Periodic consumer for ship deferrals (#3271).

    python3 scripts/ci/install_batch_certify_timer.py            # print the units
    python3 scripts/ci/install_batch_certify_timer.py --install  # write to ~/.config/systemd/user

The timer runs ``batch_certify.py consume`` at low priority every N minutes, so a
deferred test is certified later instead of skipped. ``consume --max-age`` exits
non-zero when a deferral is older than the allowed age, making a stalled timer
visible. Enable with ``systemctl --user enable --now smoothcast-batch-certify.timer``.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

NAME = "smoothcast-batch-certify"


def units(repo: Path, interval_min: int = 30) -> tuple[str, str]:
    service = (
        "[Unit]\nDescription=SmoothCast batch certification of deferred ship checks\n\n"
        f"[Service]\nType=oneshot\nNice=19\nIOSchedulingClass=idle\nWorkingDirectory={repo}\n"
        f"ExecStart={sys.executable} {repo}/scripts/ci/batch_certify.py consume --max-age 7200\n")
    timer = (
        "[Unit]\nDescription=Run SmoothCast batch certification periodically\n\n"
        f"[Timer]\nOnBootSec=5min\nOnUnitActiveSec={interval_min}min\nPersistent=true\n\n"
        "[Install]\nWantedBy=timers.target\n")
    return service, timer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--interval", type=int, default=30)
    parser.add_argument("--install", action="store_true")
    args = parser.parse_args(argv)
    service, timer = units(args.repo, args.interval)
    if not args.install:
        print(f"# {NAME}.service\n{service}\n# {NAME}.timer\n{timer}")
        return 0
    target = Path.home() / ".config/systemd/user"
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{NAME}.service").write_text(service)
    (target / f"{NAME}.timer").write_text(timer)
    print(f"wrote units to {target}; enable: systemctl --user enable --now {NAME}.timer")
    return 0


if __name__ == "__main__":
    sys.exit(main())
