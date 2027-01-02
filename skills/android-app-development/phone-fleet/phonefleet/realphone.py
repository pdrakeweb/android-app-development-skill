"""Real phones: who may borrow one, whether it is fit to lend, and putting it back as it was. SPEC.md section 6.

A real phone belongs to a person, so the rule here is to do too little rather than too much:

- Every command goes through PhoneCommands, which knows five reads and two changes. Nothing else can be sent.
- The two changes name one app id each, and only an id registered for this phone.
- An app that was on the phone before the fleet used it is never removed, even if its id is registered.
- Messages use the phone's registered name. Its serial number is taken out of every error.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable

from .contracts import FleetError, PhoneDef, Runtime

if TYPE_CHECKING:
    from .adb import Adb
    from .settings import RealPhone, Settings

LOWEST_BATTERY = 30         # percent, SPEC section 6
# A phone on a charger in a room usually sits at 25-35 C. Lithium batteries should not be charged above about 45 C, and phones slow
# themselves down before that. 40 is over normal use and under the point where the phone protects itself.
HOTTEST_BATTERY_C = 40.0
NOTE_LASTS_S = 6 * 3600
# Android's own scale: 0 is no slowing down, 1 is light. Even light slowing makes timings wrong, so only 0 will do.
HIGHEST_THERMAL_STATUS = 0

LOG_LINES = 20_000          # read from the phone, held in memory only
LOG_BYTES = 2_000_000       # kept, newest last
KEPT_DIFFERENCES = 5

_DONE = "fleet-done"        # printed by the phone after the last byte, so a cut connection is not taken for a short answer
_APP_ID = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+", re.ASCII)
_USB_SERIAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*", re.ASCII)      # no "host:port": adb is never opened to a network
# logcat -v threadtime -v uid: "12-27 20:14:01.123 10234  5123  5140 I Tag: text"
_LOG_LINE = re.compile(r"\d\d-\d\d \d\d:\d\d:\d\d\.\d+\s+(\d+)\s+\d+\s+\d+\s[VDIWEFS]\s")


def valid_app_id(app_id: object) -> bool:
    """A full Android package name and nothing else: no empty text, wildcard, slash, space, quote or '..'."""
    return isinstance(app_id, str) and len(app_id) <= 200 and _APP_ID.fullmatch(app_id) is not None


# ---- who may borrow ----

@dataclass(frozen=True)
class Lending:
    allowed: bool
    app_ids: tuple[str, ...]    # what the project may install; empty when refused
    reason: str                 # why not, with the fix; empty when allowed


def may_borrow(phone: RealPhone, project: str) -> Lending:
    if project not in phone.projects:
        return Lending(False, (), f"{project} may not borrow {phone.name}. The owner of this PC decides that, in config.toml.")
    ids = tuple(phone.app_ids.get(project, ()))
    if not ids:
        return Lending(False, (), f"{project} has no app ids for {phone.name}, so it could install nothing. "
                                  "Add them in config.toml.")
    for app_id in ids:
        if not valid_app_id(app_id):
            return Lending(False, (), f"{app_id!r} is not a full app id. Correct it for {phone.name} in config.toml.")
    return Lending(True, ids, "")


def registered_app_ids(phone: RealPhone) -> tuple[str, ...]:
    """Every id any project registered for this phone: what a reset removes. One bad id stops all of it."""
    ids: list[str] = []
    for project_ids in phone.app_ids.values():
        if isinstance(project_ids, str):
            raise FleetError(f"The app ids of {phone.name} must be a list. Correct config.toml.")
        for app_id in project_ids:
            if not valid_app_id(app_id):
                raise FleetError(f"{app_id!r} is not a full app id. Correct it for {phone.name} in config.toml.")
            if app_id not in ids:
                ids.append(app_id)
    return tuple(ids)


# ---- the only way to talk to a real phone ----

class PhoneCommands:
    """The whole list of what the fleet can send to a real phone. Anything else raises before adb is called."""

    READS = {
        "serial": "getprop ro.serialno",
        "android": "getprop ro.build.version.release",
        "battery": "dumpsys battery",
        "thermal": "dumpsys thermalservice",
        "packages": f"pm list packages --show-versioncode -U && echo {_DONE}",
        "log": f"logcat -d -b main,crash -v threadtime -v uid -t {LOG_LINES}",
    }
    CHANGES = {     # {id} is one checked app id
        "uninstall": "pm uninstall '{id}'",
        "remove files": "rm -rf '/sdcard/Android/data/{id}' '/sdcard/Android/media/{id}' '/sdcard/Android/obb/{id}'"
                        f" && echo {_DONE}",
    }

    def __init__(self, adb: Adb, phone: RealPhone):
        self._adb = adb
        self._phone = phone
        self._ids = registered_app_ids(phone)
        if not _USB_SERIAL.fullmatch(phone.serial) or phone.serial.startswith("emulator-"):
            raise FleetError(f"The serial number of {phone.name} is not that of a phone on a USB cable. Correct config.toml.")

    def read(self, what: str) -> str:
        if what not in self.READS:
            raise FleetError(f"Not sent to {self._phone.name}: {what!r} is not something the fleet reads.")
        return self._send(self._adb.shell, self.READS[what], timeout=60)

    def change(self, what: str, app_id: str) -> str:
        if what not in self.CHANGES:
            raise FleetError(f"Not sent to {self._phone.name}: {what!r} is not something the fleet does to a real phone.")
        if not valid_app_id(app_id) or app_id not in self._ids:
            raise FleetError(f"Not sent to {self._phone.name}: {app_id!r} is not registered for it.")
        return self._send(self._adb.shell, self.CHANGES[what].format(id=app_id), timeout=120)

    def connection(self) -> str:
        """'device' when it is connected and allows this PC. Otherwise adb's word for it, or its error."""
        try:
            self._send(lambda serial, timeout: self._adb.ensure_server(), timeout=30)
            return self._send(self._adb.run, "get-state", timeout=15).strip()
        except FleetError as error:
            return str(error)

    def _send(self, call: Callable, *args: str, timeout: float) -> str:
        try:
            return call(self._phone.serial, *args, timeout=timeout) or ""
        except Exception as error:      # adb.py's errors may name the serial number, and so may Windows' own
            problem = without_serial(f"{error}" or type(error).__name__, self._phone)
        # Raised out here so the original error, serial number and all, is not attached to this one.
        raise FleetError(f"{self._phone.name}: {problem}")


def without_serial(text: str, phone: RealPhone) -> str:
    return re.sub(re.escape(phone.serial), phone.name, text, flags=re.IGNORECASE)


# ---- reading what the phone says ----

@dataclass(frozen=True)
class App:
    version: str
    uids: frozenset[int] = frozenset()


def parse_packages(text: str) -> dict[str, App]:
    """From `pm list packages --show-versioncode -U`. Raises when the list is cut short, because a short list looks like
    apps that disappeared."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or lines[-1] != _DONE:
        raise FleetError("the list of apps was cut short. Check the cable")
    apps: dict[str, App] = {}
    for line in lines:
        if not line.startswith("package:"):
            continue
        name, *fields = line[len("package:"):].split()
        values = dict(field.split(":", 1) for field in fields if ":" in field)
        app = App(values.get("versionCode", "?"), frozenset(int(uid) for uid in values.get("uid", "").split(",") if uid.isdigit()))
        if name in apps:        # shared libraries can be there in two versions
            app = App("+".join(sorted({*apps[name].version.split("+"), app.version})), apps[name].uids | app.uids)
        apps[name] = app
    if "android" not in apps:   # Android itself is always in the list
        raise FleetError("the list of apps is not complete. Check the phone")
    return apps


def unfit(battery: str, thermal: str) -> str:
    """Why the phone should not be lent now, or ''. What can't be read counts as unfit: a guess would give wrong timings."""
    level = _number(r"^\s*level:\s*(-?\d+)", battery)
    scale = _number(r"^\s*scale:\s*(\d+)", battery) or 100
    tenths = _number(r"^\s*temperature:\s*(-?\d+)", battery)
    status = _number(r"^\s*Thermal Status:\s*(\d+)", thermal)
    if level is None or tenths is None:
        return "its battery could not be read"
    if level * 100 < LOWEST_BATTERY * scale:
        return f"its battery is at {level * 100 // scale}%. It is lent from {LOWEST_BATTERY}%. Leave it charging"
    if tenths / 10 >= HOTTEST_BATTERY_C:
        return f"its battery is at {tenths / 10:.0f} C. It is lent below {HOTTEST_BATTERY_C:.0f} C. Let it cool down"
    if status is None:
        return "Android did not say whether it is too hot"
    if status > HIGHEST_THERMAL_STATUS:
        return f"it is hot and slowing itself down (Android's heat level {status}). Let it cool down"
    return ""


def _number(pattern: str, text: str) -> int | None:
    found = re.search(pattern, text, re.MULTILINE)
    return int(found.group(1)) if found else None


def not_connected(state: str) -> str:
    """What to do about a phone that is not in state 'device'."""
    low = state.lower()
    if "unauthorized" in low:
        return "does not allow this PC. Unlock it and tap Allow for USB debugging"
    if "offline" in low:
        return "is offline. Unplug it and plug it in again"
    if "not found" in low or "no devices" in low or not low:
        return ("is not connected to the fleet's adb server. Check the cable. If it is plugged in, another adb server on this PC "
                "may be holding it")
    return f"is not ready: {state}"


# ---- other apps, before and after ----

@dataclass(frozen=True)
class Difference:
    missing: tuple[str, ...] = ()
    added: tuple[str, ...] = ()
    updated: tuple[str, ...] = ()       # a higher version: Android does this by itself
    changed: tuple[str, ...] = ()       # any other change of version

    def __bool__(self) -> bool:
        return bool(self.missing or self.added or self.updated or self.changed)

    @property
    def needs_a_look(self) -> bool:
        return bool(self.missing or self.added or self.changed)

    def __str__(self) -> str:
        parts = (("gone", self.missing), ("new", self.added), ("version changed", self.changed),
                 ("updated, which Android does by itself", self.updated))
        return "; ".join(f"{what}: {', '.join(names)}" for what, names in parts if names)


def compare(before: dict[str, str], after: dict[str, str]) -> Difference:
    """Both are app id -> version, without the registered ids."""
    updated, changed = [], []
    for name in sorted(before.keys() & after.keys()):
        old, new = before[name], after[name]
        if old != new:
            higher = old.isdigit() and new.isdigit() and int(new) > int(old)
            (updated if higher else changed).append(name)
    return Difference(tuple(sorted(before.keys() - after.keys())), tuple(sorted(after.keys() - before.keys())),
                      tuple(updated), tuple(changed))


# ---- what is remembered between commands, and across a restart of the manager ----

@dataclass
class Record:
    apps: dict[str, str]        # every app on the phone when the fleet last knew it was clean
    started: bool               # between start() and stop()
    differences: list[dict]     # newest last: {"at": seconds, "text", "look": bool}


class Records:
    """One small file per phone in the fleet's own folder. The file name holds a hash of the serial number, so another phone
    registered under the same name does not get this one's list."""

    def __init__(self, folder: Path, clock: Callable[[], float] = time.time):
        self.folder, self._clock = folder, clock

    def path(self, phone: RealPhone) -> Path:
        return self.folder / f"{file_name(phone)}-{hashlib.sha256(phone.serial.encode()).hexdigest()[:12]}.json"

    def load(self, phone: RealPhone) -> Record | None:
        try:
            data = json.loads(self.path(phone).read_text("utf-8"))
            return Record(dict(data["apps"]), bool(data["started"]), list(data["differences"]))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            problem = f"The fleet's notes about {phone.name} can't be read: {self.path(phone)}. Nothing on the phone was changed."
        raise FleetError(problem)

    def saved_at(self, phone: RealPhone) -> float:
        try:
            return float(json.loads(self.path(phone).read_text("utf-8"))["at"])
        except (OSError, ValueError, KeyError, TypeError):
            return 0.0          # one of an older version says nothing, so it is too old

    def save(self, phone: RealPhone, record: Record) -> None:
        path = self.path(phone)
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            fresh = path.with_suffix(".new")
            fresh.write_text(json.dumps({**vars(record), "at": self._clock()}, indent=1), "utf-8")
            os.replace(fresh, path)
        except OSError as error:
            raise FleetError(f"The fleet's notes about {phone.name} can't be saved: {error}") from None


def file_name(phone: RealPhone) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", phone.name)


# ---- the backend ----

class RealPhoneBackend:
    """contracts.Backend for kind "real"."""

    def __init__(self, settings: Settings, adb: Adb, folder: Path | None = None, clock: Callable[[], float] = time.time):
        if folder is None:
            from . import settings as settings_module
            folder = settings_module.HOME / "real-phones"
        self._settings = settings
        self._adb = adb
        self._records = Records(folder, clock)
        self._clock = clock

    def start(self, phone: PhoneDef, slow: bool = False) -> Runtime:
        real = self._registered(phone)
        commands = self._connect(real)
        self._check_fit(real, commands)
        record = self._records.load(real)
        if record and record.started:
            # The manager or the cable stopped in the middle of a loan. The list from before that loan still stands, for a while:
            # later, an app that is there now may be its owner's own.
            if self._clock() - self._records.saved_at(real) > NOTE_LASTS_S:
                raise FleetError(f"{real.name} was last used {(self._clock() - self._records.saved_at(real)) / 3600:.0f} hours ago and was not cleaned then. "
                                 f"Remove the test apps by hand, then delete {self._records.path(real)}.")
            self._clean(real, commands, record)
        else:
            apps = self._apps(real, commands)
            self._refuse_owned(real, apps)
            self._records.save(real, Record(_versions(apps), True, record.differences if record else []))
        return self._runtime(real)

    def reset(self, phone: PhoneDef, runtime: Runtime | None = None) -> Runtime:
        real = self._registered(phone)
        record = self._records.load(real)
        if record is None or not record.started:
            raise FleetError(f"There is no list of the apps {real.name} had before this loan, so nothing was removed. "
                             "Remove the test apps by hand.")
        commands = self._connect(real)
        self._clean(real, commands, record)
        self._check_fit(real, commands)     # it goes straight to the next borrower, without another start()
        return self._runtime(real)

    def stop(self, phone: PhoneDef, runtime: Runtime | None = None) -> None:
        """Nothing is sent to the phone. The fleet only notes that it no longer uses it."""
        real = self._registered(phone)
        record = self._records.load(real)
        if record and record.started:
            record.started = False
            self._records.save(real, record)

    def running(self, phones: list[PhoneDef]) -> dict[str, Runtime]:
        """Connected phones that the fleet had started. One that is only plugged in has not been checked, so it is not
        running."""
        found = {}
        for phone in phones:
            if phone.kind != "real":
                continue
            try:
                real = self._registered(phone)
                record = self._records.load(real)
                if record and record.started:
                    self._connect(real)
                    found[phone.id] = self._runtime(real)
            except FleetError:
                continue        # `phone doctor` says why
        return found

    def alive(self, phone: PhoneDef, runtime: Runtime) -> bool:
        try:
            real = self._registered(phone)
            return runtime.serial == real.serial and PhoneCommands(self._adb, real).connection() == "device"
        except FleetError:
            return False

    def save_logs(self, phone: PhoneDef, runtime: Runtime, folder: str) -> None:
        """Only lines written by the registered apps. The rest of a real phone's log can hold its owner's private data, so it is
        dropped in memory and never reaches the disk. Call this before reset(): a removed app has no number to look for."""
        real = self._registered(phone)
        commands = self._connect(real)
        ours: set[int] = set()
        others: set[int] = set()
        for name, app in self._apps(real, commands).items():
            (ours if name in registered_app_ids(real) else others).update(app.uids)
        ours -= others          # a number shared with another app would bring that app's lines too
        kept = keep_log_lines(commands.read("log"), ours) if ours else ""
        kept = kept.encode("utf-8", "replace")[-LOG_BYTES:].decode("utf-8", "ignore")
        head = (f"{real.name}, a real phone. Only lines written by the registered apps are kept; Android's own lines about them "
                "are not.\n")
        if not ours:
            head += "No registered app was installed, or it shares its user number with another app.\n"
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
            (Path(folder) / f"{file_name(real)}-logcat.txt").write_text(head + without_serial(kept, real), "utf-8")
        except OSError as error:
            raise FleetError(f"The log of {real.name} could not be saved: {error}") from None

    def why_unfit(self, phone: PhoneDef) -> str:
        """Why it should not be lent right now, or ''. For the service, just before a phone that has stood ready is lent."""
        try:
            real = self._registered(phone)
            self._check_fit(real, self._connect(real))
            return ""
        except FleetError as error:
            return str(error)

    def note(self, phone: PhoneDef) -> str:
        """The newest difference in other apps that a person should look at, for a week, or ''. For `phone list`."""
        try:
            real = self._registered(phone)
            record = self._records.load(real)
        except FleetError as error:
            return str(error)
        week_ago = self._clock() - 7 * 24 * 3600
        for difference in reversed(record.differences if record else []):
            if difference["look"] and difference["at"] > week_ago:
                return f"other apps changed {_when(difference)}: {difference['text']}"
        return ""

    def doctor_lines(self) -> list[str]:
        """For `phone doctor`. Reads registered phones only, changes nothing, and never raises."""
        lines = []
        for real in self._settings.real_phones:
            try:
                self._doctor(real, lines)
            except FleetError as error:
                lines.append(f"look: {error}")      # the lines before it still stand
        return lines or ["ok: no real phone is registered"]

    # ---- parts ----

    def _doctor(self, real: RealPhone, lines: list[str]) -> None:
        self._only_registration(real)
        for project in real.projects:
            lending = may_borrow(real, project)
            if not lending.allowed:
                lines.append(f"look: {lending.reason}")
        record = self._records.load(real)
        for difference in record.differences if record else []:
            lines.append(f"{'look' if difference['look'] else 'ok'}: {real.name}, other apps at the reset of "
                         f"{_when(difference)}: {difference['text']}")
        commands = self._connect(real)
        android = commands.read("android").strip()
        if android.split(".")[0] != str(real.android):
            lines.append(f"look: {real.name} has Android {android or '?'}, but is registered as {real.android}. "
                         "Correct config.toml.")
        if not (record and record.started):
            self._refuse_owned(real, self._apps(real, commands))
        self._check_fit(real, commands)
        lines.append(f"ok: {real.name} is connected, charged and cool")

    def _registered(self, phone: PhoneDef) -> RealPhone:
        matches = [real for real in self._settings.real_phones if real.name == phone.name]
        if phone.kind != "real" or not matches:
            raise FleetError(f"{phone.name} is not a registered real phone, so it was not touched.")
        self._only_registration(matches[0])
        return matches[0]

    def _only_registration(self, real: RealPhone) -> None:
        for other in self._settings.real_phones:
            if other is not real and (other.name == real.name or other.serial == real.serial):
                raise FleetError(f"{real.name} is registered twice, by name or by serial number. Correct config.toml.")

    def _connect(self, real: RealPhone) -> PhoneCommands:
        commands = PhoneCommands(self._adb, real)
        state = commands.connection()
        if state != "device":
            raise FleetError(f"{real.name} {not_connected(state)}.")
        # adb was asked for this serial number; the phone itself has to agree.
        if commands.read("serial").strip() != real.serial:
            raise FleetError(f"The phone that answers is not {real.name}: its serial number is another one. It was not touched.")
        return commands

    def _check_fit(self, real: RealPhone, commands: PhoneCommands) -> None:
        reason = unfit(commands.read("battery"), commands.read("thermal"))
        if reason:
            raise FleetError(f"{real.name} is not lent now: {reason}.")

    def _apps(self, real: RealPhone, commands: PhoneCommands) -> dict[str, App]:
        try:
            return parse_packages(commands.read("packages"))
        except FleetError as error:
            raise FleetError(str(error) if real.name in str(error) else f"{real.name}: {error}.") from None

    def _refuse_owned(self, real: RealPhone, before: Iterable[str]) -> None:
        """An app that was there first is its owner's. Compared without case, as the phone's storage does for folder names."""
        there = {name.lower(): name for name in before}
        for app_id in registered_app_ids(real):
            if app_id.lower() in there:
                raise FleetError(f"{there[app_id.lower()]} was on {real.name} before the fleet used it. A reset would delete it "
                                 "and its data, so nothing was removed. If it holds nothing to keep, uninstall it by hand.")

    def _clean(self, real: RealPhone, commands: PhoneCommands, record: Record) -> None:
        ids = registered_app_ids(real)
        self._refuse_owned(real, record.apps)
        installed = self._apps(real, commands)
        for app_id in ids:
            if app_id in installed:
                answer = commands.change("uninstall", app_id).strip()
                if answer.splitlines()[-1:] != ["Success"]:
                    raise FleetError(f"{app_id} was not removed from {real.name}: "
                                     f"{without_serial(answer, real) or 'no answer. Check the cable'}")
            if commands.change("remove files", app_id).split() != [_DONE]:
                raise FleetError(f"The files of {app_id} were not all removed from {real.name}.")
        after = self._apps(real, commands)
        left = [app_id for app_id in ids if app_id in after]
        if left:
            raise FleetError(f"Still on {real.name} after the reset: {', '.join(left)}.")
        difference = compare(record.apps, _versions(after))
        differences = record.differences
        if difference:
            differences = [*differences, {"at": self._clock(), "text": str(difference), "look": difference.needs_a_look}]
        self._records.save(real, Record(_versions(after), True, _keep(differences)))

    def _runtime(self, real: RealPhone) -> Runtime:
        return Runtime(real.serial, self._settings.adb_server_port)


def _versions(apps: dict[str, App]) -> dict[str, str]:
    return {name: app.version for name, app in apps.items()}


def _when(difference: dict) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(difference["at"]))


def _keep(differences: list[dict]) -> list[dict]:
    """The newest few of each sort, so that Android's own updates don't push out one that needs a look."""
    look = [d for d in differences if d["look"]][-KEPT_DIFFERENCES:]
    fine = [d for d in differences if not d["look"]][-1:]
    return [d for d in differences if d in look or d in fine]


def keep_log_lines(log: str, uids: set[int]) -> str:
    """Lines whose user number is one of these. A line that can't be read is dropped, not kept."""
    kept = []
    for line in log.splitlines():
        found = _LOG_LINE.match(line)
        if found and int(found.group(1)) in uids:
            kept.append(line)
    return "".join(f"{line}\n" for line in kept)


def doctor_lines(settings: Settings, adb: Adb, folder: Path | None = None) -> list[str]:
    return RealPhoneBackend(settings, adb, folder).doctor_lines()
