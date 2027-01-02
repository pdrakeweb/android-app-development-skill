"""Settings from config.toml. A wrong file is refused with the line to fix, never half used."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from .avd import IMAGES
from .contracts import PhoneDef, Refused

SCREENS = ("small", "normal", "big")        # big: a small screen, 8 GB of memory
NORMAL_SLOTS = 2            # each phone definition takes gigabytes of disk, and a pair needs two


def home() -> Path:
    return Path(os.environ.get("PHONE_FLEET_HOME") or Path.home() / ".config" / "phone-fleet")


def __getattr__(name: str):
    # settings.HOME is read each time, so a test that sets PHONE_FLEET_HOME after the import is still kept out of the real folder.
    if name == "HOME":
        return home()
    raise AttributeError(name)


def _sdk() -> Path:
    local = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    return Path(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or Path(local) / "Android" / "Sdk")


def cpu_count() -> int:
    """Windows puts more than 64 in groups, and a process is held on CPUs of its first group only."""
    return min(64, os.cpu_count() or 1)


def people_count(cpus: int) -> int:
    """How many of the first CPUs stay free for people when nobody said: a third, at least 4, but never more than half."""
    third = -(-cpus // 3)
    return max(1, min(cpus // 2, max(4, third + third % 2)))


def _people() -> str:
    return f"0-{people_count(cpu_count()) - 1}"


def cpu_set(text: str) -> frozenset[int]:
    """"0-7,12" as numbers. Empty when it can't be read."""
    out: set[int] = set()
    for part in text.split(","):
        m = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", part)
        if not m or int(m[2] or m[1]) < int(m[1]) or int(m[2] or m[1]) > 63:
            return frozenset()
        out.update(range(int(m[1]), int(m[2] or m[1]) + 1))
    return frozenset(out)


def _others(people: str) -> str:
    from .winproc import format_cpus
    return format_cpus(sum(1 << c for c in range(cpu_count()) if c not in cpu_set(people)))


@dataclass(frozen=True)
class RealPhone:
    name: str
    serial: str
    android: int
    projects: tuple[str, ...]
    app_ids: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Kept:
    """Two phones that keep a saved state for one project."""
    project: str
    name: str
    android: int
    port: int               # of the first phone; the second one has the next even port
    screen: str = "small"


@dataclass(frozen=True)
class Tests:
    """How `phone test` runs one project's phone tests."""
    project: str
    repo: str                       # on GitHub: "owner/name"
    build: tuple[str, ...]          # Gradle tasks that build the app and its tests
    run: tuple[str, ...]            # Gradle tasks that run them on the connected phone
    workflow: str = "phone-test.yml"


@dataclass(frozen=True)
class Settings:
    standard: int = 4
    most: int = 8
    gb_each: float = 4.5
    gb_android: dict[int, float] = field(default_factory=lambda: {17: 6.5})
    gb_free: float = 10.0
    people_cpus: str = field(default_factory=_people)       # always left to people: no phone runs there
    cpus: str = ""                  # for phones; "" means all the others
    idle_stop_s: int = 600
    loan_minutes: int = 30
    builds: int = 4                 # at once, on the whole PC
    gradle: str = ""                # what the projects should share; `phone build` warns about another. "" for no warning
    androids: tuple[int, ...] = (12, 16, 17)
    default_android: int = 17
    adb_server_port: int = 5237
    ports: tuple[int, int] = (5586, 5680)
    sdk: Path = field(default_factory=_sdk)
    real_phones: tuple[RealPhone, ...] = ()
    kept: tuple[Kept, ...] = ()
    github_jobs: int = 8            # at once
    github_minutes: int = 1800      # a month
    tests: tuple[Tests, ...] = ()

    def __post_init__(self):
        if not self.cpus:
            object.__setattr__(self, "cpus", _others(self.people_cpus))


def load() -> Settings:
    path = home() / "config.toml"
    try:
        text = path.read_text("utf-8-sig")          # Notepad and PowerShell may put a mark in front
    except FileNotFoundError:
        return Settings()
    except (OSError, UnicodeDecodeError) as e:
        raise Refused(f"Cannot read {path}: {e}") from e
    return parse(text, path)


def parse(text: str, path: Path) -> Settings:
    """path is only for the messages."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise Refused(f"{path} is not valid: {e}") from e

    def wrong(key: str, why: str):
        found = [n for n, line in enumerate(text.splitlines(), 1) if re.search(rf"(?<![\w-])[\"']?{re.escape(key)}[\"']?\s*[=\].]", line)]
        raise Refused(f"{path}{f', line {found[0]}' if found else ''}: {key} {why}")

    def number(key, value, low, high=None, kind=int):
        if isinstance(value, bool) or not isinstance(value, (int, float) if kind is float else int):
            wrong(key, "must be a number" if kind is float else "must be a whole number")
        if not (value >= low and (high is None or value <= high)):
            wrong(key, f"must be {low} or more" if high is None else f"must be from {low} to {high}")
        return kind(value)

    def text_of(key, value):
        if not isinstance(value, str) or not value.strip():
            wrong(key, "must be text in quotes")
        return value

    def texts(key, value):
        if not isinstance(value, list):
            wrong(key, "must be a list of texts in [ ]")
        return tuple(text_of(key, v) for v in value)

    known = {f.name for f in fields(Settings)}
    for key in raw:
        if key not in known:
            wrong(key, f"is not a setting. The settings are: {', '.join(sorted(known))}")
    s = dict(raw)
    for key, low, high in (("standard", 1, 40), ("most", 1, 40), ("idle_stop_s", 1, None), ("loan_minutes", 1, None), ("builds", 1, 40), ("github_jobs", 1, 40), ("github_minutes", 0, None),
                           ("default_android", 1, None), ("adb_server_port", 1024, 65535)):
        if key in s:
            s[key] = number(key, s[key], low, high)
    for key, low in (("gb_each", 0.5), ("gb_free", 0)):
        if key in s:
            s[key] = number(key, s[key], low, kind=float)
    if "gb_android" in s:
        if not isinstance(s["gb_android"], dict) or not all(k.isdigit() for k in s["gb_android"]):
            wrong("gb_android", 'must look like { "17" = 6.5 }')
        s["gb_android"] = {int(k): number("gb_android", v, 0.5, kind=float) for k, v in s["gb_android"].items()}
    if "androids" in s:
        if not isinstance(s["androids"], list) or not s["androids"]:
            wrong("androids", "must be a list such as [12, 16, 17]")
        if unknown := [v for v in s["androids"] if v not in IMAGES]:
            wrong("androids", f"has {unknown[0]!r}, but the fleet only knows Android {', '.join(map(str, IMAGES))}")
        s["androids"] = tuple(dict.fromkeys(number("androids", v, 1) for v in s["androids"]))
    for key in ("people_cpus", "cpus"):
        if key in s and not cpu_set(text_of(key, s[key])):
            wrong(key, 'must look like "8-23", with numbers up to 63')
    if "ports" in s:
        p = s["ports"]
        if not isinstance(p, list) or len(p) != 2:
            wrong("ports", "must be two numbers such as [5586, 5680]")
        s["ports"] = p = tuple(number("ports", v, 5554, 5682) for v in p)
        if p[0] % 2 or p[1] % 2 or p[0] > p[1]:
            wrong("ports", "must be even, the lower one first")
    if "gradle" in s and not isinstance(s["gradle"], str):
        wrong("gradle", 'must be text in quotes, such as "9.9.4"')
    if "sdk" in s:
        s["sdk"] = Path(text_of("sdk", s["sdk"]))
    if "real_phones" in s:
        if not isinstance(s["real_phones"], list) or not all(isinstance(r, dict) for r in s["real_phones"]):
            wrong("real_phones", "must be written as [[real_phones]]")
        phones, need = [], {"name", "serial", "android", "projects"}
        for r in s["real_phones"]:
            for key in r:
                if key not in need | {"app_ids"}:
                    wrong(key, "is not a setting of a real phone")
            if missing := need - set(r):
                wrong("real_phones", f"has a phone without {', '.join(sorted(missing))}")
            ids = r.get("app_ids", {})
            if not isinstance(ids, dict):
                wrong("app_ids", 'must look like { MyProject = ["com.example.app"] }')
            projects = texts("projects", r["projects"])
            for project in ids:
                if project not in projects:
                    wrong(project, "has app_ids but is not in this phone's projects")
            phones.append(RealPhone(text_of("name", r["name"]), text_of("serial", r["serial"]), number("android", r["android"], 1),
                                    projects, {k: texts(k, v) for k, v in ids.items()}))
        for key in ("name", "serial"):
            values = [getattr(p, key) for p in phones]
            if len(set(values)) < len(values):
                wrong(key, "is used by two real phones")
        s["real_phones"] = tuple(phones)
    if "kept" in s:
        if not isinstance(s["kept"], list) or not all(isinstance(k, dict) for k in s["kept"]):
            wrong("kept", "must be written as [[kept]]")
        need, all_kept = {"project", "name", "android", "port"}, []
        for k in s["kept"]:
            for key in k:
                if key not in need | {"screen"}:
                    wrong(key, "is not a setting of a kept pair")
            if missing := need - set(k):
                wrong("kept", f"has a pair without {', '.join(sorted(missing))}")
            pair = Kept(text_of("project", k["project"]), text_of("name", k["name"]), number("android", k["android"], 1),
                        number("port", k["port"], 5554, 5680), k.get("screen", "small"))
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,15}", pair.name):
                wrong("name", f"{pair.name!r} may have only small letters, digits and _, 16 at most")
            if pair.screen not in SCREENS:
                wrong("screen", f"must be {' or '.join(SCREENS)}")
            if pair.port % 2:
                wrong("port", "must be even")
            all_kept.append(pair)
        s["kept"] = tuple(all_kept)
    if "tests" in s:
        if not isinstance(s["tests"], list) or not all(isinstance(t, dict) for t in s["tests"]):
            wrong("tests", "must be written as [[tests]]")
        need, suites = {"project", "repo", "build", "run"}, []
        for t in s["tests"]:
            for key in t:
                if key not in need | {"workflow"}:
                    wrong(key, "is not a setting of a project's tests")
            if missing := need - set(t):
                wrong("tests", f"has a project without {', '.join(sorted(missing))}")
            suite = Tests(text_of("project", t["project"]), text_of("repo", t["repo"]), texts("build", t["build"]), texts("run", t["run"]),
                          text_of("workflow", t.get("workflow", "phone-test.yml")))
            if not re.fullmatch(r"[\w-]+/[\w.-]+", suite.repo):
                wrong("repo", 'must look like "owner/name"')
            if not re.fullmatch(r"[\w-]+\.ya?ml", suite.workflow):
                wrong("workflow", 'must be a file name such as "phone-test.yml"')
            for key in ("build", "run"):
                if not getattr(suite, key) or not all(re.fullmatch(r"[\w:.,=#/-]+", task) for task in getattr(suite, key)):
                    wrong(key, 'must be Gradle tasks such as [":app:assembleDebugAndroidTest"], without spaces')
            suites.append(suite)
        if len({t.project.lower() for t in suites}) < len(suites):
            wrong("tests", "has the same project twice")
        s["tests"] = tuple(suites)
    out = Settings(**s)
    if cpu_set(out.cpus) & cpu_set(out.people_cpus):
        wrong("cpus" if "cpus" in raw else "people_cpus", f"does not fit: phones would use CPUs of {out.people_cpus}, which people_cpus keeps for people")
    if not cpu_set(out.cpus):
        wrong("people_cpus", "leaves no CPU for phones")
    if beyond := [c for c in cpu_set(out.cpus) if c >= cpu_count()]:
        wrong("cpus", f"has CPU {min(beyond)}, but this PC has only 0-{cpu_count() - 1}")
    ports = sorted(k.port for k in out.kept)
    # Other phones have their own ports below these (phone_defs).
    if any(not out.ports[1] - 18 <= p <= out.ports[1] - 2 for p in ports) or any(b - a < 4 for a, b in zip(ports, ports[1:])):
        wrong("port", f"must be from {out.ports[1] - 18} to {out.ports[1] - 2}, and 4 apart for each pair")
    names = [p.name for p in phone_defs(out) if p.kept]
    if len(set(names)) < len(names):
        wrong("kept", "has the same pair twice")
    if wrong_android := [k.android for k in out.kept if k.android not in out.androids]:
        wrong("kept", f"has Android {wrong_android[0]}, which is not in androids")
    if out.most < out.standard:
        wrong("most" if "most" in raw else "standard", f"does not fit: most ({out.most}) must be at least standard ({out.standard})")
    if out.default_android not in out.androids:
        wrong("default_android" if "default_android" in raw else "androids", f"does not fit: default_android ({out.default_android}) must be in androids")
    return out


def phone_defs(settings: Settings) -> list[PhoneDef]:
    """Every phone that can exist, lowest slot first. An emulator's definition is only made when it is first needed."""
    out = []
    low, last = settings.ports[0], settings.ports[1] - 20       # the last ten are for kept pairs
    places = max(1, (last - low) // 2 + 1)
    for android in settings.androids:
        for screen in SCREENS:
            for slot in range(1, (settings.most if screen == "small" else NORMAL_SLOTS if screen == "normal" else 1) + 1):
                name = f"fleet_a{android}_{screen}_{slot}"
                out.append(PhoneDef(name, "emulator", android, screen, slot, name, port=low + 2 * (len(out) % places)))
    for k in settings.kept:
        for slot in (1, 2):
            name = f"fleet_kept_{re.sub('[^a-z0-9]', '_', k.project.lower())[:20]}_{k.name}_{slot}"
            out.append(PhoneDef(name, "emulator", k.android, k.screen, slot, name, (k.project,), k.name, k.port + 2 * (slot - 1)))
    for slot, r in enumerate(settings.real_phones, 1):
        out.append(PhoneDef(f"real_{r.name}", "real", r.android, "normal", slot, r.name, r.projects))
    return out
