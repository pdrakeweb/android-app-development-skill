"""The line for builds: a few at a time on the whole PC, first come, first served (SPEC 10.1).

A place belongs to the `phone build` process and the command it started. It is free again when both are gone, whatever ended
them. So a killed `phone build` whose Gradle goes on still counts, and nothing has to be told that a build crashed.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from .contracts import FleetError, Owner, ProcessId, Refused

log = logging.getLogger("phonefleet.builds")

# Started by a command, but used by others too: the fleet's adb server, and the programs Gradle keeps for the next build.
SHARED = re.compile(r"\b(?:fork-server|nodaemon)\b|GradleDaemon|KotlinCompileDaemon", re.I)


@dataclass(frozen=True)
class Build:
    id: str
    owner: Owner
    waiter: ProcessId               # the `phone build` process
    program: str                    # its file name only: arguments can hold passwords
    asked_at: float
    started_at: float | None = None         # when it got its place; None while it waits
    child: ProcessId | None = None          # what `phone build` started


class BuildLine:
    """On disk, so that builds still count after the service was restarted. Safe to call from several threads."""

    def __init__(self, path: Path, most: int, clock: Callable[[], float] = time.time):
        self.path, self.most, self.clock = path, most, clock
        self._lock = threading.RLock()
        self._builds: list[Build] = self._load()        # in the order they asked

    def _load(self) -> list[Build]:
        try:
            return [_read(b) for b in json.loads(self.path.read_text("utf-8"))]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError):
            log.exception("%s cannot be read; starting with an empty line", self.path)
            return []

    def _save(self, builds: list[Build]) -> None:
        """Hands out free places, and changes nothing here unless it is on disk."""
        free = self.most - sum(b.started_at is not None for b in builds)
        for n, build in enumerate(builds):
            if free > 0 and build.started_at is None:
                builds[n] = replace(build, started_at=self.clock())
                free -= 1
        if builds == self._builds:
            return
        new = self.path.with_name(self.path.name + ".new")
        try:
            new.write_text(json.dumps([_plain(b) for b in builds]), "utf-8")
            for attempt in range(20):
                try:
                    os.replace(new, self.path)
                    break
                except PermissionError:             # a virus scanner can hold it for a moment
                    if attempt == 19:
                        raise
                    time.sleep(0.05)
        except OSError as error:
            raise FleetError(f"Cannot write {self.path}: {error}. Check that the disk is not full.") from error
        self._builds = builds

    def ask(self, owner: Owner, waiter: ProcessId, program: str) -> dict:
        with self._lock:
            build = Build("B" + secrets.token_hex(4), owner, waiter, program, self.clock())
            self._save([*self._builds, build])
            return self.get(build.id)

    def get(self, build_id: str) -> dict:
        with self._lock:
            waiting = [b for b in self._builds if b.started_at is None]
            for build in self._builds:
                if build.id == build_id:
                    return {"id": build_id, "place": waiting.index(build) + 1 if build in waiting else 0,
                            "running": [_show(b) for b in self._builds if b.started_at is not None]}
            raise Refused(f"Build {build_id} is not in the line any more. Run `phone build` again.")

    def child(self, build_id: str, process: ProcessId) -> None:
        with self._lock:
            self.get(build_id)
            self._save([replace(b, child=process) if b.id == build_id else b for b in self._builds])

    def done(self, build_id: str, alive: Callable[[ProcessId], bool]) -> None:
        """Also for one that still waits. While the command itself still runs, sweep() decides."""
        with self._lock:
            self._save([b for b in self._builds if b.id != build_id or (b.child and alive(b.child))])

    def sweep(self, alive: Callable[[ProcessId], bool]) -> None:
        with self._lock:
            self._save([b for b in self._builds if alive(b.waiter) or (b.child and alive(b.child))])

    def drop_waiting(self, build_id: str) -> None:
        with self._lock:
            self._save([b for b in self._builds if b.id != build_id or b.started_at is not None])

    def all(self) -> list[Build]:
        with self._lock:
            return list(self._builds)

    def view(self) -> dict:
        with self._lock:
            return {"most": self.most, "running": [_show(b) for b in self._builds if b.started_at is not None],
                    "waiting": [_show(b) for b in self._builds if b.started_at is None]}


def _show(build: Build) -> dict:
    return {"id": build.id, "project": build.owner.project, "program": build.program, "asked_at": build.asked_at,
            "started_at": build.started_at}


def _plain(build: Build) -> dict:
    def process(p: ProcessId | None) -> list | None:
        return [p.pid, p.started] if p else None
    o = build.owner
    return {"id": build.id, "owner": [o.project, o.session, process(o.process), o.session_file], "waiter": process(build.waiter),
            "program": build.program, "asked_at": build.asked_at, "started_at": build.started_at, "child": process(build.child)}


def _read(data: dict) -> Build:
    project, session, process, session_file = data["owner"]
    return Build(data["id"], Owner(project, session, ProcessId(*process), session_file), ProcessId(*data["waiter"]), data["program"],
                 data["asked_at"], data["started_at"], ProcessId(*data["child"]) if data["child"] else None)


# --- Ending a command --------------------------------------------------------------------------------------------------

def end_tree(winproc: Any, root: ProcessId, failed: Callable[[ProcessId, Exception], None]) -> None:
    """The command and what it started, but not what others use too, nor what those started."""
    below = winproc.descendants(root)
    shared = [p for p, line in below if SHARED.search(line)]
    spared = {*shared, *(p for s in shared for p, _ in winproc.descendants(s))}
    for process in dict.fromkeys([root, *(p for p, _ in below)]):
        if process not in spared:
            try:
                winproc.end(process)
            except Exception as error:
                failed(process, error)


# --- Gradle's version --------------------------------------------------------------------------------------------------

def gradle_version(program: str, args: list[str], cwd: Path) -> str | None:
    """The version of the project this command builds, or None when it is not Gradle or nothing says."""
    if not Path(program).stem.lower().startswith("gradle"):
        return None
    folder = cwd
    for n, arg in enumerate(args):
        if arg in ("-p", "--project-dir") and n + 1 < len(args):
            folder = cwd / args[n + 1]
        elif arg.startswith("--project-dir="):
            folder = cwd / arg.partition("=")[2]
    # gradlew uses the wrapper beside it; a bare gradle has its own version, which nothing here knows.
    beside = Path(program).parent
    for place in ([beside] if Path(program).stem.lower() == "gradlew" else []) + [folder, *folder.parents]:
        try:
            text = (place / "gradle" / "wrapper" / "gradle-wrapper.properties").read_text("utf-8", errors="replace")
        except OSError:
            continue
        found = re.search(r"^\s*distributionUrl\s*=.*gradle-(\d[\w.-]*?)-(?:bin|all)\.zip", text, re.M)
        return found[1] if found else None
    return None
