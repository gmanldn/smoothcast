"""What ``--help`` prints: one text for the launcher (``sc.py``) and the installed command. Standard library only."""
from __future__ import annotations

FLAGS = ("--help", "-h")
TEXT = """\
SmoothCast plays your films and music on every screen in the house, from a web page.

Usage: {program} [option]

  (no option)        start SmoothCast, or find the one already running, and open its web page{first_run}
  --version          print the version
  --demo             try it with sample media and a pretend TV; nothing is kept
  --clean            reinstall the latest official build and restart; settings and media are kept
  --install          choose the folder and install; see --install --help
  --diagnostics      write a support report with private details removed
  --help             print this text and do nothing else

Guide: https://github.com/gmanldn/smoothcast/blob/develop/docs/SmoothCast_Manual.md
"""


def wanted(args: list[str]) -> bool:
    return any(flag in args for flag in FLAGS)


def show(program: str, *, installs: bool = False) -> int:
    """Print the usage text; *installs* when a plain start of *program* also installs."""
    print(TEXT.format(program=program, first_run="\n                     (the first start installs it)" if installs else ""), end="")
    return 0
