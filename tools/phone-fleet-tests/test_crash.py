"""The manager ends between every pair of states, starts again, and nothing is lost or doubled (SPEC 12.1).

A whole made-up day runs once to count its transactions. Then it runs again for each of them, ended just before that one is on
disk and just after. Phones that run keep running; actions under way and reports not yet saved are forgotten.

Planted faults, each seen to fail here: actions not given out again after a restart (_issued filled from the disk in __init__);
a phone found starting is started again instead of reset; recover() resetting every phone; _save leaving out self._done;
store.write committing each row by itself.
"""
import re
import tempfile
import unittest
from pathlib import Path

from phonefleet.contracts import PhoneState as S, ProcessId, Refused, Room, Runtime
from phonefleet.engine import Engine
from tests.test_engine import Fleet
from tests.test_random import FastStore


class Killed(BaseException):
    pass


class Day:
    """Five sessions on three phones. Every step can be tried again, as a real session would after the manager came back."""

    def __init__(self, test, path, kill=None, after=False):
        self.test, self.kill, self.after, self.commits, self.kills = test, kill, after, 0, 0
        day = self

        class DeadlyStore(FastStore):
            def commit(self):
                day.commits += 1
                last = day.commits == day.kill
                if last and not day.after:
                    day.kills += 1
                    raise Killed
                super().commit()
                if last:
                    day.kills += 1
                    raise Killed

        self.store = DeadlyStore
        self.f = Fleet(path=path, store=FastStore, standard=3, most=3)
        self.f.store.close()
        self.open()

    def open(self):
        f = self.f
        f.store = self.store(f.path)
        f.e = Engine(f.store, f.settings, lambda: f.t)
        f.actions = []

    def safely(self, step):
        """Runs a step until it gets through. The manager starts again after it was ended."""
        while True:
            try:
                return step()
            except Killed:
                self.f.store.close()
                self.open()
                self.again()

    def again(self):
        before = {x.id for x in self.f.e.view().loans if all(p.id in self.f.running for p in x.phones)}
        self.f.e.recover(dict(self.f.running))          # may be the transaction to die in; safely() then comes back here
        self.test.assertEqual({x.id for x in self.f.e.view().loans}, before, "a restart ended a loan")

    def ask(self, name, **want):
        def step():
            try:
                self.f.ask(name, **want)
            except Refused as e:                        # the first try was saved, only its answer was lost
                self.test.assertRegex(str(e), "already")
        self.safely(step)

    def tick(self):
        f = self.f
        f.busy = True
        self.safely(f.tick)
        while f.actions:
            a = f.actions.pop(0)
            if a.kind == "start":
                self.test.assertNotIn(a.phone_id, f.running, "started twice")
            if a.kind == "stop":
                f.running.pop(a.phone_id, None)
                self.report(lambda: f.e.stopped(a.phone_id, a.token))
            elif a.kind == "start" and a.phone_id in self.broken:
                self.broken.remove(a.phone_id)
                self.report(lambda: f.e.failed(a.phone_id, a.token, "no boot"))
            else:
                f.pid += 1
                f.running[a.phone_id] = r = Runtime(f"emulator-{f.pid}", 5237, f.pid, ProcessId(f.pid, 7))
                self.report(lambda: f.e.started(a.phone_id, a.token, r))
        f.check(self.test)

    def report(self, tell):
        """A report dies with the manager: it is not tried again, unless it was only a try before the end."""
        try:
            tell()
        except Killed:
            self.f.store.close()
            self.open()
            self.safely(self.again)

    def until(self, true, what):
        for _ in range(70):
            if true():
                return
            self.f.t += 60
            self.tick()
        self.test.fail(f"never happened: {what}. {self.f.states()}")

    def has(self, name):
        self.until(lambda: self.f.loan(name), f"{name} has a phone")
        return self.f.loan(name).id

    def ends(self, name, call):
        id = self.f.loan(name).id
        self.safely(lambda: self.f.loan(name) and call(id))
        self.test.assertTrue(self.f.e.loan(id).ended)

    def run(self):
        f = self.f
        self.broken = ["fleet_a16_small_1"]
        self.ask("a")
        a = self.has("a")
        self.ask("b"), self.ask("c")
        self.has("b"), self.has("c")
        self.ask("pair", count=2), self.ask("d")
        self.safely(lambda: f.e.renew(a, f.owner("a"), 30))
        self.safely(lambda: f.e.reset_loan(a, f.owner("a")))
        self.until(lambda: f.loan("a").phones[0].state == S.LENT, "a's reset")
        self.test.assertEqual(f.loan("a").id, a)
        self.ends("b", lambda id: f.e.give_back(id, f.owner("b")))
        self.until(lambda: "held" in f.states() or f.loan("pair"), "one is held")
        lost = f.loan("c").phones[0].id
        f.running.pop(lost, None)
        self.ends("c", lambda id: f.e.lost(lost, "it died"))
        self.has("pair")
        self.ends("pair", lambda id: f.e.give_back(id, f.owner("pair")))
        self.has("d")
        f.dead.add("d")
        self.until(lambda: not f.loan("d"), "d's session is gone")
        self.until(lambda: not f.loan("a"), "a's time runs out")
        self.ask("e", android=16)
        self.has("e")                                   # after a failed start
        self.ends("e", lambda id: f.e.give_back(id, f.owner("e")))
        self.until(lambda: not f.states(), "all phones stop")
        loans = f.store.history("loan", 999)
        self.test.assertEqual(sorted(h["loan"] for h in loans), sorted({h["loan"] for h in loans}), "a loan ended twice")
        self.test.assertEqual(len(loans), 6)            # a, b, c, pair, d, e
        self.test.assertEqual(len(f.store.history("wait", 999)), 6)
        self.test.assertEqual((f.running, f.e.view().line), ({}, ()))
        self.changes = {re.sub(":.*", "", h["note"]) for h in f.store.history("state", 999)}
        f.store.close()
        return self


class Crashes(unittest.TestCase):
    def test_ended_at_every_transaction(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            whole = Day(self, Path(folder) / "0.db").run()
            self.assertLessEqual({"off > starting", "starting > ready", "starting > out of use", "ready > lent", "ready > held", "held > lent",
                                  "lent > resetting", "resetting > ready", "resetting > lent", "lent > out of use", "ready > resetting",
                                  "resetting > off", "out of use > off"}, whole.changes)
            self.assertGreater(whole.commits, 40)
            for n in range(1, whole.commits + 1):
                for after in (False, True):
                    with self.subTest(transaction=n, after=after):
                        self.assertEqual(Day(self, Path(folder) / f"{n}{after}.db", n, after).run().kills, 1)


class Recover(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.folder.cleanup)
        self.f = Fleet(path=Path(self.folder.name) / "fleet.db", store=FastStore)
        self.addCleanup(lambda: self.f.store.close())

    def test_lent_and_ready_phones_go_on(self):
        f = self.f
        x = f.borrow("a", count=2)
        f.borrow("b"), f.back("b"), f.settle()
        f.seen.clear()
        f.reopen()
        f.settle()
        self.assertEqual(f.loan("a"), x)
        self.assertEqual((f.seen, f.states()), ([], ["lent", "lent", "ready"]))

    def test_a_reused_process_number_is_not_the_lent_phone(self):
        # Planted fault: only the serial compared in recover().
        f = self.f
        x = f.borrow("a")
        i = x.phones[0].id
        r = f.running[i]
        f.running[i] = Runtime(r.serial, r.adb_server_port, r.console_port, ProcessId(r.process.pid, r.process.started + 1))
        f.reopen()
        self.assertIn("The fleet failed", f.e.loan(x.id).ended)
        self.assertEqual(f.phone(i).state, S.RESETTING)

    def test_after_the_pc_restarted_everything_is_off_and_loans_say_why(self):
        f = self.f
        x = f.borrow("a", count=2)
        t = f.ask("b")
        f.running.clear()
        f.reopen()
        self.assertIn("The fleet failed", f.e.loan(x.id).ended)
        self.assertEqual(f.e.ticket(t).place, 1)
        f.settle()
        self.assertTrue(f.loan("b"))

    def test_a_phone_that_ran_unknown_is_stopped(self):
        f = self.f
        f.running["fleet_a12_small_3"] = Runtime("emulator-5600", 5237, 5600, ProcessId(9, 9))
        f.reopen()
        f.settle()
        self.assertEqual((f.running, f.states()), ({}, []))

    def test_time_while_the_manager_was_down_does_not_end_a_loan(self):
        f = self.f
        f.borrow("a")
        f.go(600)
        f.t += 5 * 3600
        f.reopen()
        f.settle()
        self.assertTrue(f.loan("a"))
        f.go(1260)
        self.assertFalse(f.loan("a"))


if __name__ == "__main__":
    unittest.main()
