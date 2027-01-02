"""`phone install`: copies the program to a place of its own and puts a `phone` command there.

A plugin's folder is replaced when the plugin is updated, while the service goes on for days and starts each phone with code from its
own folder. So it must not run from there. Each version gets a folder, and an older one stays until nothing can use it.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from . import VERSION
from .contracts import FleetError, Refused

PARTS = ("phonefleet", "templates")
CMD = '@echo off\r\ncall "%~dp0..\\app\\{version}\\phone.cmd" %*\r\nexit /b %errorlevel%\r\n'
SH = '#!/bin/sh\nexec "$(dirname "$0")/../app/{version}/phone" "$@"\n'


def numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def installed(home: Path) -> str | None:
    try:
        found = re.search(r"app\\([\d.]+)\\phone\.cmd", (home / "bin" / "phone.cmd").read_text("utf-8"))
    except OSError:
        return None
    return found[1] if found else None


def install(home: Path, client, source: Path | None = None) -> tuple[Path, str]:
    """(the folder with the `phone` command, what was done). Lent phones keep running; the service starts again by itself."""
    source = source or Path(__file__).resolve().parent.parent
    app, bin, was = home / "app", home / "bin", installed(home)
    if was and numbers(was) > numbers(VERSION):
        raise Refused(f"Version {was} is installed, which is newer than this one, {VERSION}. Nothing was changed.")
    if was == VERSION and (app / VERSION / "phonefleet" / "__main__.py").is_file():
        return bin, f"Version {VERSION} is installed already."
    if client.state() is not None:
        try:
            view = client.call("view", start=False)
        except FleetError:
            view = None             # it does not run, or is too old to ask; then it is only told to stop
        if view and (view["line"] or any(p["state"] in ("starting", "resetting") for p in view["phones"]) or view["builds"]["running"] or view["builds"]["waiting"]):
            raise Refused("The fleet is busy: a phone is starting, or someone waits or builds. Nothing was changed. Try again in a few minutes.")
    new = app / f"{VERSION}.new"
    shutil.rmtree(new, ignore_errors=True)
    for part in PARTS:
        shutil.copytree(source / part, new / part, ignore=shutil.ignore_patterns("__pycache__"))
    for file in ("phone", "phone.cmd"):
        shutil.copy2(source / file, new / file)
    shutil.rmtree(app / VERSION, ignore_errors=True)        # only ever one that was not finished
    os.replace(new, app / VERSION)
    client.stop_service()
    bin.mkdir(parents=True, exist_ok=True)
    for name, text in (("phone.cmd", CMD), ("phone", SH)):
        part = bin / f"{name}.new"
        part.write_bytes(text.format(version=VERSION).encode())
        os.replace(part, bin / name)
    for old in app.iterdir():       # the one before this stays: a `phone exec` can still be running from it
        if re.fullmatch(r"[\d.]+", old.name) and old.name not in (VERSION, was):
            shutil.rmtree(old, ignore_errors=True)
    return bin, f"Version {VERSION} is installed" + (f", instead of {was}." if was else ".")
