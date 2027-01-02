#!/usr/bin/env python3
"""What a second ordinary account of the same computer can read of the first one's SmoothCast (#10727).

    SC_OTHER_PASSWORD=... windows_other_account.py ACCOUNT LIST.json       # prints one JSON object

Run on a disposable hosted Windows worker by ``windows_link_check.ps1``. It signs ACCOUNT in and reads
as that account. A program started as another account would not do: Windows counts it as part of the
sign-in it was started from. ``packaged_youtube_windows.py`` writes the list and judges the answer.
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
    with open(sys.argv[2], encoding="ascii") as file:
        paths = json.load(file)
    security, token = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.c_void_p()
    if not (security.LogonUserW(sys.argv[1], ".", os.environ["SC_OTHER_PASSWORD"], 2, 0, ctypes.byref(token))
            and security.ImpersonateLoggedOnUser(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    found = {"user": account(), "administrator": bool(ctypes.windll.shell32.IsUserAnAdmin()),
             "asked": len(paths), "read": [path for path in paths if reads(path)]}
    security.RevertToSelf()
    print(json.dumps(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
