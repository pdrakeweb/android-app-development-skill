"""The background process: one per Windows user. It measures the PC, asks the engine what to do, and has the backends do it.

A request is one line of JSON over a loopback connection, and so is the answer. The port and a random secret are in
service.json, which only this Windows user can read. See docs/DESIGN.md for the other parts.
"""
from __future__ import annotations

import dataclasses
import hmac
import itertools
import json
import logging
import logging.handlers
import msvcrt
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .builds import BuildLine
from .contracts import (Action, Backend, Engine, FleetError, LoanView, Owner, PhoneDef, PhoneState, PhoneView, Priority,
                        ProcessId, Refused, Room, Runtime, Want)
from .engine import same_session
from .github import Jobs

PROTOCOL = 2                    # raise it when a request or an answer changes shape
ANY_VERSION = ("ping", "shutdown")      # these keep their shape for ever, so an old service can always be stopped
MAX_REQUEST = 64 * 1024
READ_SECONDS = 5.0              # for the whole request, however slowly it arrives
MAX_CONNECTIONS = 128
LOG_BYTES = 1_000_000
KEEP_LOGS_S = 24 * 3600
BUSY_CPU = 70.0

STATE_FILE = "service.json"
LOCK_FILE = "service.lock"
LOG_FILE = "service.log"
START_LOG_FILE = "service-start.log"

NO_WINDOW = subprocess.CREATE_NO_WINDOW
IN_USE = (PhoneState.READY, PhoneState.HELD, PhoneState.LENT)

log = logging.getLogger("phonefleet.service")


# --- One at a time -----------------------------------------------------------------------------------------------------

class Lock:
    """Held by an open file, so Windows releases it when the process dies in any way."""

    def __init__(self, path: Path):
        self.path = path
        self._file: Any = None

    def acquire(self, wait_s: float = 1.0) -> bool:
        """Waits a moment, because a client that looks at the lock holds it for an instant."""
        until = time.monotonic() + wait_s
        handle = open(self.path, "a+b")
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                self._file = handle
                return True
            except OSError:
                if time.monotonic() >= until:
                    handle.close()
                    return False
                time.sleep(0.05)

    def release(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


def lock_is_held(home: Path) -> bool:
    if not (home / LOCK_FILE).exists():
        return False
    probe = Lock(home / LOCK_FILE)
    if probe.acquire(0):
        probe.release()
        return False
    return True


# --- The file with the port and the secret -----------------------------------------------------------------------------

def _system_tool(name: str) -> str:
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / name)


def _run_tool(*args: str) -> str:
    done = subprocess.run(args, capture_output=True, timeout=30, creationflags=NO_WINDOW)
    if done.returncode:
        raise FleetError(f"{Path(args[0]).name} failed with code {done.returncode}: "
                         f"{(done.stderr or done.stdout).decode(errors='replace').strip()}")
    return done.stdout.decode(errors="replace")


def current_sid() -> str:
    found = re.search(r"S-1-[0-9-]+", _run_tool(_system_tool("whoami.exe"), "/user", "/fo", "csv", "/nh"))
    if not found:
        raise FleetError("Windows did not say which user this is (whoami /user).")
    return found.group()


def only_this_user(sddl: str, sid: str) -> bool:
    """True when the access list is cut off from the folder's and names this user and nobody else."""
    found = re.search(r"D:([A-Z]*)((?:\([^)]*\))*)", sddl)
    return bool(found) and "P" in found[1] and re.findall(r"\(([^)]*)\)", found[2]) == [f"A;;FA;;;{sid}"]


def set_only_this_user(path: Path, sid: str) -> None:
    _run_tool(_system_tool("icacls.exe"), str(path), "/inheritance:r", "/grant:r", f"*{sid}:F")


def read_access(path: Path) -> str:
    """The access list in Windows' own notation, which does not depend on the language or on account names."""
    saved = path.with_name(path.name + ".acl")
    try:
        _run_tool(_system_tool("icacls.exe"), str(path), "/save", str(saved))
        return saved.read_bytes().decode("utf-16-le", errors="replace")
    finally:
        saved.unlink(missing_ok=True)


def write_private(path: Path, text: str, restrict: Callable[[Path, str], None] = set_only_this_user) -> None:
    """Closes the file to others and checks that, before anything secret is in it."""
    new = path.with_name(f"{path.name}.{os.getpid()}.new")
    try:
        new.write_bytes(b"")
        sid = current_sid()
        restrict(new, sid)
        if not only_this_user(read_access(new), sid):
            raise FleetError(f"The phone service did not start: {path} could not be limited to your Windows account. "
                             f"Check the permissions of {path.parent}, then try again.")
        with open(new, "r+b") as handle:
            handle.write(text.encode())
        os.replace(new, path)       # a move within one folder keeps the file's own access list
    finally:
        new.unlink(missing_ok=True)


# --- Turning the shared types into JSON and back -----------------------------------------------------------------------

def plain(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, (PhoneState, Priority)):
        return value.value
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def read_process(data: dict) -> ProcessId:
    return ProcessId(int(data["pid"]), int(data["started"]))


def read_owner(data: dict) -> Owner:
    return Owner(str(data["project"]), str(data["session"]), read_process(data["process"]), data.get("session_file"))


def read_want(data: dict) -> Want:
    return Want(**{**data, "priority": Priority(data.get("priority", Priority.NORMAL))})


# --- What the service uses from the other parts ------------------------------------------------------------------------

@dataclass
class Parts:
    """Everything outside this file, so that tests can pass made-up ones."""
    engine: Engine
    backends: dict[str, Backend]            # by phone id, or else by phone kind
    phones: list[PhoneDef]
    me: ProcessId
    free_gb: Callable[[], float]
    cpu: Callable[[], float]
    session_alive: Callable[[Owner], bool]
    process_alive: Callable[[ProcessId], bool]
    emulators: Callable[[], list[tuple[ProcessId, str]]] = lambda: []       # every emulator on the PC, with its command line
    adb_env: Callable[[PhoneDef, str], dict[str, str]] = lambda phone, serial: {"ANDROID_SERIAL": serial}
    adb_server: Callable[[PhoneDef], ProcessId | None] = lambda phone: None     # the fleet's adb server for this phone
    sdk: str = ""
    builds: int = 2                         # at once
    end_tree: Callable[[ProcessId], None] = lambda process: None    # a build whose session is gone
    github_jobs: int = 8                    # at once
    github_minutes: int = 1800              # a month
    # Emulators only
    attach: Callable[[PhoneDef, Runtime], None] = lambda phone, runtime: None   # tells our adb server about it again
    write_record: Callable[[PhoneDef, Runtime, Owner | None], bool] = lambda phone, runtime, owner: True    # for the old scripts
    remove_record: Callable[[str], bool] = lambda serial: True
    # Real phones only
    lending: Callable[[PhoneDef, str], tuple[tuple[str, ...], str]] = lambda phone, project: ((), "")   # app ids, or why not
    doctor_lines: Callable[[], list[str]] = list
    names: dict[str, str] = field(default_factory=dict)     # serial number -> name, to keep serial numbers out of messages

    def backend(self, phone: PhoneDef) -> Backend:
        return self.backends.get(phone.id) or self.backends[phone.kind]


def build_parts(home: Path) -> Parts:
    from . import avd, builds, owners, realphone, settings as settings_module, winproc
    from .adb import Adb, listening_pid
    from .emulator import EmulatorBackend
    from .engine import Engine as RealEngine
    from .realphone import RealPhoneBackend
    from .store import Store

    settings = settings_module.load()
    phones = settings_module.phone_defs(settings)
    avd.claim_home(Path.home() / ".android" / "avd", home)
    shared = Adb(settings.sdk, settings.adb_server_port, cpus=settings.cpus)
    ports, adbs = {}, {}
    # "real" is only for a phone that left the settings: that backend refuses to touch it.
    backends: dict[str, Backend] = {"emulator": EmulatorBackend(settings, shared), "real": RealPhoneBackend(settings, shared)}
    reals = {real.name: real for real in settings.real_phones}
    own: dict[str, Any] = {}                # phone id -> settings that name only this real phone and its adb server
    for number, phone in enumerate((p for p in phones if p.kind == "real"), 1):
        # Each has an adb server of its own, so that a stop of one, or a bare `adb` in one loan, does not touch another.
        ports[phone.id] = settings.adb_server_port + number
        real = reals[phone.name]
        own[phone.id] = dataclasses.replace(settings, adb_server_port=ports[phone.id], real_phones=(real,))
        adbs[phone.id] = Adb(settings.sdk, ports[phone.id], usb=real.serial, cpus=settings.cpus)
        backends[phone.id] = RealPhoneBackend(own[phone.id], adbs[phone.id])

    def adb_server(phone: PhoneDef) -> ProcessId | None:
        pid = listening_pid(ports.get(phone.id, settings.adb_server_port))
        return winproc.identity(pid) if pid else None

    def lending(phone: PhoneDef, project: str) -> tuple[tuple[str, ...], str]:
        if phone.kind != "real":
            return (), ""
        answer = realphone.may_borrow(reals[phone.name], project)
        return answer.app_ids, answer.reason

    return Parts(
        engine=RealEngine(Store(home / "fleet.db"), settings, time.time), backends=backends, phones=phones,
        me=winproc.identity(os.getpid()), free_gb=winproc.free_gb, cpu=winproc.CpuMeter().sample,
        session_alive=owners.session_alive, process_alive=winproc.is_running, emulators=lambda: winproc.processes("qemu-system"),
        adb_env=lambda phone, serial: adbs.get(phone.id, shared).env(serial), adb_server=adb_server, sdk=str(settings.sdk),
        builds=settings.builds, end_tree=lambda process: builds.end_tree(winproc, process, lambda p, error: log.error(
            "could not end process %d of a build: %s", p.pid, error)),
        github_jobs=settings.github_jobs, github_minutes=settings.github_minutes,
        attach=lambda phone, runtime: shared.attach(runtime.console_port),
        write_record=lambda phone, runtime, owner: owners.write_record(runtime.serial, runtime, phone.name, owner),
        remove_record=owners.remove_record, lending=lending, names={real.serial: real.name for real in settings.real_phones},
        doctor_lines=lambda: [line for i in own for line in realphone.doctor_lines(own[i], adbs[i])])


def find_unmanaged(emulators: list[tuple[ProcessId, str]], phones: list[PhoneDef], ours: set) -> list[dict]:
    """Emulators that are not the fleet's: neither a process it knows, nor one that runs a phone of its own."""
    names = "|".join(re.escape(p.name) for p in phones if p.kind == "emulator")
    named = re.compile(rf"(?:-avd\s+|@)\"?(?:{names})(?![\w.-])") if names else None
    found = []
    for process, line in emulators:
        if process in ours or (named and named.search(line)):
            continue
        name = re.search(r"(?:-avd\s+|@)\"?([\w.-]+)", line)
        port = re.search(r"-ports?\s+(\d+)", line)
        found.append({"pid": process.pid, "name": name[1] if name else "unknown", "port": int(port[1]) if port else None})
    return found


# --- The service -------------------------------------------------------------------------------------------------------

@dataclass
class _Phone:
    """What the service knows about one phone and the engine does not."""
    definition: PhoneDef
    runtime: Runtime | None = None
    jobs: queue.SimpleQueue = field(default_factory=queue.SimpleQueue)
    worker: threading.Thread | None = None
    waiting: int = 0            # actions handed over and not finished
    turn: int = 0               # goes up with every action, so an answer about an earlier turn is ignored
    checking: bool = False
    away: float | None = None   # since when it has not answered, in a loan that restarts phones
    unclear: int = 0            # health checks in a row that gave an error instead of an answer
    last_loan: str | None = None
    recorded: tuple[Runtime, Owner | None] | None = None       # what its owner record says


RESTART_S = 420             # Android 17 on a busy PC takes over 5 minutes to start
RESTARTING = "it is starting again"


class Service:
    def __init__(self, home: Path, parts: Parts, tick_s: float = 1.0, alive_s: float = 10.0, scan_s: float = 10.0,
                 retry_s: float = 1.0, read_s: float = READ_SECONDS):
        self.home, self.parts, self.engine = home, parts, parts.engine
        self.tick_s, self.alive_s, self.scan_s, self.retry_s, self.read_s = tick_s, alive_s, scan_s, retry_s, read_s
        self.instance = secrets.token_hex(4)
        self.secret = secrets.token_hex(32)
        # The engine also knows phones that left the settings and may still run.
        defs = {p.id: p for p in getattr(self.engine, "defs", list)()} | {p.id: p for p in parts.phones}
        self.phones = {i: _Phone(p) for i, p in defs.items()}
        self.builds = BuildLine(home / "builds.json", parts.builds)
        self.github = Jobs(home / "github.json", parts.github_jobs, parts.github_minutes)
        self._builds_at, self._builds_trouble, self._ending = float("-inf"), None, set()
        self.trouble: str | None = None         # why the last tick failed; waiting sessions are told
        self.unmanaged: list[dict] = []
        self._guard = threading.RLock()         # a tick with its hand-over, and a report that a phone is lost, take turns
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._unclaimed: dict[str, tuple[Owner, ProcessId]] = {}    # requests whose `phone borrow` has not had its answer
        self._returned: set[str] = set()        # loans given back by their owner, whose logs nobody will ask for
        self._calm_since: float | None = None
        self._cpu_at = self._scan_at = self._alive_at = self._purge_at = float("-inf")
        self._socket: socket.socket | None = None
        self.port = 0

    def _why(self, error: BaseException) -> str:
        return hide(_reason(error), self.parts.names)

    # Start and stop

    def start(self) -> None:
        """Returns once clients can reach it. They cannot before running phones are matched to their loans."""
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(64)
            self.port = listener.getsockname()[1]
            self._recover()
            self._calm_since = None
            write_private(self.home / STATE_FILE, json.dumps(
                {"version": PROTOCOL, "port": self.port, "secret": self.secret, **plain(self.parts.me)}))
        except BaseException:
            listener.close()
            raise
        self._socket = listener
        threading.Thread(target=self._accept, name="accept", daemon=True).start()
        log.info("started on port %d", self.port)

    def run(self) -> None:
        """The loop. Returns after a shutdown request; phones keep running."""
        while not self._stopping.is_set():
            self.tick()
            self._wake.wait(self.tick_s)
            self._wake.clear()
        # Actions under way get a moment to finish. What does not is found again by recover() at the next start.
        until = time.monotonic() + 5
        while time.monotonic() < until and any(p.waiting for p in self.phones.values()):
            time.sleep(0.05)
        self.close()
        log.info("stopped; phones keep running")

    def close(self) -> None:
        self._stopping.set()
        if self._socket is not None:
            self._socket.close()
            self._socket = None
            (self.home / STATE_FILE).unlink(missing_ok=True)

    def _recover(self) -> None:
        running: dict[str, Runtime] = {}
        groups: dict[int, tuple[Backend, list[PhoneDef]]] = {}
        for phone in (p.definition for p in self.phones.values()):
            backend = self.parts.backend(phone)
            groups.setdefault(id(backend), (backend, []))[1].append(phone)
        for backend, mine in groups.values():
            kind = mine[0].kind
            for attempt in range(3):
                try:
                    running.update(backend.running(mine))
                    break
                except Exception as error:
                    log.exception("could not list the running %s phones", kind)
                    if attempt < 2:
                        time.sleep(self.retry_s)
                    elif kind != "real":    # without the list, a phone that runs could be started twice
                        raise FleetError(f"Could not find out which {kind} phones are running: {self._why(error)}") from error
        for phone_id, runtime in running.items():
            self.phones[phone_id].runtime = runtime
        self.engine.recover(running)
        log.info("found running: %s", ", ".join(running) or "none")

    # The loop

    def tick(self) -> None:
        self._look_after_builds()       # apart from the phones: trouble with one must not stop the other
        try:
            room, cpu = self._measure()
            with self._guard:
                self._remember_loans()
                actions = self.engine.tick(room, self._session_alive, self._waiter_alive)
                for action in actions:
                    self._hand_over(action)
                    log.info("%s %s%s (%.1f GB free, CPU %.0f%%, %d unmanaged)", action.kind, action.phone_id,
                             " slow" if action.slow else "", room.free_gb, cpu, room.unmanaged_emulators)
                self._remember_loans()  # again: a phone just lent can be lost before the next tick
            self._take_back_unclaimed()
            self._keep_records()
            now = time.monotonic()
            if now - self._alive_at >= self.alive_s:
                self._alive_at = now
                self._check_phones()
            if now - self._purge_at >= 3600:
                self._purge_at = now
                self._purge_logs()
            self.trouble = None
        except Exception as error:
            reason = self._why(error)
            if reason != self.trouble:      # once, not every second
                log.exception("the loop had an error and carries on")
            self.trouble = reason

    def _look_after_builds(self) -> None:
        try:
            self.builds.sweep(self._waiter_alive)
            self.github.sweep(self._waiter_alive)
            now = time.monotonic()
            if now - self._builds_at >= self.alive_s:
                self._builds_at = now
                for build in self.builds.all():
                    if self._session_alive(build.owner):
                        continue
                    if build.started_at is None:
                        log.info("build %s of %s: its session is gone, so it leaves the line", build.id, build.owner.project)
                        self.builds.drop_waiting(build.id)
                    elif build.child and build.id not in self._ending:
                        log.info("build %s of %s: its session is gone, so it is ended", build.id, build.owner.project)
                        self._ending.add(build.id)
                        threading.Thread(target=self._end_build, args=(build.id, build.child), name=f"end {build.id}", daemon=True).start()
            self._builds_trouble = None
        except Exception as error:
            reason = self._why(error)
            if reason != self._builds_trouble:
                log.exception("the build line had an error and carries on")
            self._builds_trouble = reason

    def _end_build(self, build_id: str, child: ProcessId) -> None:
        try:
            self.parts.end_tree(child)
        except Exception:
            log.exception("could not end build %s", build_id)
        finally:
            self._ending.discard(build_id)      # if it still runs, the next look tries again
            self._wake.set()

    def _measure(self) -> tuple[Room, float]:
        now = time.monotonic()
        if now - self._cpu_at >= min(1.0, self.tick_s):     # a shorter sample says little
            self._cpu_at, self._cpu = now, self.parts.cpu()
            if self._cpu >= BUSY_CPU:
                self._calm_since = None
            elif self._calm_since is None:
                self._calm_since = now
        if now - self._scan_at >= self.scan_s:
            self.unmanaged = self._find_unmanaged()
            self._scan_at = now
        calm = 0.0 if self._calm_since is None else now - self._calm_since
        return Room(self.parts.free_gb(), calm, len(self.unmanaged)), self._cpu

    def _find_unmanaged(self) -> list[dict]:
        ours = {p.runtime.process for p in self.phones.values() if p.runtime}
        return find_unmanaged(self.parts.emulators(), [p.definition for p in self.phones.values()], ours)

    def _session_alive(self, owner: Owner) -> bool:
        """An error is not an answer, and must not take a phone from someone."""
        try:
            return self.parts.session_alive(owner)
        except Exception:
            log.exception("could not tell if session %s is still there", owner.session)
            return True

    def _waiter_alive(self, process: ProcessId) -> bool:
        try:
            return self.parts.process_alive(process)
        except Exception:
            log.exception("could not tell if process %d is still there", process.pid)
            return True

    def _remember_loans(self) -> None:
        for view in self.engine.view().phones:
            if view.loan_id and view.id in self.phones:
                self.phones[view.id].last_loan = view.loan_id

    def _take_back_unclaimed(self) -> None:
        """A `phone borrow` that was killed just as it was served never told its session about the loan."""
        for ticket_id, (owner, waiter) in list(self._unclaimed.items()):
            ticket = self.engine.ticket(ticket_id)
            if ticket.ended or (ticket.loan and ticket.loan.ended):
                self._unclaimed.pop(ticket_id, None)
            elif ticket.loan and not self._waiter_alive(waiter):
                if self._unclaimed.pop(ticket_id, None):
                    log.info("loan %s: its `phone borrow` is gone, so it goes back", ticket.loan.id)
                    self._give_back(ticket.loan.id, owner)

    def _keep_records(self) -> None:
        """The old scripts read these, and then leave a fleet phone alone. Written when a phone has started, was lent or came
        back, and removed when it has stopped."""
        view = self.engine.view()
        holders = {p.id: loan.owner for loan in view.loans for p in loan.phones}
        for i, phone in self.phones.items():
            if phone.definition.kind != "emulator" or phone.waiting:
                continue
            old, wanted = phone.recorded, (phone.runtime, holders.get(i)) if phone.runtime else None
            if wanted == old:
                continue
            phone.recorded = wanted         # also when it fails: once in the log is enough
            try:
                if old and (wanted is None or wanted[0].serial != old[0].serial) and not self.parts.remove_record(old[0].serial):
                    log.warning("the owner record of %s was gone, or is not ours; left alone", old[0].serial)
                if wanted and not self.parts.write_record(phone.definition, *wanted):
                    log.warning("the owner record of %s is someone else's; left alone", wanted[0].serial)
            except Exception:
                log.exception("the owner record of %s", i)

    # Actions, one at a time for each phone

    def _hand_over(self, action: Action) -> None:
        phone = self.phones[action.phone_id]
        phone.turn, phone.away = phone.turn + 1, None
        phone.waiting += 1
        loan_id = None
        if action.kind != "start":
            loan_id, phone.last_loan = phone.last_loan, None
        phone.jobs.put((action, loan_id))
        if phone.worker is None:
            phone.worker = threading.Thread(target=self._work, args=(phone,), name=action.phone_id, daemon=True)
            phone.worker.start()

    def _work(self, phone: _Phone) -> None:
        while True:
            action, loan_id = phone.jobs.get()
            try:
                self._do(phone, action, loan_id)
            except Exception:
                log.exception("%s %s", action.kind, action.phone_id)
            finally:
                with self._guard:
                    phone.waiting -= 1
                self._wake.set()

    def _do(self, phone: _Phone, action: Action, loan_id: str | None) -> None:
        began = time.monotonic()
        try:
            backend = self.parts.backend(phone.definition)
            if loan_id and phone.runtime:
                self._save_logs(phone, backend, loan_id)
            if action.kind == "start":
                runtime = backend.start(phone.definition, action.slow, **({"clean": True} if action.clean else {}))
            elif action.kind == "reset":
                runtime = backend.reset(phone.definition, phone.runtime, **({"clean": True} if action.clean else {}))
            elif action.kind == "stop":
                backend.stop(phone.definition, phone.runtime)
                runtime = None
            else:
                raise FleetError(f"The service does not know the action {action.kind!r}")
        except Exception as error:
            if isinstance(error, FleetError):
                log.error("%s %s failed: %s", action.kind, action.phone_id, self._why(error))
            else:
                log.exception("%s %s failed", action.kind, action.phone_id)
            reason = self._why(error)
            self._report(lambda: self.engine.failed(action.phone_id, action.token, reason))
            return
        phone.runtime = runtime         # before the report: a session can have the phone the moment after it
        phone.unclear = 0
        log.info("%s %s took %.1f s", action.kind, action.phone_id, time.monotonic() - began)
        if runtime is None:
            self._report(lambda: self.engine.stopped(action.phone_id, action.token))
        else:
            self._report(lambda: self.engine.started(action.phone_id, action.token, runtime))

    def _report(self, tell: Callable[[], None]) -> None:
        """A report that does not get through, on a full disk for example, would leave the phone "starting" for ever:
        the engine waits for it without a limit. So this tries until it does, or until the service stops."""
        for attempt in itertools.count():
            try:
                tell()
                return
            except Exception:
                if attempt < 5 or attempt % 60 == 0:
                    log.exception("a report did not reach the engine (try %d)", attempt + 1)
                if self._stopping.wait(self.retry_s * min(attempt + 1, 10)):
                    return

    # Logs of loans that were taken back

    def _save_logs(self, phone: _Phone, backend: Backend, loan_id: str) -> None:
        try:
            if loan_id in self._returned or not self.engine.loan(loan_id).ended:
                return                  # returned by its owner, or `phone reset`, which keeps the loan
            folder = self.home / "logs" / _file_name(loan_id) / _file_name(phone.definition.id)
            folder.mkdir(parents=True, exist_ok=True)
            backend.save_logs(phone.definition, phone.runtime, str(folder))
            os.utime(folder.parent)     # the 24 hours start now
        except Exception:
            log.exception("could not save the logs of %s for loan %s", phone.definition.id, loan_id)

    def _purge_logs(self) -> None:
        folder = self.home / "logs"
        for old in folder.iterdir() if folder.is_dir() else ():
            if re.fullmatch(r"L\d+", old.name) and old.is_dir() and time.time() - old.stat().st_mtime > KEEP_LOGS_S:
                shutil.rmtree(old, ignore_errors=True)

    # Is each phone still there?

    def _check_phones(self) -> None:
        for view in self.engine.view().phones:
            phone = self.phones.get(view.id)
            if phone and view.state in IN_USE and phone.runtime and not phone.waiting and not phone.checking:
                phone.checking = True
                threading.Thread(target=self._check_in_background, args=(phone,), name=f"check {view.id}", daemon=True).start()

    def _check_in_background(self, phone: _Phone) -> None:
        try:
            self._check(phone)
        except Exception:
            log.exception("health check of %s", phone.definition.id)
        finally:
            phone.checking = False

    def _check(self, phone: _Phone) -> str | None:
        """None when the phone answers, else what is wrong. Tells the engine when it is lost."""
        with self._guard:
            turn, runtime = phone.turn, phone.runtime
            if phone.waiting or runtime is None:
                return "it is being reset or stopped"
        backend = self.parts.backend(phone.definition)
        reason = None
        try:
            alive = backend.alive(phone.definition, runtime)
            if not alive:           # one miss is not enough: our adb server may have been restarted, and then knows no phones
                self._attach(phone, runtime)
                alive = backend.alive(phone.definition, runtime)
            if alive:
                phone.unclear, phone.away = 0, None
                return self._check_fit(phone, backend, turn)
            reason = "the phone stopped, or its connection was lost"
            if self._may_restart(phone) and backend.runs(runtime):
                phone.away = phone.away or time.monotonic()
                if time.monotonic() - phone.away < RESTART_S:
                    return RESTARTING
                reason = f"it did not come back within {RESTART_S // 60} minutes after a restart"
        except Exception as error:
            phone.unclear += 1
            log.warning("could not check %s: %s", phone.definition.id, self._why(error))
            if phone.unclear < 3:
                return f"could not check it: {self._why(error)}"
            reason = f"it could not be checked three times in a row: {self._why(error)}"
        with self._guard:
            if phone.turn != turn:      # it was reset or stopped while we looked, so this says nothing about the new turn
                return "it was reset or stopped"
            log.error("lost %s: %s", phone.definition.id, reason)
            self.engine.lost(phone.definition.id, reason)
        self._wake.set()
        return reason

    def _may_restart(self, phone: _Phone) -> bool:
        return any(l.restarts and any(p.id == phone.definition.id for p in l.phones) for l in self.engine.view().loans if not l.ended)

    def _attach(self, phone: _Phone, runtime: Runtime) -> None:
        if phone.definition.kind == "emulator":
            try:
                self.parts.attach(phone.definition, runtime)
            except Exception as error:
                log.warning("could not attach %s again: %s", phone.definition.id, self._why(error))

    def _check_fit(self, phone: _Phone, backend: Any, turn: int) -> None:
        """A real phone that waits for a borrower can get too hot or run empty. One that is lent is left alone."""
        look = getattr(backend, "why_unfit", None)
        if look is None or self._state(phone) != PhoneState.READY:
            return
        try:
            reason = look(phone.definition)
        except Exception as error:
            log.warning("could not tell if %s is fit to lend: %s", phone.definition.id, self._why(error))
            return
        with self._guard:               # it may have been lent while we looked
            if reason and phone.turn == turn and self._state(phone) == PhoneState.READY:
                reason = hide(reason, self.parts.names).rstrip(".")
                log.warning("not lending %s: %s", phone.definition.id, reason)
                self.engine.lost(phone.definition.id, reason)

    def _state(self, phone: _Phone) -> PhoneState | None:
        return next((v.state for v in self.engine.view().phones if v.id == phone.definition.id), None)

    # Connections

    def _accept(self) -> None:
        listener = self._socket
        while listener is not None and not self._stopping.is_set():
            try:
                conn, _ = listener.accept()
            except OSError:
                if self._stopping.wait(0.1):
                    return
                continue
            if not self._slots.acquire(blocking=False):
                conn.close()
                continue
            try:
                threading.Thread(target=self._serve, args=(conn,), name="client", daemon=True).start()
            except RuntimeError:
                self._slots.release()
                conn.close()

    def _serve(self, conn: socket.socket) -> None:
        try:
            with conn:
                after: Callable[[], None] | None = None
                try:
                    line = read_line(conn, MAX_REQUEST, time.monotonic() + self.read_s)
                    answer, after = self._answer(line)
                except TooLarge:
                    answer = _error("failed", f"The request is over {MAX_REQUEST // 1024} KB.")
                conn.settimeout(self.read_s)
                conn.sendall(json.dumps(answer).encode() + b"\n")
                if after:
                    after()
                conn.shutdown(socket.SHUT_WR)       # then read what is left, or Windows drops the answer with it
                conn.settimeout(0.5)
                for _ in range(64):
                    if not conn.recv(65536):
                        break
        except OSError:
            pass                        # the client went away or was too slow
        except Exception:
            log.exception("a connection")
        finally:
            self._slots.release()

    def _answer(self, line: bytes) -> tuple[dict, Callable[[], None] | None]:
        try:
            request = json.loads(line)
            given, name, args = request["secret"], request["do"], request.get("args", {})
            if not (isinstance(given, str) and isinstance(name, str) and isinstance(args, dict)):
                raise TypeError
        except (ValueError, KeyError, TypeError, RecursionError):
            return _error("failed", "The phone service could not read the request."), None
        if not hmac.compare_digest(given.encode(errors="replace"), self.secret.encode()):
            log.warning("a request with a wrong secret")
            return _error("secret", "The phone service refused the connection: wrong secret."), None
        if request.get("version") != PROTOCOL and name not in ANY_VERSION:
            return {**_error("version", f"The running phone service has version {PROTOCOL}, and this `phone` has version "
                                        f"{request.get('version')}. Run `phone stop-service`, then try again. "
                                        "Lent phones keep running."), "version": PROTOCOL}, None
        handler = getattr(self, f"do_{name.replace('-', '_')}", None)
        if handler is None:
            return _error("failed", f"The phone service does not know the request {name!r}."), None
        after = None
        try:
            result = handler(**args)
            if isinstance(result, tuple):
                result, after = result
            return {"ok": True, "result": plain(result)}, after
        except Refused as error:
            return _error("refused", self._why(error)), None
        except FleetError as error:
            return _error("failed", self._why(error)), None
        except Exception as error:
            log.exception("request %s", name)
            return _error("failed", f"The phone service had an error: {self._why(error)}. Details are in {self.home / LOG_FILE}."), None

    # Requests. The names after do_ are what the client sends.

    def do_ping(self) -> dict:
        return {"version": PROTOCOL, "pid": self.parts.me.pid, "trouble": self.trouble}

    def do_shutdown(self) -> tuple[dict, Callable[[], None]]:
        running = sum(1 for p in self.phones.values() if p.runtime)

        def stop() -> None:
            self._stopping.set()
            self._wake.set()
        return {"pid": self.parts.me.pid, "running": running}, stop

    def do_ask(self, owner: dict, want: dict, waiter: dict) -> dict:
        who, process = read_owner(owner), read_process(waiter)
        wanted = read_want(want)
        if wanted.real:
            reasons = [self.parts.lending(p, who.project)[1] for p in self.parts.phones if p.kind == "real"]
            if reasons and all(reasons):
                raise Refused(" ".join(reasons))
        with self._guard:               # a check that is about to call a phone unfit must not see it lent in between
            ticket = self.engine.ask(who, wanted, process)
            self._unclaimed[ticket.id] = (who, process)
        self._wake.set()
        return self._ticket(ticket.id)

    def do_ticket(self, ticket: str) -> Any:
        answer = self._ticket(ticket)
        if answer["loan"]:
            return answer, lambda: self._unclaimed.pop(ticket, None)
        return answer

    def do_leave(self, ticket: str, owner: dict) -> dict:
        """Leaves the line. A loan that came at the same moment goes back."""
        view = self.engine.ticket(ticket)
        if not view.loan and not view.ended:
            self.engine.cancel(ticket)
            view = self.engine.ticket(ticket)
        if view.loan and not view.loan.ended:
            self._give_back(view.loan.id, read_owner(owner))
        self._unclaimed.pop(ticket, None)
        self._wake.set()
        return {}

    def do_loan(self, loan: str, owner: dict) -> dict:
        return self._loan(self._own_loan(loan, owner))

    def do_check(self, loan: str, owner: dict) -> dict:
        """Like loan, after asking each of its phones for a sign of life now."""
        problems = []
        for view in self._own_loan(loan, owner).phones:
            phone = self.phones.get(view.id)
            problem = self._check(phone) if phone else "it is no longer in the settings"
            if problem:
                problems.append(f"{view.id}: {problem}")
        return {**self._loan(self.engine.loan(loan)), "problems": problems, "restarting": any(p.endswith(RESTARTING) for p in problems)}

    def do_progress(self, loan: str) -> dict:
        self.engine.progress(loan)
        return {}

    def do_renew(self, loan: str, owner: dict, minutes: int | None = None) -> dict:
        return self._loan(self.engine.renew(loan, read_owner(owner), minutes))

    def do_keep(self, loan: str, owner: dict) -> dict:
        """Saves the state both phones of a kept pair are in, under one new id. If one of them fails, the ids differ from then on,
        and the pair starts clean until it is saved again."""
        view = self._own_loan(loan, owner)
        phones = [self.phones[v.id] for v in view.phones if v.id in self.phones and self.phones[v.id].definition.kept]
        if view.ended or not phones:
            raise Refused(f"Loan {loan} has ended." if view.ended else f"Loan {loan} has no phones that keep a state. Borrow them with --kept NAME.")
        if any(v.state != PhoneState.LENT for v in view.phones):
            raise Refused(f"A phone of loan {loan} is being reset. Wait for it.")
        kept, problems = time.strftime("%Y%m%d%H%M%S"), []

        def keep(phone: _Phone) -> None:
            try:
                self.parts.backend(phone.definition).keep(phone.definition, phone.runtime, kept)
            except Exception as error:
                problems.append(self._why(error))
            finally:
                phone.checking = False
        for phone in phones:
            phone.checking = True       # Android stands still while it is saved, which a check could take for a lost phone
        threads = [threading.Thread(target=keep, args=(phone,), name=f"keep {phone.definition.id}") for phone in phones]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if not problems and self.engine.loan(loan).ended:
            problems.append("The loan ended while the state was being saved.")
        if problems:
            log.error("keep for loan %s failed: %s", loan, " ".join(problems))
            raise FleetError(" ".join(problems) + " The pair starts clean until its state is kept again.")
        for phone in phones:
            self.engine.saved(phone.definition.id, kept)
        log.info("kept %s as %s", ", ".join(p.definition.id for p in phones), kept)
        return {**self._loan(self.engine.loan(loan)), "kept": kept}

    def do_reset(self, loan: str, owner: dict, clean: bool = False) -> dict:
        self.engine.reset_loan(loan, read_owner(owner), **({"clean": True} if clean else {}))
        self._wake.set()
        return self._loan(self.engine.loan(loan))

    def do_return(self, loan: str, owner: dict) -> dict:
        count = len(self.engine.loan(loan).phones)
        self._give_back(loan, read_owner(owner))
        self._wake.set()
        return {"returned": count}

    def do_return_mine(self, owner: dict) -> dict:
        who = read_owner(owner)
        mine = [v for v in self.engine.view().loans if same_session(v.owner, who) and not v.ended]
        self._returned.update(v.id for v in mine)
        self.engine.give_back_mine(who)
        self._wake.set()
        return {"returned": sum(len(v.phones) for v in mine)}

    def do_build_ask(self, owner: dict, waiter: dict, program: str) -> dict:
        return self.builds.ask(read_owner(owner), read_process(waiter), program)

    def do_build_ticket(self, build: str) -> dict:
        return {**self.builds.get(build), "trouble": self._builds_trouble}

    def do_build_child(self, build: str, child: dict) -> dict:
        self.builds.child(build, read_process(child))
        return {}

    def do_build_done(self, build: str) -> dict:
        self.builds.done(build, self._waiter_alive)
        return {}

    def do_github_start(self, project: str, waiter: dict, account: float | None) -> dict:
        job = self.github.start(project, read_process(waiter), account)
        log.info("GitHub job %s for %s", job, project)
        return {"job": job, "minutes": self.github.words()}

    def do_github_done(self, job: str, minutes: int) -> dict:
        self.github.done(job, minutes)
        log.info("GitHub job %s ended: %d minutes", job, minutes)
        return {}

    def do_view(self) -> dict:
        view = self.engine.view()
        answer = plain(view)
        answer["phones"] = [self._phone(v) for v in view.phones]
        for loan, data in zip(view.loans, answer["loans"]):
            data["phones"] = [self._phone(v) for v in loan.phones]
        return {**answer, "builds": self.builds.view(), "github": {**self.github.view(), "words": self.github.words()}, "unmanaged": self.unmanaged, "trouble": self.trouble, "now": time.time()}

    def do_real_phones(self) -> dict:
        """For `phone doctor`. Here, so that no adb server is started from a session, which would end with it."""
        return {"lines": [hide(line, self.parts.names) for line in self.parts.doctor_lines()]}

    def do_quiet(self, on: bool) -> dict:
        self.engine.set_quiet(on)
        self._wake.set()
        return {"quiet": on}

    # Shared by the requests

    def _give_back(self, loan_id: str, owner: Owner) -> None:
        self._returned.add(loan_id)     # first: the tick that resets the phone may come at once
        try:
            self.engine.give_back(loan_id, owner)
        except BaseException:
            self._returned.discard(loan_id)
            raise

    def _own_loan(self, loan_id: str, owner: dict) -> LoanView:
        loan = self.engine.loan(loan_id)
        if not same_session(loan.owner, read_owner(owner)):
            raise Refused(f"Loan {loan_id} belongs to another session ({loan.owner.project}). Borrow your own with `phone borrow`.")
        return loan

    def _phone(self, view: PhoneView, own: bool = False) -> dict:
        """With the backend's note. A real phone's serial number is only in the answer to its own borrower."""
        answer = plain(view)
        phone = self.phones.get(view.id)
        if view.kind == "real" and not own:
            answer["serial"] = None
        note = getattr(self.parts.backend(phone.definition), "note", None) if phone else None
        if note:
            try:
                answer["note"] = "; ".join(t for t in (view.note, hide(note(phone.definition), self.parts.names)) if t)
            except Exception as error:
                log.warning("no note about %s: %s", view.id, self._why(error))
        return answer

    def _ticket(self, ticket_id: str) -> dict:
        view = self.engine.ticket(ticket_id)
        failing, hopeless = self.engine.failing(ticket_id)
        return {**plain(view), "failing": hide(failing, self.parts.names), "hopeless": hopeless, "loan": self._loan(view.loan) if view.loan else None, "trouble": self.trouble}

    def _loan(self, loan: LoanView) -> dict:
        """A loan with what `phone exec` needs: the settings for adb, and marks that show if a phone changed meanwhile."""
        logs = self.home / "logs" / _file_name(loan.id)
        phones = []
        for view in loan.phones:
            phone = self.phones.get(view.id)
            if phone is None:
                continue
            phones.append({**self._phone(view, own=True), "turn": phone.turn, "keeps": phone.definition.kept,
                           "env": self.parts.adb_env(phone.definition, view.serial) if view.serial else {},
                           "adb_server": plain(self.parts.adb_server(phone.definition)),
                           "app_ids": list(self.parts.lending(phone.definition, loan.owner.project)[0])})
        return {**plain(loan), "phones": phones, "logs": str(logs) if logs.is_dir() else None, "sdk": self.parts.sdk,
                "service": self.instance}


class TooLarge(Exception):
    pass


def read_line(conn: socket.socket, limit: int, deadline: float) -> bytes:
    """One line, within a size and a time for all of it: a byte a second does not keep it open."""
    data = bytearray()
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        conn.settimeout(left)
        part = conn.recv(65536)
        if not part:
            raise ConnectionResetError
        data += part
        end = data.find(b"\n")
        if (end if end >= 0 else len(data)) > limit:
            raise TooLarge
        if end >= 0:
            return bytes(data[:end])


def _error(kind: str, message: str) -> dict:
    return {"ok": False, "kind": kind, "error": message}


def _reason(error: BaseException) -> str:
    text = str(error).strip()
    if isinstance(error, (FleetError, Refused)) and text:
        return text
    return f"{type(error).__name__}: {text}" if text else type(error).__name__


def hide(text: str, names: dict[str, str]) -> str:
    """A real phone's serial number goes only to the session that borrowed it."""
    for serial, name in names.items():
        text = re.sub(re.escape(serial), name, text, flags=re.IGNORECASE)
    return text


class _Formatter(logging.Formatter):
    names: dict[str, str] = {}

    def format(self, record: logging.LogRecord) -> str:
        return hide(super().format(record), self.names)


def _file_name(text: str) -> str:
    return re.sub(r"[^\w-]", "_", text)


# --- The process -------------------------------------------------------------------------------------------------------

def main(home: Path | None = None, build: Callable[[Path], Parts] = build_parts) -> int:
    if home is None:
        from .settings import HOME
        home = Path(HOME)
    home.mkdir(parents=True, exist_ok=True)
    os.chdir(home)                      # the caller's folder may be a worktree that someone wants to delete
    lock = Lock(home / LOCK_FILE)
    if not lock.acquire():
        return 0                        # one is running already
    handler = logging.handlers.RotatingFileHandler(home / LOG_FILE, maxBytes=LOG_BYTES, backupCount=2, encoding="utf-8")
    formatter = _Formatter("%(asctime)s %(levelname)s %(message)s")
    handler.setFormatter(formatter)
    root = logging.getLogger("phonefleet")
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    service = None
    try:
        parts = build(home)
        formatter.names = parts.names
        service = Service(home, parts)
        service.start()
        service.run()
        return 0
    except Exception as error:
        if not isinstance(error, (FleetError, Refused)):
            log.exception("the service cannot run")
        log.error("The phone service cannot run: %s", _reason(error))
        return 2
    finally:
        if service:
            service.close()
        root.removeHandler(handler)
        handler.close()
        lock.release()
