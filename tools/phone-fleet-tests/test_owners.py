"""Made-up sessions in a temporary folder. "Fault seen" says how each guard was broken once to see it fail."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from phonefleet import owners, winproc
from phonefleet.contracts import FleetError, Owner, ProcessId, Runtime

SESSION = "11111111-2222-3333-4444-555555555555"
HOST = "local_66666666-7777-8888-9999-000000000000"
SLEEP = "import time; time.sleep(60)"


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.claude = self.folder / "claude"
        (self.claude / "sessions").mkdir(parents=True)
        self.desktop = self.folder / "local/Claude-Data/x/claude-code-sessions/account/org" / f"{HOST}.json"
        self.desktop.parent.mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "GIT_"))}
        env |= {"CLAUDE_CONFIG_DIR": str(self.claude), "LOCALAPPDATA": str(self.folder / "local"), "APPDATA": str(self.folder / "roaming")}
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def child(self, code=SLEEP) -> ProcessId:
        p = subprocess.Popen([getattr(sys, "_base_executable", None) or sys.executable, "-c", code], creationflags=0x08000000)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.last = p
        return winproc.identity(p.pid)

    def gone(self) -> ProcessId:
        process = self.child()
        self.last.kill()
        self.last.wait()
        return process

    def session_record(self, process: ProcessId, session=SESSION, started=None):
        (self.claude / "sessions" / f"{process.pid}.json").write_text(
            json.dumps({"pid": process.pid, "sessionId": session, "procStart": str(started or process.started)}), "utf-8")

    def desktop_file(self, archived=False, idle_minutes=0.0):
        self.desktop.write_text(json.dumps({"isArchived": archived, "lastActivityAt": (time.time() - idle_minutes * 60) * 1000}), "utf-8")


class Project(Case):
    def git(self, *args, cwd):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd, check=True, capture_output=True)

    def test_worktrees_are_one_project(self):
        main = self.folder / "Cedar"
        (main / "sub").mkdir(parents=True)
        self.git("init", "-q", cwd=main)
        self.git("commit", "-q", "--allow-empty", "-m", "x", cwd=main)
        self.git("worktree", "add", "-q", str(self.folder / "Cedar-pdf"), cwd=main)
        # Fault seen: --show-toplevel instead of --git-common-dir names the worktree.
        for cwd in (main, main / "sub", self.folder / "Cedar-pdf"):
            self.assertEqual(owners.project_of(cwd), "Cedar")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.folder / "nowhere")}):
            self.assertEqual(owners.project_of(main), "Cedar")

    def test_outside_a_repo(self):
        plain = self.folder / "plain"
        plain.mkdir()
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(self.folder)}):
            self.assertEqual(owners.project_of(plain), "plain")

    def test_no_git_is_an_error_not_another_project(self):
        with mock.patch.object(subprocess, "run", side_effect=FileNotFoundError("git")):
            with self.assertRaises(FleetError):
                owners.project_of(self.folder)


class CurrentOwner(Case):
    def test_the_session_from_the_environment(self):
        me = winproc.identity(os.getpid())
        self.session_record(me)
        self.desktop_file()
        os.environ.update(CLAUDE_CODE_SESSION_ID=SESSION, CLAUDE_CODE_HOST_SESSION_ID=HOST, CLAUDE_PID=str(me.pid))
        with mock.patch.object(owners, "project_of", return_value="P"):
            self.assertEqual(owners.current_owner(self.folder), Owner("P", SESSION, me, str(self.desktop)))
            # Found by walking up when CLAUDE_PID is wrong.
            stranger = self.child()
            self.session_record(stranger, session="another")
            os.environ["CLAUDE_PID"] = str(stranger.pid)
            self.assertEqual(owners.current_owner(self.folder).process, me)
            os.environ["CLAUDE_CODE_HOST_SESSION_ID"] = "../x"
            self.assertIsNone(owners.current_owner(self.folder).session_file)

    def test_a_reused_claude_pid_is_not_the_owner(self):
        stranger = self.child()
        self.session_record(stranger, started=stranger.started - 5)
        os.environ.update(CLAUDE_CODE_SESSION_ID=SESSION, CLAUDE_PID=str(stranger.pid))
        # Fault seen: _describes comparing only the number.
        self.assertTrue(owners.current_owner(self.folder).session.startswith("pid:"))

    def test_without_session_files_claude_pid_must_be_above_us(self):
        above = winproc.ancestors(os.getpid())[1][0]
        os.environ.update(CLAUDE_CODE_SESSION_ID=SESSION, CLAUDE_PID=str(above.pid))
        self.assertEqual(owners.current_owner(self.folder).process, above)
        os.environ["CLAUDE_PID"] = str(self.child().pid)
        self.assertNotEqual(owners.current_owner(self.folder).session, SESSION)

    def test_outside_claude_it_is_the_shell_or_script_that_stays(self):
        def ask(*chain):
            above = [(ProcessId(i, i), name) for i, (name, _) in enumerate(chain, 1)]
            with mock.patch.object(winproc, "command_line", side_effect=lambda pid: chain[pid - 1][1]):
                return owners._long_lived(above).pid
        phone = ("python.exe", "python -m phonefleet borrow")
        cmd = ("cmd.exe", 'C:\\Windows\\system32\\cmd.exe /c ""C:\\x\\phone.cmd" borrow"')
        self.assertEqual(ask(phone, cmd, ("pwsh.exe", '"pwsh.exe"'), ("WindowsTerminal.exe", "")), 3)
        self.assertEqual(ask(phone, cmd, ("pwsh.exe", "pwsh -NoProfile -File journey.ps1"), ("explorer.exe", "")), 3)
        self.assertEqual(ask(phone, cmd, ("pwsh.exe", "pwsh -NoExit -Command x"), ("explorer.exe", "")), 3)
        self.assertEqual(ask(phone, cmd, ("python.exe", "python my_tests.py")), 3)
        self.assertEqual(ask(phone, cmd, ("bash.exe", "bash -c 'phone borrow'"), ("agent.exe", "agent")), 4)
        self.assertEqual(ask(phone, cmd, ("explorer.exe", "")), 2)
        self.assertEqual(ask(phone), 1)


class Alive(Case):
    def owner(self, process, file=False, session=SESSION):
        return Owner("P", session, process, str(self.desktop) if file else None)

    def test_the_process(self):
        process = self.child()
        self.assertTrue(owners.session_alive(self.owner(process)))
        # Fault seen: winproc.is_running comparing only the number.
        reused = replace(process, started=process.started - 1)
        self.assertFalse(owners.session_alive(self.owner(reused)))
        self.assertFalse(owners.session_alive(self.owner(reused, session=f"pid:{process.pid}")))
        self.assertFalse(owners.session_alive(self.owner(self.gone())))

    def test_archived_or_deleted_while_the_process_runs(self):
        owner = self.owner(self.child(), file=True)
        self.desktop_file()
        self.assertTrue(owners.session_alive(owner))
        self.desktop_file(archived=True)
        self.assertFalse(owners.session_alive(owner))       # fault seen: without looking at isArchived
        self.desktop.unlink()
        self.assertFalse(owners.session_alive(owner))
        self.desktop.parent.rmdir()     # the app moved its files: that says nothing
        self.assertTrue(owners.session_alive(owner))

    def test_an_unreadable_file_means_alive(self):
        owner = self.owner(self.gone(), file=True)
        # Fault seen: taking an unreadable file for an empty one, which leaves the ended process to decide.
        for text in ("", '{"isArchived": tr', "[]", "\x00\x00"):
            self.desktop.write_text(text, "utf-8")
            self.assertTrue(owners.session_alive(owner), repr(text))

    def test_the_app_restarts_an_idle_sessions_process(self):
        owner = self.owner(self.gone(), file=True)
        self.desktop_file(idle_minutes=5)
        self.assertTrue(owners.session_alive(owner))        # paused. Fault seen: False as soon as the process is gone
        self.desktop_file(idle_minutes=61)
        self.assertFalse(owners.session_alive(owner))
        transcript = self.claude / "projects" / "p" / f"{SESSION}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.touch()
        self.assertTrue(owners.session_alive(owner))        # the transcript says it did something
        os.utime(transcript, (time.time() - 7200,) * 2)
        self.assertFalse(owners.session_alive(owner))
        new = self.child()
        self.session_record(new)
        self.assertTrue(owners.session_alive(owner))        # it runs again, as another process
        self.session_record(new, started=new.started - 1)
        self.assertFalse(owners.session_alive(owner))       # that file is about an older process with this number
        self.session_record(new, session="another")
        self.assertFalse(owners.session_alive(owner))
        (self.claude / "sessions" / f"{new.pid}.json").write_text("{", "utf-8")
        self.assertTrue(owners.session_alive(owner))        # being written, perhaps for this session

    def test_a_session_in_a_terminal_ends_with_its_process(self):
        owner = self.owner(self.gone())
        self.assertFalse(owners.session_alive(owner))
        self.session_record(self.child())
        self.assertTrue(owners.session_alive(owner))        # resumed


class Records(Case):
    def setUp(self):
        super().setUp()
        self.records = self.folder / "owners"
        self.file = self.records / "emulator-5590.json"
        self.process = self.child()
        self.runtime = Runtime("emulator-5590", 5237, 5590, self.process)
        self.owner = Owner("Cedar", SESSION, self.child())

    def write(self, owner=None):
        return owners.write_record("emulator-5590", self.runtime, "fleet_a12_small_1", owner, self.records)

    def test_the_scripts_see_someone_elses_phone_in_use(self):
        winproc.set_policy(self.process.pid, "8-9", "BelowNormal")
        self.assertTrue(self.write(self.owner))
        r = json.loads(self.file.read_text("ascii"))
        self.assertEqual((r["serial"], r["port"], r["avd"], r["qemuPid"]), ("emulator-5590", 5590, "fleet_a12_small_1", self.process.pid))
        self.assertEqual(r["qemuStart"], str(self.process.started + 504911232000000000))
        self.assertEqual((r["cpus"], r["priority"]), ("8-9", "BelowNormal"))
        self.assertIn("Cedar", r["project"])
        # Fault seen: the borrower as owner. Its session could then stop the phone, and a sweep would once it ends.
        self.assertEqual((r["ownerPid"], r["ownerStart"], r["session"], r["sessionFile"]), (r["qemuPid"], r["qemuStart"], "", ""))
        self.assertTrue(self.write())       # its own record may be replaced
        self.assertEqual(json.loads(self.file.read_text("ascii"))["project"], "phone-fleet")
        self.assertEqual([f.name for f in self.records.iterdir()], [self.file.name])
        self.assertTrue(owners.remove_record("emulator-5590", self.records))
        self.assertFalse(self.file.exists())
        self.assertFalse(owners.remove_record("emulator-5590", self.records))

    def test_the_program_that_does_the_work_is_recorded(self):
        qemu = ProcessId(222, 20)
        with mock.patch.object(winproc, "family", return_value=[(self.process, "emulator.exe"), (qemu, "qemu-system-x86_64-headless.exe")]), \
                mock.patch.object(winproc, "ancestors", return_value=[(qemu, "qemu-system-x86_64-headless.exe"), (self.process, "emulator.exe")]), \
                mock.patch.object(winproc, "read_policy", return_value=("8-23", "BelowNormal")):
            self.write()
        r = json.loads(self.file.read_text("ascii"))
        self.assertEqual((r["qemuPid"], r["launcherPid"], r["ownerPid"]), (222, self.process.pid, 222))

    def test_someone_elses_record_is_never_touched(self):
        self.records.mkdir()
        # Fault seen: os.replace in every case, and remove_record without _is_fleets.
        for text in ('{"serial": "emulator-5590", "qemuPid": 1}', '{"fleet": "yes"}', "{", ""):
            self.file.write_text(text, "ascii")
            self.assertFalse(self.write(self.owner))
            self.assertFalse(owners.remove_record("emulator-5590", self.records))
            self.assertEqual(self.file.read_text("ascii"), text)
        self.assertEqual([f.name for f in self.records.iterdir()], [self.file.name])

    def test_only_emulators_have_records(self):
        with self.assertRaises(FleetError):
            owners.remove_record("../x", self.records)
        with self.assertRaises(FleetError):
            owners.write_record("emulator-5590", Runtime("emulator-5590", 5237), "a", None, self.records)


if __name__ == "__main__":
    unittest.main()
