#!/usr/bin/env python3
"""What a second ordinary account of the same computer can read of the first one's SmoothCast (#10727).

    windows_other_account.py LIST.json       # prints one JSON object

Run on a disposable hosted Windows worker by ``windows_link_check.ps1``, signed in as that account.
``packaged_youtube_windows.py`` writes the list while the app runs, and judges the answer.
"""
import ctypes
import json
import os
import sys


def account() -> str:
    """Asked of Windows: the environment may still name whoever started this."""
    name, size = ctypes.create_unicode_buffer(257), ctypes.c_ulong(257)
    return name.value if ctypes.windll.advapi32.GetUserNameW(name, ctypes.byref(size)) else ""


def reads(path: str) -> bool:
    try:
        if os.path.isdir(path):
            os.listdir(path)
            return True
        with open(path, "rb") as file:
            file.read(1)
            return True
    except OSError:
        return False


def main() -> int:
    with open(sys.argv[1], encoding="ascii") as file:
        paths = json.load(file)
    print(json.dumps({"user": account(), "administrator": bool(ctypes.windll.shell32.IsUserAnAdmin()),
                      "asked": len(paths), "read": [path for path in paths if reads(path)]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
