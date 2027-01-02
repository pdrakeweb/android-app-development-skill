"""The SDK's adb, talking only to the fleet's own server.

- One server per Adb. With usb=None it holds emulators only: it starts with --one-device and a value that matches no phone, so a
  phone someone plugs in stays with whoever had it. With a serial number it holds that one USB phone.
- The server is ours if the process that listens on the port was started with exactly our arguments. Another one is refused.
- The phone failing a command (CommandFailed) is not the phone or the connection being lost (PhoneLost, a FleetError).
- A USB serial number never appears in an error.
"""
from __future__ import annotations

import ctypes
import os
import re
import secrets
import socket
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Mapping

from .contracts import FleetError, ProcessId

SHARED_PORT = 5037              # everyone else's server
MAX_SCAN_PORT = "5553"          # below the first emulator port, so our server looks for nobody's emulators
NO_USB_PHONE = "fleet-emulators-only"       # --one-device with a serial number that no phone has
VERBS = frozenset({"shell", "exec-out", "install", "uninstall", "push", "pull", "logcat", "emu", "get-state", "forward", "reverse"})
_EMULATOR = re.compile(r"emulator-\d+")
_LOST = re.compile(
    r"device '[^']*' not found|device not found|device offline|device still (?:authorizing|connecting)|device unauthorized|no devices"
    r"|cannot connect to daemon|protocol fault|error: closed|connection reset|failed to read (?:response from server|transport id)"
    r"|failed to get feature set|could not connect to TCP port|daemon not running", re.I)
_NOT_SENT = re.compile(r"cannot connect to daemon", re.I)     # the command never reached the server, so it did nothing yet
_DROP = ("ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_ADDRESS", "ADB_TRACE", "ANDROID_SERIAL", "ANDROID_LOG_TAGS")   # the first two would
# override the port; the others change what is printed or which phone is meant


class PhoneLost(FleetError):
    """The phone, its connection or the adb server is gone, or did not answer in time. Never a test's fault."""


class CommandFailed(Exception):
    """The phone answered, and the command failed there."""

    def __init__(self, message: str, code: int, output: str):
        super().__init__(message)
        self.code = code
        self.output = output


def _run_process(args: list[str], env: Mapping[str, str], timeout: float) -> tuple[int, str, str]:
    """Exit code, output, errors. Files instead of pipes: a pipe can be held open by a process that outlives this one."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        p = subprocess.Popen(args, env=dict(env), stdin=subprocess.DEVNULL, stdout=out, stderr=err, close_fds=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            code = p.wait(timeout)
        except BaseException:
            p.kill()            # only the adb client started just above
            p.wait(10)
            raise
        texts = []
        for f in (out, err):
            f.seek(0)
            texts.append(f.read().decode("utf-8", "replace").replace("\r\n", "\n"))
        return code, texts[0], texts[1]


def _exchange(port: int, request: str, timeout: float, reply: bool = True) -> str | None:
    """One request to the adb server on this PC. None when nothing listens there."""
    data = request.encode()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout) as s:
            s.settimeout(timeout)
            s.sendall(b"%04x" % len(data) + data)
            if not reply:
                return ""
            parts = []
            while True:
                part = s.recv(65536)
                if not part:
                    break
                parts.append(part)
    except ConnectionRefusedError:
        return None
    text = b"".join(parts).decode("utf-8", "replace")
    if not text.startswith("OKAY"):
        raise OSError(f"the adb server on port {port} did not accept the request")
    return text[8:]


def listening_pid(port: int) -> int | None:
    """The process that listens on this port of this PC (IPv4)."""
    table_of = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    size = ctypes.c_ulong(0)
    buffer = ctypes.create_string_buffer(0)
    for _ in range(5):          # the table can grow between two calls
        problem = table_of(buffer, ctypes.byref(size), False, socket.AF_INET, 3, 0)     # 3: listeners, with their process
        if problem == 0:
            break
        if problem != 122:      # 122: the buffer is too small
            raise OSError(f"Windows did not list the ports in use (error {problem})")
        size.value += 4096
        buffer = ctypes.create_string_buffer(size.value)
    else:
        raise OSError("Windows did not list the ports in use")
    count = struct.unpack_from("<I", buffer, 0)[0]
    for i in range(count):
        _state, _address, local, _far, _far_port, pid = struct.unpack_from("<6I", buffer, 4 + 24 * i)
        if socket.ntohs(local & 0xFFFF) == port:
            return pid
    return None


class Adb:
    def __init__(self, sdk: Path, server_port: int, usb: str | None = None, *, folder: Path | None = None,
                 run: Callable = _run_process, exchange: Callable = _exchange, listener: Callable = listening_pid,
                 winproc=None, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic, cpus: str = ""):
        if isinstance(server_port, bool) or not isinstance(server_port, int) or not 1024 <= server_port <= 65535:
            raise FleetError(f"{server_port!r} is not a port for the fleet's adb server. Correct adb_server_port in config.toml.")
        if server_port == SHARED_PORT:
            raise FleetError(f"Port {SHARED_PORT} is the adb server everyone shares. Choose another adb_server_port in config.toml.")
        if usb is not None and (not re.fullmatch(r"[A-Za-z0-9._:-]+", usb) or usb.startswith("-") or _EMULATOR.fullmatch(usb)):
            raise FleetError("That is not the serial number of a USB phone.")
        self.sdk = Path(sdk)
        self.exe = self.sdk / "platform-tools" / "adb.exe"
        self.server_port = server_port
        self._cpus = cpus               # "" for any
        self._usb = usb
        self._folder = folder
        self._run_process, self._exchange, self._listener = run, exchange, listener
        self._winproc_given = winproc
        self._sleep, self._clock = sleep, clock
        self._lock = threading.RLock()
        self._server: ProcessId | None = None       # the last one recognised as ours

    # ---- what others use ----

    def env(self, serial: str) -> dict[str, str]:
        return {"ANDROID_SERIAL": serial, "ANDROID_ADB_SERVER_PORT": str(self.server_port), "ADB_LOCAL_TRANSPORT_MAX_PORT": MAX_SCAN_PORT}

    def run(self, serial: str, *args: str, timeout: float) -> str:
        if args and args[0] == "shell" and len(args) > 1 and not args[1].startswith("-"):
            return self.shell(serial, " ".join(args[1:]), timeout)
        code, out, err = self._on_phone(serial, args, timeout)
        if code == 0 and not (args[0] == "emu" and _LOST.search(err)):
            return out
        said = (err.strip() or out.strip())[-500:]
        if args[0] == "get-state" or _LOST.search(err) or not self._answers(serial):
            raise PhoneLost(self._clean(f"{self._name(serial)} or its connection was lost during `adb {args[0]}`: {said or 'no answer'}", serial))
        raise CommandFailed(self._clean(f"`adb {args[0]}` failed on {self._name(serial)}: {said or f'code {code}'}", serial), code,
                            self._clean(out + err, serial))

    def shell(self, serial: str, command: str, timeout: float) -> str:
        """The command's output. The phone adds a line with the exit code at the end; without it the connection broke midway,
        whatever adb's own exit code says."""
        mark = f"fleet-end-{secrets.token_hex(8)}:"
        code, out, err = self._on_phone(serial, ("shell", f"({command}\n); echo; echo {mark}$?"), timeout)
        m = re.search(rf"\n{mark}(\d+)\n?\Z", "\n" + out)
        if not m:
            said = err.strip()[-300:]
            raise PhoneLost(self._clean(f"{self._name(serial)} or its connection was lost during a command: {said or 'the answer stopped short'}", serial))
        out = ("\n" + out)[1:m.start()] if m.start() else ""
        if int(m[1]) != 0:
            said = (err.strip() or out.strip())[-500:] or f"code {m[1]}"
            raise CommandFailed(self._clean(f"A command failed on {self._name(serial)}: {said}", serial), int(m[1]), self._clean(out + err, serial))
        return out

    def console(self, serial: str, *args: str, timeout: float) -> str:
        """A command to the emulator's own console, which works even when Android is not up. Needs no adb server."""
        code, out, err = self._on_phone(serial, ("emu", *args), timeout, server=False)
        lines = [line.strip() for line in out.splitlines()]
        lines = [line for line in lines if line and not line.startswith("Android Console:")]
        failed = [line for line in lines if line.startswith("KO")]
        if failed:
            raise CommandFailed(f"The console of {serial} refused `{' '.join(args)}`: {failed[0]}", code or 1, out)
        if code != 0 or not any(line == "OK" or line.startswith("OK:") for line in lines):
            raise PhoneLost(f"The console of {serial} did not answer `{' '.join(args)}`: {err.strip()[-300:] or 'no answer'}")
        return "\n".join(line for line in lines if line != "OK")

    def attach(self, console_port: int) -> None:
        """Tells our server about an emulator, as the emulator itself does when it starts. Needed when the server was started
        after the emulator, because our server looks for none by itself."""
        if console_port % 2 or not 5554 <= console_port <= 5682:
            raise FleetError(f"{console_port} is not an emulator's port.")
        self.ensure_server()
        self._ask(f"host:emulator:{console_port + 1}", reply=False)

    def devices(self) -> dict[str, str]:
        """Every phone our server knows, and its state. Holds serial numbers: not for a log."""
        self.ensure_server()
        return dict(line.split("\t", 1) for line in self._ask("host:devices").splitlines() if "\t" in line)

    def ensure_server(self) -> None:
        """Our server runs when this returns. It is started on its own, so it holds nobody's output and ends with nobody."""
        with self._lock:
            pid = self._listening()
            if pid is not None and self._known(pid):
                return
            if pid is None:
                pid = self._start_server()
            self._recognise(pid)
            self._same_version()
            self._clean_log()
            self._server = self._winproc.identity(pid)

    # ---- the server ----

    @property
    def _winproc(self):
        if self._winproc_given is None:
            from . import winproc
            self._winproc_given = winproc
        return self._winproc_given

    def _server_args(self) -> list[str]:
        return ["-P", str(self.server_port), "--one-device", self._usb or NO_USB_PHONE, "server", "nodaemon"]

    def _environment(self, extra: Mapping[str, str] = {}) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k.upper() not in _DROP}
        env.update({"ANDROID_ADB_SERVER_PORT": str(self.server_port), "ADB_LOCAL_TRANSPORT_MAX_PORT": MAX_SCAN_PORT}, **extra)
        return env

    def _listening(self) -> int | None:
        try:
            return self._listener(self.server_port)
        except OSError as error:
            raise FleetError(f"Could not find out who uses port {self.server_port}: {error}.") from None

    def _known(self, pid: int) -> bool:
        return self._server is not None and self._server.pid == pid and self._winproc.is_running(self._server)

    def _start_server(self) -> int:
        if not self.exe.is_file():
            raise FleetError(f"adb is missing: {self.exe}. Install the Android SDK platform tools, or correct sdk in config.toml.")
        # Our own values for these: no phone over Wi-Fi by itself, and no stop from a client of another version.
        env = self._environment({"ADB_MDNS_AUTO_CONNECT": "0", "ADB_REJECT_KILL_SERVER": "1"})
        if self._usb:
            env["ANDROID_LOG_TAGS"] = "*:s"         # adb's own messages name the phone
        problem = None
        try:
            started = self._winproc.spawn_detached([str(self.exe), *self._server_args()], env, self._log(), self._cpus, "Normal")
        except Exception as error:      # Windows' own message may hold the whole command line, serial number too
            problem = self._clean(f"The fleet's adb server could not be started: {error}")
        if problem:
            raise FleetError(problem)
        until = self._clock() + 30
        while self._clock() < until:
            pid = self._listening()
            if pid is not None:
                return pid
            if not self._winproc.is_running(started):
                raise FleetError(f"The fleet's adb server ended as soon as it started. Is port {self.server_port} in use?")
            self._sleep(0.2)
        raise FleetError(f"The fleet's adb server did not open port {self.server_port} within 30 seconds.")

    def _log(self) -> Path:
        folder = self._folder
        if folder is None:
            from . import settings
            folder = Path(settings.HOME) / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"adb-{self.server_port}.log"

    def _clean_log(self) -> None:
        """Empties the server's log if a USB serial number got into it after all."""
        log = self._log()
        if self._usb and log.is_file() and self._usb.lower().encode() in log.read_bytes().lower():
            log.write_bytes(b"")

    def _recognise(self, pid: int) -> None:
        """Ours only if it is the SDK's adb with exactly our arguments: one started another way may hold USB phones."""
        line = next((line for process, line in self._winproc.processes("adb") if process.pid == pid), None)
        ours = [os.path.normcase(str(self.exe)), *self._server_args()]
        words = [a or b for a, b in re.findall(r'"([^"]*)"|(\S+)', line or "")]
        if words:
            words[0] = os.path.normcase(words[0])
        if words != ours:
            raise FleetError(f"Port {self.server_port} is used by process {pid}, which is not the fleet's adb server"
                             f"{'' if self._usb is None else ' for this phone'}. It was not touched. "
                             f"Close that program, or choose another adb_server_port in config.toml.")

    def _same_version(self) -> None:
        """adb replaces a server of another version without asking, and every phone on it is lost. So look before using it."""
        code, out, _err = self._launch(["version"], 30)
        client = re.search(r"Android Debug Bridge version 1\.0\.(\d+)", out)
        server = self._ask("host:version")
        if code != 0 or not client or not re.fullmatch(r"[0-9a-fA-F]{4}", server.strip()):
            raise FleetError("The version of adb could not be read.")
        if int(client[1]) != int(server, 16):
            raise FleetError("adb was updated while the fleet's adb server was running. Return every phone, then end that server and start again.")

    def _ask(self, request: str, reply: bool = True) -> str:
        if self.server_port == SHARED_PORT:
            raise FleetError("The fleet never talks to the shared adb server.")
        try:
            answer = self._exchange(self.server_port, request, 10, reply)
        except OSError as error:
            raise PhoneLost(self._clean(f"The fleet's adb server did not answer: {error}")) from None
        if answer is None:
            raise PhoneLost("The fleet's adb server has stopped.")
        return answer

    # ---- one adb command ----

    def _on_phone(self, serial: str, args: tuple[str, ...], timeout: float, server: bool = True) -> tuple[int, str, str]:
        if not args or args[0] not in VERBS or "kill-server" in args:
            raise FleetError(f"The fleet does not run `adb {args[0] if args else ''}`.")
        emulator = bool(_EMULATOR.fullmatch(serial or ""))
        if not emulator and (self._usb is None or serial != self._usb):
            raise FleetError("This adb server is not for that phone. Each real phone has a server of its own.")
        if args[0] == "emu" and not emulator:
            raise FleetError("Only an emulator has a console.")
        if server:
            before = self._server
            self.ensure_server()
            if emulator and before is not None and before != self._server:     # it was restarted, and knows no emulator yet
                self.attach(int(serial.split("-")[1]))
                self._sleep(1)
        for _ in range(2 if server else 0):
            code, out, err = self._launch(["-s", serial, *args], timeout, serial)
            if code == 0 or out or not _NOT_SENT.search(err):
                return code, out, err
            self._sleep(3)          # on a very busy PC Windows can turn a connection away while the server is fine (2026-12-30)
        return self._launch(["-s", serial, *args], timeout, serial)

    def _launch(self, args: list[str], timeout: float, serial: str = "") -> tuple[int, str, str]:
        """The only place that starts the adb program."""
        if any(a == "kill-server" for a in args) or self.server_port == SHARED_PORT:
            raise FleetError("The fleet never stops an adb server, and never uses the shared one.")
        if not timeout or timeout <= 0:
            raise FleetError("Every adb command needs a time limit.")
        problem = None
        try:
            return self._run_process([str(self.exe), "-P", str(self.server_port), *args], self._environment(self.env(serial) if serial else {}), timeout)
        except subprocess.TimeoutExpired:
            problem = PhoneLost(f"{self._name(serial)} did not answer within {timeout:g} seconds.")
        except OSError as error:
            problem = FleetError(self._clean(f"adb could not be run: {error.strerror or type(error).__name__}", serial))
        raise problem           # outside the handler: the original names the serial number

    def _answers(self, serial: str) -> bool:
        try:
            code, out, _err = self._launch(["-s", serial, "get-state"], 20, serial)
        except FleetError:
            return False
        return code == 0 and out.strip() == "device"

    def _name(self, serial: str) -> str:
        return serial if _EMULATOR.fullmatch(serial or "") else "the phone"

    def _clean(self, text: str, serial: str = "") -> str:
        for secret in (self._usb, serial):
            if secret and not _EMULATOR.fullmatch(secret):
                text = re.sub(re.escape(secret), "(its serial number)", text, flags=re.I)
        return text
