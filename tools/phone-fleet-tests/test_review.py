"""What the review before publishing found. Each test names the fault that it was seen to catch."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from phonefleet import VERSION, avd, install, limits, owners, programs, service, settings, winproc
from phonefleet.client import A_KEY
from phonefleet.contracts import Exit, FleetError, Room, PhoneState as S, ProcessId, Refused
from phonefleet.github import silent
from tests import test_emulator, test_engine, test_github, test_service
from tests.test_github import SHA, log, xml


class Folder(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)


class Programs(Folder):
    def test_never_from_the_current_folder(self):
        # Faults: the check for a whole folder name removed; shutil.which in place of find.
        here, there = self.folder / "project", self.folder / "tools"
        for folder in (here, there):
            folder.mkdir()
            (folder / "git.exe").touch()
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(here)
        self.assertEqual(programs.find("git", os.pathsep.join([".", "", str(there)])), str(there / "git.EXE"))
        self.assertIsNone(programs.find("git", "."))

    def test_a_batch_file_gets_no_second_command(self):
        # Fault: check_batch returning at once.
        for arg in ("a&calc", "a|b", "x>y", 'a"b', "^"):
            with self.assertRaises(Refused, msg=arg):
                programs.check_batch("C:\\p\\gradlew.bat", ["build", arg])
            programs.check_batch("C:\\p\\adb.exe", [arg])
        programs.check_batch("gradlew.bat", ["assemble", "-Pa=b,c", "a & b"])

    def test_the_service_gets_no_keys(self):
        # Fault: _KEY$ left out of the pattern.
        for name in ("GITHUB_TOKEN", "GH_TOKEN", "NPM_PASSWORD", "AWS_ACCESS_KEY_ID", "SIGNING_KEY", "client_secret"):
            self.assertRegex(name, A_KEY)
        for name in ("PATH", "ANDROID_HOME", "JAVA_HOME", "USERPROFILE", "KEYBOARD", "TEMP"):
            self.assertNotRegex(name, A_KEY)


class OneManager(Folder):
    def test_the_service_is_made_of_its_real_parts(self):
        # Fault: a missing import in build_parts. It was live on 2027-01-01, with every other test passing.
        home = self.folder / "home"
        home.mkdir()
        with mock.patch.dict(os.environ, {"PHONE_FLEET_HOME": str(home)}), mock.patch.object(Path, "home", lambda: self.folder):
            parts = service.build_parts(home)
        self.assertGreater(len(parts.phones), 10)
        self.assertEqual((self.folder / ".android" / "avd" / "phone-fleet-home.txt").read_text().strip(), str(home))
        for file in home.glob("fleet.db*"):
            self.assertTrue(file.is_file())
        store = getattr(parts.engine, "_store", None)
        if store:
            store.close()

    def test_a_second_home_is_refused(self):
        # Fault: the raise removed. Both would then stop and wipe each other's phones.
        avds, one, two = self.folder / "avd", self.folder / "one", self.folder / "two"
        one.mkdir(), two.mkdir()
        avd.claim_home(avds, one)
        avd.claim_home(avds, one)
        with self.assertRaisesRegex(FleetError, "belong to the phone fleet in"):
            avd.claim_home(avds, two)
        one.rmdir()                         # gone for good
        avd.claim_home(avds, two)


class Ports(test_emulator.Base):
    def test_each_phone_has_its_own(self):
        # Fault: every phone given the same port.
        phones = settings.phone_defs(settings.Settings())
        ports = [p.port for p in phones]
        self.assertEqual(len(set(ports)), len(ports))
        self.assertLessEqual(max(ports), settings.Settings().ports[1] - 20)

    def test_a_taken_port_means_a_full_boot_and_no_snapshot(self):
        # Faults: _place without its except; _save without its look at the port.
        import contextlib
        import dataclasses
        self.phone = dataclasses.replace(self.phone, port=5600)
        real, taken = self.pc.claim, True

        @contextlib.contextmanager
        def claim(low, high):
            if taken and low == high:
                raise FleetError("taken")
            with real(low, high) as c:
                yield c
        self.pc.claim = claim
        self.backend = self.make()
        runtime = self.backend.start(self.phone, slow=False)
        self.assertEqual(runtime.console_port, 5586)
        self.assertIsNone(self.backend.avds.record(self.phone))
        self.backend.stop(self.phone, runtime)
        taken = False
        self.assertEqual(self.backend.start(self.phone, slow=False).console_port, 5600)
        self.assertEqual(self.backend.avds.record(self.phone).port, 5600)
        self.assertIsNone(self.backend.avds.record(dataclasses.replace(self.phone, port=5602)))


class Clock(test_emulator.Base):
    def test_a_slow_phone_gets_its_clock_set_once_more(self):
        # Fault: the time of the checks over means failed, whatever the reason. The 8 GB phone's first start was lost to that.
        import dataclasses
        self.pc.on_start = lambda e, loaded: (setattr(e, "ahead", -6), setattr(e, "clock_right_at", float("inf")))
        self.backend._timing = dataclasses.replace(self.backend._timing, checks=0)
        self.backend.start(self.phone, slow=False)
        self.assertEqual(len(self.pc.spawned), 1)

    def without_root(self, off):
        self.pc.root = False
        self.pc.on_start = lambda e, loaded: (setattr(e, "ahead", off), setattr(e, "clock_right_at", float("inf")))

    def test_a_few_seconds_without_root_are_told_and_lent(self):
        # Faults: the phone refused, as four times on 2027-01-02; or lent without a word.
        self.assertEqual(self.backend.note(self.phone), "")      # Fault: self.reports[phone.id]. A warning for each phone not started yet
        self.without_root(-6)
        self.backend.start(self.phone, slow=False)
        self.assertEqual(len(self.pc.spawned), 1)
        self.assertIn("6 seconds behind", self.backend.note(self.phone))
        self.pc.on_start = lambda e, loaded: None
        self.backend.start(self.phone, slow=False)
        self.assertEqual(self.backend.note(self.phone), "")

    def test_a_clock_far_off_is_still_refused(self):
        # Fault: no limit to what is only told.
        self.without_root(-60)
        with self.assertRaisesRegex(FleetError, "60 seconds behind"):
            self.backend.start(self.phone, slow=False)


class Space(test_emulator.Base):
    def test_a_phone_that_is_off_keeps_no_boot_memory(self):
        # Faults: drop_boot_memory left out of _end_all, or of running. Four failed or stopped phones then kept 2 to 4 GB each.
        file = self.pc.home / f"{self.phone.name}.avd" / "snapshots" / "default_boot" / "ram.img"
        runtime = self.backend.start(self.phone, slow=False)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"x")
        self.backend.running([self.phone])
        self.assertTrue(file.exists(), "it is running and may need it")
        self.backend.stop(self.phone, runtime)
        self.assertFalse(file.exists())
        file.write_bytes(b"x")
        self.backend.running([self.phone])
        self.assertFalse(file.exists())


class FirstStart(test_emulator.Base):
    def drop(self, times):
        """The phone is gone from adb in the middle of the preparation, and comes back when it is looked for."""
        shell, run, left = self.pc._shell, self.pc.run, [times]

        def _shell(e, command):
            if command.startswith("wm dismiss") and left[0]:
                left[0] -= 1
                raise FleetDrop()
            return shell(e, command)

        def _run(args, env, timeout):
            try:
                return run(args, env, timeout)
            except FleetDrop:
                return 255, "", ""
        self.pc._shell, self.pc.run = _shell, _run
        self.backend = self.make()

    def test_a_short_drop_does_not_cost_the_phone(self):
        # Fault: the except removed. On 2027-01-01 that threw away two healthy phones after 5 minutes.
        self.drop(2)
        self.backend.start(self.phone, slow=False)
        self.assertEqual((len(self.pc.spawned), self.backend.reports[self.phone.id][0].saved), (1, True))

    def test_one_that_keeps_dropping_is_given_up(self):
        # Fault: no end to the tries.
        self.drop(3)
        with self.assertRaisesRegex(FleetError, "stopped short"):
            self.backend.start(self.phone, slow=False)


class FleetDrop(Exception):
    pass


class Restarts(unittest.TestCase):
    def lent(self, restarts):
        fleet = test_service.Fleet(self, start=False)
        phone = fleet.service.phones["p1"]
        phone.runtime = SimpleNamespace(process=1, console_port=5586, serial="emulator-5586")
        fleet.backend.runs = lambda runtime: self.up
        fleet.service._attach = lambda *a: None
        fleet.service.engine = mock.Mock(wraps=fleet.engine)
        fleet.service.engine.view = lambda: SimpleNamespace(loans=[SimpleNamespace(restarts=restarts, ended=None, phones=[SimpleNamespace(id="p1")])])
        fleet.service.engine.lost = self.lost
        self.up, self.fleet = True, fleet
        fleet.backend.dead.add("p1")
        return fleet.service, phone

    def setUp(self):
        self.lost = mock.Mock()

    def test_a_restart_on_purpose_is_no_loss(self):
        # Faults: _may_restart always False, or always True; runs() not looked at; no end to the time.
        service, phone = self.lent(True)
        self.assertIn("starting again", service._check(phone))
        self.lost.assert_not_called()
        self.fleet.backend.dead.clear()
        self.assertIsNone(service._check(phone))
        self.assertIsNone(phone.away)
        self.fleet.backend.dead.add("p1")
        service._check(phone)
        phone.away -= 10_000
        self.assertIn("did not come back", service._check(phone))
        self.lost.assert_called_once()

    def test_without_the_flag_or_without_its_emulator_it_is_lost(self):
        service, phone = self.lent(False)
        service._check(phone)
        self.assertEqual(self.lost.call_count, 1)
        service, phone = self.lent(True)
        self.up = False
        service._check(phone)
        self.assertEqual(self.lost.call_count, 2)

    def test_the_loan_says_it(self):
        # Fault: the flag not passed on in _lend.
        f = test_engine.Fleet()
        self.assertTrue(f.borrow("a", restarts=True).restarts)
        self.assertFalse(f.borrow("b").restarts)


class Big(unittest.TestCase):
    def test_it_counts_for_its_memory(self):
        # Fault: the screen not passed to limits.gb. A PC would then be filled by 4 GB more than it has.
        s = settings.Settings()
        self.assertEqual(limits.gb(s, 17, "big") - limits.gb(s, 17), 4)
        self.assertEqual(limits.gb(s, 12, "big") - limits.gb(s, 12), 6)
        self.assertEqual(test_engine.Fleet().borrow("a", android=17, screen="big").phones[0].id, "fleet_a17_big_1")
        room = Room(15.0, True, 0)
        self.assertTrue(limits.fits(settings.Settings(gb_free=5.0), room, False, 17, 1, 0.0))
        self.assertFalse(limits.fits(settings.Settings(gb_free=5.0), room, False, 17, 1, 0.0, "big"))


class NeverStarts(unittest.TestCase):
    def fail(self, fleet, times):
        for _ in range(times):
            fleet.tick()
            a = next(a for a in fleet.actions if a.kind == "start")
            fleet.actions = []
            fleet.e.failed(a.phone_id, a.token, "no hypervisor")

    def test_waiting_for_what_never_works_ends(self):
        # Faults: `len(out) >= 2` and `worked` taken out in turn.
        f = test_engine.Fleet()
        ticket = f.ask("a")
        f.busy = True
        self.fail(f, 1)
        self.assertEqual(f.e.failing(ticket), ("no hypervisor", False))
        self.fail(f, 1)
        self.assertEqual(f.e.failing(ticket), ("no hypervisor", True))

    def test_after_one_that_worked_it_waits(self):
        f = test_engine.Fleet()
        x = f.borrow("a")
        f.e.lost(x.phones[0].id, "gone")
        ticket = f.ask("b")
        f.busy = True
        self.fail(f, 1)
        self.assertFalse(f.e.failing(ticket)[1])


class Verdicts(unittest.TestCase):
    setUp, patch, checkout, phone, here, github = (getattr(test_github.PhoneTest, n) for n in ("setUp", "patch", "checkout", "phone", "here", "github"))

    def test_a_module_without_tests_is_no_pass(self):
        # Fault: silent() returning what it was given.
        self.assertEqual(silent([":a:test", ":b:test", "--x"], {":a"}, Exit.OK, "All passed.")[0], Exit.FLEET_FAILED)
        self.assertEqual(silent([":a:test"], {":a"}, Exit.OK, "All passed."), (Exit.OK, "All passed."))
        self.assertEqual(silent([":b:test"], set(), Exit.TESTS_FAILED, "x")[0], Exit.TESTS_FAILED)

    def test_expect_that_disagrees_with_the_log(self):
        # Fault: only the result files compared with --expect.
        self.assertEqual(test_github.verdict([xml(3)], log(4), 0, 3)[0], Exit.FLEET_FAILED)

    def test_a_strangers_commit_is_refused(self):
        # Fault: _refuse_a_stranger not called.
        self.gh.pulls = [{"head": {"repo": {"full_name": "stranger/app"}}, "merged_at": None}]
        code, data = self.phone("--where", "github")
        self.assertEqual((code, self.gh.runs), (3, {}), data)
        self.assertIn("stranger/app", data["error"])
        for fine in ({"head": {"repo": {"full_name": "Someone/App"}}, "merged_at": None}, {"head": {"repo": None}, "merged_at": "2026"}):
            self.gh.pulls = [fine]
            self.assertEqual(self.phone("--where", "github", "--android", "12")[0], 0)

    def test_files_changed_during_the_tests(self):
        # Fault: _still_the_commit not called.
        self.here()
        looks = []

        def checkout():
            looks.append(1)
            if len(looks) > 1:
                raise Refused("there are changes.")
            return self.top
        self.checkout = checkout
        code, data = self.phone("--where", "local", "--android", "12")
        self.assertEqual(code, 2, data)
        self.assertIn("changed during the tests", str(data))

    def test_ctrl_c_here_starts_nothing_on_github(self):
        # Fault: the code 130 not looked at after the build.
        self.here(build=130)
        code, _ = self.phone("--android", "12")
        self.assertEqual((code, self.gh.runs), (130, {}))


class Owners(unittest.TestCase):
    def test_git_bash_runs_the_script_in_a_shell_of_its_own(self):
        # Fault: _OURS not looked at. The owner would be that shell, which ends with the command.
        chain = [("python.exe", "python -I main.py borrow"), ("sh.exe", "/bin/sh /c/x/phone borrow"), ("bash.exe", "bash"), ("mintty.exe", "")]
        above = [(ProcessId(i, i), name) for i, (name, _) in enumerate(chain, 1)]
        with mock.patch.object(winproc, "command_line", side_effect=lambda pid: chain[pid - 1][1]):
            self.assertEqual(owners._long_lived(above).pid, 3)

    def test_a_script_on_drive_c_is_no_one_off_command(self):
        # Fault: "/c" at the start of a path taken for the option.
        chain = [("python.exe", "python -I main.py borrow"), ("bash.exe", "bash.exe /c/work/night-tests.sh"), ("mintty.exe", "")]
        above = [(ProcessId(i, i), name) for i, (name, _) in enumerate(chain, 1)]
        with mock.patch.object(winproc, "command_line", side_effect=lambda pid: chain[pid - 1][1]):
            self.assertEqual(owners._long_lived(above).pid, 2)

    def test_another_agent_gives_its_own_name(self):
        # Fault: PHONE_SESSION_PID not checked.
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")} | {"PHONE_SESSION": "blue"}
        with mock.patch.dict(os.environ, {**env, "PHONE_SESSION_PID": str(os.getpid())}, clear=True):
            owner = owners.current_owner(Path.cwd())
            self.assertEqual((owner.session, owner.process.pid), ("named:blue", os.getpid()))
        with mock.patch.dict(os.environ, {**env, "PHONE_SESSION_PID": "999999999"}, clear=True), self.assertRaises(Refused):
            owners.current_owner(Path.cwd())


class Install(Folder):
    def setUp(self):
        super().setUp()
        self.stopped, self.view = [], {"line": [], "phones": [{"state": "lent"}], "builds": {"running": [], "waiting": []}}
        self.client = SimpleNamespace(state=lambda: {"port": 1}, call=lambda *a, **k: self.view, stop_service=lambda: self.stopped.append(1))

    def test_it_runs_from_a_place_of_its_own(self):
        # Faults: the old version removed at once; the service not told to stop.
        bin, _ = install.install(self.folder, self.client)
        self.assertEqual((install.installed(self.folder), self.stopped), (VERSION, [1]))
        self.assertTrue((self.folder / "app" / VERSION / "phonefleet" / "__main__.py").is_file())
        self.assertIn(VERSION, (bin / "phone").read_text())
        with mock.patch.object(install, "VERSION", "99.0"):
            install.install(self.folder, self.client)
        self.assertEqual(sorted(p.name for p in (self.folder / "app").iterdir()), [VERSION, "99.0"])
        with self.assertRaisesRegex(Refused, "newer"):
            install.install(self.folder, self.client)

    def test_not_while_someone_waits(self):
        # Fault: the look at the line and the phones removed.
        for change in ({"line": [1]}, {"phones": [{"state": "resetting"}]}, {"builds": {"running": [1], "waiting": []}}):
            self.view = {**{"line": [], "phones": [], "builds": {"running": [], "waiting": []}}, **change}
            with self.subTest(change), self.assertRaisesRegex(Refused, "busy"):
                install.install(self.folder, self.client)
        self.assertEqual((self.stopped, install.installed(self.folder)), ([], None))


if __name__ == "__main__":
    unittest.main()
