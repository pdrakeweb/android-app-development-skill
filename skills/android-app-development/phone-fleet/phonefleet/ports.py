"""A free pair of ports for an emulator, held so that nobody else takes it before the emulator has it."""
from __future__ import annotations

import ctypes
import re
import socket
from ctypes import wintypes as w
from pathlib import Path

from . import winproc
from .contracts import FleetError

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_iphlpapi = ctypes.WinDLL("iphlpapi")
_CreateFile = winproc.declare(_kernel32, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE)
_CloseHandle = winproc.declare(_kernel32, "CloseHandle", w.BOOL, w.HANDLE)
_GetExtendedTcpTable = winproc.declare(_iphlpapi, "GetExtendedTcpTable", w.DWORD, ctypes.c_void_p, ctypes.POINTER(w.DWORD), w.BOOL,
                                       w.ULONG, ctypes.c_int, w.ULONG)
_INVALID = ctypes.c_void_p(-1).value
_READ_WRITE, _SHARED_WITH_NOBODY, _OPEN_ALWAYS, _DELETE_ON_CLOSE = 0xC0000000, 0, 4, 0x04000000
_SOMEONE_HAS_IT = (5, 32, 303)      # access denied (also while it is being deleted), sharing violation, delete pending
_TOO_SMALL = 122


def default_folder() -> Path:
    return Path.home() / ".android" / "emulator-owners"


class PortClaim:
    """port-N.claim, open so that nobody else can open it. Windows deletes it when this process ends, however it ends.
    Some projects' own scripts claim in the same way, so each respects the other's."""

    def __init__(self, port: int, handle: int):
        self.port, self._handle = port, handle

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle:
            _CloseHandle(handle)

    def __enter__(self) -> "PortClaim":
        return self

    def __exit__(self, *_) -> None:
        self.release()


def _take(port: int, folder: Path) -> PortClaim | None:
    path = folder / f"port-{port}.claim"
    handle = _CreateFile(str(path), _READ_WRITE, _SHARED_WITH_NOBODY, None, _OPEN_ALWAYS, _DELETE_ON_CLOSE, None)
    if handle != _INVALID:
        return PortClaim(port, handle)
    code = ctypes.get_last_error()
    if code in _SOMEONE_HAS_IT:
        return None
    raise FleetError(f"Cannot claim a port with {path}: {ctypes.FormatError(code).strip()}")


def listening() -> set[int]:
    """Every TCP port that any program on this PC listens on."""
    ports = set()
    for kind, row, at in ((socket.AF_INET, 24, 8), (socket.AF_INET6, 56, 20)):
        size, status = w.DWORD(1 << 16), _TOO_SMALL
        for _ in range(5):
            size.value += 4096          # the table can grow between two calls
            table = ctypes.create_string_buffer(size.value)
            status = _GetExtendedTcpTable(table, ctypes.byref(size), False, kind, 3, 0)      # 3: listeners
            if status != _TOO_SMALL:
                break
        if status:
            raise FleetError(f"Windows did not list the ports in use: {ctypes.FormatError(status).strip()}")
        raw = table.raw
        for i in range(int.from_bytes(raw[:4], "little")):
            start = 4 + i * row + at
            ports.add(int.from_bytes(raw[start:start + 2], "big"))
    return ports


def _promised() -> set[int]:
    """Ports on the command lines of emulators, which may not be listening yet."""
    lines = [line for name in ("qemu-system", "emulator") for _, line in winproc.processes(name)]
    return {int(p) for line in lines for m in re.findall(r"\s-ports?\s+\"?(\d+)(?:,(\d+))?", line) for p in m if p}


def _in_use(port: int) -> bool:
    return bool({port, port + 1} & (listening() | _promised())) or not (_can_bind(port) and _can_bind(port + 1))


def _can_bind(port: int) -> bool:
    for kind, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(kind, socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)     # else Windows can share a port in use
                s.bind((address, port))
        except OSError as e:
            if kind == socket.AF_INET6 and e.winerror in (10047, 10049):      # this PC has no IPv6
                continue
            return False
    return True


def claim(low: int, high: int, folder: Path | None = None) -> PortClaim:
    """The first even port from low to high that is free, together with the next one, and that nobody else has claimed.
    Hold it until the emulator answers on the port, then release it."""
    folder = Path(folder) if folder else default_folder()
    folder.mkdir(parents=True, exist_ok=True)
    for port in range(low + low % 2, high + 1, 2):
        held = _take(port, folder)
        if not held:
            continue
        # Looked at while the claim is held: before that, someone else could still start a phone here.
        try:
            if not _in_use(port):
                return held
        except BaseException:
            held.release()
            raise
        held.release()
    raise FleetError(f"No free pair of ports from {low} to {high}. See what uses them, or widen 'ports' in config.toml.")
