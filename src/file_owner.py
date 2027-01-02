"""Does another program's file belong to who it should? (#10779)

Used before acting by ourselves on a settings file that is not ours. Anything that cannot
be confirmed is "no", and the host is asked instead.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import stat
import sys

_SYSTEM, _ADMINISTRATORS = "S-1-5-18", "S-1-5-32-544"


def is_link(path: Path) -> bool:
    """A symbolic link, or on Windows any reparse point (a junction too)."""
    try:
        found = os.lstat(path)
    except OSError:
        return False
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(found.st_mode) or bool(getattr(found, "st_file_attributes", 0) & reparse)


def expected(fd: int, folder: Path, service: str) -> bool:
    """The open file and its folder belong to this user, the system, or the program's own ``service`` account.

    On Linux and macOS neither may be writable by everyone. On Windows the owner is this user,
    SYSTEM or Administrators.
    """
    try:
        if sys.platform == "win32":
            allowed = {_SYSTEM, _ADMINISTRATORS, _windows_user()}
            return {_windows_owner(fd), _windows_folder_owner(folder)} <= allowed
        owners = _posix_owners(service)
        return all(one.st_uid in owners and not one.st_mode & stat.S_IWOTH for one in (os.fstat(fd), os.stat(folder)))
    except (OSError, ValueError, AttributeError):
        return False


def _posix_owners(service: str) -> set[int]:
    if sys.platform == "win32" or os.name != "posix":
        raise OSError("POSIX owner lookup unavailable")
    import pwd
    owners = {0, os.getuid()}
    try:
        owners.add(pwd.getpwnam(service).pw_uid)
    except KeyError:
        pass
    return owners


# ---------------------------------------------------------------- Windows

def _library(name: str):
    return ctypes.WinDLL(name, use_last_error=True)   # type: ignore[attr-defined]


def _sid_text(sid) -> str:
    text = ctypes.c_wchar_p()
    convert = _library("advapi32").ConvertSidToStringSidW
    convert.argtypes, convert.restype = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)], ctypes.c_int
    if not convert(sid, ctypes.byref(text)):
        raise OSError("owner unknown")
    try:
        return str(text.value)
    finally:
        _free(ctypes.cast(text, ctypes.c_void_p))


def _free(pointer) -> None:
    free = _library("kernel32").LocalFree
    free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_void_p
    free(pointer)


def _owner(function: str, first_type, first) -> str:
    """GetSecurityInfo and GetNamedSecurityInfoW differ only in what names the file."""
    ask = getattr(_library("advapi32"), function)
    out = ctypes.POINTER(ctypes.c_void_p)
    ask.argtypes, ask.restype = [first_type, ctypes.c_int, ctypes.c_uint32, out, out, out, out, out], ctypes.c_uint32
    sid, held = ctypes.c_void_p(), ctypes.c_void_p()
    if ask(first, 1, 1, ctypes.byref(sid), None, None, None, ctypes.byref(held)):   # a file object; its owner only
        raise OSError("owner unknown")
    try:
        return _sid_text(sid)
    finally:
        _free(held)


def _windows_owner(fd: int) -> str:
    import msvcrt
    return _owner("GetSecurityInfo", ctypes.c_void_p, msvcrt.get_osfhandle(fd))   # type: ignore[attr-defined]


def _windows_folder_owner(folder: Path) -> str:
    return _owner("GetNamedSecurityInfoW", ctypes.c_wchar_p, str(folder))


def _windows_user() -> str:
    kernel, advapi = _library("kernel32"), _library("advapi32")
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    advapi.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    advapi.GetTokenInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
                                           ctypes.POINTER(ctypes.c_uint32)]
    token = ctypes.c_void_p()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):   # TOKEN_QUERY
        raise OSError("user unknown")
    try:
        room, used = ctypes.create_string_buffer(256), ctypes.c_uint32()
        if not advapi.GetTokenInformation(token, 1, room, len(room), ctypes.byref(used)):      # TokenUser
            raise OSError("user unknown")
        return _sid_text(ctypes.cast(room, ctypes.POINTER(ctypes.c_void_p))[0])
    finally:
        kernel.CloseHandle(token)
