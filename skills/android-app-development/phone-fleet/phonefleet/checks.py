"""The five checks after every start and reset (SPEC section 5). Each gives a plain reason when it fails.
A check that can't be read has failed."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable, Iterable

from .adb import Adb, CommandFailed, PhoneLost

CLOCK_LIMIT_S = 5.0
NAMES = ("name", "up", "packages", "clock", "lock screen")
_LOCK_COMMAND = "dumpsys window policy; dumpsys activity activities | grep -i keyguard; true"


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    reason: str = ""            # empty when it passed
    may_settle: bool = False    # it can still pass by itself: Android is busy, or its clock is about to be set
    value: float | None = None  # clock only: seconds the phone is ahead


def failed(checks: Iterable[Check]) -> str:
    return "; ".join(c.reason for c in checks if not c.ok)


def _unread(name: str, what: str, error: Exception) -> Check:
    return Check(name, False, f"{what} could not be read: {error}", may_settle=True)


def check_name(adb: Adb, serial: str, expected: str) -> Check:
    try:
        name = adb.console(serial, "avd", "name", timeout=20).strip()
    except (PhoneLost, CommandFailed) as error:
        return _unread("name", "the phone's name", error)
    if name != expected:
        return Check("name", False, f"{serial} says it is {name or 'nothing'!r}, not {expected}")
    return Check("name", True)


def check_up(adb: Adb, serial: str) -> Check:
    try:
        booted = adb.shell(serial, "getprop sys.boot_completed", 30).strip()
        service = adb.shell(serial, "service check package", 30).strip()
        path = adb.shell(serial, "pm path android", 60).strip() if booted == "1" else ""
    except (PhoneLost, CommandFailed) as error:
        return _unread("up", "whether Android is up", error)
    if booted != "1":
        return Check("up", False, "Android has not finished starting", may_settle=True)
    # "Service package: not found" also contains "found". A listed service can still hang, so it has to answer something too.
    if not re.search(r"package:\s+found", service) or not path.startswith("package:"):
        return Check("up", False, "Android's package service does not answer", may_settle=True)
    return Check("up", True)


def read_packages(adb: Adb, serial: str) -> frozenset[str]:
    """The installed apps. Raises PhoneLost when the list is empty or makes no sense: that is not a phone without apps."""
    lines = [line.strip() for line in adb.shell(serial, "pm list packages", 60).splitlines() if line.strip()]
    wrong = [line for line in lines if not re.fullmatch(r"package:[A-Za-z0-9_.]+", line)]
    names = frozenset(line[len("package:"):] for line in lines)
    if wrong or "android" not in names:
        raise PhoneLost(f"the list of apps on {serial} makes no sense: {(wrong or lines or ['it is empty'])[0][:100]}")
    return names


def check_packages(adb: Adb, serial: str, clean: Iterable[str]) -> Check:
    clean = frozenset(clean)
    if "android" not in clean:
        return Check("packages", False, "there is no clean list of apps to compare with")
    try:
        extra = sorted(read_packages(adb, serial) - clean)
    except (PhoneLost, CommandFailed) as error:
        return _unread("packages", "the list of apps", error)
    if extra:
        more = f" and {len(extra) - 5} more" if len(extra) > 5 else ""
        return Check("packages", False, f"apps that should not be there: {', '.join(extra[:5])}{more}")
    return Check("packages", True)


def check_clock(adb: Adb, serial: str, now: Callable[[], float] = time.time) -> Check:
    """The phone read its clock somewhere between `before` and `after`, so its error lies between two bounds. It passes only
    when both are within the limit, and is called wrong only when neither can be; a slow answer is asked again."""
    slowest = 0.0
    for _ in range(4):
        try:
            before = now()
            text = adb.shell(serial, "date +%s.%N", 20).strip()
            after = now()
        except (PhoneLost, CommandFailed) as error:
            return _unread("clock", "the phone's clock", error)
        if not re.fullmatch(r"\d{9,11}\.\d{1,9}", text):
            return Check("clock", False, f"the phone's clock could not be read: it said {text[:40]!r}", may_settle=True)
        low, high = float(text) - after, float(text) - before       # how far ahead the phone is, at least and at most
        if high < low:
            continue            # this PC's own clock was set back in between
        middle = (low + high) / 2
        if -CLOCK_LIMIT_S <= low and high <= CLOCK_LIMIT_S:
            return Check("clock", True, value=middle)
        if low > CLOCK_LIMIT_S or high < -CLOCK_LIMIT_S:
            return Check("clock", False, f"the phone's clock is {abs(middle):.0f} seconds {'ahead' if middle > 0 else 'behind'}",
                         may_settle=True, value=middle)
        slowest = max(slowest, high - low)
    return Check("clock", False, f"the phone's clock could not be read closely enough: an answer took {slowest:.0f} seconds", may_settle=True)


def check_lock(adb: Adb, serial: str) -> Check:
    try:
        text = adb.shell(serial, _LOCK_COMMAND, 60)
    except (PhoneLost, CommandFailed) as error:
        return _unread("lock screen", "the lock screen", error)
    # Android writes it in three places, not all in every version: showing= and mIsShowing= under KeyguardServiceDelegate,
    # and mKeyguardShowing= or KeyguardShowing= under KeyguardController.
    policy = text[text.find("KeyguardServiceDelegate"):] if "KeyguardServiceDelegate" in text else ""
    seen = re.findall(r"(?:^|\s)(?:showing|mIsShowing)=(true|false)\b", policy) + re.findall(r"\bm?KeyguardShowing=(true|false)\b", text)
    if not seen:
        return Check("lock screen", False, "the lock screen could not be read: Android did not mention it", may_settle=True)
    if "true" in seen:
        return Check("lock screen", False, "the lock screen is showing", may_settle=True)
    if re.search(r"(?:^|\s)secure=true\b", policy):
        return Check("lock screen", False, "a PIN or password is set")
    return Check("lock screen", True)


def run_all(adb: Adb, serial: str, name: str, clean: Iterable[str], now: Callable[[], float] = time.time) -> list[Check]:
    """All five, always. After a wrong or missing name nothing else is asked: it would be another phone's answer."""
    first = check_name(adb, serial, name)
    if not first.ok:
        return [first] + [Check(n, False, f"{n}: not checked, because the name is wrong", first.may_settle) for n in NAMES[1:]]
    return [first, check_up(adb, serial), check_packages(adb, serial, clean), check_clock(adb, serial, now), check_lock(adb, serial)]
