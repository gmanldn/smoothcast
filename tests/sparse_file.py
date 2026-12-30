"""Give a file a large size without writing it, on every system.

``truncate`` is sparse on Linux and macOS. On Windows Python fills the whole file with zeros:
20 GB took 165 s there and starved every other test of the disk.
"""
from __future__ import annotations

import os


def extend(handle, size: int) -> None:
    """Make the open, writable *handle* report *size* bytes; the new part reads as zeros."""
    if os.name != "nt":
        handle.truncate(size)
        return
    import ctypes
    from ctypes import wintypes
    import msvcrt

    handle.flush()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    file = wintypes.HANDLE(msvcrt.get_osfhandle(handle.fileno()))
    returned = wintypes.DWORD()
    set_sparse = 0x900C4  # FSCTL_SET_SPARSE
    if not (kernel.DeviceIoControl(file, wintypes.DWORD(set_sparse), None, 0, None, 0, ctypes.byref(returned), None)
            and kernel.SetFilePointerEx(file, ctypes.c_longlong(size), None, 0)
            and kernel.SetEndOfFile(file)):
        raise ctypes.WinError(ctypes.get_last_error())
