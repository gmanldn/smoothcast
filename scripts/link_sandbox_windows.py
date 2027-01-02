"""The Windows package's launcher for isolated YouTube work: ``link-sandbox.exe`` (#10727).

    link-sandbox.exe TOOL ARGV...            # cwd = the job's staging folder
    link-sandbox.exe isolation-test JSON     # the fixed test of scripts/link_isolation_test.py
    link-sandbox.exe --prepare               # let this sign-in's worker read this app's own folder

It needs no administrator rights and changes no system setting. The tool runs in an AppContainer
without any network capability, inside a job that ends with this program, and with a token in which
the user's own identity counts for refusals only. So Windows lets it read its system folders and
this app, and write to the staging folder. The user's files, settings, programs and devices on the
network are all refused, and so is the folder that Windows makes for every container.

Its one way out is a named pipe to ``link_egress``: public addresses, ports 80 and 443, as on Linux.
The pipe serves only processes of this job. Inside, a small relay turns it into a proxy address.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    sys.path.insert(1, str(Path(__file__).resolve().parent))
import link_egress
import link_isolation_test

PREFIX = "SmoothCast.Link."
CAPABILITY = "smoothcast.linkWorker"  # gives nothing by itself; only this app's folder names it
TEMPORARY = ".smoothcast-tmp"
CONTAINER, SESSION = "S-1-15-2-", "S-1-5-5-"  # every sign-in has an account of its own; its numbers start again when Windows does
TOOLS = ("yt-dlp.exe", "ffmpeg/ffprobe.exe")
CONTAINERS = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppContainer\Mappings"
MAX_PROCESSES, MAX_MEMORY, CPU_SECONDS = 32, 2 << 30, 43200
REFUSED = 2


class Refused(Exception):
    """Something the isolation needs is missing or unsuitable."""


def app_folder() -> Path:
    return Path(sys.executable).resolve().parent


def system_folder() -> Path:
    return Path(os.environ["SystemRoot"]) / "System32"


def ask_windows_for_folders() -> None:
    """Take the system and profile folders from Windows, not from whoever started this."""
    shell, text = ctypes.WinDLL("shell32"), ctypes.create_unicode_buffer(260)
    for name, number in (("SystemRoot", 0x24), ("USERPROFILE", 0x28), ("LOCALAPPDATA", 0x1C), ("APPDATA", 0x1A)):
        worked(shell.SHGetFolderPathW(None, number, None, 0, text), name)
        os.environ[name] = text.value


def inside_command(argv: list[str], app: Path) -> list[str]:
    """What runs in the container for *argv*: this app's own tools and the fixed test, nothing else."""
    if len(argv) == 2 and argv[0] == "isolation-test":
        json.loads(argv[1])
        return ["--isolation-test", argv[1]]
    tool = Path(argv[0])
    if not tool.is_absolute() or tool.resolve() not in [(app / name).resolve() for name in TOOLS] or not tool.is_file():
        raise Refused("only SmoothCast's own yt-dlp and FFprobe run here")
    return ["--run", str(tool), *argv[1:]]


def staging_folder(home: Path, app: Path) -> Path:
    staging, system = Path.cwd().resolve(), Path(os.environ["SystemRoot"]).resolve()
    if (home.is_relative_to(staging) or app.is_relative_to(staging) or staging.is_relative_to(app)
            or staging.is_relative_to(system) or staging == Path(staging.anchor)):
        raise Refused("start it in a private folder of your own")
    return staging


def tool_environment(app: Path, staging: Path, proxy: str) -> dict[str, str]:
    """Nothing of the user's environment: it can hold names and keys."""
    temporary, system = str(staging / TEMPORARY), str(system_folder())
    names = {"SystemRoot": os.environ["SystemRoot"], "PATH": os.pathsep.join((str(app / "ffmpeg"), system)),
             **dict.fromkeys(("TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"), temporary)}
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        names[name] = proxy
    return {**names, "NO_PROXY": "", "YTDLP_NO_PLUGINS": "1"}


# ---------------------------------------------------------------------------------- Windows itself
def windows():
    """The few calls of Windows used here, with their types; built at first use."""
    from ctypes import wintypes as w
    global _WINDOWS
    try:
        return _WINDOWS
    except NameError:
        pass
    kernel, advapi, userenv = (ctypes.WinDLL(name, use_last_error=True) for name in ("kernel32", "advapi32", "userenv"))
    base = ctypes.WinDLL("kernelbase", use_last_error=True)
    handle, pointer, dword, flag = w.HANDLE, ctypes.c_void_p, w.DWORD, w.BOOL
    ref, size = ctypes.POINTER, ctypes.c_size_t

    class Api:
        pass
    api = Api()
    for library, name, result, *arguments in (
            (kernel, "CreateJobObjectW", handle, pointer, w.LPCWSTR),
            (kernel, "SetInformationJobObject", flag, handle, ctypes.c_int, pointer, dword),
            (kernel, "TerminateJobObject", flag, handle, w.UINT),
            (kernel, "IsProcessInJob", flag, handle, handle, ref(flag)),
            (kernel, "OpenProcess", handle, dword, flag, dword),
            (kernel, "GetCurrentProcess", handle),
            (kernel, "CloseHandle", flag, handle),
            (kernel, "WaitForSingleObject", dword, handle, dword),
            (kernel, "GetExitCodeProcess", flag, handle, ref(dword)),
            (kernel, "ResumeThread", dword, handle),
            (kernel, "DuplicateHandle", flag, handle, handle, handle, ref(handle), dword, flag, dword),
            (kernel, "GetNamedPipeClientProcessId", flag, handle, ref(dword)),
            (kernel, "GetProcessTimes", flag, handle, pointer, pointer, pointer, pointer),
            (kernel, "InitializeProcThreadAttributeList", flag, pointer, dword, dword, ref(size)),
            (kernel, "UpdateProcThreadAttribute", flag, pointer, dword, size, pointer, size, pointer, pointer),
            (kernel, "LocalFree", pointer, pointer),
            (kernel, "CreateMutexW", handle, pointer, flag, w.LPCWSTR),
            (kernel, "ReleaseMutex", flag, handle),
            (advapi, "OpenProcessToken", flag, handle, dword, ref(handle)),
            (advapi, "GetTokenInformation", flag, handle, ctypes.c_int, pointer, dword, ref(dword)),
            (advapi, "SetTokenInformation", flag, handle, ctypes.c_int, pointer, dword),
            (advapi, "CreateRestrictedToken", flag, handle, dword, dword, pointer, dword, pointer, dword, pointer, ref(handle)),
            (advapi, "CreateProcessAsUserW", flag, handle, w.LPCWSTR, w.LPWSTR, pointer, pointer, flag, dword, pointer,
             w.LPCWSTR, pointer, pointer),
            (advapi, "ConvertSidToStringSidW", flag, pointer, ref(pointer)),
            (advapi, "ConvertStringSidToSidW", flag, w.LPCWSTR, ref(pointer)),
            (advapi, "ConvertStringSecurityDescriptorToSecurityDescriptorW", flag, w.LPCWSTR, dword, ref(pointer), pointer),
            (advapi, "ConvertSecurityDescriptorToStringSecurityDescriptorW", flag, pointer, dword, dword, ref(pointer), pointer),
            (advapi, "GetNamedSecurityInfoW", dword, w.LPCWSTR, ctypes.c_int, dword, pointer, pointer, pointer, pointer, ref(pointer)),
            (advapi, "GetSecurityDescriptorDacl", flag, pointer, ref(flag), ref(pointer), ref(flag)),
            (userenv, "CreateAppContainerProfile", ctypes.c_long, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, pointer, dword, ref(pointer)),
            (userenv, "DeleteAppContainerProfile", ctypes.c_long, w.LPCWSTR),
            (userenv, "GetAppContainerFolderPath", ctypes.c_long, w.LPCWSTR, ref(pointer)),
            (base, "DeriveCapabilitySidsFromName", flag, w.LPCWSTR, ref(ref(pointer)), ref(dword), ref(ref(pointer)), ref(dword))):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
        setattr(api, name, function)

    class Startup(ctypes.Structure):
        _fields_ = [("size", dword), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                    ("place", dword * 7), ("flags", dword), ("show", w.WORD), ("extra", w.WORD), ("more", pointer),
                    ("input", handle), ("output", handle), ("error", handle), ("attributes", pointer)]

    class Started(ctypes.Structure):
        _fields_ = [("process", handle), ("thread", handle), ("pid", dword), ("tid", dword)]

    class SidRow(ctypes.Structure):
        _fields_ = [("sid", pointer), ("attributes", dword)]

    class Container(ctypes.Structure):
        _fields_ = [("sid", pointer), ("capabilities", pointer), ("count", dword), ("reserved", dword)]

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("size", dword), ("descriptor", pointer), ("inherit", flag)]

    class Limits(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", dword),
                    ("least", size), ("most", size), ("processes", dword), ("affinity", size), ("priority", dword),
                    ("scheduling", dword), ("io", ctypes.c_uint64 * 6), ("process_memory", size), ("job_memory", size),
                    ("peak_process", size), ("peak_job", size)]
    api.Startup, api.Started, api.SidRow, api.Container = Startup, Started, SidRow, Container
    api.SecurityAttributes, api.Limits = SecurityAttributes, Limits
    api.handle, api.pointer, api.dword, api.flag = handle, pointer, dword, flag
    _WINDOWS = api
    return api


def good(value, what: str):
    if not value:
        raise Refused(f"{what}: {ctypes.WinError(ctypes.get_last_error())}")
    return value


def worked(code: int, what: str) -> None:
    if code:
        raise Refused(f"{what}: {code & 0xffffffff:#x}")


def sid_text(sid) -> str:
    api, text = windows(), ctypes.c_void_p()
    good(api.ConvertSidToStringSidW(sid, ctypes.byref(text)), "account name")
    try:
        return ctypes.wstring_at(text)
    finally:
        api.LocalFree(text)


def text_sid(text: str):
    sid = ctypes.c_void_p()
    good(windows().ConvertStringSidToSidW(text, ctypes.byref(sid)), "account")
    return sid


def capability_sid():
    api = windows()
    groups, capabilities = ctypes.POINTER(ctypes.c_void_p)(), ctypes.POINTER(ctypes.c_void_p)()
    some, count = api.dword(), api.dword()
    good(api.DeriveCapabilitySidsFromName(CAPABILITY, ctypes.byref(groups), ctypes.byref(some),
                                          ctypes.byref(capabilities), ctypes.byref(count)) and count.value, "capability")
    return capabilities[0]


def token_sid(token, kind: int, offset: int) -> str:
    """The first account of TokenUser (1) or TokenLogonSid (28)."""
    api, needed = windows(), windows().dword()
    api.GetTokenInformation(token, kind, None, 0, ctypes.byref(needed))
    data = ctypes.create_string_buffer(good(needed.value, "token"))
    good(api.GetTokenInformation(token, kind, data, needed, ctypes.byref(needed)), "token")
    return sid_text(ctypes.c_void_p.from_buffer(data, offset))


def descriptor(text: str):
    found = ctypes.c_void_p()
    good(windows().ConvertStringSecurityDescriptorToSecurityDescriptorW(text, 1, ctypes.byref(found), None), "access list")
    return found


def restricted_token(container: str):
    """This program's token without privileges, and with the user and administrators for refusals only."""
    api = windows()
    token, slim = api.handle(), api.handle()
    good(api.OpenProcessToken(api.GetCurrentProcess(), 0xF01FF, ctypes.byref(token)), "token")
    try:
        user, session = token_sid(token, 1, 0), token_sid(token, 28, 8)
        rows = (api.SidRow * 2)(*(api.SidRow(text_sid(name), 0) for name in (user, "S-1-5-32-544")))
        good(api.CreateRestrictedToken(token, 1, 2, rows, 0, None, 0, None, ctypes.byref(slim)), "restricted token")
        owner = text_sid(user)  # an administrator's new files would belong to the group just switched off
        good(api.SetTokenInformation(slim, 4, ctypes.byref(owner), ctypes.sizeof(owner)), "owner")
    finally:
        api.CloseHandle(token)
    # Its processes own what they make together with this session, or they could not open it themselves.
    there, found, defaulted = api.flag(), ctypes.c_void_p(), api.flag()
    good(api.GetSecurityDescriptorDacl(descriptor(f"D:(A;;GA;;;SY)(A;;GA;;;{session})(A;;GA;;;{container})"),
                                       ctypes.byref(there), ctypes.byref(found), ctypes.byref(defaulted)), "access list")
    good(api.SetTokenInformation(slim, 6, ctypes.byref(found), ctypes.sizeof(found)), "default access list")
    return slim, session


def icacls(folder: Path, *change: str) -> None:
    done = subprocess.run([str(system_folder() / "icacls.exe"), str(folder), *change, "/Q"], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=120, check=False, creationflags=0x08000000)
    if done.returncode:
        raise Refused(f"could not set access to {folder.name}: {done.stdout[-200:] + done.stderr[-200:]!r}")


def own_session() -> str:
    """The account of this sign-in: in the token of every program the user runs, and in nobody else's."""
    api, token = windows(), windows().handle()
    good(api.OpenProcessToken(api.GetCurrentProcess(), 0x8, ctypes.byref(token)), "token")
    try:
        return token_sid(token, 28, 8)
    finally:
        api.CloseHandle(token)


def access_list(folder: Path) -> str:
    api, found, text = windows(), ctypes.c_void_p(), ctypes.c_void_p()
    worked(api.GetNamedSecurityInfoW(str(folder), 1, 4, None, None, None, None, ctypes.byref(found)), "access list")
    try:
        good(api.ConvertSecurityDescriptorToStringSecurityDescriptorW(found, 1, 4, ctypes.byref(text), None), "access list")
        try:
            return ctypes.wstring_at(text)
        finally:
            api.LocalFree(text)
    finally:
        api.LocalFree(found)


def own_names(rows: str) -> set[str]:
    """The accounts that an access list names itself, without what it inherits from the folder above."""
    return {row.split(";")[5] for row in re.findall(r"\(([^()]*)\)", rows) if "ID" not in row.split(";")[1]}


def finished_names(rows: str, mine: str, running: set[str]) -> list[str]:
    """Whom a staging folder no longer has to let in: ended workers, and with the last one the sign-in."""
    named = own_names(rows)
    workers = {sid for sid in named if sid.startswith(CONTAINER)}
    ended = {sid for sid in workers if sid == mine or sid not in running}
    return sorted(ended | {sid for sid in named if sid.startswith(SESSION) and workers == ended})


def access_change(rows: str, capability: str, session: str) -> list[str]:
    """What icacls has to change so that only this sign-in's worker can read the app's folder; or nothing.

    The worker's token has the user's own identity for refusals only, so the folder names the sign-in.
    An earlier sign-in's permission is taken away again.
    """
    named = own_names(rows)
    old = sorted(sid for sid in named if sid.startswith(SESSION) and sid != session)
    if {capability, session} <= named and not old:
        return []
    remove = ["/remove:g", *(f"*{sid}" for sid in old)] if old else []
    return [*remove, "/grant", f"*{capability}:(OI)(CI)RX", f"*{session}:(OI)(CI)RX"]


@contextmanager
def one_at_a_time():
    """Two runs that start together must not read the folder's access while one changes it."""
    api = windows()
    mutex = good(api.CreateMutexW(None, False, "Local\\SmoothCast.Link.Access"), "lock")
    try:
        if api.WaitForSingleObject(mutex, 130_000) not in (0, 0x80):  # 0x80: its last holder was cancelled
            raise Refused("another start is still setting access")
        try:
            yield
        finally:
            api.ReleaseMutex(mutex)
    finally:
        api.CloseHandle(mutex)


def prepare() -> None:
    """Let this sign-in's worker read the app's folder. Every file in it inherits that."""
    with one_at_a_time():
        change = access_change(access_list(app_folder()), sid_text(capability_sid()), own_session())
        if change:
            icacls(app_folder(), *change)


def alive(pid: int) -> bool:
    api = windows()
    process = api.OpenProcess(0x1000, False, pid)
    if process:
        api.CloseHandle(process)
    return bool(process)


def remove_left_profiles() -> set[str]:
    """A cancel ends this program outright, so the next start removes that one's container. Returns the running ones."""
    import winreg
    running = set()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CONTAINERS) as mappings:
        names = [winreg.EnumKey(mappings, index) for index in range(winreg.QueryInfoKey(mappings)[0])]
        for name in names:
            try:
                with winreg.OpenKey(mappings, name) as row:
                    moniker = str(winreg.QueryValueEx(row, "Moniker")[0])
            except OSError:
                continue
            pid = moniker[len(PREFIX):].split(".")[0]
            if not moniker.casefold().startswith(PREFIX.casefold()) or not pid.isdigit():
                continue
            if alive(int(pid)):
                running.add(name)
            else:
                windows().DeleteAppContainerProfile(moniker)
    return running


def close_staging(staging: Path, mine: str) -> None:
    """The finished file stays in this folder, so only the user keeps access to it."""
    with one_at_a_time():
        names = finished_names(access_list(staging), mine, remove_left_profiles())
        if names:
            icacls(staging, "/remove:g", *(f"*{name}" for name in names))


class Profile:
    """One container for one run, so two runs cannot reach each other."""

    def __enter__(self) -> "Profile":
        api = windows()
        try:
            remove_left_profiles()
        except OSError:
            pass  # none yet, or another start is removing them
        self.name, self.sid = f"{PREFIX}{os.getpid()}.{secrets.token_hex(6)}", ctypes.c_void_p()
        worked(api.CreateAppContainerProfile(self.name, "SmoothCast", "SmoothCast link worker", None, 0,
                                             ctypes.byref(self.sid)), "container")
        try:
            self.text, folder = sid_text(self.sid), ctypes.c_void_p()
            worked(api.GetAppContainerFolderPath(self.text, ctypes.byref(folder)), "container folder")
            self.folder = Path(ctypes.wstring_at(folder))
            # Windows gives it a folder of its own. Nothing here needs that, and nobody would count it.
            icacls(self.folder.parent, "/remove:g", f"*{self.text}", "/T")
            icacls(self.folder, "/deny", f"*{self.text}:(OI)(CI)(WD,AD,WEA,WA,DC,DE)", "/T")
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_exc) -> None:
        windows().DeleteAppContainerProfile(self.name)


def new_job():
    api, limits = windows(), windows().Limits()
    job = good(api.CreateJobObjectW(None, None), "job")
    # Ends with its last handle, and a process in it cannot leave.
    limits.flags, limits.processes = 0x2000 | 0x8 | 0x200 | 0x4, MAX_PROCESSES
    limits.job_memory, limits.job_time = MAX_MEMORY, CPU_SECONDS * 10_000_000
    good(api.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)), "job limits")
    screen = api.dword(0xFF)  # no clipboard, no other program's windows, no desktop or power changes
    good(api.SetInformationJobObject(job, 4, ctypes.byref(screen), 4), "job limits")
    return job


def start(command: list[str], environment: dict[str, str], staging: Path, profile: Profile, token, job, streams: list):
    """Start *command* in the container and the job. It inherits *streams* and nothing else."""
    api, size = windows(), ctypes.c_size_t()
    api.InitializeProcThreadAttributeList(None, 3, 0, ctypes.byref(size))
    attributes = ctypes.create_string_buffer(size.value)
    good(api.InitializeProcThreadAttributeList(attributes, 3, 0, ctypes.byref(size)), "start")
    capability = api.SidRow(capability_sid(), 4)
    container = api.Container(profile.sid, ctypes.cast(ctypes.byref(capability), ctypes.c_void_p), 1, 0)
    jobs, inherited = (api.handle * 1)(job), (api.handle * 3)(*streams)  # Windows keeps their addresses
    for number, value in ((0x20009, container), (0x2000D, jobs), (0x20002, inherited)):
        good(api.UpdateProcThreadAttribute(attributes, 0, number, ctypes.byref(value), ctypes.sizeof(value), None, None), "start")
    startup, started = api.Startup(), api.Started()
    startup.size, startup.flags = ctypes.sizeof(startup), 0x100
    startup.input, startup.output, startup.error = streams
    startup.attributes = ctypes.cast(attributes, ctypes.c_void_p)
    block = ctypes.create_unicode_buffer("".join(f"{key}={value}\0" for key, value in sorted(environment.items())) + "\0")
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
    good(api.CreateProcessAsUserW(token, command[0], line, None, None, True, 0x80000 | 0x400 | 0x08000000, block,
                                  str(staging), ctypes.byref(startup), ctypes.byref(started)), "start")
    api.CloseHandle(started.thread)
    return started.process


def in_job(pid: int, job) -> bool:
    api, member = windows(), windows().flag()
    process = api.OpenProcess(0x1000, False, pid)
    if not process:
        return False
    try:
        return bool(api.IsProcessInJob(process, job, ctypes.byref(member)) and member.value)
    finally:
        api.CloseHandle(process)


def serve(address: str, access: str, job, stopped: threading.Event, ready: threading.Event) -> None:
    """Every connection of the job through the one egress policy. Anyone else is turned away."""
    import _winapi
    from asyncio import windows_events, windows_utils
    attributes = windows().SecurityAttributes()
    attributes.size, attributes.descriptor = ctypes.sizeof(attributes), descriptor(access)
    policy = link_egress.EgressProxy(None)

    class Pipes(windows_events.PipeServer):
        def _server_pipe_handle(self, first):
            if self.closed():
                return None
            # Duplex and overlapped; only the first may create the name; byte stream; no other computer.
            made = _winapi.CreateNamedPipe(self._address, 0x3 | 0x40000000 | (0x80000 if first else 0), 0x8,
                                           255, 65536, 65536, 0, ctypes.addressof(attributes))
            pipe = windows_utils.PipeHandle(made)
            self._free_instances.add(pipe)
            return pipe

    async def connected(reader, writer) -> None:
        pid = windows().dword()
        pipe = writer.get_extra_info("pipe")
        if (not windows().GetNamedPipeClientProcessId(pipe.handle, ctypes.byref(pid)) or not in_job(pid.value, job)):
            writer.close()
            return
        near, far = socket.socketpair()
        threading.Thread(target=policy.serve, args=(far,), daemon=True).start()
        await bridge(reader, writer, *await asyncio.open_connection(sock=near))

    async def work() -> None:
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda *_: None)

        def protocol():
            reader = asyncio.StreamReader()
            return asyncio.StreamReaderProtocol(reader, connected)
        await loop.start_serving_pipe(protocol, address)
        ready.set()
        while not stopped.is_set():
            await asyncio.sleep(0.2)
    windows_events.PipeServer = Pipes
    asyncio.run(work())


async def bridge(reader, writer, other_reader, other_writer) -> None:
    async def copy(source, sink) -> None:
        while data := await source.read(65536):
            sink.write(data)
            await sink.drain()
    ways = [asyncio.ensure_future(copy(reader, other_writer)), asyncio.ensure_future(copy(other_reader, writer))]
    try:
        await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
        try:
            await asyncio.wait_for(writer.drain(), 5)
        except (OSError, TimeoutError):
            pass
    finally:
        for way in ways:
            way.cancel()
        await asyncio.gather(*ways, return_exceptions=True)
        for end in (writer, other_writer):
            end.close()


def parent_process():
    """A handle of the app that started this. It must be older, or its number was given to another."""
    api = windows()
    process = good(api.OpenProcess(0x101000, False, os.getppid()), "the app that started this is gone")

    def born(which) -> int:
        times = [ctypes.c_uint64() for _ in range(4)]
        good(api.GetProcessTimes(which, *map(ctypes.byref, times)), "start time")
        return times[0].value
    if born(process) > born(api.GetCurrentProcess()):
        raise Refused("the app that started this is gone")
    return process


def own_streams() -> list:
    """Inheritable copies of this program's three streams."""
    import msvcrt
    api, copies = windows(), []
    for number, mode in ((0, os.O_RDONLY), (1, os.O_WRONLY), (2, os.O_WRONLY)):
        try:
            source = msvcrt.get_osfhandle(number)
        except OSError:
            source = msvcrt.get_osfhandle(os.open("nul", mode))
        copy = api.handle()
        good(api.DuplicateHandle(api.GetCurrentProcess(), source, api.GetCurrentProcess(), ctypes.byref(copy), 0, True, 2), "streams")
        copies.append(copy)
    return copies


def launch(argv: list[str]) -> int:
    api, app, home = windows(), app_folder(), Path.home().resolve()
    inside, staging = inside_command(argv, app), staging_folder(home, app)
    parent = parent_process()
    prepare()  # the user may have signed in again since the app did this
    with Profile() as profile:
        token, session = restricted_token(profile.text)
        with one_at_a_time():
            icacls(staging, "/grant", f"*{profile.text}:(OI)(CI)M", f"*{session}:(OI)(CI)M")
        temporary = staging / TEMPORARY
        temporary.mkdir(exist_ok=True)
        job, stopped, ready = new_job(), threading.Event(), threading.Event()
        address = r"\\.\pipe\smoothcast-link-" + secrets.token_hex(16)
        access = f"D:P(A;;GA;;;{session})(A;;GA;;;{profile.text})S:(ML;;NW;;;LW)"
        threading.Thread(target=serve, args=(address, access, job, stopped, ready), daemon=True).start()
        try:
            if not ready.wait(15):
                raise Refused("the way to the internet did not open")
            # Windows itself reads the three folder names while it starts a container.
            environment = {name: os.environ[name] for name in ("SystemRoot", "USERPROFILE", "APPDATA", "LOCALAPPDATA")
                           if name in os.environ}
            environment.update(TEMP=str(temporary), TMP=str(temporary), PATH=str(system_folder()))
            process = start([sys.executable, "--inside", address, *inside], environment, staging, profile, token, job, own_streams())
            while api.WaitForSingleObject(process, 250) == 0x102:
                if api.WaitForSingleObject(parent, 0) == 0:
                    return REFUSED  # an app that is killed cannot stop its download
            code = api.dword()
            good(api.GetExitCodeProcess(process, ctypes.byref(code)), "result")
            return code.value
        finally:
            api.TerminateJobObject(job, 1)
            stopped.set()
            shutil.rmtree(temporary, ignore_errors=True)
            close_staging(staging, profile.text)


# ------------------------------------------------------------------------------- in the container
def relay(address: str) -> str:
    """Give the tool an ordinary proxy address; each connection to it becomes one of the pipe's."""
    made: list[int] = []
    ready = threading.Event()

    async def connected(reader, writer) -> None:
        loop, pipe_reader = asyncio.get_running_loop(), asyncio.StreamReader()
        try:
            transport, protocol = await loop.create_pipe_connection(lambda: asyncio.StreamReaderProtocol(pipe_reader), address)
        except OSError:
            writer.close()
            return
        await bridge(reader, writer, pipe_reader, asyncio.StreamWriter(transport, protocol, pipe_reader, loop))

    async def work() -> None:
        asyncio.get_running_loop().set_exception_handler(lambda *_: None)
        server = await asyncio.start_server(connected, "127.0.0.1", 0)
        made.append(server.sockets[0].getsockname()[1])
        ready.set()
        await server.serve_forever()
    threading.Thread(target=lambda: asyncio.run(work()), daemon=True).start()
    if not ready.wait(15):
        raise Refused("the relay did not start")
    return f"http://127.0.0.1:{made[0]}"


def inside(argv: list[str]) -> int:
    address, kind, *command = argv
    app, staging = app_folder(), Path.cwd()
    if kind == "--isolation-test":
        spec = json.loads(command[0])
        {"isolation": lambda: link_isolation_test.isolation(spec, hold=[sys.executable, "--hold"])}[spec["test"]]()
        return 0
    environment = tool_environment(app, staging, relay(address))
    # Windows refuses a container its "nul" device, so the streams come from outside.
    return subprocess.call(command, env=environment, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr,
                           creationflags=0x08000000)


def main(argv: list[str]) -> int:
    if argv[:1] == ["--hold"]:  # the test's detached child
        time.sleep(60)
        return 0
    try:
        if argv[:1] == ["--inside"]:
            return inside(argv[1:])
        ask_windows_for_folders()
        if argv == ["--prepare"]:
            prepare()
            return 0
        if not argv:
            print("usage: link-sandbox TOOL ARGV...", file=sys.stderr)
            return REFUSED
        return launch(argv)
    except (Refused, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"link-sandbox: {type(exc).__name__}: {exc}", file=sys.stderr)
        return REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
