"""A pair of phones that keeps a project's saved state (SPEC section 5): settings, line, emulator, service and commands.
"Fault:" says what was broken once to see the test fail."""
import dataclasses
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from phonefleet.avd import KEPT, SNAPSHOT
from phonefleet.contracts import FleetError, PhoneDef, PhoneState as S, ProcessId, Refused, Room, Runtime
from phonefleet.engine import Engine
from phonefleet.settings import Kept, Settings, load, phone_defs
from phonefleet.store import Store
from tests import test_cli, test_emulator, test_engine, test_service

PAIR = Kept("Birch", "couple", 12, 5676)
A, B = "fleet_kept_birch_couple_1", "fleet_kept_birch_couple_2"


class SettingsTests(unittest.TestCase):
    def read(self, *pairs, more=""):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict("os.environ", {"PHONE_FLEET_HOME": folder}):
            text = more + "".join("[[kept]]\n" + "".join(f"{k} = {v!r}\n" for k, v in ({"project": "Birch", "name": "couple", "android": 17,
                                                                                         "port": 5676} | pair).items()) for pair in pairs)
            Path(folder, "config.toml").write_text(text)
            return load()

    def test_a_pair_has_two_phones_of_its_own_on_fixed_ports(self):
        defs = [d for d in phone_defs(self.read({})) if d.kept]
        self.assertEqual(defs, [PhoneDef(f"fleet_kept_birch_couple_{n}", "emulator", 17, "small", n, f"fleet_kept_birch_couple_{n}", ("Birch",),
                                         "couple", port) for n, port in ((1, 5676), (2, 5678))])

    def test_what_is_wrong(self):
        # Fault: each check removed in turn.
        for pairs, words in ((({"port": 5677},), "even"), (({"port": 5600},), "5662 to 5678"), (({"port": 5680},), "5662 to 5678"),
                             (({}, {"name": "x", "port": 5678}), "4 apart"), (({}, {"port": 5670}), "same pair twice"),
                             (({"name": "My-couple"},), "small letters"), (({"android": 9},), "not in androids"),
                             (({"screen": "huge"},), "small or normal or big"), (({"colour": 1},), "not a setting")):
            with self.subTest(words), self.assertRaisesRegex(Refused, words):
                self.read(*pairs)


class LineFleet(test_engine.Fleet):
    """Its kept phones start from the state in `states`, unless they must be clean."""

    def __init__(self, **more):
        self.states = {}
        super().__init__(**{"most": 8, "kept": (PAIR,)} | more)

    def do(self, a):
        if a.kind == "stop":
            return super().do(a)
        self.pid += 1
        kept = "" if a.clean else self.states.get(a.phone_id, "")
        self.running[a.phone_id] = r = Runtime(f"emulator-{5586 + 2 * self.pid}", 5237, 5586 + 2 * self.pid, ProcessId(self.pid, 7), kept)
        self.e.started(a.phone_id, a.token, r)


class LineTests(unittest.TestCase):
    def fleet(self, **more):
        f = LineFleet(**more)
        self.addCleanup(f.store.close)
        return f

    def lent(self, f, name="e"):
        f.settle().check(self)
        return [(p.id, p.kept) for p in f.loan(name).phones] if f.loan(name) else None

    def test_the_pair_comes_from_its_state(self):
        f = self.fleet()
        f.states = {A: "s1", B: "s1"}
        f.ask("e", "Birch", count=2, kept="couple")
        self.assertEqual(self.lent(f), [(A, "s1"), (B, "s1")])

    def test_nobody_else_gets_them(self):
        # Fault: `want.kept != d.kept` removed from _suits.
        f = self.fleet(most=4)
        f.ask("e", "Birch", count=2, kept="couple")
        f.settle()
        f.e.give_back_mine(f.owner("e", "Birch"))
        f.settle()
        self.assertEqual(f.phone(A).state, S.READY)
        for n in range(4):
            f.ask(f"o{n}", "Birch")
        f.settle()
        self.assertFalse({A, B} & {p.id for x in f.e.view().loans for p in x.phones})

    def test_one_from_the_state_and_one_not_both_start_clean(self):
        # Fault: the mixed pair lent as it is.
        for states in ({A: "s1"}, {A: "s1", B: "s2"}):
            f = self.fleet()
            f.states = states
            f.ask("e", "Birch", count=2, kept="couple")
            self.assertEqual(self.lent(f), [(A, ""), (B, "")])

    def test_after_a_loan_it_is_back_at_its_state(self):
        # Fault: p.clean not set again in _reset, so that one clean start made it clean for ever.
        f = self.fleet()
        f.states = {A: "s1", B: "s1"}
        for _ in range(2):
            f.ask("e", "Birch", count=2, kept="couple")
            self.assertEqual(self.lent(f), [(A, "s1"), (B, "s1")])
            f.e.reset_loan(f.loan("e").id, f.owner("e", "Birch"), clean=True)
            self.assertEqual(self.lent(f), [(A, ""), (B, "")])
            f.e.give_back_mine(f.owner("e", "Birch"))
            f.settle()

    def test_a_clean_reset_is_still_clean_after_a_restart(self):
        # Fault: clean kept in memory only.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            f = self.fleet(path=folder + "/f.db")
            f.states = {A: "s1", B: "s1"}
            f.ask("e", "Birch", count=2, kept="couple")
            f.settle()
            f.busy = True
            f.e.reset_loan(f.loan("e").id, f.owner("e", "Birch"), clean=True)
            f.tick()
            f.reopen()
            f.busy = False
            self.assertEqual(self.lent(f), [(A, ""), (B, "")])
            f.store.close()

    def test_a_restart_remembers_what_it_started_from(self):
        # Fault: recover() took over what the backend found, which can't know.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            f = self.fleet(path=folder + "/f.db")
            f.states = {A: "s1", B: "s1"}
            f.ask("e", "Birch", count=2, kept="couple")
            f.settle()
            f.running = {i: dataclasses.replace(r, kept="") for i, r in f.running.items()}
            f.reopen()
            self.assertEqual(self.lent(f), [(A, "s1"), (B, "s1")])
            f.store.close()

    def test_with_four_the_pair_comes_first_and_two_clean_ones_after_it(self):
        # Fault: the parts in the other order.
        f = self.fleet()
        f.states = {A: "s1", B: "s1"}
        f.ask("e", "Birch", count=4, kept="couple", android=None)
        got = self.lent(f)
        self.assertEqual(got[:2], [(A, "s1"), (B, "s1")])
        self.assertEqual([(i.startswith("fleet_a12_small"), k) for i, k in got[2:]], [(True, "")] * 2)

    def test_the_first_phone_is_always_the_first(self):
        # Fault: the sort by slot removed from _serve. Seen on real phones: the second one was ready first, was held, and led the loan.
        f = self.fleet()
        f.busy = True
        f.ask("e", "Birch", count=2, kept="couple")
        f.tick()
        for a in sorted(f.actions, key=lambda a: a.phone_id, reverse=True):
            f.do(a)
            f.e.tick(f.room, lambda o: True, lambda p: True)
        f.actions, f.busy = [], False
        self.assertEqual([i for i, _ in self.lent(f)], [A, B])

    def test_four_become_the_pair_when_there_is_no_room(self):
        f = self.fleet()
        f.room = Room(100, 999, 4)
        f.ask("e", "Birch", count=4, kept="couple")
        self.assertEqual([i for i, _ in self.lent(f)], [A, B])

    def test_what_is_refused(self):
        # Fault: each check removed in turn.
        f = self.fleet()
        for project, want, words in (("Cedar", {"count": 2}, "for Cedar"), ("Birch", {"count": 2, "kept": "other"}, "'other'"),
                                     ("Birch", {"count": 2, "android": 17}, "Android 17"), ("Birch", {"count": 1}, "pair")):
            with self.subTest(words), self.assertRaisesRegex(Refused, words):
                f.ask("e", project, **{"kept": "couple"} | want)

    def test_two_sessions_want_the_pair(self):
        f = self.fleet()
        f.ask("e", "Birch", count=2, kept="couple")
        f.ask("e2", "Birch", count=4, kept="couple")
        self.assertEqual(len(self.lent(f)), 2)
        self.assertIsNone(self.lent(f, "e2"))
        f.e.give_back_mine(f.owner("e", "Birch"))
        self.assertEqual([i for i, _ in self.lent(f, "e2")][:2], [A, B])


class EmulatorTests(test_emulator.Base):
    def setUp(self):
        super().setUp()
        self.phone = PhoneDef(A, "emulator", 12, "small", 1, A, ("Birch",), "couple", 5676)
        real, saved = self.pc._console, {}

        def console(pid, e, words):         # the made-up PC knows one snapshot; this one has the kept one too
            if words == ["avd", "snapshot", "save", KEPT]:
                clean = self.pc.saved.get(e.name)
                answer = real(pid, e, ["avd", "snapshot", "save", SNAPSHOT])
                saved[e.name], self.pc.saved[e.name] = self.pc.saved[e.name], clean
                where = self.pc.home / f"{e.name}.avd" / "snapshots"
                (where / KEPT).mkdir(exist_ok=True)
                for file in ("snapshot.pb", "ram.bin"):
                    (where / KEPT / file).write_bytes((where / SNAPSHOT / file).read_bytes())
                return answer
            return real(pid, e, words)
        self.pc._console = console
        start = self.pc._start

        def _start(worker, launcher, args, log):
            clean = self.pc.saved.get(A)
            if KEPT in args:
                self.pc.saved[A] = saved[A]
            start(worker, launcher, args, log)
            if KEPT in args:
                self.pc.saved[A] = clean
        self.pc._start = _start

    def set_up(self):
        runtime = self.backend.start(self.phone, slow=False)
        self.pc.emulators[runtime.process.pid].packages.add("com.birch")
        self.pc.time += 300
        self.backend.keep(self.phone, runtime, "s1")
        return runtime

    def packages(self, runtime):
        return self.pc.emulators[runtime.process.pid].packages

    def test_first_clean_then_from_the_state(self):
        runtime = self.backend.start(self.phone, slow=False)
        self.assertEqual((runtime.kept, runtime.console_port), ("", 5676))
        self.backend.stop(self.phone, runtime)
        runtime = self.backend.reset(self.phone, self.set_up())
        self.assertEqual((runtime.kept, runtime.console_port), ("s1", 5676))
        self.assertIn("com.birch", self.packages(runtime))

    def test_the_clock_is_set_when_the_project_turned_automatic_time_off(self):
        # Fault: _set_clock not called. Birch's first saved pair came back clean, "283 seconds behind" (2026-12-30).
        runtime = self.set_up()
        self.pc.late_clock = float("inf")
        self.assertEqual(self.backend.reset(self.phone, runtime).kept, "s1")

    def test_a_clock_that_cannot_be_set_gives_a_clean_phone(self):
        # Fault: a failed `su` taken for a right clock.
        runtime = self.set_up()
        self.pc.late_clock, self.pc.root = float("inf"), False
        start = self.pc._start

        def only_the_kept_one(worker, launcher, args, log):
            self.pc.late_clock = float("inf") if KEPT in args else 0
            start(worker, launcher, args, log)
        self.pc._start = only_the_kept_one
        self.assertEqual(self.backend.reset(self.phone, runtime).kept, "")

    def test_clean_when_asked(self):
        # Fault: `and not clean` removed from start().
        runtime = self.backend.reset(self.phone, self.set_up(), clean=True)
        self.assertEqual(runtime.kept, "")
        self.assertNotIn("com.birch", self.packages(runtime))
        self.assertEqual(self.backend.reset(self.phone, runtime).kept, "s1")        # the state is still there

    def test_a_state_that_does_not_load_gives_a_clean_phone(self):
        # Fault: the except in start() removed.
        runtime = self.set_up()
        self.pc.load = "silent"
        runtime = self.backend.reset(self.phone, runtime)
        self.assertEqual(runtime.kept, "")
        self.assertNotIn("com.birch", self.packages(runtime))

    def test_a_state_that_fails_twice_in_a_row_is_given_up(self):
        # Faults: no count (Birch's frozen phone cost 4 minutes at every start); the count not set back by a good load.
        runtime = self.set_up()
        record = lambda: self.backend.avds.record(self.phone, KEPT)
        start, how = self.pc._start, [""]

        def _start(worker, launcher, args, log):        # the clean snapshot always works
            self.pc.load = how[0] if KEPT in args else "works"
            start(worker, launcher, args, log)
        self.pc._start = _start
        for how[0], failed in (("silent", 1), ("works", 0), ("silent", 1), ("silent", None)):
            runtime = self.backend.reset(self.phone, runtime)
            self.assertEqual(record() and record().failed, failed)
        how[0] = "works"
        self.assertEqual(self.backend.reset(self.phone, runtime).kept, "")

    def test_a_port_that_is_taken_does_not_count(self):
        # Fault: every failure counted, also before the emulator was started.
        runtime = self.set_up()
        claim = self.backend._claim
        for _ in range(3):
            left = [1]

            def taken(*ports):
                if left.pop() if left else 0:
                    raise FleetError("port 5676 is taken")
                return claim(*ports)
            self.backend._claim = taken
            runtime = self.backend.reset(self.phone, runtime)
            self.assertEqual(runtime.kept, "")
        self.backend._claim = claim
        self.assertEqual(self.backend.reset(self.phone, runtime).kept, "s1")

    def test_a_full_boot_ends_the_state(self):
        # Fault: forget() without the kept record: wiping takes both snapshots.
        self.set_up()
        self.backend.avds.forget(A, SNAPSHOT)
        self.backend.start(self.phone, slow=False, clean=True)
        self.assertIsNone(self.backend.avds.record(self.phone, KEPT))

    def test_another_port_ends_the_state(self):
        # Fault: the port left out of record().
        self.set_up()
        self.assertIsNotNone(self.backend.avds.record(self.phone, KEPT))
        self.assertIsNone(self.backend.avds.record(dataclasses.replace(self.phone, port=5672), KEPT))

    def test_a_phone_with_a_pin_is_not_kept(self):
        # Fault: the checks removed from keep().
        runtime = self.backend.start(self.phone, slow=False)
        with mock.patch("phonefleet.emulator.checks.check_lock", lambda adb, serial: pin_is_set()):
            with self.assertRaisesRegex(FleetError, "PIN"):
                self.backend.keep(self.phone, runtime, "s1")
        self.assertIsNone(self.backend.avds.record(self.phone, KEPT))

    def test_a_save_that_fails_leaves_no_state(self):
        # Fault: forget() left out of keep(): the old record would vouch for a half-written snapshot.
        runtime = self.set_up()
        self.pc.saves = False
        with self.assertRaisesRegex(FleetError, "not kept"):
            self.backend.keep(self.phone, runtime, "s2")
        self.assertIsNone(self.backend.avds.record(self.phone, KEPT))

    def test_a_new_state_is_tried_out_first(self):
        # Fault: start() loading a kept state with _boot, not _load.
        runtime = self.set_up()
        self.backend.try_out = True
        runtime = self.backend.reset(self.phone, runtime)
        self.assertEqual((runtime.kept, [r.how for r in self.backend.reports[A]]), ("s1", ["snapshot"] * 2))
        self.assertTrue(self.backend.avds.record(self.phone, KEPT).tried)

    def test_other_phones_keep_nothing(self):
        phone = test_emulator.phone()
        with self.assertRaisesRegex(FleetError, "not a phone that keeps"):
            self.backend.keep(phone, self.backend.start(phone, slow=False), "s1")


def pin_is_set():
    from phonefleet.checks import Check
    return Check("lock screen", False, "a PIN or password is set")


class KeepingBackend(test_service.FakeBackend):
    def __init__(self):
        super().__init__()
        self.states, self.refuse = {}, set()

    def _run(self, kind, phone, clean=False):
        return dataclasses.replace(super()._run(kind, phone), kept="" if clean or phone.id in self.refuse else self.states.get(phone.id, ""))

    def start(self, phone, slow, clean=False):
        return self._run("start", phone, clean)

    def reset(self, phone, runtime, clean=False):
        return self._run("reset", phone, clean)

    def keep(self, phone, runtime, id):
        if phone.id in self.refuse:
            raise FleetError(f"{phone.id} said no.")
        self.states[phone.id] = id


class CommandTests(test_cli.CliTest):
    """The commands with the real engine."""

    def setUp(self):
        super().setUp()
        settings = Settings(kept=(dataclasses.replace(PAIR, project=self.owner.project),), gb_free=0)
        store = Store(":memory:")
        self.addCleanup(store.close)
        self.backend = KeepingBackend()
        self.fleet = test_service.Fleet(self, defs=phone_defs(settings), engine=Engine(store, settings, time.time),
                                        backends={"emulator": self.backend})
        self.winproc = test_cli.FakeWinproc(self.fleet)
        self.names = [d.id for d in phone_defs(settings) if d.kept]
        self.want = ("borrow", "--count", "2", "--why", "core test", "--kept", "couple")

    def test_set_up_keep_and_borrow_again(self):
        # Fault: engine.saved not called; the pair not marked as kept in the answer.
        code, out, _ = self.phone(*self.want)
        self.assertEqual(code, 0)
        self.assertIn("No kept state was loaded", out)
        loan = self.data("list")[1]["loans"][0]["id"]
        code, kept = self.data("keep", loan)
        self.assertEqual((code, len(kept["kept"])), (0, 14))
        self.assertEqual(self.phone("return", loan)[0], 0)
        code, again = self.data(*self.want)
        self.assertEqual((again["kept"], [p["id"] for p in again["phones"]]), (kept["kept"], self.names))
        self.assertEqual(self.data("reset", again["loan"], "--clean")[1]["kept"], "")
        self.assertEqual(self.data("reset", again["loan"])[1]["kept"], kept["kept"])

    def test_a_reset_that_gives_one_of_each_makes_both_clean(self):
        # Fault: the second reset removed from do_reset.
        self.backend.states = dict.fromkeys(self.names, "s1")
        loan = self.data(*self.want)[1]
        self.assertEqual(loan["kept"], "s1")
        self.backend.refuse = {self.names[1]}
        code, data = self.data("reset", loan["loan"])
        self.assertEqual((code, [p["kept"] for p in data["phones"]] if "kept" in data["phones"][0] else data["kept"]), (0, ""))
        self.assertGreaterEqual(sum(c == ("reset", self.names[0]) for c in self.backend.calls), 2)

    def test_when_one_phone_can_not_be_saved(self):
        # Fault: do_keep's problems ignored.
        loan = self.data(*self.want)[1]["loan"]
        self.backend.refuse = {self.names[1]}
        code, data = self.data("keep", loan)
        self.assertEqual(code, 2)
        self.assertIn("said no", data["error"])
        self.backend.refuse = set()
        self.phone("return", loan)
        self.assertEqual(self.data(*self.want)[1]["kept"], "")

    def test_what_keep_refuses(self):
        loan = self.data("borrow")[1]["loan"]
        self.assertEqual(self.phone("keep", loan)[0], 3)
        self.assertEqual(self.phone("borrow", "--kept", "couple")[0], 3)


if __name__ == "__main__":
    unittest.main()
