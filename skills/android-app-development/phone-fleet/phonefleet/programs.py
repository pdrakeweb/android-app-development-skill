"""Where a program is, and what may be given to a batch file. Windows looks in the current folder first, and that folder can be a
project someone else wrote, with a git.exe of its own."""
from __future__ import annotations

import os
import re
from pathlib import Path

from .contracts import FleetError, Refused


def find(name: str, path: str | None = None) -> str | None:
    """On the PATH, never in the current folder. Only whole folder names on the PATH count: "." is the current folder too."""
    endings = [""] if Path(name).suffix else []
    endings += [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
    for folder in (path if path is not None else os.environ.get("PATH", "")).split(os.pathsep):
        folder = folder.strip('"')
        if os.path.isabs(folder):
            for ending in endings:
                file = os.path.join(folder, name + ending)
                if os.path.isfile(file):
                    return file
    return None


def need(name: str, do: str) -> str:
    file = find(name)
    if file is None:
        raise FleetError(f"The program `{name}` is not on the PATH. {do}")
    return file


def check_batch(program: str, args: list[str]) -> None:
    """Windows hands a batch file's arguments to cmd, which would run what comes after an &."""
    if program.lower().endswith((".bat", ".cmd")):
        for arg in args:
            if '"' in arg or (re.search(r"[&|<>^]", arg) and not re.search(r"\s", arg)):
                raise Refused(f"{Path(program).name} cannot be given {arg!r}: Windows gives & | < > ^ and \" a meaning of their own in a batch file.")
