"""How `phone` reaches the background process, and starts it when it is not running."""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
from pathlib import Path
from typing import Any

from .contracts import FleetError, ProcessId, Refused
from .service import LOG_FILE, PROTOCOL, START_LOG_FILE, STATE_FILE, TooLarge, lock_is_held, plain, read_line

SLOW = {"check": 5, "real_phones": 5, "keep": 10}       # these ask phones, which can take minutes on a busy PC: times as patient
MAX_ANSWER = 8 * 1024 * 1024
# A session's own settings and keys must not reach the service, and through it every phone. Names that start like this:
A_KEY = re.compile(r"TOKEN|SECRET|PASSW|PASSPHRASE|CREDENTIAL|API_?KEY|ACCESS_?KEY|_KEY$|_PAT$|_AUTH$|^AWS_", re.I)   # it lives for days; keys are not its business
NOT_FOR_THE_SERVICE = ("CLAUDE", "ANTHROPIC", "ANDROID_SERIAL", "ANDROID_ADB_", "ADB_", "PHONE_SERIAL_", "PHONE_ADB_PORT_", "PHONE_BUILD",
                       "PYTHON")


class NotRunning(FleetError):
    """Nothing listens: the request did not arrive, so it is safe to send again."""


class OtherVersion(FleetError):
    pass


class Client:
    def __init__(self, home: Path, winproc: Any = None, start_seconds: float = 60.0, answer_seconds: float = 60.0):
        self.home = Path(home)
        self._winproc = winproc
        self.start_seconds, self.answer_seconds = start_seconds, answer_seconds

    @property
    def winproc(self) -> Any:
        if self._winproc is None:
            from . import winproc
            self._winproc = winproc
        return self._winproc

    # Requests

    def call(self, name: str, start: bool = True, **args: Any) -> Any:
        """Raises Refused, or FleetError with what to do. Starts the service first when it is not running."""
        try:
            return self._send(name, args)
        except NotRunning:
            if not start:
                raise
        self.start_service()
        return self._send(name, args)

    def state(self) -> dict | None:
        """The running service's port and secret, or None. A file left by a crash does not count: its port may be
        someone else's by now, and the secret must not go there."""
        try:
            state = json.loads(self._read_state())
            process = ProcessId(state["pid"], state["started"])
            state["port"], state["secret"]
        except FileNotFoundError:
            return None
        except PermissionError as error:
            if not lock_is_held(self.home):
                return None
            raise FleetError(f"Only the Windows user who started the phone service can read {self.home / STATE_FILE}.") from error
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return state if self.winproc.is_running(process) else None

    def _read_state(self) -> str:
        for _ in range(10):
            try:
                return (self.home / STATE_FILE).read_text(encoding="utf-8")
            except PermissionError:         # also for an instant while the service puts the file in place
                time.sleep(0.05)
        return (self.home / STATE_FILE).read_text(encoding="utf-8")

    def _send(self, name: str, args: dict) -> Any:
        state = self.state()
        if state is None:
            raise NotRunning("The phone service is not running.")
        try:
            conn = socket.create_connection(("127.0.0.1", state["port"]), timeout=10)
        except OSError as error:
            raise NotRunning("The phone service is not answering.") from error
        with conn:
            try:
                conn.sendall(json.dumps({"version": PROTOCOL, "secret": state["secret"], "do": name,
                                         "args": plain(args)}).encode() + b"\n")
                answer = json.loads(read_line(conn, MAX_ANSWER, time.monotonic() + self.answer_seconds * SLOW.get(name, 1)))
            except (OSError, ValueError, TooLarge) as error:
                raise FleetError(f"The phone service did not answer ({type(error).__name__}). Try again. If it happens "
                                 f"again, see {self.home / LOG_FILE}, or run `phone stop-service`; lent phones keep "
                                 "running.") from error
        if answer.get("ok"):
            return answer["result"]
        kind, message = answer.get("kind"), answer.get("error", "The phone service failed and did not say why.")
        if kind == "refused":
            raise Refused(message)
        raise (OtherVersion if kind == "version" else FleetError)(message)

    # Starting and stopping

    def start_service(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        start_log, log = self.home / START_LOG_FILE, self.home / LOG_FILE
        try:
            start_log.unlink(missing_ok=True)       # it only has what Python prints when it cannot start at all
        except OSError:
            pass                                    # a service that is just starting has it open
        before = log.stat().st_size if log.exists() else 0
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(NOT_FOR_THE_SERVICE) and not A_KEY.search(k)}
        env["PHONE_FLEET_HOME"] = str(self.home)
        script = Path(__file__).with_name("__main__.py")
        try:
            python = getattr(sys, "_base_executable", None) or sys.executable   # a virtual environment's one ends with us
            process = self.winproc.spawn_detached([python, "-I", str(script), "run-service"], env, start_log,
                                                  "", priority="Normal")      # "": no limit on its CPUs
        except Exception as error:
            raise FleetError(f"The phone service could not be started: {error}") from error
        until = time.monotonic() + self.start_seconds
        gone = 0
        while time.monotonic() < until:
            try:
                self._send("ping", {})
                return
            except NotRunning:
                pass
            # Two commands can start one each; the second exits at once, and then the first is worth waiting for.
            gone = gone + 1 if not self.winproc.is_running(process) and not lock_is_held(self.home) else 0
            if gone >= 3:
                raise FleetError("The phone service could not run, so no phone was started." + self._why(before))
            time.sleep(0.2)
        raise FleetError(f"The phone service did not answer within {self.start_seconds:.0f} seconds." + self._why(before))

    def _why(self, before: int) -> str:
        lines: list[str] = []
        for path, skip in ((self.home / START_LOG_FILE, 0), (self.home / LOG_FILE, before)):
            try:
                data = path.read_bytes()
            except OSError:
                continue
            lines += (data[skip:] if len(data) >= skip else data).decode(errors="replace").splitlines()
        last = [line for line in lines if line.strip()][-8:]
        return f" Its last log lines ({self.home / LOG_FILE}):\n  " + "\n  ".join(last) if last else \
            f" It wrote nothing to {self.home / LOG_FILE}."

    def stop_service(self, seconds: float = 20.0) -> dict | None:
        """None when it was not running. Phones keep running."""
        try:
            state = self.state()
            answer = self._send("shutdown", {})
        except NotRunning:
            return None
        process = ProcessId(state["pid"], state["started"]) if state else None
        until = time.monotonic() + seconds
        while process and self.winproc.is_running(process) and lock_is_held(self.home):
            if time.monotonic() > until:
                raise FleetError(f"The phone service (process {process.pid}) was told to stop and is still running after "
                                 f"{seconds:.0f} seconds. See {self.home / LOG_FILE}.")
            time.sleep(0.1)
        return answer
