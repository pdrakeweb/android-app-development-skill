"""`phone setup`: what this PC has, what to ask its owner, and writing the answers to config.toml.

It asks nothing itself. It prints the questions with a suggested answer each, so that an agent can put them to a person; then
`phone setup --set key=value ...` writes them. Nothing is downloaded or started.
"""
from __future__ import annotations

import os
import re
import shutil
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any

from . import avd, programs, settings as settings_module, winproc
from .contracts import FleetError, Refused

KEYS = ("people_cpus", "cpus", "most", "standard", "androids", "default_android", "builds", "gradle", "github_minutes", "github_jobs", "sdk",
        "gb_each", "gb_free", "idle_stop_s", "loan_minutes")
HEAD = "# Settings of the phone fleet on this PC. `phone setup` shows them; `phone doctor` checks them.\n"


def look() -> dict:
    """Facts only. Each thing that is missing comes with what to do about it."""
    sdk = settings_module.Settings().sdk
    try:
        sdk = settings_module.load().sdk
    except Refused:
        pass
    installed = []
    for android in avd.IMAGES:
        try:
            avd.Avds(sdk).image(android)
            installed.append(android)
        except FleetError:
            pass
    missing = [name for name, file in (("the Android platform tools (adb)", "platform-tools/adb.exe"), ("the Android emulator", "emulator/emulator.exe"))
               if not (sdk / file).is_file()]
    return {"cpus": settings_module.cpu_count(), "memory_gb": round(winproc.total_gb()), "free_gb": round(winproc.free_gb()),
            "sdk": str(sdk), "missing": missing, "androids_installed": installed, "androids_possible": list(avd.IMAGES),
            "gh": programs.find("gh") is not None}


def suggest(facts: dict) -> dict[str, Any]:
    cpus, people = facts["cpus"], settings_module.people_count(facts["cpus"])
    most = max(1, min(8, (cpus - people) // 2, int(facts["memory_gb"] // 6)))
    androids = facts["androids_installed"] or [max(facts["androids_possible"])]
    return {"people_cpus": f"0-{people - 1}", "most": most, "standard": min(4, most), "androids": androids, "default_android": max(androids),
            "builds": max(1, min(4, cpus // 4, int(facts["memory_gb"] // 12))), "gradle": "", "github_minutes": 0}


def questions(facts: dict) -> list[dict]:
    """In the order to ask them. `sets` says which settings an answer changes."""
    s = suggest(facts)
    people = settings_module.people_count(facts["cpus"])
    out = [{"ask": f"This PC has {facts['cpus']} processors. How many should be reserved for interactive use and not available for emulators?", "suggested": people,
            "sets": "people_cpus", "how": f'the first ones, such as people_cpus="0-{people - 1}"; phones get the rest. A shared, gaming or streaming PC needs more'},
           {"ask": "How many phones may run at once?", "suggested": s["most"], "sets": "most, standard",
            "how": "each takes 4.5 to 6.5 GB. standard is the lower limit while `phone quiet on` is set"}]
    has, could = facts["androids_installed"], [a for a in facts["androids_possible"] if a not in facts["androids_installed"]]
    out.append({"ask": "Which Android versions do your apps need to be tested on?", "suggested": s["androids"], "sets": "androids, default_android",
                "how": f"installed: {', '.join(map(str, has)) or 'none'}" + (f". Possible after a download of a few GB each, which needs the owner's yes: "
                                                                          f"{', '.join(map(str, could))}" if could else "")})
    out.append({"ask": "How many Gradle builds may run at once, over all projects?", "suggested": s["builds"], "sets": "builds",
                "how": "a build can hold several GB of memory"})
    out.append({"ask": "Should all projects share one Gradle version? Each other version keeps its own process in memory.", "suggested": "no",
                "sets": "gradle", "how": 'a version such as gradle="9.6.0"; `phone build` then warns about another one. Empty for no'})
    out.append({"ask": "May tests run on GitHub's machines when no phone here is free? It uses the GitHub account's monthly minutes.", "suggested": "no",
                "sets": "github_minutes", "how": "the most minutes a month, such as 1800 of a free plan's 2000; 0 for never. Each project also needs "
                "[[tests]] and the workflow file" + ("" if facts["gh"] else ". The `gh` program is not installed")})
    return out


def write(given: list[str]) -> Path:
    """Changes only these settings. The file is checked as a whole before it replaces the old one, which is kept beside it."""
    home = settings_module.home()
    path = home / "config.toml"
    new: dict[str, str] = {}
    for item in given:
        key, sign, value = item.partition("=")
        key, value = key.strip(), value.strip()
        if not sign or key not in KEYS:
            raise Refused(f"{item!r} is not a setting to set here. Write key=value, with one of: {', '.join(KEYS)}.")
        try:
            tomllib.loads(f"x = {value}")
        except tomllib.TOMLDecodeError:
            value = _quoted(value)          # a shell takes the quotes away
        if "\n" in value or "\r" in value:
            raise Refused(f"{key} must be on one line.")
        new[key] = value
    try:
        old = path.read_text("utf-8-sig")
    except FileNotFoundError:
        old = None
        facts = suggest(look())
        new = {**{k: _toml(v) for k, v in facts.items()}, **new}
        # Answers that go together: the other one follows, unless it was given too.
        said = {item.partition("=")[0].strip() for item in given}
        if "most" in said and "standard" not in said and new["most"].isdigit():
            new["standard"] = str(min(4, int(new["most"])))
        if "androids" in said and "default_android" not in said:
            listed = [int(n) for n in re.findall(r"\d+", new["androids"])]
            if listed:
                new["default_android"] = str(max(listed))
    lines = (old if old is not None else HEAD).splitlines()
    table = next((n for n, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines))
    while 0 < table < len(lines) and lines[table - 1].lstrip().startswith("#"):        # what is said about the table stays with it
        table -= 1
    top, rest = lines[:table], lines[table:]
    for key, value in new.items():
        at = next((n for n, line in enumerate(top) if re.match(rf"\s*{key}\s*=", line)), None)
        if at is None:
            while top and not top[-1].strip():
                top.pop()
            top.append(f"{key} = {value}")
        else:
            top[at] = f"{key} = {value}"
    text = "\n".join(top + ([""] if rest else []) + rest) + "\n"
    settings_module.parse(text, path)
    home.mkdir(parents=True, exist_ok=True)
    if old is not None:
        shutil.copy2(path, path.with_name(f"config.toml.{datetime.now():%Y%m%d-%H%M%S}.bak"))
    part = path.with_name("config.toml.new")
    part.write_text(text, "utf-8", newline="\n")
    os.replace(part, path)
    return path


def _quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _toml(value: Any) -> str:
    return _quoted(value) if isinstance(value, str) else str(list(value)) if isinstance(value, (list, tuple)) else str(value)
