"""The state on disk: all or nothing, also when the disk is full."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from phonefleet.contracts import FleetError, ProcessId, Want
from phonefleet.engine import Engine
from phonefleet.store import Store
from tests.test_engine import Fleet


class StoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "deep" / "fleet.db"

    def open(self):
        s = Store(self.path)
        self.addCleanup(s.close)
        return s

    def test_what_was_written_is_there_after_opening_again(self):
        s = self.open()
        s.write([("loans", "L1", "{}", None), ("loans", "L2", "[]", 5.0)], history=[{"what": "boot", "seconds": 3}])
        s.close()
        s = self.open()
        self.assertEqual(s.live(), {("loans", "L1"): "{}"})
        self.assertEqual(s.get("loans", "L2"), "[]")
        self.assertEqual(s.history("boot")[0]["seconds"], 3)
        s.write([], drop=[("loans", "L1")], forget_before=6)
        self.assertEqual((s.live(), s.get("loans", "L2")), ({}, None))

    def test_a_write_that_fails_half_way_leaves_nothing(self):
        # Planted fault: each row committed by itself in write().
        s = self.open()
        with self.assertRaises(FleetError):
            s.write([("loans", "L1", "{}", None), ("nothing", "x", "{}", None)])
        self.assertEqual(s.live(), {})
        s.write([("loans", "L1", "{}", None)])

    def test_full_disk(self):
        # SQLite's own page limit gives the same error as a full disk.
        # Planted faults: `self._restore()` removed from _change; _saved set before the write in _save.
        f = Fleet(path=self.path)
        self.addCleanup(f.store.close)
        f.borrow("a")
        f.store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        pages = f.store.db.execute("PRAGMA page_count").fetchone()[0]
        f.store.db.execute(f"PRAGMA max_page_count={pages}")
        for n in range(200):
            before = f.e.view()
            try:
                f.ask(f"s{n}")
            except FleetError as e:
                self.assertIn("disk space", str(e))
                break
        else:
            self.fail("the disk never filled")
        self.assertEqual(f.e.view(), before)
        other = Store(self.path)
        self.addCleanup(other.close)
        self.assertEqual(Engine(other, f.settings, lambda: f.t).view(), before)
        f.store.db.execute("PRAGMA max_page_count=1000000")
        f.back("a")
        f.settle()
        self.assertEqual(len(f.e.view().loans), 4)

    def test_a_full_disk_during_a_tick_does_not_lose_the_action(self):
        f = Fleet(path=self.path)
        self.addCleanup(f.store.close)
        f.ask("a")
        write = f.store.write
        f.store.write = lambda *a, **k: (_ for _ in ()).throw(FleetError("full"))
        with self.assertRaises(FleetError):
            f.tick()
        f.store.write = write
        f.settle()
        self.assertTrue(f.loan("a"))

    def test_a_damaged_or_newer_file_is_refused_with_the_reason(self):
        self.path.parent.mkdir()
        self.path.write_text("this is not a database, " * 100)
        with self.assertRaisesRegex(FleetError, "damaged"):
            Store(self.path)
        self.path.unlink()
        self.open().close()
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA user_version=99")
        db.close()
        with self.assertRaisesRegex(FleetError, "newer"):
            Store(self.path)

    def test_from_several_threads(self):
        import threading
        f = Fleet(path=self.path)
        self.addCleanup(f.store.close)
        errors = []

        def session(k):
            try:
                for n in range(5):
                    t = f.e.ask(f.owner(f"{k}-{n}"), Want(12), ProcessId(1, 1)).id
                    f.e.view()
                    f.e.cancel(t)
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=session, args=(k,)) for k in range(6)]
        [t.start() for t in threads], [f.tick() for _ in range(20)], [t.join() for t in threads]
        self.assertEqual((errors, f.e.view().line), ([], ()))
        f.settle()
        f.check(self)


if __name__ == "__main__":
    unittest.main()
