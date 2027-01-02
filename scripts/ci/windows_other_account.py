#!/usr/bin/env python3
"""What a second ordinary account of the same computer can read of the first one's SmoothCast (#10727).

    SC_OTHER_PASSWORD=... windows_other_account.py ACCOUNT LIST.json       # prints one JSON object

Run on a disposable hosted Windows worker by ``windows_link_check.ps1``. It signs ACCOUNT in and reads
as that account. A program started as another account would not do: Windows counts it as part of the
sign-in it was started from. The checks write the list with ``ask`` and judge the answer.
"""
import ctypes
import json
import os
from pathlib import Path
import sys
import time
import uuid

ASKED = Path(r"C:\sc-ask")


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


def ask(paths: list) -> dict:
    """Called by the first account: what the second one can read of *paths*."""
    name = uuid.uuid4().hex
    question, answer = ASKED / f"{name}.tmp", ASKED / f"{name}.answer"
    question.write_text(json.dumps([str(path) for path in paths]), encoding="ascii")
    question.replace(ASKED / f"{name}.json")
    until = time.monotonic() + 120
    while not answer.exists():
        if time.monotonic() > until:
            raise TimeoutError("the other account did not answer")
        time.sleep(0.2)
    seen = json.loads(answer.read_text(encoding="utf-8-sig"))
    if not seen["user"] or seen["user"] == account() or seen["administrator"] or seen["asked"] != len(paths):
        raise ValueError(f"not a second ordinary account: {seen['user']} {seen['administrator']} {seen['asked']}")
    return seen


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
