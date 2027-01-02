"""How many phones may run (SPEC 5, Limits)."""
import unittest

from phonefleet.contracts import PhoneState as S, Room
from tests.test_engine import Fleet

GB = {17: 5.5}


def fleet(free=1000, calm=999, unmanaged=0, **more):
    f = Fleet(**{"standard": 4, "most": 8, "gb_free": 10, "gb_each": 4.0, "gb_android": GB} | more)
    f.room = Room(free, calm, unmanaged)
    return f


class Memory(unittest.TestCase):
    def test_each_version_has_its_size_and_10_gb_stay_free(self):
        # Planted faults: gb() always gb_each; gb_free ignored in fits().
        for android, free, fits in ((12, 14, True), (12, 13.9, False), (17, 15.5, True), (17, 15.4, False)):
            f = fleet(free=1000)
            f.borrow("first")
            f.room = Room(free, 999, 0)
            f.ask("a", android=android)
            f.settle()
            self.assertEqual(bool(f.loan("a")), fits, (android, free))

    def test_phones_still_starting_count(self):
        # 23 GB has room for three phones of 4 GB, one after the other or at once. Planted fault: `starting = []` in _fits.
        f = fleet(free=23)
        f.busy = True
        for name in "abcde":
            f.ask(name)
        f.tick(), f.tick()
        self.assertEqual([(a.kind, a.slow) for a in f.seen], [("start", False)] * 3)

    def test_the_first_phone_always_starts_and_says_it_is_slow(self):
        # Planted fault: the slow start removed from _serve.
        f = fleet(free=2)
        f.ask("a"), f.ask("b")
        f.settle()
        self.assertEqual(([(a.kind, a.slow) for a in f.seen], f.has("a", "b")), ([("start", True)], ["a"]))
        self.assertIn("slow", f.loan("a").phones[0].note)
        f.back("a")
        f.settle()
        self.assertEqual(f.has("a", "b"), ["b"])

    def test_someone_first_in_line_gets_the_room_not_a_smaller_phone_behind(self):
        # Planted fault: `full = True` removed from _serve.
        f = fleet(free=1000)
        f.borrow("x")
        f.room = Room(14.5, 999, 0)                          # enough for Android 12, not for 17
        f.ask("big", android=17), f.ask("small")
        f.settle()
        self.assertEqual(f.has("big", "small"), [])


class Extras(unittest.TestCase):
    def many(self, f, n=10):
        for i in range(n):
            f.ask(f"s{i}")
        f.settle()
        return len(f.e.view().loans)

    def test_8_also_on_a_busy_pc_and_4_when_quiet(self):
        # Planted faults: the CPU looked at again in most_now(); quiet ignored there.
        self.assertEqual(self.many(fleet(calm=0)), 8)
        f = fleet()
        f.e.set_quiet(True)
        self.assertEqual((self.many(f), f.e.view().quiet), (4, True))
        f.e.set_quiet(False)
        f.settle()
        self.assertEqual(len(f.e.view().loans), 8)

    def test_unmanaged_emulators_count(self):
        # Planted fault: unmanaged_emulators left out of fits().
        self.assertEqual(self.many(fleet(unmanaged=3)), 5)
        f = fleet(unmanaged=9)
        self.assertEqual((self.many(f), f.seen[0].slow), (1, True))

    def test_idle_extras_stop_first_and_a_lent_one_finishes(self):
        # Planted fault: _drop_extras doing nothing.
        f = fleet()
        self.many(f, 6)
        f.back("s4")
        f.settle()
        f.e.set_quiet(True)
        f.settle()
        self.assertEqual(f.states(), ["lent"] * 5)
        f.ask("w")
        f.back("s0")                                        # still 5, so this one is not lent again
        f.settle()
        self.assertEqual((f.states(), f.has("w")), (["lent"] * 4, []))
        f.back("s1")
        f.settle()
        self.assertEqual(f.has("w"), ["w"])

    def test_an_idle_phone_stops_when_others_start_emulators(self):
        # Planted fault: unmanaged_emulators left out of ours_allowed().
        f = fleet()
        self.many(f, 6)
        f.back("s4")
        f.settle()
        f.room = Room(1000, 999, 3)
        f.settle()
        self.assertEqual(f.states(), ["lent"] * 5)

    def test_an_extra_started_for_someone_is_lent_once_even_if_others_start_some(self):
        # Otherwise it stops before anyone has it, and it starts again, for ever.
        # Planted fault: `p.fresh and` replaced by `False and` in _drop_extras.
        for quiet, served in ((False, True), (True, False)):
            f = fleet()
            self.many(f, 4)
            f.ask("w")
            f.busy = True
            f.tick()
            f.room = Room(1000, 0, 4)
            f.e.set_quiet(quiet)
            f.busy = False
            f.finish()
            f.settle()
            self.assertEqual(bool(f.loan("w")), served)


class Idle(unittest.TestCase):
    def test_idle_phones_stop_after_10_minutes(self):
        # Planted fault: _stop_idle not called.
        f = fleet()
        f.borrow("a")
        f.back("a")
        f.settle()
        f.go(9 * 60)
        self.assertEqual(f.states(), ["ready"])
        f.go(90)
        self.assertEqual((f.states(), f.running), ([], {}))

    def test_an_idle_phone_of_the_wrong_version_makes_room(self):
        # Planted fault: _make_room doing nothing.
        f = fleet(standard=1, most=1)
        f.borrow("a")
        f.back("a")
        f.settle()
        self.assertEqual(f.borrow("b", android=16).phones[0].android, 16)
        self.assertEqual([a.kind for a in f.seen], ["start", "reset", "stop", "start"])
        f.ask("c")
        f.back("b")                                         # not reset first: it would only be stopped after that
        f.settle()
        self.assertEqual([a.kind for a in f.seen[4:]], ["stop", "start"])

    def test_no_phone_is_stopped_when_there_is_room_or_someone_earlier_wants_it(self):
        f = fleet()
        f.borrow("a"), f.back("a"), f.settle()
        f.borrow("b", android=16)
        self.assertNotIn("stop", [a.kind for a in f.seen])
        f = fleet(standard=2, most=2)
        f.borrow("a"), f.borrow("b")
        f.ask("pair", count=2), f.ask("c", android=16)
        f.back("a")
        f.settle()
        self.assertEqual(f.states(), ["held", "lent"])

    def test_stopping_is_not_ready_and_waits_for_the_report(self):
        f = fleet(standard=1, most=1)
        f.borrow("a"), f.back("a"), f.settle()
        f.busy = True
        f.ask("b", android=16)
        for _ in range(3):
            f.tick()
        self.assertEqual(([a.kind for a in f.actions], f.states()), (["stop"], ["resetting"]))
        self.assertIn("stopping", f.phone("fleet_a12_small_1").note)


class Settings(unittest.TestCase):
    def test_a_phone_that_left_the_settings_finishes_its_loan_then_stops(self):
        import tempfile, pathlib
        with tempfile.TemporaryDirectory() as folder:
            f = fleet(path=pathlib.Path(folder) / "fleet.db")
            f.borrow("a", android=16)
            t = f.ask("b", android=16)
            f.reopen(androids=(12, 17))
            self.assertTrue(f.loan("a"))
            self.assertIn("no Android 16", f.e.ticket(t).ended)
            f.back("a")
            f.settle()
            self.assertEqual((f.running, [p for p in f.e.view().phones if p.android == 16]), ({}, []))
            f.store.close()


if __name__ == "__main__":
    unittest.main()
