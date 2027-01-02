"""adb.py with a made-up adb program, server and process list. Nothing here starts adb.
"Fault:" says what was broken once to see the test fail."""
import re
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from phonefleet.adb import NO_USB_PHONE, Adb, CommandFailed, PhoneLost
from phonefleet.contracts import FleetError, ProcessId

SERIAL, USB = "emulator-5586", "8A2X0MADEUP"


class FakeAdb:
    """The adb program, the server and Windows' process list."""

    def __init__(self, sdk: Path):
        self.exe = sdk / "platform-tools" / "adb.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.touch()
        self.listening: int | None = None
        self.lines: dict[int, str] = {}
        self.calls, self.spawned, self.asked, self.envs = [], [], [], []
        self.server_version, self.time = "0029", 0.0
        self.opens_port = True
        self.answer = lambda args: (0, "", "")

    def run(self, args, env, timeout):
        self.calls.append(args)
        self.envs.append(env)
        args = args[3:]
        if args == ["version"]:
            return 0, "Android Debug Bridge version 1.0.41\nVersion 37.0.1-1\n", ""
        return self.answer(args[2:])

    def exchange(self, port, request, timeout, reply=True):
        self.asked.append((port, request))
        if self.listening is None:
            return None
        return {"host:version": self.server_version, "host:devices": f"{SERIAL}\tdevice\n"}.get(request, "")

    def listener(self, port):
        return self.listening

    # winproc
    def spawn_detached(self, args, env, log, cpus, priority="BelowNormal"):
        self.spawned.append((args, env, log, cpus, priority))
        pid = 700 + len(self.spawned)
        self.lines[pid] = subprocess.list2cmdline(args)
        self.listening = pid if self.opens_port else None
        return ProcessId(pid, 1)

    def processes(self, prefix):
        return [(ProcessId(pid, 1), line) for pid, line in self.lines.items()]

    def identity(self, pid):
        return ProcessId(pid, 1) if pid in self.lines else None

    def is_running(self, process):
        return process.pid in self.lines

    def sleep(self, seconds):
        self.time += seconds


def shell_answer(out="", code=0, cut=False, err="", adb_code=0):
    def answer(args):
        mark = re.search(r"echo (fleet-end-\w+:)", args[-1])[1]
        return adb_code, out + ("" if cut else f"\n{mark}{code}\n"), err
    return answer


class AdbTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.pc = FakeAdb(self.folder / "sdk")

    def adb(self, usb=None, port=5237):
        pc = self.pc
        return Adb(self.folder / "sdk", port, usb, folder=self.folder / "logs", run=pc.run, exchange=pc.exchange, listener=pc.listener,
                   winproc=pc, sleep=pc.sleep, clock=lambda: pc.time, cpus="8-15")

    def test_every_command_names_the_port_and_the_phone(self):
        self.pc.answer = lambda args: (0, "device\n", "")
        self.assertEqual(self.adb().run(SERIAL, "get-state", timeout=5), "device\n")
        self.assertEqual(self.pc.calls[-1][1:], ["-P", "5237", "-s", SERIAL, "get-state"])
        env = self.pc.envs[-1]
        self.assertEqual((env["ANDROID_ADB_SERVER_PORT"], env["ADB_LOCAL_TRANSPORT_MAX_PORT"], env["ANDROID_SERIAL"]), ("5237", "5553", SERIAL))

    def test_a_command_that_never_reached_the_server_is_sent_again(self):
        # Faults: no second try; a second try after any other trouble, when the command may have run already.
        for err, tries, works in (("error: cannot connect to daemon at tcp:5237: (10060)", 3, True), ("error: closed", 1, False)):
            sent = []

            def answer(args):
                sent.append(args)
                return shell_answer("hi")(args) if len(sent) == 3 else (1, "", err)
            self.pc.answer = answer
            if works:
                self.assertIn("hi", self.adb().shell(SERIAL, "echo hi", 5))
            else:
                with self.assertRaises(PhoneLost):
                    self.adb().shell(SERIAL, "echo hi", 5)
            self.assertEqual(len(sent), tries)

    def test_a_server_that_stays_away_is_a_lost_phone(self):
        # Fault: trying for ever.
        self.pc.answer = lambda args: (1, "", "error: cannot connect to daemon")
        with self.assertRaises(PhoneLost):
            self.adb().shell(SERIAL, "echo hi", 5)

    def test_an_inherited_server_address_is_dropped(self):
        # Fault: ADB_SERVER_SOCKET left out of _DROP. It overrides the port, so every command would go to the shared server.
        with unittest.mock.patch.dict("os.environ", {"ADB_SERVER_SOCKET": "tcp:5037", "ANDROID_ADB_SERVER_ADDRESS": "elsewhere"}):
            self.adb().run(SERIAL, "get-state", timeout=5)
        for env in self.pc.envs + [self.pc.spawned[0][1]]:
            self.assertFalse({"ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_ADDRESS"} & set(env))

    def test_the_shared_port_is_refused(self):
        # Fault: the SHARED_PORT check in __init__ removed.
        with self.assertRaisesRegex(FleetError, "everyone shares"):
            self.adb(port=5037)
        adb = self.adb()
        adb.server_port = 5037          # even when changed afterwards
        for call in (lambda: adb._launch(["version"], 5), lambda: adb._ask("host:version")):
            with self.assertRaises(FleetError):
                call()
        self.assertEqual((self.pc.calls, self.pc.asked), ([], []))

    def test_kill_server_cannot_be_run(self):
        # Fault: both kill-server checks and VERBS removed; the fake then saw it.
        adb = self.adb()
        for args in (("kill-server",), ("install", "kill-server"), ("-P", "5037", "kill-server"), ("start-server",), ("reconnect",), ("root",), ()):
            with self.subTest(args), self.assertRaises(FleetError):
                adb.run(SERIAL, *args, timeout=5)
        with self.assertRaises(FleetError):
            adb._launch(["kill-server"], 5)
        self.assertEqual(self.pc.calls, [])

    def test_a_time_limit_is_required(self):
        with self.assertRaisesRegex(FleetError, "time limit"):
            self.adb().run(SERIAL, "get-state", timeout=0)

    # ---- the phone failed, or was lost ----

    def test_shell(self):
        for out in ("", "one\ntwo\n", "no line end"):
            self.pc.answer = shell_answer(out)
            self.assertEqual(self.adb().shell(SERIAL, "x", 5), out)

    def test_a_failed_command_is_not_a_lost_phone(self):
        self.pc.answer = shell_answer("Failure [x]\n", code=20)
        with self.assertRaises(CommandFailed) as e:
            self.adb().shell(SERIAL, "pm uninstall x", 5)
        self.assertEqual(e.exception.code, 20)
        self.assertNotIsInstance(e.exception, FleetError)

    def test_connection_lost_midway_is_never_a_result(self):
        # Fault: a missing end line taken as "the command ended, use adb's code". adb can end with 0 or 1 here.
        for adb_code in (0, 1, 255):
            self.pc.answer = shell_answer("Tests run: 3\n", cut=True, adb_code=adb_code)
            with self.subTest(adb_code), self.assertRaises(PhoneLost):
                self.adb().shell(SERIAL, "am instrument", 5)

    def test_a_failed_install_and_a_lost_phone(self):
        self.pc.answer = lambda args: (0, "device\n", "") if args == ["get-state"] else (1, "", "adb: failed to install x.apk: Failure [INSTALL_FAILED_OLDER_SDK]")
        with self.assertRaisesRegex(CommandFailed, "OLDER_SDK"):
            self.adb().run(SERIAL, "install", "x.apk", timeout=5)
        self.pc.answer = lambda args: (1, "", "error: device offline")
        with self.assertRaises(PhoneLost):
            self.adb().run(SERIAL, "install", "x.apk", timeout=5)
        # Fault: the get-state question removed. An error adb words in a new way was then the command's fault.
        self.pc.answer = lambda args: (1, "", "something new")
        with self.assertRaises(PhoneLost):
            self.adb().run(SERIAL, "install", "x.apk", timeout=5)

    def test_no_answer_in_time_is_a_lost_phone(self):
        def hang(args):
            raise subprocess.TimeoutExpired(args, 5)
        self.pc.answer = hang
        with self.assertRaisesRegex(PhoneLost, "within 5 seconds"):
            self.adb().shell(SERIAL, "x", 5)

    def test_console(self):
        adb = self.adb()
        self.pc.answer = lambda args: (0, "fleet_a12_small_1\r\nOK\r\n", "")
        self.assertEqual(adb.console(SERIAL, "avd", "name", timeout=5), "fleet_a12_small_1")
        self.pc.answer = lambda args: (0, "OK: killing emulator, bye bye\r\n", "")
        adb.console(SERIAL, "kill", timeout=5)
        self.assertEqual(self.pc.spawned, [])           # the console needs no server
        self.pc.answer = lambda args: (0, "KO: Snapshot save is skipped. Reason: x\r\n", "")
        with self.assertRaisesRegex(CommandFailed, "skipped"):
            adb.console(SERIAL, "avd", "snapshot", "save", "x", timeout=5)
        self.pc.answer = lambda args: (1, "", "error: could not connect to TCP port 5586")
        with self.assertRaises(PhoneLost):
            adb.console(SERIAL, "avd", "name", timeout=5)
        self.pc.answer = lambda args: (0, "", "")
        with self.assertRaises(PhoneLost):
            adb.console(SERIAL, "avd", "name", timeout=5)

    # ---- the server ----

    def test_the_server_takes_no_usb_phone_and_no_wifi_phone(self):
        # Faults: --one-device left out when usb is None; fixed CPUs, which a smaller PC does not have.
        self.adb().ensure_server()
        args, env, log, cpus, priority = self.pc.spawned[0]
        self.assertEqual(args[1:], ["-P", "5237", "--one-device", NO_USB_PHONE, "server", "nodaemon"])
        self.assertEqual((env["ADB_MDNS_AUTO_CONNECT"], env["ADB_LOCAL_TRANSPORT_MAX_PORT"], env["ANDROID_ADB_SERVER_PORT"]), ("0", "5553", "5237"))
        self.assertEqual((cpus, priority), ("8-15", "Normal"))

    def test_the_server_starts_once(self):
        adb = self.adb()
        for _ in range(3):
            adb.ensure_server()
        self.adb().ensure_server()          # another manager, after a restart, knows it again
        self.assertEqual(len(self.pc.spawned), 1)

    def test_a_strangers_server_is_not_used(self):
        # Fault: _recognise not called.
        exe = self.pc.exe
        for line in (f'"{exe}" -L tcp:5237 fork-server server --reply-fd 700',       # started by a bare adb: it takes every USB phone
                     f'"{exe}" -P 5237 server nodaemon',
                     f'"{exe}" -P 5237 --one-device {USB} server nodaemon',
                     rf'C:\other\adb.exe -P 5237 --one-device {NO_USB_PHONE} server nodaemon', ""):
            self.pc.listening, self.pc.lines = 44, {44: line}
            with self.subTest(line), self.assertRaisesRegex(FleetError, "not the fleet's adb server") as e:
                self.adb().run(SERIAL, "get-state", timeout=5)
            self.assertNotIn(USB, str(e.exception))
        self.assertEqual((self.pc.calls, self.pc.spawned), ([], []))

    def test_a_stranger_that_takes_the_port_later_is_noticed(self):
        adb = self.adb()
        adb.ensure_server()
        self.pc.lines[45] = "adb -L tcp:5237 fork-server server"
        self.pc.listening = 45
        with self.assertRaises(FleetError):
            adb.run(SERIAL, "get-state", timeout=5)

    def test_after_a_server_restart_the_emulator_is_introduced_again(self):
        # Fault: the attach after a restart removed. Our server looks for no emulator, so the phone stayed unknown.
        adb = self.adb()
        adb.ensure_server()
        self.pc.lines, self.pc.listening = {}, None
        adb.run(SERIAL, "get-state", timeout=5)
        self.assertEqual(len(self.pc.spawned), 2)
        self.assertIn((5237, "host:emulator:5587"), self.pc.asked)

    def test_another_version_is_refused(self):
        # Fault: _same_version not called. A client of another version ends the server, and with it every phone's connection.
        self.pc.server_version = "0028"
        with self.assertRaisesRegex(FleetError, "updated"):
            self.adb().ensure_server()

    def test_a_server_that_ends_or_never_listens(self):
        self.pc.opens_port = False
        with self.assertRaisesRegex(FleetError, "30 seconds"):
            self.adb().ensure_server()
        self.pc.is_running = lambda process: False
        with self.assertRaisesRegex(FleetError, "ended as soon"):
            self.adb().ensure_server()

    # ---- USB phones ----

    def test_a_usb_phone_has_its_own_server(self):
        self.pc.answer = lambda args: (0, "device\n", "")
        adb = self.adb(USB, 5238)
        adb.run(USB, "get-state", timeout=5)
        self.assertEqual(self.pc.spawned[0][0][1:], ["-P", "5238", "--one-device", USB, "server", "nodaemon"])
        self.assertEqual(self.pc.spawned[0][1]["ANDROID_LOG_TAGS"], "*:s")
        for other, serial in ((adb, "9OTHER"), (self.adb(), USB)):
            with self.assertRaisesRegex(FleetError, "not for that phone"):
                other.run(serial, "get-state", timeout=5)

    def test_wrong_usb_values(self):
        for usb in ("", "-a", "a b", SERIAL):
            with self.subTest(usb), self.assertRaises(FleetError):
                self.adb(usb)

    def test_a_usb_serial_is_in_no_error_and_no_log(self):
        # Fault: _clean returned its text unchanged; then the log's clean-up removed.
        def hang(args):
            raise subprocess.TimeoutExpired([USB], 5)
        answers = (lambda args: (1, "", f"error: device '{USB}' not found"), hang,
                   lambda args: (0, "device", "") if args == ["get-state"] else (1, "", f"{USB.lower()}: broken"))
        for answer in answers:
            self.pc.answer = answer
            with self.assertRaises((FleetError, CommandFailed)) as e:
                self.adb(USB, 5238).run(USB, "push", "a", "b", timeout=5)
            error = e.exception
            self.assertNotIn(USB.lower(), (str(error) + getattr(error, "output", "")).lower())
            self.assertIsNone(error.__cause__ or error.__context__)
        log = self.folder / "logs" / "adb-5238.log"
        log.write_text(f"transport: {USB}: read thread spawning")
        self.adb(USB, 5238).ensure_server()
        self.assertNotIn(USB, log.read_text())

    def test_a_failed_server_start_does_not_name_the_phone(self):
        def broken(args, *rest):
            raise OSError(f"cannot run {args}")
        self.pc.spawn_detached = broken
        with self.assertRaises(FleetError) as e:
            self.adb(USB, 5238).ensure_server()
        self.assertNotIn(USB, str(e.exception))
        self.assertIsNone(e.exception.__context__)


if __name__ == "__main__":
    unittest.main()
