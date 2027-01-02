"""Every command and exit code, against a service in this process with a made-up engine and made-up phones."""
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
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from phonefleet import cli as cli_module
from phonefleet.cli import Cli
from phonefleet.client import Client
from phonefleet.contracts import FleetError, PhoneState, Priority, ProcessId, Want
from tests.test_client import FakeWinproc
from tests.test_service import OWNER, SERIAL, Fleet, until

PYTHON = sys.executable
ROOT = Path(__file__).resolve().parent.parent


class CliTest(unittest.TestCase):
    real = False

    def setUp(self):
        self.fleet = Fleet(self, phones=1 if self.real else 2, real=self.real)
        self.winproc = FakeWinproc(self.fleet)
        self.owner = OWNER

    def phone(self, *argv, out=None):
        """(exit code, stdout, stderr)"""
        out, err = out or io.StringIO(), io.StringIO()
        self.err = err
        owners = SimpleNamespace(current_owner=lambda cwd: self.owner)
        cli = Cli(Client(self.fleet.home, self.winproc), owners, out, err, poll_s=0.02, watch_s=0.05)
        return cli.run(list(argv)), out.getvalue() if isinstance(out, io.StringIO) else "", err.getvalue()

    def data(self, *argv):
        code, out, _ = self.phone(*argv, "--json")
        self.assertEqual(len(out.splitlines()), 1, out)
        return code, json.loads(out)

    def borrow(self, *more):
        code, data = self.data("borrow", *more)
        self.assertEqual(code, 0, data)
        return data["loan"]

    def python(self, loan, code, *before):
        return self.phone("exec", loan, *before, "--", PYTHON, "-c", code)


class Arguments(CliTest):
    def test_mistakes_give_3(self):
        # Fault: Parser without its own error(), which gives argparse's 2.
        for argv in ([], ["nonsense"], ["borrow", "--count", "x"], ["borrow", "--count", "0"], ["borrow", "--count", "3"],
                     ["borrow", "--count", "2"], ["borrow", "--wait-at-most", "soon"], ["borrow", "--screen", "huge"],
                     ["borrow", "--andr", "12"], ["exec"], ["exec", "L1"], ["exec", "L1", "--"], ["renew"],
                     ["renew", "L1", "--minutes", "-5"], ["return"], ["return", "L1", "--mine"], ["quiet"], ["quiet", "maybe"],
                     ["list", "--", "x"], ["test"], ["test", "--project", "P", "--commit", "abc"]):
            code, out, err = self.phone(*argv)
            self.assertEqual((code, out), (3, ""), argv)
            self.assertTrue(err.strip(), argv)
            self.assertNotIn("Traceback", err)
        self.assertEqual(self.fleet.engine.tickets, {})

    def test_an_error_of_its_own_gives_2(self):
        # Fault: run() without its last except. Python would end with 1, "the tests failed".
        with mock.patch.object(Cli, "do_list", side_effect=ZeroDivisionError("oops")):
            self.assertEqual(self.phone("list")[0], 2)

    def test_the_real_program(self):
        """The files themselves, from another folder with a json.py in it. Nothing here reaches a service."""
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "json.py").write_text("raise SystemExit('the wrong json')")
            for command in ([str(ROOT / "phone.cmd")], [PYTHON, "-I", str(ROOT / "phonefleet" / "__main__.py")]):
                done = subprocess.run([*command, "test", "--json"], cwd=folder, capture_output=True, text=True, timeout=60)
                self.assertEqual((done.returncode, json.loads(done.stdout)["exit"]), (3, 3), done.stderr)


class Borrow(CliTest):
    def test_text_and_place_in_line(self):
        self.fleet.engine.lending = False
        done = []
        thread = threading.Thread(target=lambda: done.append(self.phone("borrow", "--why", "x")))
        thread.start()
        ticket = until(lambda: self.fleet.engine.tickets.get("T1"))
        until(lambda: "You are next: about 2 minutes." in self.err.getvalue())
        self.fleet.engine.tickets["T1"] = replace(ticket, place=3, estimate_s=None)
        until(lambda: "You are number 3 in the line: no estimate yet." in self.err.getvalue())
        self.fleet.engine.lending = True
        thread.join(20)
        code, out, err = done[0]
        self.assertEqual(code, 0)
        self.assertRegex(out.splitlines()[0], r"^Loan L1, until \d\d:\d\d:$")
        self.assertIn("serial emulator-", out)
        self.assertIn("adb port 5237", out)
        self.assertIn("phone return L1", out)
        self.assertEqual(len(err.splitlines()), 2)          # only when it changed

    def test_json(self):
        code, data = self.data("borrow", "--count", "2", "--why", "pairing", "--minutes", "10")
        self.assertEqual((code, data["ok"], data["loan"], len(data["phones"])), (0, True, "L1", 2))
        self.assertEqual(data["phones"][0]["env"]["ANDROID_SERIAL"], data["phones"][0]["serial"])
        self.assertEqual(self.fleet.engine.tickets["T1"].want.minutes, 10)

    def test_priorities(self):
        for flags, priority in (((), Priority.NORMAL), (("--release",), Priority.RELEASE), (("--release", "--urgent"), Priority.URGENT_RELEASE)):
            loan = self.borrow(*flags)
            self.assertEqual(self.fleet.engine.loans[loan].priority, priority)
            self.phone("return", loan)

    def test_wait_at_most(self):
        # Fault: 4 returned without leaving the line.
        self.fleet.engine.lending = False
        code, data = self.data("borrow", "--wait-at-most", "0.2s")
        self.assertEqual((code, data["exit"]), (4, 4))
        self.assertIn(("cancel", "T1"), self.fleet.engine.calls)

    def test_ctrl_c_leaves_the_line(self):
        # Fault: do_borrow without its except.
        self.fleet.engine.lending = False
        with mock.patch.object(cli_module.time, "sleep", side_effect=KeyboardInterrupt):
            self.assertEqual(self.phone("borrow")[0], 130)
        self.assertIn(("cancel", "T1"), self.fleet.engine.calls)

    def test_a_loan_nobody_can_read_goes_back(self):
        # Fault: do_borrow catching only KeyboardInterrupt.
        class Closed(io.StringIO):
            def write(self, text):
                raise OSError("closed")
        self.assertEqual(self.phone("borrow", out=Closed())[0], 2)
        self.assertIn(("give_back", "L1"), self.fleet.engine.calls)

    def test_leaving_when_the_service_is_gone(self):
        # Fault: _leave without its except.
        self.fleet.engine.lending = False
        with mock.patch.object(self.fleet.service, "do_leave", side_effect=FleetError("gone")):
            self.assertEqual(self.data("borrow", "--wait-at-most", "0.1s")[0], 4)

    def test_nobody_reads_the_error(self):
        # Fault: fail() without its except.
        class Closed(io.StringIO):
            def write(self, text):
                raise OSError("closed")
        self.assertEqual(self.phone("borrow", "--why", "refuse", "--json", out=Closed())[0], 3)

    def test_refused(self):
        code, data = self.data("borrow", "--why", "refuse")
        self.assertEqual((code, data["error"]), (3, "You hold a phone already."))

    def test_no_service_and_no_phone(self):
        # The service cannot run: exit 2 with the reason.
        self.fleet.stop()
        self.winproc.on_spawn = lambda: (self.fleet.home / "service.log").write_text("cannot run: no disk")
        code, _, err = self.phone("borrow")
        self.assertEqual(code, 2)
        self.assertIn("no disk", err)
        self.assertEqual(self.fleet.backend.calls, [])

    def test_the_service_stops_while_it_waits(self):
        self.fleet.engine.lending = False
        done = []
        thread = threading.Thread(target=lambda: done.append(self.phone("borrow")))
        thread.start()
        until(lambda: self.fleet.engine.tickets)
        self.winproc.on_spawn = lambda: (self.fleet.home / "service.log").write_text("cannot run: no disk")
        self.fleet.stop()
        thread.join(30)
        self.assertEqual(done[0][0], 2)


class Exec(CliTest):
    def setUp(self):
        super().setUp()
        self.loan = self.borrow()
        self.started = threading.Event()        # so that a change is made while the command runs, and not before
        real = subprocess.Popen

        def popen(*args, **more):
            process = real(*args, **more)
            self.started.set()
            return process
        patch = mock.patch.object(cli_module.subprocess, "Popen", popen)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_bare_adb_reaches_only_this_phone(self):
        # Fault: OTHER_ADB not taken out of the environment.
        with mock.patch.dict(os.environ, {"ADB_SERVER_SOCKET": "tcp:5037", "ANDROID_SERIAL": "other"}):
            code, out, err = self.python(self.loan, "import os; e = os.environ; print(e['ANDROID_SERIAL'], "
                                         "e['ANDROID_ADB_SERVER_PORT'], 'ADB_SERVER_SOCKET' in e, e['PATH'].split(';')[0])")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.split(), [self.fleet.engine.phones["p1"].serial, "5237", "False", r"C:\sdk\platform-tools"])

    def test_the_exit_code_passes_through(self):
        for given in (0, 1, 7):
            self.assertEqual(self.python(self.loan, f"raise SystemExit({given})")[0], given)

    def test_real_files_go_to_the_command_itself(self):
        """The other tests catch the output in memory, which takes the other way through _run_and_watch."""
        owners = SimpleNamespace(current_owner=lambda cwd: OWNER)
        with open(self.fleet.home / "out", "w+") as out, open(self.fleet.home / "err", "w+") as err:
            cli = Cli(Client(self.fleet.home, self.winproc), owners, out, err)
            code = cli.run(["exec", self.loan, "--", PYTHON, "-c", "import sys; print('one'); print('two', file=sys.stderr); sys.exit(5)"])
            out.seek(0), err.seek(0)
            self.assertEqual((code, out.read().split(), err.read().split()), (5, ["one"], ["two"]))

    def test_json_keeps_the_commands_output_apart(self):
        # Fault: the command's stdout going to ours.
        code, out, err = self.python(self.loan, "print('hello')", "--json")
        self.assertEqual((code, json.loads(out)), (0, {"ok": True, "loan": self.loan, "exit": 0}))
        self.assertIn("hello", err)

    def while_it_runs(self, change):
        """Runs a command that ends when `change` has been made, and says 0."""
        flag = self.fleet.home / "go"
        script = f"import os, time\nprint('on', flush=True)\nwhile not os.path.exists({str(flag)!r}): time.sleep(0.01)"
        done = []
        thread = threading.Thread(target=lambda: done.append(self.python(self.loan, script)))
        thread.start()
        try:
            until(self.started.is_set)
            change()
        finally:
            flag.touch()
        thread.join(30)
        return done[0]

    def test_a_dead_phone_gives_2_though_the_command_said_0(self):
        # Fault: _what_changed always None.
        code, _, err = self.while_it_runs(lambda: self.fleet.backend.dead.add("p1"))
        self.assertEqual(code, 2)
        self.assertIn("does not count", err)
        self.assertIn("ended with code 0", err)

    def test_a_phone_that_was_reset_meanwhile(self):
        # Fault: the comparison of turns and serials removed.
        def reset():
            self.fleet.send("reset", loan=self.loan, owner=OWNER)
            until(lambda: self.fleet.engine.phones["p1"].state == PhoneState.LENT and not self.fleet.service.phones["p1"].waiting)
        code, _, err = self.while_it_runs(reset)
        self.assertEqual(code, 2)
        self.assertIn("reset or started again", err)

    def test_an_adb_server_that_was_restarted(self):
        # Fault: the comparison of adb servers removed.
        code, _, err = self.while_it_runs(lambda: setattr(self.fleet, "adb_server", ProcessId(51, 2)))
        self.assertEqual(code, 2)
        self.assertIn("adb server", err)

    def test_a_service_that_cannot_confirm_it(self):
        # Fault: an error in _what_changed taken as "nothing changed".
        def broken(**_):
            raise FleetError("broken")
        code, _, err = self.while_it_runs(lambda: setattr(self.fleet.service, "do_check", broken))
        self.assertEqual(code, 2)
        self.assertIn("could not confirm", err)

    def test_a_loan_that_ends_stops_the_command(self):
        # Fault: the check for an ended loan while the command runs removed: the command would run on for a minute.
        child, server = ProcessId(71, 1), ProcessId(72, 1)
        self.winproc.below = [(child, "adb shell"), (server, "adb -P 5237 --one-device fleet-emulators-only server nodaemon")]
        done = []
        thread = threading.Thread(target=lambda: done.append(self.python(self.loan, "import time; time.sleep(60)")))
        began = time.monotonic()
        thread.start()
        until(self.started.is_set)
        self.fleet.engine.end(self.loan, "Its time ran out.")
        thread.join(40)
        self.assertLess(time.monotonic() - began, 40)
        self.assertEqual(done[0][0], 2)
        self.assertIn("Its time ran out. The command was stopped.", done[0][2])
        self.assertEqual(self.winproc.ended[1:], [child])       # and not the adb server, which others use

    def test_the_warning(self):
        def warn():
            self.fleet.engine.change(self.loan, warned=True)
            until(lambda: "For more time: phone renew L1" in self.err.getvalue())
        code, _, err = self.while_it_runs(warn)
        self.assertEqual((code, err.count("For more time")), (0, 1))

    def test_a_loan_that_has_ended(self):
        self.fleet.engine.end(self.loan, "Its time ran out.")
        code, out, err = self.python(self.loan, "print('ran')")
        self.assertEqual((code, out), (2, ""))
        self.assertRegex(err, r"has ended: Its time ran out\..* Borrow again")

    def test_mistakes(self):
        self.assertEqual(self.phone("exec", "L9", "--", PYTHON)[0], 3)
        code, _, err = self.phone("exec", self.loan, "--", "no-such-program-here")
        self.assertEqual(code, 3)
        self.assertIn("no-such-program-here", err)

    def test_a_releases_output_is_its_progress(self):
        # Fault: progress never called.
        self.phone("return", self.loan)
        self.loan = self.borrow("--release")
        self.started.clear()
        code, out, _ = self.while_it_runs(lambda: until(lambda: self.fleet.engine.called("progress")))
        self.assertEqual((code, out.strip()), (0, "on"))


class Short(CliTest):
    def test_renew(self):
        loan = self.borrow()
        code, out, _ = self.phone("renew", loan, "--minutes", "5")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"^Loan L1 now ends at \d\d:\d\d\.\n$")
        code, _, err = self.phone("renew", loan, "--minutes", "99")
        self.assertEqual((code, err), (3, "Birch waits for this phone.\n"))

    def test_reset_waits_until_it_is_clean(self):
        # Fault: do_reset not waiting.
        loan = self.borrow()
        self.fleet.backend.hold = threading.Event()
        threading.Timer(0.3, self.fleet.backend.hold.set).start()
        code, out, err = self.phone("reset", loan)
        self.assertEqual(code, 0)
        self.assertIn("is clean again", out)
        self.assertIn("being reset", err)
        self.assertEqual(self.fleet.engine.phones["p1"].state, PhoneState.LENT)

    def test_a_reset_that_fails(self):
        loan = self.borrow()
        self.fleet.backend.error = FleetError("it did not boot")
        code, _, err = self.phone("reset", loan)
        self.assertEqual(code, 2)
        self.assertIn("it did not boot", err)

    def test_return(self):
        self.borrow()
        self.assertEqual(self.data("return", "--mine"), (0, {"ok": True, "returned": 1}))
        self.assertEqual(self.phone("return", "--mine")[1], "This session has no phones.\n")
        self.assertEqual(self.phone("return", self.borrow())[1], "Gave back loan L2.\n")
        self.assertEqual(self.phone("return", "L9")[0], 3)

    def test_quiet(self):
        self.assertEqual(self.phone("quiet", "on")[0], 0)
        self.assertTrue(self.fleet.engine.quiet)
        self.assertEqual(self.data("quiet", "off"), (0, {"ok": True, "quiet": False}))

    def test_list(self):
        self.borrow("--why", "one")
        self.fleet.engine.lending = False
        self.fleet.send("ask", owner=OWNER, want=Want(count=2, android=12, why="pairing"), waiter=ProcessId(1, 1))
        self.fleet.service.unmanaged = [{"pid": 5, "name": "cedar_12", "port": 5566}]
        code, out, _ = self.phone("list")
        self.assertEqual(code, 0)
        for part in ("lent to Cedar, loan L1, until ", "1. Cedar, 2 phones, Android 12: about 2 minutes (pairing)",
                     "did not start: 1.", "cedar_12, port 5566, process 5", "GitHub: 0 of 8 jobs running, 0 of 1000 minutes used this month"):
            self.assertIn(part, out)
        code, data = self.data("list")
        self.assertEqual((code, len(data["phones"]), data["github_minutes"]), (0, 2, 0))

    def test_stop_service(self):
        self.borrow()
        code, out, _ = self.phone("stop-service")
        self.assertEqual(code, 0)
        self.assertIn("kept running", out)
        self.assertEqual(self.data("stop-service"), (0, {"ok": True, "stopped": False}))
        self.assertEqual(self.winproc.spawned, [])


class RealPhone(CliTest):
    real = True

    def test_borrow_says_what_may_be_installed(self):
        code, out, _ = self.phone("borrow", "--real")
        self.assertEqual(code, 0)
        self.assertIn("Android 13 real phone", out)
        self.assertIn(SERIAL, out)
        self.assertIn("Install only: com.example.test", out)
        self.assertNotIn(SERIAL, self.phone("list")[1])


class Doctor(CliTest):
    record = staticmethod(lambda phone: None)
    no_acceleration = 0

    def doctor(self, **settings):
        sdk = self.fleet.home / "sdk"
        for name in ("platform-tools/adb.exe", "emulator/emulator.exe"):
            (sdk / name).parent.mkdir(parents=True, exist_ok=True)
            (sdk / name).touch()
        values = SimpleNamespace(**{**dict(sdk=sdk, androids=(12,), ports=(5586, 5680), adb_server_port=1, gb_each=4.0, gb_free=10.0, gb_android={}, default_android=12, github_minutes=0,
                                           real_phones=(), tests=()), **settings})
        module = SimpleNamespace(load=lambda: values, phone_defs=lambda s: self.fleet.defs)
        ports = mock.MagicMock()
        ports.claim.return_value.__enter__.return_value.port = 5586
        avds = SimpleNamespace(image=lambda android: None, record=self.record)
        import phonefleet
        with mock.patch.dict(sys.modules, {"phonefleet.settings": module, "phonefleet.ports": ports,
                                           "phonefleet.avd": SimpleNamespace(Avds=lambda sdk: avds)}), \
                mock.patch.object(cli_module.subprocess, "run", return_value=SimpleNamespace(returncode=self.no_acceleration)), \
                mock.patch.object(phonefleet, "settings", module, create=True), mock.patch.object(phonefleet, "ports", ports, create=True):
            code, out, _ = self.phone("doctor", "--json")
        self.checks = json.loads(out)["checks"]
        return code, {c["name"]: c for c in self.checks}

    def test_all_well(self):
        code, checks = self.doctor()
        self.assertEqual(code, 0, checks)
        self.assertEqual({checks[n]["state"] for n in ("service", "adb", "emulator", "phone ports", "adb port", "memory", "other emulators")}, {"ok"})
        self.assertNotIn("real phones", checks)
        self.assertEqual(checks["Android 12 snapshots"]["state"], "note")
        self.no_acceleration = 6
        self.assertIn("virtualization on", self.doctor()[1]["virtualization"]["do"])
        self.no_acceleration = 0
        self.record = lambda phone: object()
        self.assertIn("2 of 2", self.doctor()[1]["Android 12 snapshots"]["text"])

    def test_problems_say_what_to_do(self):
        self.fleet.engine.put("p2", state=PhoneState.OUT_OF_USE, note="it did not boot")
        self.fleet.service.unmanaged = [{"pid": 5, "name": "cedar_12", "port": 5566}]
        self.winproc.free_gb = lambda: 3.0
        self.record = mock.Mock(side_effect=FleetError("The Android 12 image is not installed."))
        code, checks = self.doctor(sdk=self.fleet.home / "nowhere")
        self.assertEqual(code, 2)
        self.assertEqual([checks[n]["state"] for n in ("adb", "emulator", "p2", "Android 12")], ["bad"] * 4)
        self.assertEqual([checks[n]["state"] for n in ("memory", "other emulators")], ["note"] * 2)
        self.assertTrue(all(c["do"] for c in checks.values() if c["state"] != "ok"))

    def test_one_broken_check_does_not_stop_the_others(self):
        # Fault: attempt() without its except.
        self.winproc.free_gb = mock.Mock(side_effect=OSError("denied"))
        code, checks = self.doctor()
        self.assertEqual((code, checks["memory"]["state"], checks["other emulators"]["state"]), (2, "bad", "ok"))

    def test_it_does_not_start_the_service(self):
        self.fleet.stop()
        code, checks = self.doctor()
        self.assertEqual((code, checks["service"]["state"], self.winproc.spawned), (0, "note", []))

    def test_real_phones(self):
        self.fleet.parts.doctor_lines = lambda: [f"look: {SERIAL} is not connected", "ok: new is connected, charged and cool"]
        self.fleet.parts.names[SERIAL] = "old"
        self.assertEqual(self.doctor(real_phones=(1, 2))[0], 0)
        self.assertEqual([(c["state"], c["text"]) for c in self.checks if c["name"] == "real phones"],
                         [("note", "old is not connected"), ("ok", "new is connected, charged and cool")])


class WithTheRealEngine(CliTest):
    """The other tests use a made-up engine; this one shows that the two sides fit. The phones are still made up."""

    def setUp(self):
        from phonefleet.engine import Engine
        from phonefleet.settings import Settings, phone_defs
        from phonefleet.store import Store
        settings = Settings(androids=(12,), default_android=12)
        store = Store(Path(":memory:"))
        self.fleet = Fleet(self, start=False, engine=Engine(store, settings, time.time), defs=phone_defs(settings))
        self.fleet.engine = self.fleet.parts.engine
        self.fleet.start()
        self.addCleanup(store.close)
        self.addCleanup(self.fleet.stop)
        self.winproc, self.owner = FakeWinproc(self.fleet), OWNER

    def test_a_whole_loan(self):
        loan = self.borrow("--count", "2", "--why", "pairing")
        self.assertEqual(self.python(loan, "print('hi')")[1].split(), ["hi"])
        self.assertEqual(self.phone("borrow")[0], 3)            # one loan for each session
        self.assertEqual(self.phone("renew", loan)[0], 0)
        self.assertEqual(self.phone("reset", loan)[0], 0)
        self.assertIn(f"lent to Cedar, loan {loan}", self.phone("list")[1])
        self.assertEqual(self.data("return", "--mine")[1]["returned"], 2)
        code, _, err = self.python(loan, "print('hi')")
        self.assertEqual(code, 2)
        self.assertIn("has ended: Returned. Borrow again", err)

    def test_a_phone_that_dies_during_the_command(self):
        loan = self.borrow()
        self.fleet.backend.alive = lambda phone, runtime: False
        code, _, err = self.python(loan, "pass")
        self.assertEqual(code, 2)
        self.assertIn("The fleet failed, not your app.", err)


if __name__ == "__main__":
    unittest.main()
