"""EmulatorBackend and the snapshot trial on a made-up PC: processes, emulators, consoles, adb and time. Nothing real is started.
"Fault:" says what was broken once to see the test fail."""
import contextlib
import json
import logging
import re
import subprocess
import tempfile
import dataclasses
import types
import unittest
from pathlib import Path

from phonefleet.adb import Adb
from phonefleet.avd import SNAPSHOT, Avds
from phonefleet.contracts import FleetError, PhoneDef, ProcessId, Runtime
from phonefleet.emulator import EmulatorBackend
from tests.test_avd import make_sdk, phone, save_snapshot
from tests.test_checks import POLICY

STOCK = ("android", "com.android.settings", "com.google.android.gms")
QEMU = "qemu-system-x86_64-headless.exe"


class Emulator:
    def __init__(self, name, port, log):
        self.name, self.port, self.log = name, port, log
        self.packages, self.files, self.settings = set(STOCK), {}, {}
        self.up_since, self.ready_at, self.boot_id, self.android_id = 0.0, 0.0, "", ""
        self.ahead, self.clock_right_at = 0.0, 0.0
        self.known = True           # to our adb server


class Pc:
    """Stands in for winproc, ports.claim, the adb program, its server and the clock."""

    def __init__(self, root: Path):
        self.root, self.sdk, self.home = root, root / "sdk", root / "avd"
        make_sdk(self.sdk)
        (self.sdk / "platform-tools").mkdir()
        (self.sdk / "platform-tools" / "adb.exe").touch()
        self.time, self.count, self.pids = 0.0, 0, 100
        self.table: dict[int, tuple[str, str, int]] = {}         # pid: program, command line, parent
        self.emulators: dict[int, Emulator] = {}                # by qemu's pid
        self.saved: dict[str, dict] = {}
        self.policies: dict[int, tuple[str, str]] = {}
        self.spawned: list[list[str]] = []
        self.ended, self.wakes, self.claims, self.held = [], 0, [], False
        # what goes wrong
        self.load = "works"         # "exits" | "silent" | "lies"
        self.policy_takes = self.saves = self.kill_works = True
        self.boot_takes, self.late_clock, self.busy, self.root = 60.0, 0.0, 0.05, True
        self.answers: dict[str, object] = {}                    # start of a shell command: text, or None for a connection lost midway
        self.on_start = lambda emulator, snapshot: None
        self.server: int | None = None

    # ---- time ----
    def clock(self):
        return self.time

    def now(self):
        return 1_800_000_000 + self.time

    def sleep(self, seconds):
        self.time += seconds

    # ---- winproc ----
    def _add(self, program, line, parent=0):
        self.pids += 1
        self.table[self.pids] = (program, line, parent)
        return self.pids

    def _gone(self, pid):
        self.table.pop(pid, None)
        self.emulators.pop(pid, None)

    def spawn_detached(self, args, env, log, cpus, priority="BelowNormal"):
        line = subprocess.list2cmdline(args)
        if args[0].endswith("adb.exe"):
            self.server = self._add("adb.exe", line)
            return ProcessId(self.server, 1)
        assert self.held, "the port was not claimed"
        assert self.server, "the adb server has to run first"
        self.spawned.append(args)
        self.env = env
        launcher = self._add("emulator.exe", line)
        worker = self._add(QEMU, line.replace("emulator.exe", QEMU), launcher)
        self._add("netsimd.exe", "netsimd.exe", launcher)
        self._start(worker, launcher, args, log)
        return ProcessId(launcher, 1)

    def _start(self, worker, launcher, args, log):
        name, port = args[args.index("-avd") + 1], int(args[args.index("-port") + 1])
        e = Emulator(name, port, log)
        self.count += 1
        wants = "-snapshot" in args
        log.write_text("INFO         | Android emulator version 37.2.13.0\n")
        works = wants and self.load == "works"
        if wants and self.load == "exits":
            log.write_text(f"INFO | Loading snapshot '{SNAPSHOT}'...\nERROR | fatal\n")
            self._gone(worker)
            self._gone(launcher)
            return
        if works:
            old = self.saved[name]
            e.packages, e.files, e.settings = set(old["packages"]), dict(old["files"]), dict(old["settings"])
            e.boot_id, e.android_id, e.up_since = old["boot_id"], old["android_id"], self.time - old["uptime"]
            e.ready_at = self.time + 3
            e.ahead, e.clock_right_at = -5000, self.time + self.late_clock
        else:
            e.boot_id, e.android_id = f"{self.count:08x}-0000-4000-8000-000000000000", f"{self.count:016x}"
            e.up_since, e.ready_at = self.time, self.time + self.boot_takes
        if wants and self.load == "lies":       # one that works says nothing yet: the emulator holds these lines back until it ends
            log.write_text(log.read_text() + f"INFO         | Loading snapshot '{SNAPSHOT}'...\n"
                                             f"INFO         | Successfully loaded snapshot '{SNAPSHOT}' using 2971 ms\n")
        self.emulators[worker] = e
        self.on_start(e, works)

    def processes(self, prefix):
        return [(ProcessId(pid, 1), line) for pid, (program, line, _) in self.table.items() if program.startswith(prefix)]

    def descendants(self, process):
        return [(ProcessId(pid, 1), line) for pid, (_, line, parent) in self.table.items() if parent == process.pid]

    def identity(self, pid):
        return ProcessId(pid, 1) if pid in self.table else None

    def is_running(self, process):
        return process.started == 1 and process.pid in self.table

    def set_policy(self, pid, cpus, priority):
        if self.policy_takes:
            self.policies[pid] = (cpus, priority)

    def read_policy(self, pid):
        return self.policies.get(pid, ("0-23", "Normal"))

    def end(self, process):
        assert process.started == 1
        self.ended.append(self.table[process.pid][0])
        self._gone(process.pid)
        return True

    def reset_wake_event(self):
        self.wakes += 1
        return "reset"

    @contextlib.contextmanager
    def claim(self, low, high):
        self.held = True
        self.claims.append((low, high))
        used = {e.port for e in self.emulators.values()}
        try:
            yield types.SimpleNamespace(port=next(p for p in range(low, high + 1, 2) if p not in used))
        finally:
            self.held = False

    # ---- adb ----
    def listener(self, port):
        return self.server

    def exchange(self, port, request, timeout, reply=True):
        if request.startswith("host:emulator:"):
            for e in self.emulators.values():
                e.known |= e.port + 1 == int(request.split(":")[2])
        if request == "host:devices":
            return "".join(f"emulator-{e.port}\tdevice\n" for e in self.emulators.values() if e.known)
        return "0029"

    def run(self, args, env, timeout):
        args = args[3:]
        if args == ["version"]:
            return 0, "Android Debug Bridge version 1.0.41\n", ""
        serial, verb, rest = args[1], args[2], args[3:]
        pid, e = next(((p, e) for p, e in self.emulators.items() if f"emulator-{e.port}" == serial), (0, None))
        if verb == "emu":
            return self._console(pid, e, rest)
        if e is None or not e.known:
            return 1, "", f"error: device '{serial}' not found"
        if verb == "get-state":
            return 0, "device\n", ""
        if verb == "install":
            e.packages.add("com.example.probe")
            return 0, "Success\n", ""
        mark = re.search(r"echo (fleet-end-\w+:)\$", rest[-1])[1]
        command = rest[-1][1:rest[-1].index("\n); echo; echo ")]
        for start, answer in self.answers.items():
            if command.startswith(start):
                return (1, "half an ans", "") if answer is None else (0, f"{answer}\n{mark}0\n", "")
        out, code = self._shell(e, command), 0
        if isinstance(out, tuple):
            out, code = out
        return 0, f"{out}\n{mark}{code}\n", ""

    def _console(self, pid, e, words):
        if e is None:
            return 1, "", "error: could not connect to TCP port"
        if words == ["avd", "name"]:
            return 0, f"{e.name}\r\nOK\r\n", ""
        if words == ["kill"]:
            assert e.name.startswith("fleet_"), "someone else's emulator was told to stop"
            if self.kill_works:
                self._gone(self.table[pid][2])
                self._gone(pid)
            return 0, "OK: killing emulator, bye bye\r\n", ""
        if words == ["avd", "snapshot", "save", SNAPSHOT]:
            if not self.saves:
                return 0, "KO: Snapshot save is skipped. Reason: Vulkan\r\n", ""
            self.saved[e.name] = {"packages": set(e.packages), "files": dict(e.files), "settings": dict(e.settings), "boot_id": e.boot_id,
                                  "android_id": e.android_id, "uptime": self.time - e.up_since}
            save_snapshot(self.home / f"{e.name}.avd")
            return 0, "OK\r\n", ""
        raise AssertionError(words)

    def _shell(self, e, command):
        ready = self.time >= e.ready_at
        if command == "getprop sys.boot_completed":
            return "1\n" if ready else "\n"
        if command == "service check package":
            return "Service package: found\n" if ready else "Service package: not found\n"
        if command == "getprop":
            return f"[x]: [{int(self.time - e.up_since) // 20}]\n"      # something new every 20 seconds
        if command.startswith("pm path"):
            return "package:/system/framework/framework-res.apk\n"
        if command == "pm list packages":
            return "".join(f"package:{p}\n" for p in sorted(e.packages))
        if command.startswith("su 0 date @"):
            if not self.root:
                return "su: not found\n", 1
            e.ahead, e.clock_right_at = float(command[11:]) - self.now(), float("inf")
            return ""
        if command.startswith("date"):
            return f"{self.now() + (e.ahead if self.time < e.clock_right_at else 0):.6f}\n"
        if command.startswith("dumpsys window policy"):
            return POLICY
        if command == "getprop init.svc.bootanim":
            return "stopped\n"
        if command.startswith("head -n 1 /proc/stat"):
            total = int((self.time - e.up_since) * 400)
            busy = int(total * self.busy)
            return f"cpu  {busy} 0 0 {total - busy} 0 0 0 0 0 0\n"
        if command == "cat /proc/uptime":
            return f"{self.time - e.up_since:.2f} 100.00\n"
        if command == "cat /proc/sys/kernel/random/boot_id":
            return e.boot_id + "\n"
        if command.startswith("mkdir -p /sdcard"):
            mark = re.search(r"echo (\w+) >", command)[1]
            e.files["trial"], e.settings["trial"] = mark, mark
            return ""
        if command.startswith("if [ -e"):
            return f"{e.files.get('trial', 'gone')}\n{e.settings.get('trial', 'null')}\n"
        if command == "settings get secure android_id":
            return e.android_id + "\n"
        return ""           # sync, locksettings, svc, input, wm, logcat


class Base(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pc = Pc(self.root)
        self.settings = types.SimpleNamespace(sdk=self.pc.sdk, cpus="8-23", people_cpus="0-7", ports=(5586, 5680), adb_server_port=5237, gb_free=10.0, gb_each=4.0,
                                              gb_android={17: 5.5})
        self.compacted = []
        self.backend = self.make()
        self.phone = phone()

    def make(self, **more):
        """These tests count starts, so new snapshots are not tried out; TryOutTests does that."""
        pc, more = self.pc, {"try_out": False} | more
        self.adb = Adb(pc.sdk, 5237, folder=self.root / "logs", run=pc.run, exchange=pc.exchange, listener=pc.listener, winproc=pc,
                       sleep=pc.sleep, clock=pc.clock)
        return EmulatorBackend(self.settings, self.adb, avds=Avds(pc.sdk, pc.home, compact=self.compacted.append), winproc=pc, claim=pc.claim, folder=self.root / "logs",
                               clock=pc.clock, sleep=pc.sleep, now=pc.now, **more)

    def how(self):
        return [r.how for r in self.backend.reports[self.phone.id]]


class StartTests(Base):
    def test_first_start_makes_the_snapshot(self):
        runtime = self.backend.start(self.phone, slow=False)
        self.assertEqual((runtime.serial, runtime.adb_server_port, runtime.console_port), ("emulator-5586", 5237, 5586))
        self.assertIn(runtime.process.pid, self.pc.emulators)       # the process that does the work, not the launcher
        self.assertEqual(self.pc.spawned[0][1:], [
            "-avd", "fleet_a12_small_1", "-port", "5586", "-no-window", "-no-audio", "-no-boot-anim", "-no-metrics", "-gpu", "lavapipe",
            "-no-snapshot-load", "-no-snapshot-save", "-wipe-data"])
        record = self.backend.avds.record(self.phone)
        self.assertEqual(record.packages, tuple(sorted(STOCK)))
        self.assertGreater(record.uptime_s, 60)
        self.assertTrue(self.backend.reports[self.phone.id][0].saved)
        self.assertEqual((self.pc.env["ANDROID_ADB_SERVER_PORT"], self.pc.env["ANDROID_AVD_HOME"]), ("5237", str(self.pc.home)))
        self.assertEqual(self.pc.claims, [(5586, 5680)])
        self.assertFalse(self.pc.held)

    def test_a_reset_starts_from_the_snapshot(self):
        runtime = self.backend.start(self.phone, slow=False)
        next(iter(self.pc.emulators.values())).packages.add("com.example.left")
        self.pc.late_clock = 20         # the emulator sets the clock some seconds after loading
        runtime = self.backend.reset(self.phone, runtime)
        self.assertEqual(self.pc.spawned[-1][-4:], ["-snapshot", SNAPSHOT, "-force-snapshot-load", "-no-snapshot-save"])
        self.assertNotIn("-wipe-data", self.pc.spawned[-1])
        self.assertEqual(self.how(), ["snapshot"])
        self.assertEqual(self.pc.emulators[runtime.process.pid].packages, set(STOCK))
        self.assertEqual(self.pc.ended, [])             # it stopped when asked
        self.assertEqual(self.pc.wakes, 1)

    def fall_back(self, words, **faults):
        """A reset with these faults must not count as a snapshot start: a full boot follows, and a new snapshot."""
        runtime = self.backend.start(self.phone, slow=False)
        for name, value in faults.items():
            setattr(self.pc, name, value)
        self.backend.reset(self.phone, runtime)
        self.assertEqual(self.how(), ["snapshot", "full boot"])
        self.assertRegex(self.backend.reports[self.phone.id][0].problem, words)
        self.assertEqual(len(self.pc.emulators), 1)
        self.assertTrue(self.backend.reports[self.phone.id][1].saved)

    def test_a_snapshot_that_silently_did_not_load(self):
        # Fault: _prove_loaded not called. The full boot was reported as a snapshot start.
        self.fall_back("started again", load="silent")

    def test_a_proof_that_gets_no_answer_at_first_is_asked_for_again(self):
        # Fault: one try only, as on 2026-12-30: two good resets became full boots of 5 minutes.
        runtime = self.backend.start(self.phone, slow=False)
        shell, left = self.pc._shell, [4]

        def deaf(e, command):
            if command == "cat /proc/uptime" and left[0]:
                left[0] -= 1
                return "nonsense"
            return shell(e, command)
        self.pc._shell = deaf
        self.backend.reset(self.phone, runtime)
        self.assertEqual((self.how(), left), (["snapshot"], [0]))

    def test_a_proof_that_never_comes_means_a_full_boot(self):
        # Fault: asking without an end.
        runtime = self.backend.start(self.phone, slow=False)
        shell, began = self.pc._shell, self.pc.time
        self.pc._shell = lambda e, command: "nonsense" if command == "cat /proc/uptime" and e.port and self.how() == ["snapshot"] else shell(e, command)
        self.backend.reset(self.phone, runtime)
        self.assertEqual(self.how(), ["snapshot", "full boot"])
        self.assertLess(self.pc.time - began, 600)

    def test_the_same_when_android_hides_its_boot_number(self):
        # Fault: the comparison with how long this start took removed. The new boot was up for longer than the snapshot's record.
        def hidden(e, snapshot):
            e.boot_id = ""
        self.pc.on_start = hidden
        runtime = self.backend.start(self.phone, slow=False)
        self.backend.avds.keep(self.phone, dataclasses.replace(self.backend.avds.record(self.phone), boot_id="", uptime_s=1))
        self.pc.load = "silent"
        self.backend.reset(self.phone, runtime)
        self.assertEqual(self.how(), ["snapshot", "full boot"])
        self.assertIn("started again", self.backend.reports[self.phone.id][0].problem)

    def test_the_log_says_loaded_but_android_started_again(self):
        # Fault: the uptime and boot comparison removed.
        self.fall_back("started again", load="lies")

    def test_boot_completed_in_the_log_means_a_full_boot(self):
        # Fault: _NOT_LOADED never matched.
        def late(e, snapshot):
            if snapshot:
                e.log.write_text(e.log.read_text() + "INFO         | Boot completed in 41000 ms\n")
        self.fall_back("Boot completed in", on_start=late)

    def test_the_emulator_ends_when_the_snapshot_does_not_load(self):
        self.fall_back("fatal", load="exits")

    def test_an_app_too_many_after_a_reset(self):
        # Fault: _check returned without looking at its results.
        def extra(e, snapshot):
            if snapshot:
                e.packages.add("com.example.extra")
        self.fall_back("com.example.extra", on_start=extra)

    def test_a_clock_that_stays_six_seconds_off(self):
        def wrong(e, snapshot):
            if snapshot:
                e.ahead, e.clock_right_at = 60, float("inf")
        self.fall_back("60 seconds ahead", on_start=wrong, root=False)

    def test_a_clock_that_fell_behind_is_set(self):
        # Fault: the clock set for kept states only. A phone 12 seconds behind then cost a full boot (2026-12-30).
        runtime = self.backend.start(self.phone, slow=False)

        def behind(e, snapshot):
            e.ahead, e.clock_right_at = -12, float("inf")
        self.pc.on_start = behind
        self.backend.reset(self.phone, runtime)
        self.assertEqual(self.how(), ["snapshot"])

    def test_a_check_that_cannot_be_read(self):
        # Fault: a check with may_settle taken as passed when the time was up.
        runtime = self.backend.start(self.phone, slow=False)
        self.pc.answers["dumpsys window policy"] = "something else"
        with self.assertRaisesRegex(FleetError, "lock screen could not be read"):
            self.backend.reset(self.phone, runtime)
        self.assertEqual(self.how(), ["snapshot", "full boot"])
        self.assertEqual(self.pc.emulators, {})         # nothing is left running
        self.assertIsNone(self.backend.avds.record(self.phone))

    def test_connection_lost_midway(self):
        runtime = self.backend.start(self.phone, slow=False)
        self.pc.answers["pm list packages"] = None
        with self.assertRaises(FleetError):
            self.backend.reset(self.phone, runtime)
        self.assertEqual(self.pc.emulators, {})

    def test_another_phone_answers_on_the_port(self):
        # Fault: _named took any answer. Then: `emu kill` sent without asking the name first, which the made-up console refuses.
        def other(e, snapshot):
            e.name = "cedar_phone31"
        self.pc.on_start = other
        with self.assertRaisesRegex(FleetError, "answers as 'cedar_phone31'"):
            self.backend.start(self.phone, slow=False)
        self.assertIn(QEMU, self.pc.ended)

    def test_policy_not_taken(self):
        # Fault: the read-back removed.
        self.pc.policy_takes = False
        with self.assertRaisesRegex(FleetError, "0-23 at priority Normal"):
            self.backend.start(self.phone, slow=False)
        self.assertEqual(self.pc.emulators, {})

    def test_policy_lost_while_booting(self):
        # Fault: the second _hold_policy removed.
        run = self.pc.run

        def lose(args, env, timeout):
            if args[-1].startswith("(sync"):
                self.pc.policies.clear()
            return run(args, env, timeout)
        self.adb._run_process = lose
        with self.assertRaisesRegex(FleetError, "priority Normal"):
            self.backend.start(self.phone, slow=False)
        self.assertEqual(self.pc.emulators, {})

    def test_peoples_cpus_are_refused(self):
        # Fault: the `wanted & people` check removed.
        self.settings.cpus = "4-23"
        with self.assertRaisesRegex(FleetError, "0-7"):
            self.backend.start(self.phone, slow=False)
        self.assertEqual(self.pc.emulators, {})

    def test_a_slow_boot_that_moves_is_waited_for(self):
        # Fault: `moved` never updated, which is a fixed clock.
        self.pc.boot_takes = 1000
        self.backend.start(self.phone, slow=False)
        self.assertGreater(self.pc.time, 1000)

    def test_a_boot_that_stands_still_ends(self):
        self.pc.boot_takes = float("inf")
        run = self.pc.run

        def still(args, env, timeout):
            self.pc.answers["getprop\n"] = ""
            code, out, err = run(args, env, timeout)
            return code, re.sub(r"\[x\]: \[\d+\]", "[x]: [same]", out), err
        self.adb._run_process = still
        with self.assertRaisesRegex(FleetError, "no progress for 600 seconds"):
            self.backend.start(self.phone, slow=False)
        self.assertLess(self.pc.time, 800)
        self.assertEqual(self.pc.emulators, {})

    def test_a_boot_that_moves_for_ever_ends_too(self):
        # Fault: the backstop set to a day.
        self.pc.boot_takes = float("inf")
        with self.assertRaisesRegex(FleetError, "within 1500 seconds"):
            self.backend.start(self.phone, slow=False)

    def test_a_phone_that_never_settles_gets_no_snapshot(self):
        # Fault: _settle's answer ignored.
        self.pc.busy = 0.9
        self.backend.start(self.phone, slow=False)
        self.assertIsNone(self.backend.avds.record(self.phone))
        self.assertIn("90% busy", self.backend.reports[self.phone.id][0].problem)

    def test_a_snapshot_that_was_not_saved(self):
        self.pc.saves = False
        self.backend.start(self.phone, slow=False)
        self.assertIsNone(self.backend.avds.record(self.phone))
        self.assertIn("Vulkan", self.backend.reports[self.phone.id][0].problem)

    def test_a_new_emulator_version_rebuilds(self):
        self.backend.start(self.phone, slow=False)
        file = self.pc.sdk / "emulator" / "source.properties"
        file.write_text(file.read_text().replace("37.2.13", "37.3.1"))
        self.backend.reset(self.phone, None)
        self.assertEqual(self.how(), ["full boot"])

    def test_without_snapshots_every_reset_is_a_full_boot(self):
        self.backend = self.make(snapshots=False)
        self.backend.start(self.phone, slow=False)
        self.backend.reset(self.phone, None)
        self.assertEqual(self.how(), ["full boot"])
        self.assertEqual(self.pc.saved, {})


class TryOutTests(Base):
    """A new snapshot is loaded and used once before it counts (2026-12-31)."""
    def setUp(self):
        super().setUp()
        self.backend = self.make(try_out=True)
        self.bad, self.saves, shell, console = set(), 0, self.pc._shell, self.pc._console

        def _console(pid, e, words):
            if words[:3] == ["avd", "snapshot", "save"]:
                self.saves += 1
            return console(pid, e, words)

        def _shell(e, command):         # one that loaded a bad state answers its checks, and then no more
            if self.saves in self.bad and e.loaded and command.startswith("dd "):
                e.known = False
            return shell(e, command)
        self.pc._shell, self.pc._console = _shell, _console
        self.pc.on_start = lambda e, loaded: setattr(e, "loaded", loaded)
        run = self.pc.run

        def _run(args, env, timeout):
            code, out, err = run(args, env, timeout)
            lost = any(not e.known for e in self.pc.emulators.values()) and args[-1].startswith("(dd ")
            return (1, "", f"error: device '{args[4]}' not found") if lost else (code, out, err)
        self.pc.run = _run
        self.backend = self.make(try_out=True)

    def tried(self):
        record = self.backend.avds.record(self.phone)
        return record and record.tried

    def test_a_new_one_is_used_and_then_loaded_again(self):
        # Faults: tried not written down (every reset loaded twice); not loaded again, so what the use left was lent.
        runtime = self.backend.start(self.phone, slow=False)
        self.assertEqual((self.how(), self.tried()), (["full boot", "snapshot", "snapshot"], True))
        self.assertEqual(len(self.pc.emulators), 1)
        self.backend.reset(self.phone, runtime)
        self.assertEqual(self.how(), ["snapshot"])

    def test_a_bad_one_is_made_again(self):
        # Fault: _use not called. The phone was lent and stopped answering while an app was installed.
        self.bad = {1}
        runtime = self.backend.start(self.phone, slow=False)
        self.assertEqual((self.how(), self.tried()), (["full boot", "snapshot", "full boot"], False))
        self.assertIn("stopped answering", self.backend.reports[self.phone.id][1].problem)
        self.assertIn(runtime.process.pid, self.pc.emulators)
        self.backend.reset(self.phone, runtime)         # the second one is tried out at its first use
        self.assertEqual((self.how(), self.tried()), (["snapshot", "snapshot"], True))

    def test_one_from_before_is_tried_out_too(self):
        # Fault: a record without the word taken as tried.
        runtime = self.make().start(self.phone, slow=False)
        path = self.pc.home / f"{self.phone.name}.avd" / f"{SNAPSHOT}.json"
        path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "tried"}))
        self.backend.reset(self.phone, runtime)
        self.assertEqual((self.how(), self.tried()), (["snapshot", "snapshot"], True))

    def test_the_space_is_given_back_while_the_phone_is_off(self):
        # Faults: shrink() before the phone had ended; the large file left.
        folder = self.pc.home / f"{self.phone.name}.avd" / "snapshots"

        def on_start(e, loaded):
            e.loaded = loaded
            if not loaded:
                (folder / "default_boot").mkdir(parents=True, exist_ok=True)
                (folder / "default_boot" / "ram.img").write_bytes(b"x")
        self.pc.on_start = on_start
        self.backend.avds._compact = lambda path: self.compacted.append((path, len(self.pc.emulators)))
        self.backend.start(self.phone, slow=False)
        self.assertEqual(self.compacted, [(folder / SNAPSHOT / "ram.bin", 0)])
        self.assertFalse((folder / "default_boot" / "ram.img").exists())

    def test_without_compression_it_still_works(self):
        # Fault: the except in shrink() removed.
        def fails(path):
            raise subprocess.CalledProcessError(1, "compact")
        self.backend.avds._compact = fails
        self.backend.start(self.phone, slow=False)
        self.assertTrue(self.tried())


class OtherTests(Base):
    def other(self, name="cedar_phone31", port=5566):
        line = f"{QEMU} -avd {name} -port {port} -no-window"
        pid = self.pc._add(QEMU, line, self.pc._add("emulator.exe", line))
        self.pc.emulators[pid] = Emulator(name, port, None)
        return pid

    def test_other_emulators_are_never_touched(self):
        # Fault: _processes matched names that only start with ours; then own_name let every name through.
        pids = [self.other(), self.other("xfleet_a12_small_1", 5568), self.other("fleet_a12_small_10", 5570)]
        runtime = self.backend.start(self.phone, slow=False)
        self.backend.stop(self.phone, runtime)
        for pid in pids:
            self.assertIn(pid, self.pc.emulators)
        cedar = PhoneDef("x", "emulator", 12, "small", 1, "cedar_phone31")
        for do in (lambda: self.backend.stop(cedar, None), lambda: self.backend.start(cedar, False), lambda: self.backend.running([cedar]),
                   lambda: self.backend.reset(cedar, None), lambda: self.backend.command("cedar_phone31", 5586, True)):
            with self.assertRaisesRegex(FleetError, "not one of the fleet's"):
                do()
        self.assertEqual(len(self.pc.emulators), 3)

    def test_one_that_does_not_stop_is_ended_by_its_own_identity(self):
        runtime = self.backend.start(self.phone, slow=False)
        self.pc.kill_works = False
        self.backend.stop(self.phone, runtime)
        self.assertEqual(sorted(self.pc.ended), ["emulator.exe", QEMU])       # not netsimd.exe, which all emulators share
        self.assertEqual(self.pc.wakes, 1)

    def test_one_that_cannot_be_ended_is_said(self):
        runtime = self.backend.start(self.phone, slow=False)
        self.pc.kill_works, self.pc.end = False, lambda process: False
        with self.assertRaisesRegex(FleetError, "could not be stopped"):
            self.backend.stop(self.phone, runtime)

    def test_running_needs_the_name_on_the_line_and_from_the_phone(self):
        # Fault: the console's answer not compared.
        runtime = self.backend.start(self.phone, slow=False)
        two = phone(name="fleet_a12_small_2")
        self.pc.emulators[self.other("fleet_a12_small_2", 5600)].name = "somebody_else"
        real = PhoneDef("r", "real", 14, "normal", 1, "pixel")
        self.assertEqual(self.make().running([self.phone, two, real]), {self.phone.id: runtime})

    def test_running_introduces_the_phone_to_a_new_adb_server(self):
        self.backend.start(self.phone, slow=False)
        emulator = next(iter(self.pc.emulators.values()))
        emulator.known = False
        self.make().running([self.phone])
        self.assertTrue(emulator.known)

    def test_alive(self):
        runtime = self.backend.start(self.phone, slow=False)
        self.assertTrue(self.backend.alive(self.phone, runtime))
        # Fault: only adb's "device" looked at.
        self.pc.answers["service check package"] = "Service package: not found\n"
        self.assertFalse(self.backend.alive(self.phone, runtime))
        self.pc.answers.clear()
        reused = Runtime(runtime.serial, 5237, 5586, ProcessId(runtime.process.pid, 2))
        self.assertFalse(self.backend.alive(self.phone, reused))
        self.pc.emulators.clear()
        self.assertFalse(self.backend.alive(self.phone, runtime))

    def test_logs_are_capped_and_a_dead_phone_still_has_one(self):
        runtime = self.backend.start(self.phone, slow=False)
        self.pc.answers["logcat"] = "x" * 6_000_000
        self.backend.save_logs(self.phone, runtime, str(self.root / "kept"))
        self.assertEqual((self.root / "kept" / f"{self.phone.id}-logcat.txt").stat().st_size, 5_000_000)
        self.pc.emulators.clear()
        self.backend.save_logs(self.phone, runtime, str(self.root / "dead"))
        self.assertIn("could not be read", (self.root / "dead" / f"{self.phone.id}-logcat.txt").read_text())
        self.assertIn("Android emulator version", (self.root / "dead" / f"{self.phone.id}-emulator.txt").read_text())


if __name__ == "__main__":
    unittest.main()
