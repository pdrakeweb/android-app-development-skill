"""The fleet's emulators: start from the clean snapshot, check, stop. Implements contracts.Backend.

A start or reset loads the snapshot `fleet-clean`. When that is missing, out of date, does not load or fails a check, the phone is
wiped, boots fully, and the snapshot is made again. A new snapshot is loaded and used once before it counts. Only emulators whose name starts with fleet_ are ever touched.
"""
from __future__ import annotations

import contextlib
import logging
import os
import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from . import checks
from .adb import Adb, CommandFailed, PhoneLost
from .avd import KEPT, SNAPSHOT, Avds, Record, own_name
from .checks import Check
from .contracts import FleetError, PhoneDef, ProcessId, Runtime
from .settings import cpu_set

log = logging.getLogger(__name__)

KEPT_TRIES = 2              # a kept state that fails this often in a row is given up
FIRST_TRIES = 3
SET_CLOCK = ("su 0 date @{s:.0f}", "cmd alarm set-time {ms:.0f}", "cmd network_time_update_service force_refresh")     # the last two need no root
CLOCK_WAIT_S = 30           # Android and the emulator also set it themselves
CLOCK_TOLD_S = 30           # up to this far off, a phone is lent with a note when nothing can set its clock
PRIORITY = "BelowNormal"
LOGCAT_LINES = 5000
LOG_BYTES = 5_000_000
LOGS_KEPT = 6
_NOT_LOADED = re.compile(r"[^\n]*(?:Failed to load snapshot|can not be loaded|cannot load snapshot|Unable to load (?:VM from )?snapshot|Snapshot load failure"
                         r"|snapshot doesn't exist|cold boot|Boot completed in)[^\n]*", re.I)       # the last is written after a full boot only


@dataclass(frozen=True)
class Timing:
    """Seconds. A start fails after `stall` without progress, or at `most` whatever happens; both double for a slow start."""
    process: float = 60
    boot_stall: float = 600         # 240 was too short for Android 17 on a full PC (2026-12-30); boots took up to 16 minutes here on a busy day
    boot_most: float = 1500
    load_stall: float = 240         # a load takes 10 to 40 seconds; after `load_most` a full boot is the better bet
    load_most: float = 600
    settle_every: float = 10
    settle_most: float = 600
    checks: float = 180              # for the clock, which the emulator sets some seconds after a snapshot loads
    save: float = 300
    use: float = 20                  # how long a new snapshot is used before it counts; bad ones stopped at once or within seconds
    kill: float = 40


@dataclass
class Report:
    """How the last start of a phone went, for the trial and for `phone doctor`."""
    how: str                                    # "snapshot" | "full boot"
    seconds: float = 0.0                        # until every check had passed, saving included
    ready_s: float | None = None                # until every check had first passed
    checks: list[Check] = field(default_factory=list)
    problem: str = ""                           # why it failed, or for a full boot, why no snapshot was used or saved
    saved: bool = False
    clock: str = ""                             # how far its clock is off, when that could not be set


class EmulatorBackend:
    def __init__(self, settings, adb: Adb, *, avds: Avds | None = None, winproc=None, claim: Callable | None = None, folder: Path | None = None,
                 snapshots: bool = True, try_out: bool = True, timing: Timing = Timing(), clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, now: Callable[[], float] = time.time):
        if winproc is None:
            from . import winproc
        if claim is None:
            from .ports import claim
        if folder is None:
            from . import settings as settings_module
            folder = Path(settings_module.HOME) / "logs"
        self.settings, self.adb = settings, adb
        self.avds = avds or Avds(settings.sdk)
        self.snapshots = snapshots              # False: every reset is a full boot, if the trial says so
        self.try_out = try_out                  # False: for the trial, which counts every load itself
        self.reports: dict[str, list[Report]] = {}      # by phone id: each attempt of the last start or reset
        self._winproc, self._claim, self._folder, self._timing = winproc, claim, Path(folder), timing
        self._clock, self._sleep, self._now = clock, sleep, now

    # ---- Backend ----

    def start(self, phone: PhoneDef, slow: bool, clean: bool = False) -> Runtime:
        self._own(phone)
        self.reports[phone.id] = []
        self._end_all(phone)                    # one left from a crash would hold the phone's files
        self.adb.ensure_server()                # before the phone: a phone registers with the server that runs when it starts
        self.avds.ensure(phone)
        kept = self.avds.record(phone, KEPT) if phone.kept and not clean else None
        if kept:
            try:
                return replace(self._load(phone, kept, slow, KEPT), kept=kept.id)
            except FleetError as error:         # its record stays for now: the reason may pass, such as a port that is taken
                log.warning("%s did not start from the state it keeps: %s; now clean", phone.name, error)
        record = self.avds.record(phone) if self.snapshots else None
        why = "" if record or not self.snapshots else "there was no usable snapshot"
        if record:
            try:
                return self._load(phone, record, slow)
            except FleetError as error:
                why = f"from the snapshot: {error}"
                log.warning("%s did not start %s; now a full boot", phone.name, why)
        packages = record.packages if record else None
        for last in (False, True):
            try:
                runtime = self._boot(phone, None, slow, clean=packages, why=why)
            except FleetError as error:
                raise FleetError(f"{phone.name} did not start by a full boot: {error}" + (f" Before that, {why}" if why.startswith("from") else "")) from error
            made = self.avds.record(phone) if self.snapshots and self.try_out else None
            if last or not made:                # after two full boots the phone itself is lent; its next start tries the snapshot out
                return runtime
            try:
                return self._load(phone, made, slow)
            except FleetError as error:
                why = f"from the new snapshot: {error}"
                log.warning("%s: its new snapshot is no good, so it is made again: %s", phone.name, error)

    def _load(self, phone: PhoneDef, record: Record, slow: bool, snapshot: str = SNAPSHOT) -> Runtime:
        """Some snapshots are bad from the start: each time, the phone stops answering at once or some seconds after it passed its
        checks, when it may be lent already (2026-12-31: one of six new ones, three loads out of three; the others never). So a new
        one is loaded and used first, and then loaded again, which removes what that left."""
        if self.try_out and not record.tried:
            self._end_all(phone)
            self.avds.shrink(phone.name, snapshot)
            self._boot(phone, record, slow, snapshot=snapshot, use=True)
            self._end_all(phone)
            record = replace(record, tried=True, failed=0)
            self.avds.keep(phone, record, snapshot)
        return self._boot(phone, record, slow, snapshot=snapshot)

    def reset(self, phone: PhoneDef, runtime: Runtime | None, clean: bool = False) -> Runtime:
        self.stop(phone, runtime)
        return self.start(phone, slow=False, clean=clean)

    def keep(self, phone: PhoneDef, runtime: Runtime, id: str) -> None:
        """Saves the state a kept phone is in now. Later starts load it, and must find the same apps, clock and lock screen checks."""
        self._own(phone)
        if not phone.kept:
            raise FleetError(f"{phone.name} is not a phone that keeps a state.")
        serial = runtime.serial
        try:
            packages = tuple(sorted(checks.read_packages(self.adb, serial)))
            bad = [c for c in checks.run_all(self.adb, serial, phone.name, packages, self._now) if not c.ok]
            if bad:
                raise FleetError(f"it would fail its checks later: {checks.failed(bad)}.")
            self.adb.shell(serial, "sync", 60)
            boot_id, uptime = self._boot_id(serial), self._uptime(serial)
            self.avds.forget(phone.name, KEPT)
            self.adb.console(serial, "avd", "snapshot", "save", KEPT, timeout=self._timing.save)
            if not self.avds.has_snapshot(phone.name, KEPT):
                raise FleetError("the emulator said it saved the state, but its files are not there")
        except (FleetError, CommandFailed) as error:
            raise FleetError(f"The state of {phone.name} was not kept: {error}") from error
        self.avds.keep(phone, Record(self.avds.fingerprint(phone), packages, boot_id, uptime, id, phone.port), KEPT)

    def stop(self, phone: PhoneDef, runtime: Runtime | None) -> None:
        self._own(phone)
        self._end_all(phone)

    def running(self, phones: list[PhoneDef]) -> dict[str, Runtime]:
        found: dict[str, Runtime] = {}
        for phone in phones:
            if phone.kind != "emulator":
                continue
            for process, port, worker in self._processes(own_name(phone.name)):
                if not worker:
                    continue
                if self._says(port, tries=3) != phone.name:
                    log.warning("process %s has the name of %s on its command line, but port %s does not answer with it", process.pid, phone.name, port)
                    continue
                self._connected(port)
                found[phone.id] = self._runtime(port, process)
            if not self._processes(own_name(phone.name)):
                self.avds.drop_boot_memory(phone.name)
        return found

    def alive(self, phone: PhoneDef, runtime: Runtime) -> bool:
        if not runtime.process or not runtime.console_port or not self._winproc.is_running(runtime.process):
            return False
        if not self._connected(runtime.console_port):
            return False
        try:        # adb can say "device" while Android behind it is dead
            return bool(re.search(r"package:\s+found", self.adb.shell(runtime.serial, "service check package", 60)))
        except (FleetError, CommandFailed):
            return False

    def runs(self, runtime: Runtime) -> bool:
        """Whether the emulator is still there, also while Android in it starts again."""
        return bool(runtime.process) and self._winproc.is_running(runtime.process)

    def save_logs(self, phone: PhoneDef, runtime: Runtime, folder: str) -> None:
        """The last lines of logcat and of the emulator's own log. A dead phone still has the second."""
        self._own(phone)
        to = Path(folder)
        to.mkdir(parents=True, exist_ok=True)
        try:
            text = self.adb.shell(runtime.serial, f"logcat -d -v threadtime -t {LOGCAT_LINES}", 60)
        except (FleetError, CommandFailed) as error:
            text = f"The phone's log could not be read: {error}\n"
        (to / f"{phone.id}-logcat.txt").write_bytes(text.encode("utf-8", "replace")[-LOG_BYTES:])
        logs = self._old_logs(phone)
        if logs:
            (to / f"{phone.id}-emulator.txt").write_bytes(logs[-1].read_bytes()[-LOG_BYTES:])

    # ---- one start ----

    def command(self, name: str, port: int, snapshot: str) -> list[str]:
        args = [str(Path(self.settings.sdk) / "emulator" / "emulator.exe"), "-avd", own_name(name), "-port", str(port),
                "-no-window", "-no-audio", "-no-boot-anim", "-no-metrics", "-gpu", "lavapipe"]
        if snapshot:            # -force-snapshot-load: end instead of quietly booting fully
            return args + ["-snapshot", snapshot, "-force-snapshot-load", "-no-snapshot-save"]
        return args + ["-no-snapshot-load", "-no-snapshot-save", "-wipe-data"]

    def _boot(self, phone: PhoneDef, record: Record | None, slow: bool, clean: tuple[str, ...] | None = None, why: str = "",
              snapshot: str = SNAPSHOT, use: bool = False) -> Runtime:
        """Starts the phone and returns it checked, or ends what it started and raises."""
        report = Report("snapshot" if record else "full boot", problem=why)
        self.reports[phone.id].append(report)
        began = self._clock()
        started = False
        times = 2 if slow else 1
        if not record:
            self.avds.forget(phone.name)        # wiping spoils every snapshot
        try:
            out = self._new_log(phone)
            with self._place(phone, record is not None) as claimed:      # held until the phone answers there with its name
                port = claimed.port
                launcher = self._winproc.spawn_detached(self.command(phone.name, port, snapshot if record else ""), self._environment(), out,
                                                        self.settings.cpus, PRIORITY)
                started = True
                worker = self._find_worker(phone, port, launcher, out, self._timing.process * times)
                self._hold_policy(worker, set_it=True)
                self._wait(worker, out, record, self._timing.load_stall * times, self._timing.load_most * times,
                           lambda: self._named(port, phone.name), "its console did not answer")
            runtime = self._runtime(port, worker)
            stall, most = (self._timing.load_stall, self._timing.load_most) if record else (self._timing.boot_stall, self._timing.boot_most)
            self._wait(worker, out, record, stall * times, most * times, lambda: self._booted(runtime), "Android did not finish starting")
            if record:
                self._prove_loaded(runtime, record, out, began, times)
                self._check(phone, runtime, record.packages, report, times)
                if use:
                    self._use(runtime)
                report.ready_s = self._clock() - began
            else:
                for left in reversed(range(FIRST_TRIES)):
                    try:
                        self._first_time(phone, runtime, clean, report, times, began)
                        break
                    except PhoneLost as error:
                        # During a first start on a busy PC, Android drops its adb connection for a moment (seen 2027-01-01, on two
                        # phones at once). Nobody has this phone yet, so it may come back and be prepared again.
                        if not left or not self._winproc.is_running(worker):
                            raise
                        log.info("%s: %s It is prepared again.", phone.name, error)
                        self._wait(worker, out, record, stall * times, most * times, lambda: self._booted(runtime), "Android did not come back")
            self._hold_policy(worker, set_it=False)
            report.seconds = self._clock() - began
            if snapshot == KEPT and record.failed:
                self.avds.keep(phone, replace(record, failed=0), KEPT)
            return runtime
        except BaseException as error:
            report.seconds = self._clock() - began
            report.problem = str(error) or type(error).__name__
            if snapshot == KEPT and started and isinstance(error, (FleetError, CommandFailed)):
                self._count_failure(phone, record)
            try:
                self._end_all(phone)
            except FleetError as also:
                raise FleetError(f"{error} It could not be stopped either: {also}") from error
            if isinstance(error, CommandFailed):
                raise FleetError(str(error)) from error
            raise

    @contextlib.contextmanager
    def _place(self, phone: PhoneDef, only_its_own: bool):
        """Its own port. When another program has that, any free one will do for a full boot, but not for a saved state."""
        with contextlib.ExitStack() as stack:
            try:
                claimed = stack.enter_context(self._claim(*((phone.port, phone.port) if phone.port else self.settings.ports)))
            except FleetError:
                if only_its_own or phone.kept or not phone.port:
                    raise
                claimed = stack.enter_context(self._claim(*self.settings.ports))
            yield claimed

    def _first_time(self, phone: PhoneDef, runtime: Runtime, clean, report: Report, times: int, began: float) -> None:
        serial, report.saved = runtime.serial, False
        for command in ("locksettings set-disabled true", "svc power stayon true", "input keyevent KEYCODE_WAKEUP", "wm dismiss-keyguard"):
            try:
                self.adb.shell(serial, command, 60)
            except CommandFailed as error:      # the lock screen check decides whether it mattered
                log.info("%s: %s", phone.name, error)
        unsettled = self._settle(serial, self._timing.settle_most * times)
        packages = clean or tuple(sorted(checks.read_packages(self.adb, serial)))
        self._check(phone, runtime, packages, report, times)
        report.ready_s = self._clock() - began
        if not self.snapshots:
            return
        if phone.port and runtime.console_port != phone.port:
            report.problem = f"no snapshot was saved: another program has its port {phone.port}"
            return
        if unsettled:
            report.problem = f"no snapshot was saved: {unsettled}"
            log.warning("%s: %s", phone.name, report.problem)
            return
        try:
            self.adb.shell(serial, "sync", 60)
            boot_id, uptime = self._boot_id(serial), self._uptime(serial)
            self.adb.console(serial, "avd", "snapshot", "save", SNAPSHOT, timeout=self._timing.save * times)
            if not self.avds.has_snapshot(phone.name):
                raise FleetError("the emulator said it saved the snapshot, but its files are not there")
        except (FleetError, CommandFailed) as error:
            # The phone itself may be fine: the checks below decide. The next start is a full boot again.
            report.problem = f"no snapshot was saved: {error}"
            log.warning("%s: %s", phone.name, report.problem)
        else:
            report.saved = True
        self._check(phone, runtime, packages, report, times)        # saving stops the phone for a while
        if report.saved:
            self.avds.keep(phone, Record(self.avds.fingerprint(phone), tuple(packages), boot_id, uptime, port=phone.port))

    def _settle(self, serial: str, most: float) -> str:
        """Android has settled when, three times in a row and 10 seconds apart, the list of apps is the same, the start animation
        has ended and the phone's processors are under 30% busy. If their use can't be read, six times. "" or why it hasn't."""
        until, quiet, last, before = self._clock() + most, 0, None, None
        while True:
            packages = checks.read_packages(self.adb, serial)
            animation = self.adb.shell(serial, "getprop init.svc.bootanim", 30).strip()
            times = self._processor_times(serial)
            busy = None
            if times and before and times[1] > before[1]:
                busy = 1 - (times[0] - before[0]) / (times[1] - before[1])
            calm = packages == last and animation != "running" and (times is None or (busy is not None and busy < 0.3))
            quiet = quiet + 1 if calm else 0
            last, before = packages, times
            if quiet >= (3 if times else 6):
                return ""
            if self._clock() >= until:
                return f"Android had not settled after {most:.0f} seconds" + (f", its processors were {busy:.0%} busy" if busy is not None else "")
            self._sleep(self._timing.settle_every)

    def _processor_times(self, serial: str) -> tuple[int, int] | None:
        """(idle, total) since the phone started."""
        try:
            words = self.adb.shell(serial, "head -n 1 /proc/stat", 30).split()
        except CommandFailed:
            return None
        if len(words) < 6 or words[0] != "cpu" or not all(x.isdigit() for x in words[1:]):
            return None
        numbers = [int(x) for x in words[1:9]]
        return numbers[3] + numbers[4], sum(numbers)

    def _uptime(self, serial: str) -> float:
        text = self.adb.shell(serial, "cat /proc/uptime", 30)
        m = re.match(r"(\d+(?:\.\d+)?)\s", text)
        if not m:
            raise FleetError("how long the phone has been up could not be read")
        return float(m[1])

    def _boot_id(self, serial: str) -> str:
        try:
            text = self.adb.shell(serial, "cat /proc/sys/kernel/random/boot_id", 30).strip()
        except CommandFailed:       # not every Android lets the shell read it; then the uptime has to do
            return ""
        return text if re.fullmatch(r"[0-9a-f-]{36}", text) else ""

    def _prove_loaded(self, runtime: Runtime, record: Record, out: Path, began: float, times: int = 1) -> None:
        """The emulator can boot fully without a word when the snapshot doesn't load. So the phone must have been up for longer
        than when the snapshot was saved, and longer than this start took, in the same boot. The log cannot prove it: the emulator
        holds its last lines back, "Successfully loaded" among them, until it ends (seen 2026-12-30). A failure in it counts."""
        text = _read(out)
        bad = _NOT_LOADED.search(text)
        if bad:
            raise FleetError(f"the snapshot did not load: {bad[0].strip()}.")
        until = self._clock() + self._timing.checks * times
        while True:
            try:
                uptime, boot_id = self._uptime(runtime.serial), self._boot_id(runtime.serial) if record.boot_id else ""
                break
            except (CommandFailed, FleetError) as error:        # no answer proves nothing either way, so ask again for a while
                if self._clock() >= until or not self._winproc.is_running(runtime.process):
                    raise FleetError(f"it could not be shown that the snapshot loaded: {error}") from None
                self._sleep(3)
        if uptime < record.uptime_s or uptime <= self._clock() - began or boot_id != record.boot_id:
            raise FleetError(f"the snapshot did not load: Android started again {uptime:.0f} seconds ago.")

    def _use(self, runtime: Runtime) -> None:
        until = self._clock() + self._timing.use
        while True:
            try:
                self.adb.shell(runtime.serial, "dd if=/dev/zero of=/data/local/tmp/fleet-try bs=1M count=20 && sync; rm -f /data/local/tmp/fleet-try", 60)
                self.adb.shell(runtime.serial, "service check package", 60)
            except CommandFailed as error:          # it answered, so it does not stand still
                log.info("%s: %s", runtime.serial, error)
            except PhoneLost as error:
                raise FleetError(f"the phone stopped answering after it had loaded: {error}") from error
            if self._clock() >= until:
                return
            self._sleep(2)

    def _count_failure(self, phone: PhoneDef, record: Record) -> None:
        """A state can be saved in a way that Android stands still each time it is loaded (seen 2026-12-30: six times out of six,
        4 minutes each). So it gets a second chance and no third: its project then sets it up again."""
        if record.failed + 1 < KEPT_TRIES:
            self.avds.keep(phone, replace(record, failed=record.failed + 1), KEPT)
        else:
            self.avds.forget(phone.name, KEPT)
            log.warning("%s: its kept state %s failed %s times in a row and is given up", phone.name, record.id, KEPT_TRIES)

    def _set_clock(self, phone: PhoneDef, serial: str, tries: int) -> None:
        """A project may have turned automatic time off before it kept the state (seen 2026-12-30). Then the clock goes on from
        the moment of saving, and nothing on the phone corrects it. On a full PC any phone can fall behind while it starts: 6 and
        12 seconds were seen, and each cost a full boot."""
        command, now = SET_CLOCK[tries % len(SET_CLOCK)], self._now()
        try:
            self.adb.shell(serial, command.format(s=now, ms=now * 1000), 60)
            said = "done"
        except (CommandFailed, PhoneLost) as error:
            said = str(error)[:200]
        log.info("%s: clock: %s: %s", phone.name, command.split("{")[0].rstrip(" @"), said)         # the next check says whether it helped

    def _check(self, phone: PhoneDef, runtime: Runtime, clean, report: Report, times: int) -> None:
        """All five checks, repeated while the only failures are ones that can still pass by themselves."""
        began, sets, report.clock = self._clock(), 0, ""
        while True:
            report.checks = checks.run_all(self.adb, runtime.serial, phone.name, clean, self._now)
            bad = [c for c in report.checks if not c.ok]
            if not bad:
                return
            only_clock = all(c.name == "clock" and c.value is not None for c in bad)
            passed = self._clock() - began
            # A slow phone can use up all the time before its clock was set once, so each way to set it gets its turn.
            late = passed >= self._timing.checks * times and not (only_clock and sets < 2 * len(SET_CLOCK))
            if late or not all(c.may_settle for c in bad) or not self._winproc.is_running(runtime.process):
                raise FleetError(f"{phone.name} failed its checks: {checks.failed(report.checks)}.")
            if only_clock:
                if sets >= 2 * len(SET_CLOCK) and passed >= CLOCK_WAIT_S and abs(bad[0].value) <= CLOCK_TOLD_S:
                    # An image without root. Starting again does not help and takes 10 minutes (four times in a row, 2027-01-02).
                    report.clock = checks.failed(bad)
                    log.warning("%s is lent all the same: %s", phone.name, report.clock)
                    return
                self._set_clock(phone, runtime.serial, sets)
                sets += 1
            self._sleep(2)

    def note(self, phone: PhoneDef) -> str:
        """What its borrower must know about this start."""
        reports = self.reports.get(phone.id)
        return reports[-1].clock if reports else ""

    # ---- waiting ----

    def _wait(self, worker: ProcessId, out: Path, record: Record | None, stall: float, most: float, look: Callable, what: str) -> None:
        """look() gives (done, a sign of how far it is). Fails when that sign and the emulator's log stand still for `stall` seconds."""
        began = moved = self._clock()
        last = None
        while True:
            done, sign = look()
            if done:
                return
            now = self._clock()
            text = _read(out)
            if record:
                bad = _NOT_LOADED.search(text)
                if bad:
                    raise FleetError(f"the snapshot did not load: {bad[0].strip()}.")
            if not self._winproc.is_running(worker):
                raise FleetError(f"the emulator ended by itself. Its last words: {_tail(text)}")
            if (sign, len(text)) != last:
                last, moved = (sign, len(text)), now
            if now - moved >= stall:
                raise FleetError(f"{what}: no progress for {stall:.0f} seconds. Last seen: {sign}.")
            if now - began >= most:
                raise FleetError(f"{what} within {most:.0f} seconds. Last seen: {sign}.")
            self._sleep(1)

    def _named(self, port: int, name: str) -> tuple[bool, str]:
        said = self._says(port)
        if said is not None and said != name:
            raise FleetError(f"port {port} answers as {said or 'nothing'!r}, not as {name}.")
        return said == name, "no answer"

    def _booted(self, runtime: Runtime) -> tuple[bool, str]:
        try:
            up = checks.check_up(self.adb, runtime.serial)
            if up.ok:
                return True, "up"
            properties = self.adb.shell(runtime.serial, "getprop", 30)      # services starting one by one show here
        except CommandFailed as error:
            return False, str(error)
        except PhoneLost as error:
            if "not found" in str(error):
                self.adb.attach(runtime.console_port)       # the emulator registers itself, but only once
            return False, "not connected yet"
        return False, f"{up.reason} ({len(properties.splitlines())} properties, {hash(properties) & 0xFFFF:04x})"

    def _find_worker(self, phone: PhoneDef, port: int, launcher: ProcessId, out: Path, most: float) -> ProcessId:
        """emulator.exe only launches qemu-system-*, which does the work."""
        until = self._clock() + most
        while True:
            for process, line in self._winproc.descendants(launcher):
                if "qemu-system" in line and _avd_and_port(line) == (phone.name, port):
                    return process
            if not self._winproc.is_running(launcher):
                raise FleetError(f"the emulator ended by itself. Its last words: {_tail(_read(out))}")
            if self._clock() >= until:
                raise FleetError(f"the emulator's own process did not appear within {most:.0f} seconds.")
            self._sleep(0.5)

    # ---- processes ----

    def _hold_policy(self, worker: ProcessId, set_it: bool) -> None:
        """On its CPUs and at low priority, as read back from the process that does the work."""
        wanted, people = cpu_set(self.settings.cpus), cpu_set(self.settings.people_cpus)
        if not wanted or wanted & people:
            raise FleetError(f"Phones may not use CPUs {self.settings.people_cpus}. Correct cpus in config.toml.")
        if set_it:
            self._winproc.set_policy(worker.pid, self.settings.cpus, PRIORITY)
        cpus, priority = self._winproc.read_policy(worker.pid)
        if cpu_set(cpus) != wanted or priority != PRIORITY:
            raise FleetError(f"the emulator runs on CPUs {cpus} at priority {priority}, not on {self.settings.cpus} at {PRIORITY}.")

    def _processes(self, name: str) -> list[tuple[ProcessId, int, bool]]:
        """(process, port, does it do the work) for this phone. The -avd on the command line has to be exactly its name."""
        out = []
        for prefix in ("qemu-system", "emulator"):
            for process, line in self._winproc.processes(prefix):
                avd, port = _avd_and_port(line)
                if avd == name and port:
                    out.append((process, port, prefix == "qemu-system"))
        return out

    def _end_all(self, phone: PhoneDef) -> None:
        """Asks the phone to stop, then ends exactly the processes that are left. Nothing else, such as netsimd, which all share."""
        name = own_name(phone.name)
        mine = self._processes(name)
        if not mine:
            self.avds.drop_boot_memory(name)
            return
        for port in {port for _, port, _ in mine}:
            if self._says(port) == name:        # else the port is someone else's by now
                try:
                    self.adb.console(f"emulator-{port}", "kill", timeout=20)
                except (FleetError, CommandFailed):
                    pass        # it may be gone before it answers
        until = self._clock() + self._timing.kill
        while self._clock() < until and any(self._winproc.is_running(p) for p, _, _ in mine):
            self._sleep(0.5)
        problems = []
        for process, _, _ in mine:
            if self._winproc.is_running(process):
                try:
                    self._winproc.end(process)
                except FleetError as error:
                    problems.append(str(error))
        wake = self._winproc.reset_wake_event()         # else the other headless emulators each use a full core while idle
        if str(wake).startswith("failed"):
            log.warning("the event that headless emulators share could not be reset: %s", wake)
        if any(self._winproc.is_running(p) for p, _, _ in mine):
            raise FleetError(f"{name} could not be stopped. {' '.join(problems)}".strip())
        self.avds.drop_boot_memory(name)

    # ---- small things ----

    def _own(self, phone: PhoneDef) -> None:
        if phone.kind != "emulator":
            raise FleetError(f"{phone.name} is not an emulator.")
        own_name(phone.name)

    def _runtime(self, port: int, process: ProcessId) -> Runtime:
        return Runtime(f"emulator-{port}", self.adb.server_port, port, process)

    def _says(self, port: int, tries: int = 1) -> str | None:
        """The name the emulator on this port gives, or None without an answer."""
        for left in range(tries - 1, -1, -1):
            try:
                return self.adb.console(f"emulator-{port}", "avd", "name", timeout=20).strip()
            except (FleetError, CommandFailed):
                if left:
                    self._sleep(2)
        return None

    def _connected(self, port: int) -> bool:
        """Known to our adb server; told about it again if not."""
        for attempt in range(2):
            try:
                if self.adb.run(f"emulator-{port}", "get-state", timeout=20).strip() == "device":
                    return True
                if attempt == 0:
                    self.adb.attach(port)
                    self._sleep(3)
            except (FleetError, CommandFailed):
                if attempt == 0:
                    try:
                        self.adb.attach(port)
                    except FleetError:
                        return False
                    self._sleep(3)
        return False

    def _environment(self) -> dict[str, str]:
        drop = {"ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_ADDRESS", "ANDROID_SERIAL", "ANDROID_SDK_HOME", "ANDROID_PREFS_ROOT", "ANDROID_USER_HOME",
                "ANDROID_EMULATOR_HOME", "ANDROID_LOG_TAGS", "ANDROID_EMULATOR_FEATURES"}
        env = {k: v for k, v in os.environ.items() if k.upper() not in drop}
        env.update({k: v for k, v in self.adb.env("").items() if k != "ANDROID_SERIAL"})
        env.update(ANDROID_HOME=str(self.settings.sdk), ANDROID_SDK_ROOT=str(self.settings.sdk), ANDROID_AVD_HOME=str(self.avds.home))
        return env

    def _old_logs(self, phone: PhoneDef) -> list[Path]:
        return sorted(self._folder.glob(f"{phone.name}.*.log"))

    def _new_log(self, phone: PhoneDef) -> Path:
        """A new file each time: an old one could say that an earlier snapshot loaded."""
        self._folder.mkdir(parents=True, exist_ok=True)
        for old in self._old_logs(phone)[:-(LOGS_KEPT - 1)]:
            try:
                old.unlink()
            except OSError:
                pass            # a helper process can hold it open
        return self._folder / f"{phone.name}.{time.time_ns()}.log"


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8", "replace")
    except FileNotFoundError:
        return ""


def _tail(text: str) -> str:
    return " / ".join(line.strip() for line in text.strip().splitlines()[-4:])[-600:] or "none"


def _avd_and_port(line: str) -> tuple[str | None, int | None]:
    avd = re.search(r'\s-avd\s+"?([^\s"]+)', line)
    port = re.search(r'\s-port\s+"?(\d+)', line)
    return avd[1] if avd else None, int(port[1]) if port else None
