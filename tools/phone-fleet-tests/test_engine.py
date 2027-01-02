"""The line, loans and states, with a made-up clock and made-up phones (SPEC 12.1).

"Planted fault" in a comment: with that change in the program, the test was seen to fail.
"""
import unittest

from phonefleet.contracts import Action, Owner, PhoneState as S, Priority, ProcessId, Refused, Room, Runtime, Want
from phonefleet.engine import Engine
from phonefleet.settings import RealPhone, Settings
from phonefleet.store import Store

ROOMY = Room(free_gb=100, cpu_below_70_for_s=999, unmanaged_emulators=0)
RELEASE, URGENT = Priority.RELEASE, Priority.URGENT_RELEASE


class Fleet:
    """An engine with made-up phones, sessions and time. Actions finish at once, unless `busy` holds them back."""

    def __init__(self, path=":memory:", store=Store, **settings):
        self.settings = Settings(**{"standard": 4, "most": 4, "gb_free": 0, "gb_android": {}} | settings)
        self.t, self.room, self.path = 1_000_000.0, ROOMY, path
        self.running: dict[str, Runtime] = {}
        self.dead, self.gone = set(), set()         # sessions, waiters
        self.busy = False
        self.actions: list[Action] = []             # not done yet
        self.seen: list[Action] = []
        self.pid = 0
        self.store = store(path)
        self.e = Engine(self.store, self.settings, lambda: self.t)

    def reopen(self, **settings):
        """The manager ends and starts again. Phones keep running, actions under way are forgotten."""
        self.store.close()
        self.settings = Settings(**vars(self.settings) | settings)
        self.actions = []
        self.store = Store(self.path)
        self.e = Engine(self.store, self.settings, lambda: self.t)
        self.e.recover(dict(self.running))

    def owner(self, name, project="Cedar"):
        return Owner(project, name, ProcessId(sum(map(ord, name)) + 1000, 1))

    def ask(self, name, project="Cedar", **want):
        want = {"android": 12} | want
        if want.get("count", 1) > 1:
            want.setdefault("why", "pairing")
        return self.e.ask(self.owner(name, project), Want(**want), ProcessId(sum(map(ord, name)) + 5000, 1)).id

    def tick(self):
        new = self.e.tick(self.room, lambda o: o.session not in self.dead, lambda p: p not in self.gone)
        self.seen += new
        self.actions += new
        if not self.busy:
            self.finish()
        return new

    def finish(self):
        todo, self.actions = self.actions, []
        for a in todo:
            self.do(a)

    def do(self, a):
        if a.kind == "stop":
            self.running.pop(a.phone_id, None)
            self.e.stopped(a.phone_id, a.token)
        else:
            self.pid += 1
            self.running[a.phone_id] = r = Runtime(f"emulator-{5586 + 2 * self.pid}", 5237, 5586 + 2 * self.pid, ProcessId(self.pid, 7))
            self.e.started(a.phone_id, a.token, r)

    def settle(self):
        for _ in range(30):
            before = self.e.view()
            if not self.tick() and self.e.view() == before:
                return self
        raise AssertionError("it never settles")

    def go(self, seconds, step=30):
        end = self.t + seconds
        while self.t < end:
            self.t += min(step, end - self.t)
            self.tick()
        return self.settle()

    def loan(self, name):
        return next((x for x in self.e.view().loans if x.owner.session == name), None)

    def has(self, *names):
        return [n for n in names if self.loan(n)]

    def phone(self, id):
        return next(p for p in self.e.view().phones if p.id == id)

    def check(self, test):
        """What must hold after every step: each lent phone in one loan, each loan with all its phones, held ones for a pair."""
        view = self.e.view()
        lent = [p.id for x in view.loans for p in x.phones]
        test.assertEqual(len(lent), len(set(lent)), "a phone is lent twice")
        test.assertEqual(sorted(lent), sorted(p.id for p in view.phones if p.loan_id), "a phone and its loan disagree")
        for p in view.phones:
            test.assertEqual(p.state == S.LENT or p.state == S.RESETTING and p.loan_id is not None, p.loan_id is not None, p)
            if p.state in (S.READY, S.LENT):
                test.assertIn(p.id, self.running)
        pairs = {t.id for t in view.line if t.want.count > 1}
        for x in view.loans:
            test.assertIn(len(x.phones), (2, 4) if x.why else (1,))
        for p in self.e._phones.values():
            test.assertEqual(p.held is not None, p.state == S.HELD)
            test.assertTrue(p.held is None or p.held in pairs or not any(t.id == p.held for t in view.line))
        return view

    def states(self):
        return sorted(p.state.value for p in self.e.view().phones if p.state != S.OFF)

    def back(self, name):
        self.e.give_back(self.loan(name).id, self.owner(name))

    def borrow(self, name, project="Cedar", **want):
        self.ask(name, project, **want)
        self.settle()
        assert self.loan(name), f"{name} got nothing"
        return self.loan(name)


def full(**settings):
    """Four phones, all lent to a, b, c and d of project Other."""
    f = Fleet(**settings)
    for name in "abcd":
        f.borrow(name, "Other")
    return f


class Order(unittest.TestCase):
    def test_priority_then_oldest(self):
        # Planted fault: the priority left out of _line's key.
        f = full()
        f.ask("normal"), f.ask("release", priority=RELEASE), f.ask("urgent", priority=URGENT)
        f.settle()
        self.assertEqual([t.owner.session for t in f.e.view().line], ["urgent", "release", "normal"])
        for freed, gets in (("a", "urgent"), ("b", "release"), ("c", "normal")):
            f.back(freed)
            f.settle()
            self.assertTrue(f.loan(gets), gets)

    def test_project_with_fewest_phones_goes_first(self):
        # Planted fault: holds[...] left out of _line's key.
        f = Fleet()
        for name in "abc":
            f.borrow(name, "Cedar")
        f.borrow("d", "Birch")
        f.ask("l1", "Cedar"), f.ask("n1", "New"), f.ask("e1", "Birch")
        self.assertEqual([t.owner.session for t in f.e.view().line], ["n1", "e1", "l1"])

    def test_the_share_counts_within_one_tick(self):
        # Two phones come free at once: one for each project, not both for the project that asked first.
        # Planted fault: the line not sorted again after a loan in _plan.
        f = full()
        f.ask("x1", "X"), f.ask("x2", "X"), f.ask("y1", "Y")
        f.back("a"), f.back("b")
        f.settle()
        self.assertEqual(f.has("x1", "x2", "y1"), ["x1", "y1"])

    def test_release_never_takes_a_lent_phone(self):
        f = full()
        f.ask("r", priority=URGENT)
        f.go(20 * 60)
        self.assertEqual(f.has("a", "b", "c", "d", "r"), ["a", "b", "c", "d"])
        f.back("b")
        f.settle()
        self.assertEqual(f.has("a", "b", "c", "d", "r"), ["a", "c", "d", "r"])

    def renewing(self, f, names, seconds):
        """Holds loans for longer than renewals allow, as a session that never lets go would if it could."""
        for _ in range(int(seconds // 60)):
            f.go(60)
            for x in f.e._loans.values():
                if x.owner.session in names:
                    x.due = f.e._now + 1800

    def test_after_60_minutes_a_normal_request_counts_as_a_release_but_not_as_urgent(self):
        # Planted faults: AGED_S = 2 hours; an aged request ranked as URGENT_RELEASE.
        f = full()
        f.ask("old")
        self.renewing(f, "abcd", 59 * 60)
        f.ask("release", priority=RELEASE)
        self.assertEqual([t.owner.session for t in f.e.view().line], ["release", "old"])
        self.renewing(f, "abcd", 120)
        f.ask("urgent", priority=URGENT)
        self.assertEqual([t.owner.session for t in f.e.view().line], ["urgent", "old", "release"])
        self.assertEqual(f.e.view().line[1].want.priority, Priority.NORMAL)

    def test_one_phone_is_never_refused_it_waits(self):
        f = full()
        for n in range(30):
            f.ask(f"w{n}")
        self.assertEqual([t.place for t in f.e.view().line], list(range(1, 31)))


class Pairs(unittest.TestCase):
    def test_held_for_the_pair_and_nothing_overtakes_it(self):
        # Planted faults: _plan without `pinned`; READY phones of a waiting pair not set to HELD.
        f = full()
        f.ask("pair", count=2)
        f.settle()
        f.ask("single"), f.ask("urgent", priority=URGENT)
        f.back("a")
        f.settle()
        self.assertEqual(f.states(), ["held", "lent", "lent", "lent"])
        self.assertEqual(f.has("pair", "single", "urgent"), [])
        f.go(300)
        self.assertEqual(f.has("pair", "single", "urgent"), [])
        f.back("b")
        f.settle()
        self.assertEqual(f.has("pair", "single", "urgent"), ["pair"])
        self.assertEqual(len({p.id for p in f.loan("pair").phones}), 2)

    def test_a_pair_behind_singles_waits_its_turn(self):
        f = full()
        f.ask("s1"), f.ask("s2"), f.ask("pair", count=2), f.ask("s3")
        for freed, has in (("a", ["s1"]), ("b", ["s1", "s2"]), ("c", ["s1", "s2"]), ("d", ["s1", "s2", "pair"])):
            f.back(freed)
            f.settle()
            self.assertEqual(f.has("s1", "s2", "pair", "s3"), has)
        f.back("s1")
        f.settle()
        self.assertTrue(f.loan("s3"))

    def test_two_pairs_at_once_both_finish(self):
        # Planted fault: _serve(..., set(), ...), so that each pair sees every phone as unclaimed and takes the other's held one.
        for first, second in ((12, 12), (12, 16), (16, 12)):
            f = full()
            f.ask("p1", "P", android=first, count=2), f.ask("p2", "Q", android=second, count=2)
            f.back("a")
            f.settle()
            self.assertEqual(f.states(), ["held", "lent", "lent", "lent"])
            f.back("b")
            f.settle()
            self.assertEqual(f.has("p1", "p2"), ["p1"])
            f.back("c"), f.back("p1")
            f.settle()
            self.assertEqual(f.has("p1", "p2"), ["p2"])

    def test_two_pairs_never_share_three_free_phones(self):
        f = Fleet(standard=3, most=3)
        f.ask("p1", count=2), f.ask("p2", count=2)
        f.settle()
        self.assertEqual(f.has("p1", "p2"), ["p1"])
        self.assertEqual(f.states(), ["held", "lent", "lent"])
        f.back("p1")
        f.settle()
        self.assertEqual(f.has("p1", "p2"), ["p2"])

    def test_a_pair_that_leaves_lets_go_of_its_held_phone(self):
        f = full()
        t = f.ask("pair", count=2)
        f.back("a")
        f.settle()
        f.e.cancel(t)
        f.ask("single")
        f.settle()
        self.assertEqual(f.has("single"), ["single"])

    def test_with_no_room_for_its_second_phone_it_lets_others_pass_after_10_minutes(self):
        # Without this, one pair on a PC short of memory would keep everyone from the only phone, for as long as that lasts.
        # Planted fault: STUCK_S = 1e9.
        f = Fleet(gb_free=10)
        f.room = Room(3, 999, 0)
        f.ask("pair", count=2), f.ask("single")
        f.settle()
        self.assertEqual(f.states(), ["held"])
        f.go(9 * 60)
        self.assertEqual(f.has("pair", "single"), [])
        f.go(2 * 60)
        self.assertEqual(f.has("pair", "single"), ["single"])
        f.back("single")
        f.room = ROOMY
        f.settle()
        self.assertEqual(f.has("pair"), ["pair"])


class Asking(unittest.TestCase):
    def refused(self, pattern, call, *args, **more):
        with self.assertRaisesRegex(Refused, pattern):
            call(*args, **more)

    def test_what_is_refused(self):
        # Planted fault: each check removed in turn from ask().
        f = Fleet(real_phones=(RealPhone("old", "S1", 13, ("Cedar",)),))
        self.refused("1, 2 or 4", f.ask, "a", count=3)
        self.refused("--why", f.ask, "a", count=2, why=" ")
        self.refused("no Android 9", f.ask, "a", android=9)
        self.refused("No real phone is registered for Birch", f.ask, "a", "Birch", real=True, android=None)
        self.refused("No Android 12 real phone", f.ask, "a", real=True, android=12)
        self.refused("Only 1 real phone", f.ask, "a", real=True, android=None, count=2)
        self.refused("small or normal", f.ask, "a", screen="huge")
        self.refused("1 minute", f.ask, "a", minutes=0)
        self.refused("1, 2 or 4", f.ask, "a", count=0)
        self.assertEqual(f.e.view().line, ())

    def test_one_loan_or_request_for_each_session(self):
        # Planted fault: each of the two loops removed from ask().
        f = Fleet()
        f.ask("a")
        self.refused("already waiting", f.ask, "a")
        f.settle()
        self.refused("already has loan", f.ask, "a")
        f.back("a")
        f.ask("a")

    def test_a_reused_process_number_is_not_thesame_session(self):
        # Planted fault: same_session without the process.
        f = Fleet()
        old, new = (Owner("P", "pid:44", ProcessId(44, started)) for started in (1, 2))
        f.e.ask(old, Want(12), ProcessId(1, 1))
        f.settle()
        loan = f.e.view().loans[0].id
        self.refused("another session", f.e.give_back, loan, new)
        f.e.ask(new, Want(12), ProcessId(2, 1))
        f.settle()
        self.assertEqual(len(f.e.view().loans), 2)
        self.assertEqual(f.e.give_back_mine(new), 1)
        self.assertEqual(f.e.view().loans[0].owner, old)

    def test_a_new_session_id_with_the_same_file_is_thesame_session(self):
        # Planted faults: the session_file comparison removed from same_session; _came_back doing nothing.
        file = r"C:\claude\sessions\one.json"
        old, new = Owner("P", "id1", ProcessId(1, 1), file), Owner("P", "id2", ProcessId(2, 2), file.upper())
        for call in (lambda e, i: e.renew(i, new, None), lambda e, i: e.reset_loan(i, new), lambda e, i: e.give_back(i, new),
                     lambda e, i: self.assertEqual(e.give_back_mine(new), 1)):
            f = Fleet()
            f.e.ask(old, Want(12), ProcessId(1, 1))
            self.refused("already waiting", f.e.ask, new, Want(12), ProcessId(2, 1))
            self.assertEqual(f.e.view().line[0].owner, new)     # kept, although the request was refused
            f.dead.add("id1")                                   # its old process is gone, which must not cost it the phone
            f.settle()
            self.refused("already has loan", f.e.ask, new, Want(12), ProcessId(2, 1))
            call(f.e, f.e.view().loans[0].id)

    def test_another_file_and_id_is_another_session(self):
        # Planted fault: same_session true whenever both have a file.
        f = Fleet()
        one, two = Owner("P", "id1", ProcessId(1, 1), "one.json"), Owner("P", "id2", ProcessId(2, 2), "two.json")
        f.e.ask(one, Want(12), ProcessId(1, 1))
        f.settle()
        loan = f.e.view().loans[0].id
        for call in (lambda: f.e.renew(loan, two, None), lambda: f.e.reset_loan(loan, two), lambda: f.e.give_back(loan, two)):
            self.refused("another session", call)
        self.assertEqual(f.e.give_back_mine(two), 0)
        f.e.ask(two, Want(12), ProcessId(2, 1))
        f.settle()
        self.assertEqual([x.owner for x in f.e.view().loans], [one, two])

    def test_no_version_means_the_default_unless_one_is_ready(self):
        # Planted fault: the default version not first in the order of `pool`.
        f = Fleet()
        self.assertEqual(f.borrow("a", android=None).phones[0].android, 17)
        f.borrow("b", android=12)
        f.back("b")
        f.settle()
        self.assertEqual(f.borrow("c", android=None).phones[0].android, 12)
        f.back("a"), f.back("c")
        f.settle()                                          # now both are ready
        self.assertEqual(f.borrow("d", android=None).phones[0].android, 17)

    def test_no_version_waits_for_the_default_even_if_another_could_start(self):
        # Planted fault: `off` not limited to the default version.
        f = Fleet()
        for name in "abc":
            f.ask(name, android=None, screen="normal")      # two phones of each version have this screen
        f.settle()
        self.assertEqual(f.has("a", "b", "c"), ["a", "b"])

    def test_screen(self):
        self.assertEqual(Fleet().borrow("a", screen="normal").phones[0].screen, "normal")

    def test_a_waiter_that_is_gone_leaves_the_line(self):
        # Planted fault: `t.waiter in gone` removed from tick.
        f = full()
        t = f.ask("x")
        f.gone.add(ProcessId(ord("x") + 5000, 2))          # the number again, but another process
        f.settle()
        self.assertEqual(len(f.e.view().line), 1)
        f.gone.add(ProcessId(ord("x") + 5000, 1))
        f.settle()
        self.assertEqual(f.e.view().line, ())
        self.assertIn("gone", f.e.ticket(t).ended)

    def test_cancel(self):
        f = Fleet()
        t = f.ask("a")
        f.settle()
        self.assertEqual(f.e.ticket(t).place, 0)
        f.e.cancel(t)                                       # the loan came just as the caller gave up
        self.assertIsNone(f.loan("a"))
        self.assertEqual(f.e.ticket(t).loan.ended, "Cancelled.")
        self.refused("no request", f.e.ticket, "T99")


class Loans(unittest.TestCase):
    def test_30_minutes_with_a_warning_for_the_last_5_then_reset_before_the_next(self):
        # Planted faults: WARN_S = 0; the `_now >= loan.due` check removed; _end setting READY instead of a reset.
        f = Fleet(standard=1, most=1)
        x = f.borrow("a")
        self.assertEqual(x.due_at - x.lent_at, 1800)
        f.ask("b")
        f.go(24 * 60)
        self.assertFalse(f.loan("a").warned)
        f.go(2 * 60)
        self.assertTrue(f.loan("a").warned)
        f.seen.clear()
        f.busy = True
        f.t += 60; f.tick(); f.t += 60; f.tick(); f.t += 60; f.tick(); f.t += 60; f.tick()
        self.assertEqual(f.has("a", "b"), [])
        self.assertEqual([a.kind for a in f.seen], ["reset"])
        self.assertEqual(f.states(), ["resetting"])
        self.assertEqual(f.e.loan(x.id).ended, "Its time ran out.")
        f.busy = False
        f.finish()
        f.settle()
        self.assertEqual(f.has("a", "b"), ["b"])

    def test_renew_is_free_until_someone_waits_then_twice(self):
        # Planted fault: RENEWALS = 3.
        f = full()
        a, owner = f.loan("a").id, f.owner("a", "Other")
        for _ in range(5):
            f.go(1200)
            for name in "abcd":
                f.e.renew(f.loan(name).id, f.owner(name, "Other"), None)
        f.ask("w", "Birch")
        for _ in range(2):
            f.go(600)
            self.assertAlmostEqual(f.e.renew(a, owner, 30).due_at, f.t + 1800)
        with self.assertRaisesRegex(Refused, "Birch"):
            f.e.renew(a, owner, 30)
        with self.assertRaisesRegex(Refused, "another session"):
            f.e.renew(a, f.owner("b"), 30)
        f.back("b")
        f.settle()
        f.e.renew(a, owner, 30)                            # nobody waits any more

    def test_renewing_never_shortens_a_loan(self):
        f = Fleet()
        x = f.borrow("a")
        self.assertEqual(f.e.renew(x.id, f.owner("a"), 1).due_at, x.due_at)

    def test_someone_waiting_for_a_real_phone_does_not_limit_an_emulator_loan(self):
        f = Fleet(real_phones=(RealPhone("old", "S1", 13, ("P",)),))
        f.borrow("r", "P", real=True, android=None)
        x = f.borrow("a")
        f.ask("q", "P", real=True, android=None)
        for _ in range(4):
            f.go(600)
            f.e.renew(x.id, f.owner("a"), 30)

    def test_a_release_keeps_its_phone_while_its_test_gets_further(self):
        # Planted fault: progress() for every priority; progress() doing nothing.
        f = Fleet()
        release, normal = f.borrow("r", priority=RELEASE).id, f.borrow("n").id
        for _ in range(12):
            f.go(480)
            f.e.progress(release), f.e.progress(normal)
        self.assertEqual(f.has("r", "n"), ["r"])
        f.go(9 * 60)
        self.assertEqual(f.has("r"), ["r"])
        f.go(90)
        self.assertEqual(f.has("r"), [])

    def test_the_session_has_ended(self):
        # Planted fault: `loan.owner in dead` removed from tick.
        f = Fleet()
        x = f.borrow("a", count=2)
        f.dead.add("a")
        f.settle()
        self.assertIn("ended or was archived", f.e.loan(x.id).ended)
        self.assertEqual(f.states(), ["ready", "ready"])

    def test_a_loan_moves_with_its_session_to_a_new_process(self):
        f = Fleet()
        x = f.borrow("a")
        new = Owner("Cedar", "a", ProcessId(77, 7))
        f.e.renew(x.id, new, None)
        self.assertEqual(f.loan("a").owner, new)

    def test_ended_loans_are_kept_for_24_hours(self):
        # Planted fault: KEEP_S = 1 hour.
        f = Fleet()
        x = f.borrow("a")
        f.back("a")
        f.e.give_back(x.id, f.owner("a"))                   # twice does no harm
        f.go(22 * 3600, 60)
        f.borrow("c"), f.back("c")                          # old records go when something is written
        f.go(3600, 60)
        self.assertEqual(f.e.loan(x.id).ended, "Returned.")
        self.assertIsNone(f.e.loan(x.id).phones[0].serial)
        f.go(3 * 3600, 60)
        f.borrow("b")
        with self.assertRaisesRegex(Refused, "no loan"):
            f.e.loan(x.id)

    def test_reset_keeps_the_loan(self):
        f = Fleet()
        x = f.borrow("a")
        f.busy = True
        f.e.reset_loan(x.id, f.owner("a"))
        f.tick()
        self.assertEqual((f.states(), f.loan("a").id), (["resetting"], x.id))
        f.busy = False
        f.finish()
        self.assertEqual((f.states(), f.loan("a").id), (["lent"], x.id))
        self.assertNotEqual(f.loan("a").phones[0].serial, x.phones[0].serial)

    def test_returned_during_its_reset_it_is_reset_once_more(self):
        # The owner could still have used the phone after the first reset. Planted fault: `p.again = True` removed from _end.
        f = Fleet()
        x = f.borrow("a")
        f.busy = True
        f.e.reset_loan(x.id, f.owner("a"))
        f.tick()
        f.back("a")
        f.finish()
        self.assertEqual(f.states(), ["resetting"])
        f.busy = False
        f.settle()
        self.assertEqual(f.states(), ["ready"])


class Failures(unittest.TestCase):
    def test_a_lost_phone_ends_its_loan_and_says_the_fleet_failed(self):
        # Planted fault: the _end call removed from _out.
        f = Fleet()
        x = f.borrow("a", count=2)
        f.e.lost(x.phones[0].id, "it stopped answering")
        self.assertRegex(f.e.loan(x.id).ended, "The fleet failed, not your app.*stopped answering")
        p = f.phone(x.phones[0].id)
        self.assertEqual((p.state, p.note), (S.OUT_OF_USE, "it stopped answering"))
        self.assertEqual(f.phone(x.phones[1].id).state, S.RESETTING)

    def test_out_of_use_comes_back_after_10_minutes_then_after_an_hour(self):
        # Planted faults: _cool_off doing nothing; COOL_LONG_S = COOL_S.
        f = Fleet()
        id = "fleet_a12_small_1"
        f.ask("a")
        f.busy = True
        for wait in (600, 3600, 3600):
            f.tick()
            start = next(a for a in f.actions if a.phone_id == id and a.kind == "start")
            f.actions = []
            f.e.failed(id, start.token, "no boot")
            f.dead.add("a")
            f.tick()
            f.finish()
            f.go(wait - 60)
            self.assertEqual(f.phone(id).state, S.OUT_OF_USE)
            f.go(90)
            self.assertEqual(f.phone(id).state, S.OFF)
            f.dead.clear()
            f.ask("a")

    def test_a_failed_start_moves_on_to_another_phone(self):
        f = Fleet()
        f.ask("a")
        f.busy = True
        f.tick()
        f.e.failed("fleet_a12_small_1", f.actions.pop().token, "no boot")
        f.busy = False
        f.settle()
        self.assertEqual(f.loan("a").phones[0].id, "fleet_a12_small_2")

    def test_a_failed_reset_ends_a_kept_loan(self):
        f = Fleet()
        x = f.borrow("a")
        f.busy = True
        f.e.reset_loan(x.id, f.owner("a"))
        f.tick()
        f.e.failed(x.phones[0].id, f.actions[-1].token, "an app is left")
        self.assertIn("The fleet failed", f.e.loan(x.id).ended)

    def test_a_phone_that_cannot_be_stopped_still_counts(self):
        # Planted fault: `p.up = False` in failed().
        f = Fleet(standard=1, most=1)
        x = f.borrow("a")
        f.e.lost(x.phones[0].id, "gone quiet")
        f.busy = True
        f.tick()
        stop = f.actions.pop()
        self.assertEqual(stop.kind, "stop")
        f.e.failed(stop.phone_id, stop.token, "it does not end")
        f.ask("b", android=16)
        f.tick()                                            # nothing else runs, so the first phone is still allowed
        self.assertEqual([(a.kind, a.slow) for a in f.actions], [("start", True)])
        f.actions.clear()
        for _ in range(12):
            f.t += 60
            f.tick()
        self.assertEqual([(a.kind, a.phone_id) for a in f.actions], [("stop", stop.phone_id)])

    def test_old_and_repeated_reports_are_ignored(self):
        # Planted fault: the token not compared in _reported.
        f = Fleet()
        f.ask("a")
        f.busy = True
        f.tick()
        a = f.actions[0]
        r = Runtime("emulator-5586", 5237, 5586, ProcessId(1, 1))
        for report in (lambda: f.e.started(a.phone_id, a.token + 1, r), lambda: f.e.failed(a.phone_id, a.token - 1, "x"),
                       lambda: f.e.stopped(a.phone_id, a.token), lambda: f.e.started("nothing", a.token, r),
                       lambda: f.e.lost(a.phone_id, "its process ended")):
            report()
            self.assertEqual(f.states(), ["starting"])
        f.e.started(a.phone_id, a.token, r)
        f.e.failed(a.phone_id, a.token, "x")
        f.e.started(a.phone_id, a.token, r)
        self.assertEqual(f.states(), ["ready"])

    def test_an_action_is_given_out_once(self):
        # Planted fault: `not in self._issued` removed from tick.
        f = Fleet()
        f.ask("a")
        f.busy = True
        f.tick(), f.tick(), f.tick()
        self.assertEqual(len(f.seen), 1)


class Clock(unittest.TestCase):
    def test_a_jump_does_not_end_loans_or_age_requests(self):
        # Planted fault: MAX_STEP_S = 1e9 (forwards), and max(..., 0) removed (backwards).
        for jump in (7200, -7200, 10 * 365 * 86400):
            f = full()
            f.ask("w")
            f.go(600)
            f.t += jump
            f.settle()
            self.assertEqual(f.has("a", "b", "c", "d"), ["a", "b", "c", "d"])
            self.assertFalse(f.loan("a").warned)
            left = f.loan("a").due_at - f.t                 # shown in the new clock's time
            self.assertTrue(1130 <= left <= 1200, left)
            f.ask("r", priority=RELEASE)
            self.assertEqual(f.e.view().line[0].owner.session, "r")
            f.go(left + 60)
            self.assertEqual(f.has("a", "w"), ["w"])

    def test_a_small_step_back_costs_nothing_but_that_step(self):
        f = Fleet()
        f.borrow("a")
        for _ in range(40):
            f.go(60)
            f.t -= 5
        self.assertEqual(f.has("a"), [])


class RealPhones(unittest.TestCase):
    def test_only_its_projects_and_no_limits(self):
        # Planted fault: `project in d.projects` removed from _suits (Birch is then served).
        f = Fleet(real_phones=(RealPhone("old", "S1", 13, ("Cedar",)),))
        f.room = Room(0, 0, 9)
        x = f.borrow("a", real=True, android=None)
        self.assertEqual((x.phones[0].kind, f.seen[0].slow), ("real", False))
        with self.assertRaises(Refused):
            f.ask("b", "Birch", real=True, android=None)
        f.ask("c", android=13, real=True)
        f.borrow("e", android=12)                           # someone waiting for the real phone does not hold up emulators
        f.back("a")
        f.settle()
        self.assertTrue(f.loan("c"))


class Estimates(unittest.TestCase):
    def test_none_without_history_then_from_it(self):
        # Planted fault: _usual returning 0 instead of None.
        f = Fleet(standard=1, most=1)
        t = f.ask("a")
        self.assertIsNone(f.e.ticket(t).estimate_s)
        f.busy = True
        f.tick()
        f.t += 50; f.tick(); f.t += 50
        f.busy = False
        f.finish()                                          # a boot of 100 s
        f.settle()
        t = f.ask("b")
        self.assertIsNone(f.e.ticket(t).estimate_s)         # no loan has ended yet
        f.go(600)
        f.busy = True
        f.back("a")
        f.tick()
        f.t += 20
        f.busy = False
        f.finish()                                          # a loan of 600 s and a reset of 20 s
        f.settle()
        t, u = f.ask("c"), f.ask("d", android=16)
        self.assertAlmostEqual(f.e.ticket(t).estimate_s, 620)
        self.assertAlmostEqual(f.e.ticket(u).estimate_s, 620 + 620 + 100)
        f.go(300)
        self.assertAlmostEqual(f.e.ticket(t).estimate_s, 320)

    def test_history(self):
        f = Fleet(gb_free=5)
        f.room = Room(33, 70, 2)
        f.borrow("a")
        f.back("a")
        f.settle()
        start = f.store.history("start")[0]
        self.assertEqual((start["free_gb"], start["cpu_below_70_s"], start["android"]), (33, 70, 12))
        for what in ("wait", "boot", "reset", "loan"):
            self.assertEqual(len(f.store.history(what)), 1, what)
        self.assertEqual([h["note"] for h in f.store.history("state")],
                         ["off > starting", "starting > ready", "ready > lent", "lent > resetting", "resetting > ready"])


class Fours(unittest.TestCase):
    """Who asks for four gets four when five are available, else two (the owner, 2026-12-30)."""

    def fleet(self, **more):
        self.f = Fleet(**{"most": 8} | more)
        self.addCleanup(self.f.store.close)
        return self.f

    def lent(self, name):
        self.f.settle().check(self)
        loan = self.f.loan(name)
        return len(loan.phones) if loan else 0

    def test_four_when_five_are_available(self):
        f = self.fleet()
        f.ask("a", count=4)
        self.assertEqual(self.lent("a"), 4)

    def test_five_is_the_limit(self):
        # Faults: FOUR_NEEDS 4, and 6.
        for others, gets in ((3, 4), (4, 2)):
            f = self.fleet()
            for n in range(others):
                f.ask(f"other{n}")
            f.settle()
            f.ask("a", count=4)
            self.assertEqual(self.lent("a"), gets, f"{others} lent")

    def test_emulators_of_others_memory_and_quiet_count_but_not_a_busy_pc(self):
        # Fault: _available from the settings alone, without limits.fits.
        for room in (Room(100, 999, 4), Room(4.4 * 5, 999, 0)):
            f = self.fleet(gb_each=4.5)
            f.room = room
            f.ask("a", count=4)
            self.assertEqual(self.lent("a"), 2, room)
        f = self.fleet(gb_each=4.5)
        f.room = Room(100, 0, 0)
        f.ask("a", count=4)
        self.assertEqual(self.lent("a"), 4)
        f = self.fleet()
        f.e.set_quiet(True)
        f.ask("a", count=4)
        self.assertEqual(self.lent("a"), 2)

    def test_phones_that_stand_ready_count_as_available(self):
        # Fault: _available without the idle ones.
        f = self.fleet(gb_each=4.5)
        for n in range(4):
            f.ask(f"b{n}")
        f.settle()
        f.room = Room(5, 999, 0)        # memory for one more
        for n in range(4):
            f.e.give_back_mine(f.owner(f"b{n}"))
        f.settle()
        f.ask("a", count=4)
        self.assertEqual(self.lent("a"), 4)

    def test_room_that_goes_while_they_start_makes_it_two(self):
        # Fault: the step down in _serve removed: it then waits for ever.
        f = self.fleet(gb_each=4.5)
        f.room = Room(4.5 * 5, 999, 0)
        f.busy = True
        f.ask("a", count=4)
        f.tick()
        self.assertEqual(sum(a.kind == "start" for a in f.actions), 4)
        for a in f.actions[2:]:
            f.e.failed(a.phone_id, a.token, "no boot")
        f.actions, f.busy, f.room = f.actions[:2], False, Room(1, 0, 0)
        f.finish()
        self.assertEqual(self.lent("a"), 2)

    def test_it_never_grows_back(self):
        # Fault: t.give raised again.
        f = self.fleet()
        f.room = Room(100, 999, 4)
        f.busy = True
        f.ask("a", count=4)
        f.tick()
        f.room = ROOMY
        f.tick()
        self.assertEqual(sum(a.kind == "start" for a in f.seen), 2)

    def test_phones_out_of_use_do_not_count(self):
        # Fault: the count of usable phones in _serve taken from all of them: it then waits for the broken ones.
        f = self.fleet()
        f.busy = True
        for n in range(5):
            f.ask(f"o{n}")
        f.tick()
        for a in f.actions:
            f.e.failed(a.phone_id, a.token, "no boot")
        for t in f.e.view().line:
            f.e.cancel(t.id)
        f.actions, f.busy = [], False
        f.tick()                    # they are stopped, so there is room for eight
        f.ask("a", count=4)
        for _ in range(3):
            f.tick()
        self.assertEqual(len(f.loan("a").phones), 2)

    def test_two_fours_at_once_both_finish(self):
        f = self.fleet()
        f.ask("a", count=4)
        f.ask("b", "Birch", count=4)
        self.assertEqual((self.lent("a"), self.lent("b")), (4, 2))

    def test_what_is_refused(self):
        f = self.fleet(real_phones=(RealPhone("old", "S1", 13, ("Cedar",)),))
        for want in ({"count": 3}, {"count": 5}, {"count": 4, "why": " "}, {"count": 4, "real": True, "android": None}):
            with self.assertRaises(Refused):
                f.ask("a", **want)

    def test_it_outlives_a_restart(self):
        # Fault: `t.give or` removed, so that it is decided again.
        import tempfile
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            f = self.fleet(path=folder + "/f.db")
            f.busy = True
            f.ask("a", count=4)
            f.tick()
            f.room = Room(100, 999, 4)          # too few now, but it was promised four
            f.reopen()
            f.busy = False
            self.assertEqual(self.lent("a"), 4)
            f.store.close()

if __name__ == "__main__":
    unittest.main()
