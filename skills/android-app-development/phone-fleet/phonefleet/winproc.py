"""Windows processes, their CPUs, and how busy the PC is. Win32 calls through ctypes; the standard library only.

A process is always a number AND its start time (contracts.ProcessId), because Windows reuses numbers.
"""
from __future__ import annotations

import base64
import ctypes
import json
import msvcrt
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes as w
from dataclasses import dataclass
from pathlib import Path

from .contracts import FleetError, ProcessId

WAKE_EVENT = "winsys-qt::sWakeEvent"    # all headless emulators in this Windows session share it
PRIORITIES = {"Idle": 0x40, "BelowNormal": 0x4000, "Normal": 0x20}

_TERMINATE, _SET_INFORMATION, _QUERY_LIMITED, _SYNCHRONIZE = 0x1, 0x200, 0x1000, 0x100000
_EVENT_MODIFY_STATE = 0x2
_WAIT_OBJECT_0, _WAIT_TIMEOUT = 0, 0x102
_ACCESS_DENIED, _FILE_NOT_FOUND = 5, 2
_CREATE_SUSPENDED, _DETACHED_PROCESS, _CREATE_UNICODE_ENVIRONMENT = 0x4, 0x8, 0x400
_CREATE_NO_WINDOW, _CREATE_BREAKAWAY_FROM_JOB = 0x08000000, 0x01000000
_LENGTH_MISMATCH = 0xC0000004
_LAUNCH_TIMEOUT_S = 90.0                # Python alone can take many seconds to start when builds use every CPU


# --- Win32 ----------------------------------------------------------------------------------------

class _StartupInfo(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR),
                ("dwX", w.DWORD), ("dwY", w.DWORD), ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
                ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
                ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE)]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE), ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("dwLength", w.DWORD), ("dwMemoryLoad", w.DWORD)] + [(n, ctypes.c_ulonglong) for n in (
        "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile", "ullTotalVirtual", "ullAvailVirtual",
        "ullAvailExtendedVirtual")]


class _UnicodeString(ctypes.Structure):
    _fields_ = [("Length", w.USHORT), ("MaximumLength", w.USHORT), ("Buffer", ctypes.c_void_p)]


class _PageFile(ctypes.Structure):              # SYSTEM_PAGEFILE_INFORMATION_EX; sizes in pages of 4 KB
    _fields_ = [("NextEntryOffset", w.ULONG), ("TotalSize", w.ULONG), ("TotalInUse", w.ULONG), ("PeakUsage", w.ULONG),
                ("PageFileName", _UnicodeString), ("MinimumSize", w.ULONG), ("MaximumSize", w.ULONG)]


class _SystemProcess(ctypes.Structure):         # SYSTEM_PROCESS_INFORMATION, as far as it is used
    _fields_ = [("NextEntryOffset", w.ULONG), ("NumberOfThreads", w.ULONG), ("WorkingSetPrivateSize", ctypes.c_longlong),
                ("HardFaultCount", w.ULONG), ("NumberOfThreadsHighWatermark", w.ULONG), ("CycleTime", ctypes.c_ulonglong),
                ("CreateTime", ctypes.c_longlong), ("UserTime", ctypes.c_longlong), ("KernelTime", ctypes.c_longlong),
                ("ImageName", _UnicodeString), ("BasePriority", w.LONG), ("UniqueProcessId", ctypes.c_size_t),
                ("InheritedFromUniqueProcessId", ctypes.c_size_t)]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")


def declare(dll, name, restype, *argtypes):
    function = getattr(dll, name)
    function.restype, function.argtypes = restype, list(argtypes)
    return function


_P = ctypes.POINTER
_OpenProcess = declare(_kernel32, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_CloseHandle = declare(_kernel32, "CloseHandle", w.BOOL, w.HANDLE)
_GetProcessTimes = declare(_kernel32, "GetProcessTimes", w.BOOL, w.HANDLE, _P(w.FILETIME), _P(w.FILETIME), _P(w.FILETIME), _P(w.FILETIME))
_WaitForSingleObject = declare(_kernel32, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
_TerminateProcess = declare(_kernel32, "TerminateProcess", w.BOOL, w.HANDLE, w.UINT)
_GetProcessAffinityMask = declare(_kernel32, "GetProcessAffinityMask", w.BOOL, w.HANDLE, _P(ctypes.c_size_t), _P(ctypes.c_size_t))
_SetProcessAffinityMask = declare(_kernel32, "SetProcessAffinityMask", w.BOOL, w.HANDLE, ctypes.c_size_t)
_GetPriorityClass = declare(_kernel32, "GetPriorityClass", w.DWORD, w.HANDLE)
_SetPriorityClass = declare(_kernel32, "SetPriorityClass", w.BOOL, w.HANDLE, w.DWORD)
_IsProcessInJob = declare(_kernel32, "IsProcessInJob", w.BOOL, w.HANDLE, w.HANDLE, _P(w.BOOL))
_CreateProcess = declare(_kernel32, "CreateProcessW", w.BOOL, w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, w.BOOL,
                         w.DWORD, ctypes.c_void_p, w.LPCWSTR, _P(_StartupInfo), _P(_ProcessInformation))
_ResumeThread = declare(_kernel32, "ResumeThread", w.DWORD, w.HANDLE)
_GlobalMemoryStatusEx = declare(_kernel32, "GlobalMemoryStatusEx", w.BOOL, _P(_MemoryStatus))
_GetSystemTimes = declare(_kernel32, "GetSystemTimes", w.BOOL, _P(w.FILETIME), _P(w.FILETIME), _P(w.FILETIME))
_OpenEvent = declare(_kernel32, "OpenEventW", w.HANDLE, w.DWORD, w.BOOL, w.LPCWSTR)
_ResetEvent = declare(_kernel32, "ResetEvent", w.BOOL, w.HANDLE)
_NtQueryInformationProcess = declare(_ntdll, "NtQueryInformationProcess", w.ULONG, w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.ULONG, _P(w.ULONG))
_NtQuerySystemInformation = declare(_ntdll, "NtQuerySystemInformation", w.ULONG, ctypes.c_int, ctypes.c_void_p, w.ULONG, _P(w.ULONG))


def _why() -> str:
    code = ctypes.get_last_error()
    return f"{ctypes.FormatError(code).strip()} (Windows error {code})"


def _ticks(t: w.FILETIME) -> int:
    return (t.dwHighDateTime << 32) | t.dwLowDateTime


class _Handle:
    """An open process, closed at the end of the block. Falsy when it could not be opened."""

    def __init__(self, pid: int, access: int):
        self.value = _OpenProcess(access, False, pid) if 0 < pid <= 0xFFFFFFFF else None
        self.error = 0 if self.value else ctypes.get_last_error()

    def __bool__(self) -> bool:
        return bool(self.value)

    def __enter__(self) -> "_Handle":
        return self

    def __exit__(self, *_) -> None:
        if self.value:
            _CloseHandle(self.value)
            self.value = None


def _started(handle) -> int:
    times = [w.FILETIME() for _ in range(4)]
    if not _GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
        raise FleetError(f"Windows did not say when a process started: {_why()}")
    return _ticks(times[0])


# --- Which process --------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Row:
    id: ProcessId
    parent: int
    name: str


def _snapshot() -> dict[int, _Row]:
    """Every process on the PC in one call, elevated ones included."""
    size = 1 << 20
    while True:
        buffer, needed = ctypes.create_string_buffer(size), w.ULONG()
        status = _NtQuerySystemInformation(5, buffer, size, ctypes.byref(needed))
        if status == _LENGTH_MISMATCH:
            size = max(size * 2, needed.value + (1 << 16))
            continue
        if status:
            raise FleetError(f"Windows did not list its processes (status 0x{status:X}).")
        break
    rows, offset = {}, 0
    while True:
        p = _SystemProcess.from_buffer(buffer, offset)
        name = ctypes.wstring_at(p.ImageName.Buffer, p.ImageName.Length // 2) if p.ImageName.Buffer else ""
        rows[p.UniqueProcessId] = _Row(ProcessId(p.UniqueProcessId, p.CreateTime), p.InheritedFromUniqueProcessId, name)
        if not p.NextEntryOffset:
            return rows
        offset += p.NextEntryOffset


def identity(pid: int) -> ProcessId | None:
    """The process with this number now, or None when it is gone."""
    with _Handle(pid, _QUERY_LIMITED | _SYNCHRONIZE) as h:
        if h:
            # An ended process can still be opened while anyone holds a handle to it.
            return ProcessId(pid, _started(h.value)) if _WaitForSingleObject(h.value, 0) == _WAIT_TIMEOUT else None
        if h.error != _ACCESS_DENIED:
            return None
    row = _snapshot().get(pid)      # it exists, but may not be opened
    return row.id if row else None


def is_running(process: ProcessId) -> bool:
    return identity(process.pid) == process


def command_line(pid: int) -> str:
    """Empty when it has ended or may not be read."""
    with _Handle(pid, _QUERY_LIMITED) as h:
        if not h:
            return ""
        size = w.ULONG(4096)
        for _ in range(3):
            buffer = ctypes.create_string_buffer(size.value)
            status = _NtQueryInformationProcess(h.value, 60, buffer, len(buffer), ctypes.byref(size))
            if status == 0:
                text = _UnicodeString.from_buffer(buffer)
                return ctypes.wstring_at(text.Buffer, text.Length // 2) if text.Buffer else ""
            if status != _LENGTH_MISMATCH:
                return ""
    return ""


def processes(name_prefix: str) -> list[tuple[ProcessId, str]]:
    """Running programs whose file name starts like this, with their command lines."""
    prefix = name_prefix.lower()
    return [(r.id, command_line(r.id.pid)) for r in _snapshot().values() if r.name.lower().startswith(prefix)]


def family(process: ProcessId) -> list[tuple[ProcessId, str]]:
    """The process, if it runs, and everything it started, with program names. Parents come before their children.

    Works when the process itself has ended: its children keep its number as their parent's.
    """
    rows = _snapshot()
    found = [(process, rows[process.pid].name)] if process.pid in rows and rows[process.pid].id == process else []
    todo, seen = [process], {process.pid}
    while todo:
        parent = todo.pop(0)
        now = rows.get(parent.pid)
        # A child is younger than its parent. If the number has a new owner, only what is older than that owner is ours.
        until = now.id.started if now and now.id != parent else None
        for r in rows.values():
            if r.parent == parent.pid and r.id.pid not in seen and r.id.started >= parent.started and (until is None or r.id.started < until):
                seen.add(r.id.pid)
                found.append((r.id, r.name))
                todo.append(r.id)
    return found


def descendants(process: ProcessId) -> list[tuple[ProcessId, str]]:
    """Everything it started, and what those started, with command lines. Not the process itself."""
    return [(p, command_line(p.pid)) for p, _ in family(process) if p != process]


def ancestors(pid: int) -> list[tuple[ProcessId, str]]:
    """The process itself, its parent, and so on up, with program names. Ends where a parent has gone."""
    rows, found = _snapshot(), []
    row = rows.get(pid)
    while row and row.id.pid and row.id not in (p for p, _ in found):
        found.append((row.id, row.name))
        above = rows.get(row.parent)
        row = above if above and above.id.started <= row.id.started else None
    return found


def end(process: ProcessId, wait_s: float = 10.0) -> bool:
    """Ends that one process. False when it had already gone, or its number now belongs to another."""
    with _Handle(process.pid, _TERMINATE | _QUERY_LIMITED | _SYNCHRONIZE) as h:
        if not h:
            if h.error == _ACCESS_DENIED and is_running(process):
                raise FleetError(f"Windows does not allow ending process {process.pid}. It may run as administrator.")
            return False
        # Checked on the handle that is used to end it, so the number cannot change hands in between.
        if _started(h.value) != process.started or _WaitForSingleObject(h.value, 0) == _WAIT_OBJECT_0:
            return False
        ok, why = _TerminateProcess(h.value, 1), _why()
        if _WaitForSingleObject(h.value, int(wait_s * 1000) if ok else 1000) != _WAIT_OBJECT_0:
            raise FleetError(f"Process {process.pid} did not end" + (f" in {wait_s:g} seconds." if ok else f": {why}"))
        return True


# --- CPUs and priority ----------------------------------------------------------------------------

def parse_cpus(text: str) -> int:
    """"8-15,20" as a mask."""
    cpus: set[int] = set()
    for part in text.split(","):
        m = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", part)
        first, last = (int(m[1]), int(m[2] or m[1])) if m else (1, 0)
        if last < first or last > 63:
            raise FleetError(f"Cannot read the CPU list '{text}'. Write it like 8-23.")
        cpus.update(range(first, last + 1))
    return sum(1 << c for c in cpus)


def format_cpus(mask: int) -> str:
    runs: list[list[int]] = []
    for c in (c for c in range(64) if mask >> c & 1):
        if runs and runs[-1][1] == c - 1:
            runs[-1][1] = c
        else:
            runs.append([c, c])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def _check_priority(priority: str) -> None:
    if priority not in PRIORITIES:
        raise FleetError(f"Unknown priority '{priority}'. Use one of: {', '.join(PRIORITIES)}.")


def _read(handle) -> tuple[str, str]:
    mine, system = ctypes.c_size_t(), ctypes.c_size_t()
    if not _GetProcessAffinityMask(handle, ctypes.byref(mine), ctypes.byref(system)):
        raise FleetError(f"Windows did not say which CPUs a process uses: {_why()}")
    value = _GetPriorityClass(handle)
    if not value:
        raise FleetError(f"Windows did not say which priority a process has: {_why()}")
    return format_cpus(mine.value), next((n for n, v in PRIORITIES.items() if v == value), f"0x{value:X}")


def _apply(handle, pid: int, cpus: str, priority: str) -> None:
    _check_priority(priority)
    mask = parse_cpus(cpus) if cpus else None
    if mask is not None and not _SetProcessAffinityMask(handle, mask):
        raise FleetError(f"Process {pid} could not be put on CPUs {cpus}: {_why()}")
    if not _SetPriorityClass(handle, PRIORITIES[priority]):
        raise FleetError(f"Process {pid} could not be given priority {priority}: {_why()}")
    now_cpus, now_priority = _read(handle)
    if (mask is not None and now_cpus != format_cpus(mask)) or now_priority != priority:
        raise FleetError(f"The setting did not take: process {pid} runs on CPUs {now_cpus} at {now_priority}, "
                         f"instead of CPUs {cpus or 'as before'} at {priority}.")


def set_policy(pid: int, cpus: str, priority: str) -> None:
    """Sets both and reads them back. FleetError when they did not take."""
    if not cpus:
        raise FleetError("No CPUs given. Write them like 8-23.")
    with _Handle(pid, _SET_INFORMATION | _QUERY_LIMITED) as h:
        if not h:
            raise FleetError(f"Process {pid} has ended or cannot be changed.")
        _apply(h.value, pid, cpus, priority)


def read_policy(pid: int) -> tuple[str, str]:
    """("8-23", "BelowNormal"), as Windows reports it."""
    with _Handle(pid, _QUERY_LIMITED) as h:
        if not h:
            raise FleetError(f"Process {pid} has ended or cannot be read.")
        return _read(h.value)


# --- Starting a process that outlives its caller --------------------------------------------------
#
# What was found here on 2026-12-27: a command run by Claude's Bash tool is in a Windows job object with everything else the
# app started (530 processes). Its children join it, and asking to leave (CREATE_BREAKAWAY_FROM_JOB) is refused. Whoever ends
# that job ends them all. Commands run by its PowerShell tool are in no job. A process made by Windows' management service
# (WMI, Win32_Process.Create) is in no job either way, in the same Windows session, and is not our child.
#
# So a small launcher is started first: directly if that leaves the job, else through WMI. It checks that it is in no job,
# starts the real process, and exits, so ending the caller's process tree does not reach that process.

def in_job(pid: int) -> bool:
    with _Handle(pid, _QUERY_LIMITED) as h:
        answer = w.BOOL()
        if not h or not _IsProcessInJob(h.value, None, ctypes.byref(answer)):
            raise FleetError(f"Cannot tell whether process {pid} belongs to a Windows job.")
        return bool(answer.value)


def _still_in_job(process: ProcessId) -> bool:
    try:
        return in_job(process.pid)
    except FleetError:
        if is_running(process):
            raise
        return False        # a short program that has already ended is no failure


def spawn_detached(args, env, log: Path, cpus: str, priority: str = "BelowNormal") -> ProcessId:
    """Starts a program with no window that lives on when the caller, its session or the Claude app ends.

    env is the whole environment (None: this one). Output is added to log, and log's folder is the program's current folder.
    It is on its CPUs and at its priority before its first instruction, or it is ended and FleetError is raised.
    cpus "" leaves the CPUs alone: only for the manager itself, never for a phone.
    """
    args = [str(a) for a in args]
    program = shutil.which(args[0])
    if not program:
        raise FleetError(f"There is no program {args[0]}.")
    if cpus:
        parse_cpus(cpus)
    _check_priority(priority)
    log = Path(log).absolute()
    log.parent.mkdir(parents=True, exist_ok=True)
    request = {"args": [os.path.abspath(program), *args[1:]], "env": dict(os.environ if env is None else env), "log": str(log),
               "cpus": cpus, "priority": priority}
    reasons = []
    for start in (_launcher_directly, _launcher_by_wmi):
        answer = _launch(start, request)
        if "started" in answer:
            process = ProcessId(answer["pid"], answer["started"])
            if _still_in_job(process):
                end(process)
                raise FleetError(f"{args[0]} was started inside a Windows job and could end with the caller, so it was ended.")
            return process
        if "error" in answer:
            raise FleetError(f"Could not start {args[0]}: {answer['error']}")
        reasons.append(answer["stuck"])
    raise FleetError(f"Could not start {args[0]} so that it outlives this session: {'; '.join(reasons)}.")


def _launch(start, request: dict) -> dict:
    """The new process, or {"error"} from starting it, or {"stuck"} when this way does not leave the job."""
    folder = Path(tempfile.mkdtemp(prefix="phone-fleet-"))      # only this user can read it: the environment may hold keys
    try:
        (folder / "request.json").write_text(json.dumps(request), "ascii")
        # Not a virtual environment's python.exe: that one puts its child in a job of its own.
        python = getattr(sys, "_base_executable", None) or sys.executable
        code = "import sys; sys.path.insert(0, sys.argv[1]); from phonefleet.winproc import _launcher; _launcher(sys.argv[2])"
        launcher = start([python, "-I", "-c", code, str(Path(__file__).resolve().parent.parent), str(folder)])
        if isinstance(launcher, str):
            return {"stuck": launcher}
        deadline = time.monotonic() + _LAUNCH_TIMEOUT_S
        while True:
            alive = is_running(launcher)        # looked at before the answer, so an answer given while ending is not missed
            answer = _read_json(folder / "answer.json")
            if answer:
                return answer
            if not alive or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        end(launcher)
        half = _read_json(folder / "child.json")        # made, but perhaps never let go
        if half:
            end(ProcessId(half["pid"], half["started"]))
        return {"error": f"the launcher took over {_LAUNCH_TIMEOUT_S:g} seconds" if alive else "the launcher ended without an answer"}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path: Path, value: dict) -> None:
    part = path.with_suffix(".part")
    part.write_text(json.dumps(value), "ascii")
    os.replace(part, path)


def _launcher_directly(command: list[str]) -> ProcessId | str:
    try:
        p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             cwd=tempfile.gettempdir(), creationflags=_CREATE_BREAKAWAY_FROM_JOB | _CREATE_NO_WINDOW)
    except OSError as e:
        return f"this session's Windows job does not let a process leave ({e.strerror or e})"
    started = _started(int(p._handle))
    p.returncode = 0        # it is not waited for, so Python must not warn about it
    return ProcessId(p.pid, started)


def _launcher_by_wmi(command: list[str]) -> ProcessId | str:
    # The command goes through the environment, so nothing in it can be taken for PowerShell.
    script = ("$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; try { "
              "$s = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property "
              f"@{{ShowWindow=[uint16]0; CreateFlags=[uint32]{_DETACHED_PROCESS}}}; "
              "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
              "@{CommandLine=$env:PHONE_FLEET_LAUNCH; ProcessStartupInformation=$s}; "
              "\"$($r.ReturnValue) $($r.ProcessId)\" } catch { \"failed $($_.Exception.Message)\" }")
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    before = time.time()
    try:
        out = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand",
                              base64.b64encode(script.encode("utf-16-le")).decode()],
                             env={**os.environ, "PHONE_FLEET_LAUNCH": subprocess.list2cmdline(command)}, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, errors="replace", timeout=_LAUNCH_TIMEOUT_S,
                             creationflags=_CREATE_NO_WINDOW).stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"Windows' management service (WMI) could not be asked: {e}"
    m = re.fullmatch(r"0 (\d+)", out)
    if not m:
        return f"Windows' management service (WMI) did not start it: {out or 'no answer'}"
    now = identity(int(m[1]))
    if now and now.started >= int((before + 11644473600 - 2) * 10_000_000):
        return now
    return ProcessId(int(m[1]), 0)      # it has ended already; its answer is in the folder


def _launcher(folder: str) -> None:
    """Runs in the launcher process."""
    here = Path(folder)
    request = json.loads((here / "request.json").read_text("ascii"))
    (here / "request.json").unlink()
    if in_job(os.getpid()):
        answer = {"stuck": "the launcher was still inside a Windows job"}
    else:
        try:
            process = _create(request["args"], request["env"], request["log"], request["cpus"], request["priority"],
                              lambda p: _write_json(here / "child.json", {"pid": p.pid, "started": p.started}))
            answer = {"pid": process.pid, "started": process.started}
        except Exception as e:
            answer = {"error": str(e)}
    _write_json(here / "answer.json", answer)


def _create(args: list[str], env: dict, log: str, cpus: str, priority: str, made=lambda process: None) -> ProcessId:
    """Makes the process stopped, sets its CPUs and priority, reads them back, and only then lets it run."""
    block = ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda i: i[0].upper())) + "\0")
    info, new = _StartupInfo(), _ProcessInformation()
    with open(log, "ab") as out, open(os.devnull, "rb") as nothing:
        info.cb, info.dwFlags = ctypes.sizeof(info), 0x100     # STARTF_USESTDHANDLES
        info.hStdInput = msvcrt.get_osfhandle(nothing.fileno())
        info.hStdOutput = info.hStdError = msvcrt.get_osfhandle(out.fileno())
        for handle in (info.hStdInput, info.hStdOutput):
            os.set_handle_inheritable(handle, True)
        if not _CreateProcess(None, ctypes.create_unicode_buffer(subprocess.list2cmdline(args)), None, None, True,
                              _CREATE_SUSPENDED | _CREATE_NO_WINDOW | _CREATE_UNICODE_ENVIRONMENT | PRIORITIES[priority], block,
                              str(Path(log).parent), ctypes.byref(info), ctypes.byref(new)):
            raise FleetError(_why())
    try:
        process = ProcessId(new.dwProcessId, _started(new.hProcess))
        made(process)
        _apply(new.hProcess, process.pid, cpus, priority)
        if _ResumeThread(new.hThread) == 0xFFFFFFFF:
            raise FleetError(f"it could not be let go: {_why()}")
        return process
    except BaseException:
        _TerminateProcess(new.hProcess, 1)
        raise
    finally:
        _CloseHandle(new.hThread)
        _CloseHandle(new.hProcess)


# --- The PC ---------------------------------------------------------------------------------------

DISK_KEPT_GB = 50                       # the page file is not counted on to grow into the last of the disk


def _page_files() -> list[tuple[str, float, float]]:
    """(path, size now, largest size) in GB of each page file. Empty when Windows does not say."""
    buffer, files, at = ctypes.create_string_buffer(65536), [], 0
    if _NtQuerySystemInformation(144, buffer, len(buffer), None):       # SystemPageFileInformationEx
        return []
    while True:
        one = _PageFile.from_buffer(buffer, at)
        if one.TotalSize:
            path = ctypes.wstring_at(one.PageFileName.Buffer, one.PageFileName.Length // 2).removeprefix("\\??\\")
            files.append((path, one.TotalSize * 4096 / 2**30, one.MaximumSize * 4096 / 2**30))
        if not one.NextEntryOffset:
            return files
        at += one.NextEntryOffset


def _page_file_growth_gb() -> float:
    """How much more Windows can promise by growing its page files, as far as their limits and the disk allow. What cannot
    be read counts as nothing."""
    growth = 0.0
    for path, size, largest in _page_files():
        try:
            disk = shutil.disk_usage(os.path.splitdrive(path)[0] + "\\").free / 2**30 - DISK_KEPT_GB
        except OSError:
            continue
        growth += max(0.0, min(largest - size, disk))
    return growth


def free_gb() -> float:
    """What Windows can still promise programs: free memory and the page file together, with what the page file can still
    grow. Windows decides what stays in memory and what goes to disk. When this runs out, programs fail
    to get memory and crash, games too."""
    status = _MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    if not _GlobalMemoryStatusEx(ctypes.byref(status)):
        raise FleetError(f"Windows did not say how much memory is free: {_why()}")
    return status.ullAvailPageFile / 2**30 + _page_file_growth_gb()


def total_gb() -> float:
    status = _MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    if not _GlobalMemoryStatusEx(ctypes.byref(status)):
        raise FleetError(f"Windows did not say how much memory there is: {_why()}")
    return status.ullTotalPhys / 2**30


def _system_times() -> tuple[int, int]:
    """(idle, total) since Windows started, over all CPUs."""
    idle, kernel, user = w.FILETIME(), w.FILETIME(), w.FILETIME()
    if not _GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        raise FleetError(f"Windows did not say how busy it is: {_why()}")
    return _ticks(idle), _ticks(kernel) + _ticks(user)      # kernel time includes idle time


class CpuMeter:
    """How busy the whole PC was since the last sample, 0 to 100."""

    def __init__(self):
        self._last, self._value = _system_times(), 0.0

    def sample(self) -> float:
        now = _system_times()
        idle, total = now[0] - self._last[0], now[1] - self._last[1]
        if total > 0:
            self._last, self._value = now, min(100.0, max(0.0, 100.0 * (total - idle) / total))
        return self._value


def reset_wake_event(name: str = WAKE_EVENT) -> str:
    """After a headless emulator has gone: without this, each of the others uses a full core while idle.

    "none" (no headless emulator is open), "clear", "reset", or "failed: <why>". Never raises: the stop itself has worked.
    """
    handle = _OpenEvent(_SYNCHRONIZE | _EVENT_MODIFY_STATE, False, name)
    if not handle:
        return "none" if ctypes.get_last_error() == _FILE_NOT_FOUND else f"failed: {_why()}"
    try:
        if _WaitForSingleObject(handle, 0) != _WAIT_OBJECT_0:
            return "clear"
        return "reset" if _ResetEvent(handle) else f"failed: {_why()}"
    finally:
        _CloseHandle(handle)
