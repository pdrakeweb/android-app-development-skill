"""The client against a service in this process. No process is started: FakeWinproc says what would have been."""
from __future__ import annotations

import json
import os
import threading
import unittest
from pathlib import Path
from unittest import mock

from phonefleet import client as client_module
from phonefleet.client import Client, NotRunning, OtherVersion
from phonefleet.contracts import FleetError, ProcessId, Refused
from phonefleet.service import LOG_FILE, START_LOG_FILE, STATE_FILE
from tests.test_service import ME, OWNER, Fleet


class FakeWinproc:
    def __init__(self, fleet: Fleet, on_spawn=lambda: None):
        self.fleet, self.on_spawn = fleet, on_spawn
        self.spawned, self.ended, self.below = [], [], []
        self.gone = set()

    def identity(self, pid):
        return ProcessId(pid, 7)

    def is_running(self, process):
        if process == ME:
            thread = getattr(self.fleet, "thread", None)
            return bool(thread and thread.is_alive())
        return process not in self.gone and process.pid != 999

    def spawn_detached(self, args, env, log, cpus, priority="BelowNormal"):
        self.spawned.append((args, env, log, cpus, priority))
        self.on_spawn()
        return ProcessId(999, 1)            # has ended, as a second service would

    def descendants(self, process):
        return [] if process in [p for p, _ in self.below] else self.below

    def end(self, process):
        self.ended.append(process)

    def processes(self, prefix):
        return []

    def free_gb(self):
        return 40.0


class Connection(unittest.TestCase):
    def test_answers_and_refusals(self):
        fleet = Fleet(self)
        client = Client(fleet.home, FakeWinproc(fleet))
        self.assertEqual(client.call("quiet", on=True), {"quiet": True})
        with self.assertRaisesRegex(Refused, "no loan L9"):
            client.call("loan", loan="L9", owner=OWNER)
        with mock.patch.object(client_module, "PROTOCOL", 99), self.assertRaisesRegex(OtherVersion, "phone stop-service"):
            client.call("view")
        self.assertEqual(client.winproc.spawned, [])

    def test_the_secret_does_not_go_to_a_port_a_crash_left(self):
        # Fault: state() without the is_running check.
        fleet = Fleet(self)
        client = Client(fleet.home, FakeWinproc(fleet))
        client.winproc.is_running = lambda process: False
        with mock.patch("socket.create_connection") as connect, self.assertRaises(NotRunning):
            client.call("view", start=False)
        connect.assert_not_called()

    def test_a_silent_service_is_a_failure_with_advice(self):
        fleet = Fleet(self)
        blocked = threading.Event()
        self.addCleanup(blocked.set)
        fleet.service.do_view = lambda: blocked.wait(10)
        with self.assertRaisesRegex(FleetError, "did not answer.*phone stop-service"):
            Client(fleet.home, FakeWinproc(fleet), answer_seconds=0.2).call("view")


class Starting(unittest.TestCase):
    def test_starts_it_when_it_is_not_running(self):
        fleet = Fleet(self, start=False)

        def spawn():
            fleet.start()
            self.addCleanup(fleet.stop)
        winproc = FakeWinproc(fleet, spawn)
        # Fault: the whole environment passed on.
        theirs = dict.fromkeys(("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "claude_code_token", "ANTHROPIC_API_KEY", "ANDROID_SERIAL",
                                "ANDROID_ADB_SERVER_PORT", "ADB_SERVER_SOCKET", "ADB_LOCAL_TRANSPORT_MAX_PORT"), "x")
        with mock.patch.dict(os.environ, {**theirs, "ANDROID_HOME": "sdk"}):
            self.assertEqual(Client(fleet.home, winproc).call("view")["line"], [])
        args, env, log, cpus, priority = winproc.spawned[0]
        self.assertEqual(args[-1], "run-service")
        self.assertTrue(Path(args[-2]).is_file())
        self.assertEqual((log, cpus, priority), (fleet.home / START_LOG_FILE, "", "Normal"))
        self.assertEqual(env["PHONE_FLEET_HOME"], str(fleet.home))
        self.assertEqual([k for k in env if k.upper().startswith(("CLAUDE", "ANTHROPIC", "ADB_", "ANDROID_SERIAL", "ANDROID_ADB"))], [])
        self.assertEqual((env["ANDROID_HOME"], "PATH" in {k.upper() for k in env}), ("sdk", True))

    def test_says_why_it_cannot_run(self):
        fleet = Fleet(self, start=False)
        (fleet.home / LOG_FILE).write_text("an older problem\n")

        def spawn():
            with open(fleet.home / LOG_FILE, "a") as log:
                log.write("The phone service cannot run: the disk is full\n")
        with self.assertRaises(FleetError) as caught:
            Client(fleet.home, FakeWinproc(fleet, spawn)).call("view")
        self.assertIn("no phone was started", str(caught.exception))
        self.assertIn("the disk is full", str(caught.exception))
        self.assertNotIn("an older problem", str(caught.exception))

    def test_waits_for_the_one_that_another_command_started(self):
        # Fault: giving up at once when the process it started has ended.
        fleet = Fleet(self, start=False)
        timer = threading.Timer(1.0, fleet.start)

        def spawn():
            held = client_module.lock_is_held
            patch = mock.patch.object(client_module, "lock_is_held", lambda home: not hasattr(fleet, "thread") or held(home))
            patch.start()
            self.addCleanup(patch.stop)
            timer.start()
            self.addCleanup(fleet.stop)
        self.assertEqual(Client(fleet.home, FakeWinproc(fleet, spawn)).call("view")["line"], [])

    def test_gives_up_in_the_end(self):
        fleet = Fleet(self, start=False)
        winproc = FakeWinproc(fleet)
        winproc.is_running = lambda process: True
        with self.assertRaisesRegex(FleetError, "did not answer within"):
            Client(fleet.home, winproc, start_seconds=0.3).call("view")


class Stopping(unittest.TestCase):
    def test_stop(self):
        fleet = Fleet(self)
        fleet.lend()
        client = Client(fleet.home, FakeWinproc(fleet))
        self.assertEqual(client.stop_service()["running"], 1)
        self.assertFalse(fleet.thread.is_alive())
        self.assertIsNone(client.stop_service())
        self.assertEqual(client.winproc.spawned, [])

    def test_a_damaged_file_counts_as_not_running(self):
        fleet = Fleet(self, start=False)
        for text in ("", "{", "[]", json.dumps({"pid": 1})):
            (fleet.home / STATE_FILE).write_text(text)
            self.assertIsNone(Client(fleet.home, FakeWinproc(fleet)).state(), text)


if __name__ == "__main__":
    unittest.main()
