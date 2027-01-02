"""Only harmless Python processes that these tests start themselves. "Fault seen" says how each guard was broken once to see it fail."""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from ctypes import wintypes as w
from pathlib import Path
from unittest import mock

from phonefleet import winproc
from phonefleet.contracts import FleetError, ProcessId

ROOT = Path(__file__).resolve().parent.parent
PYTHON = getattr(sys, "_base_executable", None) or sys.executable
NO_WINDOW = 0x08000000
SLEEP = "import time; time.sleep(60)"
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
CreateJobObject = winproc.declare(kernel32, "CreateJobObjectW", w.HANDLE, ctypes.c_void_p, w.LPCWSTR)
SetInformationJobObject = winproc.declare(kernel32, "SetInformationJobObject", w.BOOL, w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD)
AssignProcessToJobObject = winproc.declare(kernel32, "AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
CreateEvent = winproc.declare(kernel32, "CreateEventW", w.HANDLE, ctypes.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR)
SetEvent = winproc.declare(kernel32, "SetEvent", w.BOOL, w.HANDLE)
CloseHandle = winproc.declare(kernel32, "CloseHandle", w.BOOL, w.HANDLE)
KILL_ON_CLOSE, BREAKAWAY_OK = 0x2000, 0x800


def until(check, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    return check()


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def child(self, code=SLEEP, *args, **options) -> subprocess.Popen:
        p = subprocess.Popen([PYTHON, "-c", code, *args], creationflags=NO_WINDOW, **options)

        def stop():
            p.kill()        # by the handle Popen holds, so it can only be ours
            p.wait()
            for pipe in (p.stdin, p.stdout):
                if pipe:
                    pipe.close()
        self.addCleanup(stop)
        return p

    def spawn(self, code, *args, env=None, cpus="8-9", priority="BelowNormal") -> ProcessId:
        process = winproc.spawn_detached([PYTHON, "-c", code, *args], env, self.folder / "log.txt", cpus, priority)
        self.addCleanup(winproc.end, process)
        return process


class WhichProcess(Case):
    def test_identity_and_a_reused_number(self):
        p = self.child()
        me = winproc.identity(p.pid)
        self.assertTrue(winproc.is_running(me))
        # Fault seen: is_running comparing only the number.
        self.assertFalse(winproc.is_running(ProcessId(p.pid, me.started - 1)))

    def test_an_ended_process_is_gone_even_while_a_handle_is_open(self):
        p = self.child("pass")
        p.wait()
        # Fault seen: identity without the wait. Popen still holds a handle, so Windows still opens it.
        self.assertIsNone(winproc.identity(p.pid))
        self.assertIsNone(winproc.identity(0))
        self.assertIsNone(winproc.identity(-1))

    def test_identity_agrees_with_the_list(self):
        p = self.child()
        self.assertEqual(winproc.identity(p.pid), winproc._snapshot()[p.pid].id)

    def test_command_lines(self):
        long = "x" * 9000
        p = self.child(SLEEP, "a b", long)
        name = Path(PYTHON).name
        lines = dict(winproc.processes(name[:4].upper()))
        self.assertIn('"a b"', lines[winproc.identity(p.pid)])
        self.assertTrue(lines[winproc.identity(p.pid)].endswith(long))
        self.assertEqual(winproc.processes("no-such-program"), [])

    def test_descendants_also_when_the_middle_one_has_gone(self):
        middle = self.child("import subprocess,sys; p=subprocess.Popen([sys.executable,'-c',sys.argv[1],'grandchild']); print(p.pid,flush=True); sys.stdin.read()",
                            SLEEP, stdout=subprocess.PIPE, stdin=subprocess.PIPE)
        parent = winproc.identity(middle.pid)
        grandchild = winproc.identity(int(middle.stdout.readline()))
        self.addCleanup(winproc.end, grandchild)
        found = dict(winproc.descendants(parent))
        self.assertIn("grandchild", found[grandchild])
        self.assertNotIn(parent, found)
        self.assertIn(parent, [p for p, _ in winproc.ancestors(grandchild.pid)])
        middle.stdin.close()
        middle.wait()
        self.assertIn(grandchild, dict(winproc.descendants(parent)))

    def test_descendants_of_a_reused_number_are_not_ours(self):
        row = lambda pid, started, parent: winproc._Row(ProcessId(pid, started), parent, "x.exe")
        rows = {r.id.pid: r for r in (row(10, 500, 1), row(11, 200, 10), row(12, 600, 10), row(13, 50, 10), row(14, 210, 11))}
        with mock.patch.object(winproc, "_snapshot", return_value=rows):
            # 10 was ours from 100 on, and someone else's from 500 on. Fault seen: without `until`, 12 is taken for ours; without
            # the start time of the parent, 13 is.
            self.assertEqual([p.pid for p, _ in winproc.family(ProcessId(10, 100))], [11, 14])
            self.assertEqual([p.pid for p, _ in winproc.family(ProcessId(10, 500))], [10, 12])
            # Fault seen: ancestors without the comparison climbs from 11 to the new owner of number 10.
            self.assertEqual([p.pid for p, _ in winproc.ancestors(14)], [14, 11])


class End(Case):
    def test_only_with_the_right_start_time(self):
        p, other = self.child(), self.child()
        me = winproc.identity(p.pid)
        # Fault seen: end() without the start time check ends the process here.
        self.assertFalse(winproc.end(ProcessId(p.pid, me.started + 1)))
        self.assertIsNone(p.poll())
        self.assertTrue(winproc.end(me))
        self.assertIsNotNone(p.wait(1))
        self.assertIsNone(other.poll())
        self.assertFalse(winproc.end(me))


class Policy(Case):
    def test_set_and_read_back(self):
        p = self.child()
        winproc.set_policy(p.pid, "8-10,12", "Idle")
        self.assertEqual(winproc.read_policy(p.pid), ("8-10,12", "Idle"))

    def test_a_wrong_policy_is_refused_and_nothing_changes(self):
        p = self.child()
        before = winproc.read_policy(p.pid)
        for cpus in ("", "x", "9-8", "8-64"):
            with self.assertRaises(FleetError, msg=cpus):
                winproc.set_policy(p.pid, cpus, "BelowNormal")
        with self.assertRaises(FleetError):
            winproc.set_policy(p.pid, "8", "High")
        self.assertEqual(winproc.read_policy(p.pid), before)
        for cpus in ("x", "9-8"):
            with self.assertRaises(FleetError):
                winproc.spawn_detached([PYTHON, "-c", SLEEP], None, self.folder / "log.txt", cpus)

    def test_a_policy_that_did_not_take_is_an_error(self):
        p = self.child()
        for answer in (("0-23", "BelowNormal"), ("8-9", "Normal")):
            with mock.patch.object(winproc, "_read", return_value=answer):
                # Fault seen: _apply without reading back.
                with self.assertRaisesRegex(FleetError, "did not take"):
                    winproc.set_policy(p.pid, "8-9", "BelowNormal")


class Spawn(Case):
    def test_it_starts_on_its_cpus_with_its_environment_and_log(self):
        code = ("import os,sys; sys.path.insert(0,sys.argv[1]); from phonefleet import winproc; "
                "print(*winproc.read_policy(os.getpid()), os.environ['FLEET_TEST'], 'CLAUDE_PID' in os.environ, winproc.in_job(os.getpid()), os.getcwd(), flush=True); "
                "print('error text', file=sys.stderr, flush=True); import time; time.sleep(60)")
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PID"} | {"FLEET_TEST": "é b"}
        env["PYTHONIOENCODING"] = "utf-8"
        process = self.spawn(code, str(ROOT), env=env)
        log = until(lambda: (t := (self.folder / "log.txt").read_text("utf-8")).count("\n") == 2 and t)
        self.assertEqual(log.splitlines(), [f"8-9 BelowNormal é b False False {self.folder.resolve()}", "error text"])
        self.assertTrue(winproc.is_running(process))
        self.assertNotIn(process, dict(winproc.descendants(winproc.identity(os.getpid()))))     # ending this tree does not reach it

    def test_a_policy_that_did_not_take_leaves_nothing_running(self):
        marker = self.folder / "ran"
        code = "import sys; open(sys.argv[1],'w').close(); import time; time.sleep(60)"
        made = []
        self.addCleanup(lambda: [winproc.end(p) for p in made])
        with mock.patch.object(winproc, "_read", return_value=("0-23", "Normal")):
            with self.assertRaisesRegex(FleetError, "did not take"):
                winproc._create([PYTHON, "-c", code, str(marker)], dict(os.environ), str(self.folder / "log.txt"), "8-9", "BelowNormal",
                                lambda p: (made.append(p), time.sleep(2)))      # time enough to run, if it could
        # Faults seen: without the TerminateProcess it stays, stopped, for ever. Without CREATE_SUSPENDED it runs before the check.
        self.assertTrue(until(lambda: not winproc.is_running(made[0]), 5))
        self.assertFalse(marker.exists())
        # The same through the launcher, with a CPU this PC does not have.
        token = uuid.uuid4().hex
        with self.assertRaisesRegex(FleetError, "could not be put on CPUs"):
            winproc.spawn_detached([PYTHON, "-c", code, str(marker), token], None, self.folder / "log.txt", "63")
        self.assertEqual([line for _, line in winproc.processes("py") if token in line], [])
        self.assertFalse(marker.exists())

    def test_errors_say_what_is_wrong(self):
        with self.assertRaisesRegex(FleetError, "no program"):
            winproc.spawn_detached(["no-such-program-here"], None, self.folder / "log.txt", "8")
        bad = self.folder / "bad.exe"
        bad.write_bytes(b"not a program")
        with self.assertRaisesRegex(FleetError, "Could not start"):
            winproc.spawn_detached([bad], None, self.folder / "log.txt", "8")

    def outlives(self, limits: int, expect_way: str):
        """A stand-in for a session, in a job that ends everything in it when it closes."""
        code = ("import sys,json,subprocess; sys.path.insert(0,sys.argv[1]); from phonefleet import winproc\n"
                "ways=[]\n"
                "def watched(name,real):\n"
                "    def start(command):\n        r=real(command); ways.append([name, not isinstance(r,str)]); return r\n"
                "    return start\n"
                "for n in ('_launcher_directly','_launcher_by_wmi'): setattr(winproc,n,watched(n,getattr(winproc,n)))\n"
                "sys.stdin.readline()\n"
                "sleep=[sys.executable,'-c','import time; time.sleep(60)']\n"
                "plain=winproc.identity(subprocess.Popen(sleep,creationflags=0x08000000).pid)\n"
                "own=winproc.spawn_detached(sleep,None,sys.argv[2],'8-9')\n"
                "print(json.dumps([[plain.pid,plain.started],[own.pid,own.started],ways]),flush=True); sys.stdin.readline()")
        job = CreateJobObject(None, None)
        self.addCleanup(lambda: job and CloseHandle(job))
        info = (ctypes.c_ubyte * 144)()         # JOBOBJECT_EXTENDED_LIMIT_INFORMATION; LimitFlags is at 16
        info[16:20] = limits.to_bytes(4, "little")
        self.assertTrue(SetInformationJobObject(job, 9, info, 144))
        session = self.child(code, str(ROOT), str(self.folder / "log.txt"), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.assertTrue(AssignProcessToJobObject(job, int(session._handle)))
        session.stdin.write("go\n")
        session.stdin.flush()
        plain, own, ways = json.loads(session.stdout.readline())
        plain, own = ProcessId(*plain), ProcessId(*own)
        self.addCleanup(winproc.end, own)
        self.addCleanup(winproc.end, plain)
        CloseHandle(job)
        job = None
        session.wait(10)
        self.assertTrue(until(lambda: not winproc.is_running(plain), 10), "the job did not end an ordinary child, so this test shows nothing")
        time.sleep(0.5)
        self.assertTrue(winproc.is_running(own), "it ended with the job")
        self.assertEqual(ways[-1], [expect_way, True])

    def test_it_outlives_a_job_that_lets_nothing_leave(self):
        # Fault seen: with no breakaway flag, and neither the launcher nor spawn_detached looking for a job, it ended with the job.
        self.outlives(KILL_ON_CLOSE, "_launcher_by_wmi")

    def test_it_outlives_a_job_that_allows_leaving(self):
        # Fault seen, from a shell in no job: without the breakaway flag it takes the slow way.
        # In a job of Claude's that forbids leaving, this one's permission is not enough.
        way = "_launcher_by_wmi" if winproc.in_job(os.getpid()) else "_launcher_directly"
        self.outlives(KILL_ON_CLOSE | BREAKAWAY_OK, way)

    def test_when_no_way_leaves_the_job_it_says_so(self):
        # Fault seen: a launcher that does not look whether it is still in a job.
        plain = lambda command: winproc.identity(self.child_in_job(command).pid)
        with mock.patch.object(winproc, "_launcher_directly", plain), mock.patch.object(winproc, "_launcher_by_wmi", return_value="WMI is off"):
            with self.assertRaisesRegex(FleetError, "outlives this session: the launcher was still inside a Windows job; WMI is off"):
                winproc.spawn_detached([PYTHON, "-c", SLEEP], None, self.folder / "log.txt", "8")

    def child_in_job(self, command) -> subprocess.Popen:
        job = CreateJobObject(None, None)
        self.addCleanup(CloseHandle, job)
        # The launcher's folder is its last argument. It is not let in until it is in the job.
        gate = "import sys,runpy; sys.stdin.readline(); sys.argv=['-c',*sys.argv[2:]]; exec(%r)" % command[3]
        p = subprocess.Popen([command[0], "-I", "-c", gate, "", *command[4:]], stdin=subprocess.PIPE, creationflags=NO_WINDOW, text=True)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertTrue(AssignProcessToJobObject(job, int(p._handle)))
        with p.stdin:
            p.stdin.write("go\n")
        return p


class ThePc(Case):
    def test_the_page_file_can_still_grow(self):
        """Planted faults: the growth left out; the largest size without taking off the size now; the disk not looked at."""
        def say(ref):
            ref._obj.ullAvailPhys, ref._obj.ullAvailPageFile = 1 * 2**30, 2 * 2**30
            return True
        for size, largest, disk, free in ((36, 60, 500, 26), (36, 288, 60, 12), (36, 288, 500, 254), (36, 288, 45, 2), (36, 36, 500, 2)):
            with self.subTest(size=size, largest=largest, disk=disk), \
                    mock.patch.object(winproc, "_GlobalMemoryStatusEx", say), \
                    mock.patch.object(winproc, "_page_files", return_value=[("C:\\pagefile.sys", size, largest)]), \
                    mock.patch.object(winproc.shutil, "disk_usage", return_value=mock.Mock(free=disk * 2**30)):
                self.assertEqual(winproc.free_gb(), free)
        with mock.patch.object(winproc, "_NtQuerySystemInformation", return_value=0xC0000003):
            self.assertEqual(winproc._page_file_growth_gb(), 0)
        for path, size, largest in winproc._page_files():       # the real ones, so the layout is right
            self.assertTrue(path.lower().endswith(".sys") and 0 < size <= largest, (path, size, largest))

    def test_memory_and_cpu(self):
        self.assertTrue(0 < winproc.free_gb() < 4096)
        for physical, commit in ((9, 5), (3, 5)):       # Planted fault: the smaller of the two, or only ullAvailPhys
            def say(ref):
                ref._obj.ullAvailPhys, ref._obj.ullAvailPageFile = physical * 2**30, commit * 2**30
                return True
            with mock.patch.object(winproc, "_GlobalMemoryStatusEx", say), mock.patch.object(winproc, "_page_files", list):
                self.assertEqual(winproc.free_gb(), 5)
        meter = winproc.CpuMeter()
        time.sleep(0.1)
        self.assertTrue(0 <= meter.sample() <= 100)
        with mock.patch.object(winproc, "_system_times", side_effect=[(0, 0), (30, 100), (30, 100), (130, 200)]):
            meter = winproc.CpuMeter()
            self.assertEqual([meter.sample(), meter.sample(), meter.sample()], [70.0, 70.0, 0.0])

        def times(idle, kernel, user):
            for pointer, value in ((idle, 30), (kernel, 80), (user, 20)):
                pointer._obj.dwLowDateTime = value
            return True
        with mock.patch.object(winproc, "_GetSystemTimes", times):
            # Fault seen: taking idle time off the kernel time, which Windows gives with idle time in it.
            self.assertEqual(winproc._system_times(), (30, 100))

    def test_wake_event_under_a_made_up_name(self):
        name = f"phone-fleet-test-{uuid.uuid4().hex}"
        self.assertEqual(winproc.reset_wake_event(name), "none")
        event = CreateEvent(None, True, False, name)
        self.addCleanup(CloseHandle, event)
        self.assertEqual(winproc.reset_wake_event(name), "clear")
        SetEvent(event)
        self.assertEqual(winproc.reset_wake_event(name), "reset")
        self.assertEqual(winproc.reset_wake_event(name), "clear")       # fault seen: without ResetEvent this says "reset" again


if __name__ == "__main__":
    unittest.main()
