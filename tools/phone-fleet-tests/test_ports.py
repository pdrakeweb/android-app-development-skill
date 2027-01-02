"""Ports far from any emulator's, claims in a temporary folder. "Fault seen" says how each guard was broken once to see it fail."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from phonefleet import ports
from phonefleet.contracts import FleetError

ROOT = Path(__file__).resolve().parent.parent
LOW, HIGH = 28600, 28798


class Ports(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def claim(self, low=LOW, high=HIGH):
        held = ports.claim(low, high, self.folder)
        self.addCleanup(held.release)
        return held

    def listen(self, port, address="127.0.0.1", listen=True):
        s = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET)
        self.addCleanup(s.close)
        s.bind((address, port))
        if listen:
            s.listen()
        return s

    def test_even_and_held_until_released(self):
        a = self.claim(LOW + 1)
        self.assertEqual(a.port % 2, 0)
        self.assertTrue((self.folder / f"port-{a.port}.claim").exists())
        self.assertNotEqual(self.claim(LOW + 1).port, a.port)
        a.release()
        a.release()     # twice is harmless
        self.assertFalse((self.folder / f"port-{a.port}.claim").exists())
        with ports.claim(LOW + 1, HIGH, self.folder) as again:
            self.assertEqual(again.port, a.port)
        with self.assertRaises(OSError):        # shared with nobody, as Birch's scripts open it
            with self.claim() as held:
                open(self.folder / f"port-{held.port}.claim")

    def test_neither_port_of_the_pair_may_be_in_use(self):
        base = self.claim().port
        # Fault seen: _in_use looking only at the first port of the pair.
        for offset, address in ((2, "127.0.0.1"), (5, "0.0.0.0"), (6, "::1")):
            self.listen(base + offset, address)
        self.assertGreaterEqual(self.claim(base).port, base + 8)

    def test_each_look_finds_a_port_in_use_alone(self):
        base = self.claim().port
        self.listen(base + 3)
        self.assertIn(base + 3, ports.listening())
        self.assertFalse(ports._can_bind(base + 3))
        self.listen(base + 5, listen=False)     # taken but not listening: only binding shows it
        self.assertNotIn(base + 5, ports.listening())
        self.assertFalse(ports._can_bind(base + 5))     # fault seen: without trying to bind
        self.listen(base + 7, "::1")
        self.assertIn(base + 7, ports.listening())
        self.assertGreaterEqual(self.claim(base).port, base + 8)

    def test_an_emulator_that_does_not_listen_yet_has_its_port(self):
        base = self.claim().port
        lines = [(None, f'"emulator.exe" -avd a -port {base + 2} -no-window'), (None, f"qemu -avd b -ports {base + 4},{base + 7}")]
        with mock.patch.object(ports.winproc, "processes", side_effect=lambda name: lines if name == "emulator" else []):
            # Fault seen: without _promised.
            self.assertEqual(self.claim(base).port, base + 8)

    def test_none_free_is_an_error(self):
        a = self.claim()
        with self.assertRaisesRegex(FleetError, "No free pair"):
            ports.claim(a.port, a.port, self.folder)

    def test_threads_at_the_same_moment(self):
        # Fault seen: opening the claim file as shared (FILE_SHARE_READ, WRITE and DELETE). Several threads then get one port.
        start, got = threading.Barrier(12), []

        def one():
            start.wait()
            got.append(self.claim())
        threads = [threading.Thread(target=one) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len({c.port for c in got}), 12)

    def process(self):
        code = ("import sys,json; sys.path.insert(0,sys.argv[1]); from phonefleet import ports\n"
                "for line in sys.stdin:\n"
                "    held=[ports.claim(int(sys.argv[3]),int(sys.argv[4]),sys.argv[2]) for _ in range(5)]\n"
                "    print(json.dumps([h.port for h in held]),flush=True); sys.stdin.readline()\n"
                "    for h in held: h.release()\n"
                "    print('released',flush=True)")
        p = subprocess.Popen([getattr(sys, "_base_executable", None) or sys.executable, "-c", code, str(ROOT), str(self.folder), str(LOW), str(HIGH)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, creationflags=0x08000000)

        def stop():
            p.kill()
            p.wait()
            p.stdin.close()
            p.stdout.close()
        self.addCleanup(stop)
        return p

    def test_two_processes_at_the_same_moment_and_a_crash(self):
        both = [self.process(), self.process()]

        def tell():
            for p in both:
                p.stdin.write("\n")
                p.stdin.flush()
        for _ in range(10):
            tell()
            got = [json.loads(p.stdout.readline()) for p in both]
            self.assertEqual(len({*got[0], *got[1]}), 10, got)      # fault seen: as for the threads
            tell()
            for p in both:
                self.assertEqual(p.stdout.readline(), "released\n")
        both[0].stdin.write("\n")
        both[0].stdin.flush()
        held = json.loads(both[0].stdout.readline())
        self.assertNotIn(self.claim().port, held)
        both[0].kill()
        both[0].wait()
        self.assertEqual([f for f in held if (self.folder / f"port-{f}.claim").exists()], [])
        self.assertIn(self.claim().port, held)

    def test_a_program_started_meanwhile_does_not_keep_the_claim(self):
        held = ports.claim(LOW, HIGH, self.folder)
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], close_fds=False, creationflags=0x08000000)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        held.release()
        self.assertEqual(self.claim().port, held.port)

    def test_the_default_folder_is_the_one_the_scripts_share(self):
        self.assertEqual(ports.default_folder(), Path(os.path.expanduser("~/.android/emulator-owners")))


if __name__ == "__main__":
    unittest.main()
