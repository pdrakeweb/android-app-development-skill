"""Whose session is asking, whether it still lives, and the owner records the older emulator scripts read."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from . import programs, winproc
from .contracts import FleetError, Owner, ProcessId, Refused, Runtime
from .ports import default_folder

IDLE_MINUTES = 60                       # as in the Android skill's scripts
_NET_TICKS = 504_911_232_000_000_000    # from Windows' start times (since 1601) to .NET's (since year 1), which the scripts use
_NO_WINDOW = 0x08000000


# --- Who is asking --------------------------------------------------------------------------------

def project_of(cwd: Path) -> str:
    """The main repo's folder name, so every worktree of a repo is the same project. Outside a repo, the folder's own name."""
    cwd = Path(cwd).resolve()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}     # a git hook sets these for its own repo
    git = programs.find("git")
    if git is None:                     # then the nearest folder with a .git
        return next((p.name for p in (cwd, *cwd.parents) if (p / ".git").is_dir()), cwd.name or str(cwd))
    try:
        r = subprocess.run([git, "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd, env={**env, "LC_ALL": "C"},
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                           creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise FleetError(f"Cannot ask git which project {cwd} is: {e}")
    if r.returncode:
        if "not a git repository" in r.stderr:
            return cwd.name or str(cwd)
        raise FleetError(f"git cannot say which project {cwd} is: {r.stderr.strip()}")
    common = Path(r.stdout.strip()).resolve()
    return common.parent.name if common.name == ".git" else common.name.removesuffix(".git")


def _claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def _read_json(path: Path) -> dict | None:
    """None when it cannot be read as an object, for example while it is being written."""
    try:
        value = json.loads(path.read_text("utf-8-sig"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _find_session_file(host_session: str) -> str | None:
    """The desktop app keeps a file per session, which says whether it is archived. Undocumented, so None is fine."""
    if not re.fullmatch(r"[\w-]+", host_session):
        return None
    for variable, pattern in (("APPDATA", "Claude/claude-code-sessions/*/*/"), ("LOCALAPPDATA", "Claude-Data/*/claude-code-sessions/*/*/")):
        root = os.environ.get(variable)
        found = next(Path(root).glob(f"{pattern}{host_session}.json"), None) if root else None
        if found:
            return str(found)
    return None


def _describes(record: dict, process: ProcessId) -> bool:
    """Is this the process that a file in ~/.claude/sessions is about? Its procStart is the start time as Windows gives it."""
    return record.get("pid") == process.pid and str(record.get("procStart") or process.started) == str(process.started)


def _session_process(session: str, above: list[tuple[ProcessId, str]]) -> ProcessId | None:
    """This session's Claude process. CLAUDE_PID is checked: a copied environment can outlive its session."""
    given = int(os.environ["CLAUDE_PID"]) if os.environ.get("CLAUDE_PID", "").isdigit() else 0
    for pid in [given, *(p.pid for p, _ in above)]:
        process = winproc.identity(pid)
        record = _read_json(_claude_dir() / "sessions" / f"{pid}.json") if process else None
        if record and record.get("sessionId") == session and _describes(record, process):
            return process
    # No such file (another version of Claude): then CLAUDE_PID counts only if it is above this process.
    return next((p for p, _ in above if p.pid == given), None)


_SHELLS = ("cmd.exe", "powershell.exe", "pwsh.exe", "bash.exe", "sh.exe")
_ONE_COMMAND = re.compile(r"\s[-/](c|lc|command|encodedcommand|enc|ec|e)(?=[\s\"]|$)", re.I)
_STAYS_OPEN = re.compile(r"\s[-/](noexit|k)\b", re.I)
_OURS = re.compile(r"[\\/]phone\"?\s", re.I)
_TOP = ("explorer.exe", "services.exe", "svchost.exe", "sihost.exe", "windowsterminal.exe", "conhost.exe", "openconsole.exe")


def _long_lived(above: list[tuple[ProcessId, str]]) -> ProcessId:
    """Outside Claude: the shell a person types in, or the script that asks. Not the `phone` command, nor a shell made to run it."""
    short = None
    for process, name in above[1:]:
        name = name.lower()
        if name in _TOP:
            break
        line = winproc.command_line(process.pid)
        if name.startswith("py") and re.search(r"-m\s+phonefleet\b", line):
            continue
        if name in _SHELLS and _OURS.search(line):      # Git Bash runs the `phone` script in a shell of its own
            continue
        if name in _SHELLS and _ONE_COMMAND.search(line) and not _STAYS_OPEN.search(line):
            short = process
            continue
        return process
    return short or above[0][0]


def current_owner(cwd: Path) -> Owner:
    project = project_of(cwd)
    above = winproc.ancestors(os.getpid())
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    process = _session_process(session, above) if session else None
    if process:
        return Owner(project, session, process, _find_session_file(os.environ.get("CLAUDE_CODE_HOST_SESSION_ID", "")))
    process = _long_lived(above)
    if named := os.environ.get("PHONE_SESSION", "").strip():        # another agent, which starts a new shell for each command
        given = os.environ.get("PHONE_SESSION_PID", "")
        alive = winproc.identity(int(given)) if given.isdigit() else None
        if given and alive is None:
            raise Refused(f"PHONE_SESSION_PID is {given}, which is not a running process. Set it to one that lives as long as the session.")
        return Owner(project, f"named:{named}", alive or process)
    return Owner(project, f"pid:{process.pid}", process)


# --- Does it still live ---------------------------------------------------------------------------

def _runs_elsewhere(session: str) -> bool:
    """The desktop app ends the process of an idle session, and starts a new one when the person comes back."""
    for f in (_claude_dir() / "sessions").glob("*.json"):
        process = winproc.identity(int(f.stem)) if f.stem.isdigit() else None
        if process:
            record = _read_json(f)
            if record is None or (record.get("sessionId") == session and _describes(record, process)):
                return True     # one that cannot be read, because it is being written, may be this session's
    return False


def _idle_minutes(session: str, desktop: dict) -> float | None:
    """Since the session last did something, or None when nothing says."""
    times = []
    for f in _claude_dir().glob(f"projects/*/{session}.jsonl"):
        try:
            times.append(f.stat().st_mtime)
        except OSError:
            continue        # gone since it was listed
    if isinstance(desktop.get("lastActivityAt"), (int, float)):
        times.append(desktop["lastActivityAt"] / 1000)
    return (time.time() - max(times)) / 60 if times else None


def session_alive(owner: Owner) -> bool:
    """False: archived or deleted, or its process has gone and nothing continues it. When in doubt, True: the loan runs out anyway."""
    desktop = None
    if owner.session_file:
        path = Path(owner.session_file)
        if not path.exists():
            time.sleep(0.2)     # a file being replaced can be missing for a moment
        if path.exists():
            desktop = _read_json(path)
            if desktop is None:
                return True
            if desktop.get("isArchived") is True:
                return False
        elif path.parent.is_dir():
            return False        # the session was deleted
    if winproc.is_running(owner.process):
        return True
    if owner.session.startswith("pid:"):
        return False
    if _runs_elsewhere(owner.session):
        return True
    if desktop is None:
        return False            # a session in a terminal ends with its process
    idle = _idle_minutes(owner.session, desktop)
    return idle is None or idle < IDLE_MINUTES      # paused by the desktop app


# --- Records for the older scripts ----------------------------------------------------------------
#
# Those scripts stop an emulator whose recorded owner is archived or gone, and let the recorded session stop it. A fleet phone
# is the fleet's to stop, also while a session has it and while the manager is down. So the owner in the record is the
# emulator itself, which lives exactly as long as the record matters. Who has the phone is only in the text.

def _record_path(serial: str, folder: Path | None) -> Path:
    if not re.fullmatch(r"emulator-\d+", serial):
        raise FleetError(f"'{serial}' is not an emulator's serial.")
    return (Path(folder) if folder else default_folder()) / f"{serial}.json"


def _is_fleets(path: Path) -> bool:
    return (_read_json(path) or {}).get("fleet") is True


def _stamp(process: ProcessId | None) -> str:
    return str(process.started + _NET_TICKS) if process else ""


def _worker_and_launcher(process: ProcessId) -> tuple[ProcessId, ProcessId | None]:
    """The scripts look for qemu-system, which does the work, and emulator.exe, which started it. The fleet may know either."""
    worker = next((p for p, name in winproc.family(process) if name.lower().startswith("qemu-system")), process)
    launcher = next((p for p, name in winproc.ancestors(worker.pid)[1:2] if name.lower() == "emulator.exe"), None)
    return worker, launcher


def write_record(serial: str, runtime: Runtime, avd: str, owner: Owner | None, folder: Path | None = None) -> bool:
    """For when a phone starts and when it is lent. owner None: nobody has it. False when someone else's record is there."""
    path = _record_path(serial, folder)
    if not runtime.process:
        raise FleetError(f"{serial} has no process to write a record for.")
    worker, launcher = _worker_and_launcher(runtime.process)
    cpus, priority = winproc.read_policy(worker.pid)
    record = {
        "serial": serial, "port": int(serial.split("-")[1]), "avd": avd, "headless": True,
        "qemuPid": worker.pid, "qemuStart": _stamp(worker), "launcherPid": launcher.pid if launcher else 0, "launcherStart": _stamp(launcher),
        "session": "", "hostSession": "", "sessionFile": "", "ownerPid": worker.pid, "ownerStart": _stamp(worker), "ownerNamed": True,
        "project": f"phone-fleet, lent to {owner.project}" if owner else "phone-fleet",
        "recorded": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "cpus": cpus, "priority": priority,
        "emulators": 1, "bothAtOnce": False, "fleet": True,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f"{path.name}.{os.getpid()}.fleet")
    try:
        part.write_text(json.dumps(record, indent=2), "ascii")
        if _is_fleets(path):
            os.replace(part, path)
        else:
            os.rename(part, path)       # on Windows this fails if any file is there, even one written a moment ago
        return True
    except FileExistsError:
        return False
    finally:
        part.unlink(missing_ok=True)


def remove_record(serial: str, folder: Path | None = None) -> bool:
    """False when there is none, or it is someone else's."""
    path = _record_path(serial, folder)
    if not _is_fleets(path):
        return False
    path.unlink(missing_ok=True)
    return True
