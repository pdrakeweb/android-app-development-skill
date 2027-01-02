"""The build line. "Fault:" names the change that was made once to see the test fail."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from phonefleet import builds, cli as cli_module, winproc
from phonefleet.builds import BuildLine, end_tree, gradle_version
from phonefleet.cli import Cli
from phonefleet.client import Client
from phonefleet.contracts import FleetError, ProcessId, Refused
from tests.test_client import FakeWinproc
from tests.test_service import OTHER, OWNER, Fleet, until

PYTHON = sys.executable


def waiter(n):
    return ProcessId(1000 + n, n)


class Line(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "builds.json"
        self.now, self.gone = 100.0, set()
        self.line = self.open()

    def open(self, most=2):
        return BuildLine(self.path, most, lambda: self.now)

    def alive(self, process):
        return process not in self.gone

    def ask(self, n, owner=OWNER):
        return self.line.ask(owner, waiter(n), "gradlew.bat")["id"]

    def places(self, *ids):
        return [self.line.get(i)["place"] for i in ids]

    def test_two_at_once_in_the_order_they_asked(self):
        # Faults: `free` = most + 1 in _save; the for loop there going backwards.
        a, b, c, d = self.ask(1), self.ask(2, OTHER), self.ask(3), self.ask(4, OTHER)
        self.assertEqual(self.places(a, b, c, d), [0, 0, 1, 2])
        self.line.done(b, self.alive)
        self.assertEqual(self.places(a, c, d), [0, 0, 1])
        with self.assertRaises(Refused):
            self.line.get(b)

    def test_leaving_the_line_gives_nobody_a_place(self):
        a, b, c, d = (self.ask(n) for n in range(4))
        self.line.done(c, self.alive)
        self.assertEqual(self.places(a, b, d), [0, 0, 1])

    def test_a_killed_phone_build_counts_until_its_command_ends(self):
        # Fault: sweep() that looks only at the waiter.
        a, b, c = (self.ask(n) for n in range(3))
        child = ProcessId(50, 1)
        self.line.child(a, child)
        self.gone.add(waiter(0))
        self.line.sweep(self.alive)
        self.assertEqual(self.places(c), [1])
        self.gone.add(child)
        self.line.sweep(self.alive)
        self.assertEqual(self.places(c), [0])

    def test_done_while_the_command_still_runs_keeps_the_place(self):
        # Fault: done() without its look at the child.
        a, b, c = (self.ask(n) for n in range(3))
        self.line.child(a, ProcessId(50, 1))
        self.line.done(a, self.alive)
        self.assertEqual(self.places(c), [1])

    def test_a_waiting_one_that_is_gone_leaves(self):
        a, b, c, d = (self.ask(n) for n in range(4))
        self.gone.add(waiter(2))
        self.line.sweep(self.alive)
        self.assertEqual(self.places(d), [1])

    def test_a_restart_keeps_the_line(self):
        # Fault: _save without os.replace.
        a, b, c = self.ask(1), self.ask(2, OTHER), self.ask(3)
        self.line.child(a, ProcessId(50, 1))
        before = self.line.all()
        self.line = self.open()
        self.assertEqual(self.line.all(), before)
        self.assertEqual(self.places(a, b, c), [0, 0, 1])

    def test_a_damaged_file_does_not_stop_builds(self):
        self.path.write_text('[{"id": 1')
        with self.assertLogs("phonefleet.builds", "ERROR"):
            self.line = self.open()
        self.assertEqual(self.places(self.ask(1)), [0])

    def test_nothing_changes_when_it_cannot_be_written(self):
        # Fault: self._builds set before the file is written.
        with mock.patch.object(builds.os, "replace", side_effect=OSError("disk full")), self.assertRaisesRegex(FleetError, "disk full"):
            self.ask(1)
        self.assertEqual(self.line.all(), [])


class Ending(unittest.TestCase):
    def test_what_others_use_stays(self):
        # Faults: `spared` = only the shared ones; KotlinCompileDaemon taken out of SHARED.
        root, java, daemon, kotlin, worker = (ProcessId(n, 1) for n in range(1, 6))
        tree = {root: [(java, "java GradleWrapperMain"), (daemon, "java GradleDaemon 9.9.4"), (kotlin, "java x.KotlinCompileDaemon"),
                       (worker, "java GradleWorkerMain")],
                daemon: [(kotlin, ""), (worker, "")]}
        ended = []
        fake = SimpleNamespace(descendants=lambda p: tree.get(p, []), end=ended.append)
        end_tree(fake, root, lambda *a: self.fail(a))
        self.assertEqual(ended, [root, java])
        del tree[root][1]           # started by an earlier build, so not below this one
        tree[root].pop()
        ended.clear()
        end_tree(fake, root, lambda *a: self.fail(a))
        self.assertEqual(ended, [root, java])


class GradleVersion(unittest.TestCase):
    def test_finds_the_wrapper(self):
        with tempfile.TemporaryDirectory() as folder:
            top = Path(folder)
            for name, version in (("a", "9.6.1-bin"), ("b", "9.9.4-all")):
                wrapper = top / name / "gradle" / "wrapper"
                wrapper.mkdir(parents=True)
                (wrapper / "gradle-wrapper.properties").write_text(
                    f"distributionBase=X\ndistributionUrl=https\\://services.gradle.org/distributions/gradle-{version}.zip\n")
            (top / "a" / "app").mkdir()
            gradlew = str(top / "a" / "gradlew.bat")
            self.assertEqual(gradle_version(gradlew, ["assemble"], top), "9.6.1")
            self.assertEqual(gradle_version("gradle.exe", [], top / "a" / "app"), "9.6.1")
            self.assertEqual(gradle_version("gradle.exe", ["-p", "b", "x"], top), "9.9.4")
            self.assertIsNone(gradle_version(str(top / "a" / "python.exe"), [], top / "a"))


class Command(unittest.TestCase):
    def setUp(self):
        self.fleet = Fleet(self)
        self.winproc = FakeWinproc(self.fleet)
        self.fleet.gone = self.gone = set()
        self.fleet.service.parts.process_alive = lambda p: p not in self.gone and (p.started != 7 or self.really(p.pid))
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("PHONE_BUILD", None)

    @staticmethod
    def really(pid):                # FakeWinproc gives every process the start time 7
        return winproc.identity(pid) is not None

    def phone(self, *argv, owner=OWNER, err=None):
        out, err = io.StringIO(), err or io.StringIO()
        cli = Cli(Client(self.fleet.home, self.winproc), SimpleNamespace(current_owner=lambda cwd: owner), out, err, poll_s=0.02)
        return cli.run(list(argv)), out.getvalue(), err.getvalue()

    def fill(self):
        return [self.fleet.send("build_ask", owner=OTHER, waiter=waiter(n), program="gradlew.bat")["result"]["id"] for n in range(2)]

    def view(self):
        return self.fleet.send("view")["result"]["builds"]

    def test_its_output_and_exit_code(self):
        code, out, _ = self.phone("build", "--", PYTHON, "-c", "print('hello'); raise SystemExit(5)")
        self.assertEqual((code, out.strip()), (5, "hello"))
        until(lambda: self.view()["running"] == [])
        code, out, err = self.phone("build", "--json", "--", PYTHON, "-c", "print('hello')")
        self.assertEqual((code, json.loads(out)), (0, {"ok": True, "exit": 0}))
        self.assertIn("hello", err)

    def test_waits_and_says_for_whom(self):
        # Fault: do_build that ignores what _wait_for_place says.
        first, second = self.fill()
        err, done = io.StringIO(), []
        thread = threading.Thread(target=lambda: done.append(self.phone("build", "--", PYTHON, "-c", "print('ran')", err=err)))
        thread.start()
        until(lambda: "You are next in the build line. Building now: Birch since " in err.getvalue())
        self.assertEqual(done, [])
        listed = self.phone("list")[1]
        self.assertIn("Builds: 2 of 2 places used, 1 waiting", listed)
        self.fleet.send("build_done", build=first)      # its made-up process counts as gone from here
        thread.join(30)
        self.assertEqual((done[0][0], done[0][1].strip()), (0, "ran"))

    def test_wait_at_most(self):
        self.fill()
        code, out, err = self.phone("build", "--wait-at-most", "0.1s", "--", PYTHON, "-c", "print('ran')")
        self.assertEqual((code, out), (124, ""))
        self.assertEqual(self.view()["waiting"], [])

    def test_ctrl_c_leaves_the_line(self):
        # Fault: do_build without its finally.
        self.fill()
        with mock.patch.object(cli_module.time, "sleep", side_effect=KeyboardInterrupt):
            self.assertEqual(self.phone("build", "--", PYTHON, "-c", "1")[0], 130)
        self.assertEqual(self.view()["waiting"], [])

    def test_a_build_inside_a_build_does_not_wait_for_itself(self):
        # Fault: _inside_a_build always False.
        first, _ = self.fill()
        os.environ["PHONE_BUILD"] = first
        self.assertEqual(self.phone("build", "--wait-at-most", "0.1s", "--", PYTHON, "-c", "1")[0], 0)
        self.fleet.send("build_done", build=first)
        self.fill()
        self.assertEqual(self.phone("build", "--wait-at-most", "0.1s", "--", PYTHON, "-c", "1")[0], 124)     # an old mark

    def test_mistakes(self):
        for argv in (["build"], ["build", "--"], ["build", "--", "no-such-program-here"], ["build", "gradlew"]):
            self.assertEqual(self.phone(*argv)[0], 123, argv)
        self.assertEqual(self.view()["running"], [])

    def test_no_service_means_no_build(self):
        # Fault: a build that starts anyway.
        self.fleet.stop()
        code, out, err = self.phone("build", "--", PYTHON, "-c", "print('ran')")
        self.assertEqual((code, out), (122, ""))
        self.assertIn("The build line, not the build: ", err)

    def test_a_build_s_own_codes_stay_its_own(self):
        # Fault: fail() without BUILD_LINE, which the tests around this one see; or 120 added to the build's code too.
        for code in (1, 2, 3, 4):
            self.assertEqual(self.phone("build", "--", PYTHON, "-c", f"raise SystemExit({code})")[0], code)

    def test_warns_about_another_gradle(self):
        (self.fleet.home / "config.toml").write_text('gradle = "9.9.4"')
        with tempfile.TemporaryDirectory() as folder:
            wrapper = Path(folder) / "gradle" / "wrapper"
            wrapper.mkdir(parents=True)
            Path(folder, "gradlew.bat").write_text("@echo built %*\n")
            for version, warns in (("9.6.1", True), ("9.9.4", False)):
                (wrapper / "gradle-wrapper.properties").write_text(f"distributionUrl=https\\://x/gradle-{version}-bin.zip\n")
                code, out, err = self.phone("build", "--", str(Path(folder, "gradlew.bat")), "assemble", "-Pa=b,c")
                self.assertEqual((code, out.strip()), (0, "built assemble -Pa=b,c"), err)
                self.assertEqual("uses Gradle 9.6.1; the others should share 9.9.4" in err, warns)


class SessionGone(unittest.TestCase):
    def test_its_build_is_ended_and_its_request_leaves(self):
        # Faults: the session never looked at; end_tree called for a build whose session is there.
        ended, gone = [], set()

        def end(process):
            ended.append(process)
            gone.add(process)
            gone.add(waiter(1))
        fleet = Fleet(self, start=False, process_alive=lambda p: p not in gone, end_tree=end)
        fleet.service.alive_s = 0.02
        fleet.start()
        self.addCleanup(fleet.stop)
        ask = lambda n, owner: fleet.send("build_ask", owner=owner, waiter=waiter(n), program="x")["result"]["id"]
        a, b, c, d = ask(1, OTHER), ask(2, OWNER), ask(3, OTHER), ask(4, OWNER)
        fleet.send("build_child", build=a, child=ProcessId(51, 1))
        fleet.send("build_child", build=b, child=ProcessId(52, 1))
        fleet.some_ticks()
        self.assertEqual(ended, [])
        fleet.sessions_gone.add(OTHER.session)
        until(lambda: [x["id"] for x in fleet.send("view")["result"]["builds"]["running"]] == [b, d])
        self.assertEqual(ended, [ProcessId(51, 1)])
        self.assertEqual(fleet.send("build_ticket", build=c)["kind"], "refused")

    def test_trouble_with_builds_does_not_stop_phones(self):
        # Fault: _look_after_builds without its except.
        fleet = Fleet(self)
        with mock.patch.object(fleet.service.builds, "sweep", side_effect=FleetError("disk full")):
            self.assertTrue(fleet.lend()["id"])


if __name__ == "__main__":
    unittest.main()
