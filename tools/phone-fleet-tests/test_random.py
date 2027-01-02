"""Random runs: thousands of made-up sessions that borrow, crash, renew and return, with fixed seeds (SPEC 12.1).

Planted faults, each seen to fail here: a lent phone set READY without a reset in _end; _save leaving out the loans; recover() giving every phone a reset.
"""
import random
import tempfile
import unittest
from pathlib import Path

from phonefleet.contracts import PhoneState as S, Priority, ProcessId, Refused, Room, Runtime
from phonefleet.settings import Kept, RealPhone
from phonefleet.store import Store
from tests.test_engine import Fleet

SESSIONS = 500      # for each seed


class FastStore(Store):
    def __init__(self, path):
        super().__init__(path)
        self.db.execute("PRAGMA synchronous=OFF")       # these tests end the manager, not the PC


class Run:
    def __init__(self, test, seed, folder):
        self.test, self.r = test, random.Random(seed)
        self.f = Fleet(path=Path(folder) / f"{seed}.db", store=FastStore, most=6, androids=(12, 17), gb_android={17: 5.5}, gb_free=10,
                       kept=(Kept("P0", "couple", 12, 5676),), real_phones=(RealPhone("old", "S1", 13, ("P0", "P1")),))
        self.f.busy = True
        self.n = 0
        self.live: dict[str, dict] = {}         # sessions under way
        self.loans: dict[str, str] = {}         # every loan ever seen, and its session
        self.used = set()                       # processes that were lent: a phone must be reset before its next loan
        self.due: list = []                     # (time, action) the made-up backend is busy with
        self.over: set[str] = set()             # loans seen to have ended
        self.served = self.failed = self.fours = 0
        self.other_gb, self.unmanaged, self.calm = 20.0, 0, 999

    def room(self):
        used = sum(5.5 if "a17" in i else 4 for i in self.f.running if i.startswith("fleet"))
        return Room(64 - self.other_gb - used, self.calm, self.unmanaged)

    def step(self, trouble=True):
        f, r = self.f, self.r
        f.t += r.choice((1, 60, 60, 60))
        if trouble and r.random() < 0.05:
            self.other_gb, self.unmanaged, self.calm = r.uniform(0, 60), r.choice((0, 0, 1, 5)), r.choice((0, 999, 999))
            f.e.set_quiet(r.random() < 0.2)
        if trouble and r.random() < 0.004:
            f.t += r.choice((-1, 1)) * r.uniform(100, 1e6)      # the clock is changed
            self.due = [(f.t + 30, a) for _, a in self.due]
        if self.n < SESSIONS and len(self.live) < 14 and r.random() < 0.6:
            self.arrive()
        waiting = set(f.e._tickets)
        for name, s in list(self.live.items()):
            if s["ticket"] not in waiting or r.random() < 0.05:
                self.act(name, trouble)
        if trouble and f.running and r.random() < 0.004:
            i = r.choice(sorted(f.running))
            if f.phone(i).state in (S.READY, S.HELD, S.LENT):
                del f.running[i]
                f.e.lost(i, "it died")
        if trouble and r.random() < 0.01:
            self.restart()
        self.backend(trouble)
        f.room = self.room()
        before = {p.d.id: p.up for p in f.e._phones.values()}
        new = f.tick()
        up = sum(before.values())
        for a in new:
            self.test.assertFalse(any(a.phone_id == b.phone_id for _, b in self.due), "two actions for one phone at once")
            if a.kind == "start":
                self.test.assertTrue(a.phone_id == "real_old" or a.phone_id not in f.running, "started twice")
                if a.phone_id.startswith("fleet") and not before[a.phone_id]:     # not one given out again after a restart
                    up += 1
                    self.test.assertTrue(a.slow or up + self.unmanaged <= 6, "too many phones")
                    self.test.assertTrue(a.slow or f.room.free_gb >= 14, "too little memory")
            self.due.append((f.t + r.choice((3, 40, 40, 200)), a))
        f.actions.clear()
        self.look()

    def arrive(self, four=False):
        f, r = self.f, self.r
        self.n += 1
        name = f"s{self.n:04d}#{self.n}"
        want = {"android": r.choice((12, 12, 17, None)), "priority": r.choice((Priority.NORMAL,) * 8 + (Priority.RELEASE, Priority.URGENT_RELEASE))}
        project = f"P{r.randrange(4)}"
        if four:
            want |= {"count": 4, "android": 12}
        elif r.random() < 0.25:
            want["count"] = r.choice((2, 2, 4))
        elif project == "P0" and r.random() < 0.2:
            want |= {"kept": "couple", "count": r.choice((2, 4)), "android": None}
        elif project in ("P0", "P1") and r.random() < 0.1:
            want |= {"real": True, "android": None}
        self.live[name] = {"project": project, "ticket": f.ask(name, project, **want)}

    def act(self, name, trouble):
        f, r, s = self.f, self.r, self.live[name]
        ticket = f.e.ticket(s["ticket"])
        self.test.assertIsNone(ticket.ended, "a request left the line by itself")
        loan = ticket.loan
        if trouble and r.random() < 0.004:              # the session crashes, waiting or not
            f.dead.add(name)
            self.live.pop(name)
            return
        if not loan:
            return
        if loan.ended:
            self.test.assertTrue("The fleet failed" in loan.ended or "time ran out" in loan.ended, loan.ended)
            self.failed += "The fleet failed" in loan.ended
            self.live.pop(name)
            return
        if "end" not in s:
            s["end"] = f.t + r.choice((30, 30, 60, 60, 60, 120, 120, 300, 600, 4000))
            self.served += 1
        x = r.random()
        if f.t >= s["end"] or f.t < s["end"] - 5000:
            f.e.give_back(loan.id, f.owner(name, s["project"]))
            self.live.pop(name)
        elif x < 0.05:
            try:
                f.e.renew(loan.id, f.owner(name, s["project"]), r.choice((None, 5, 30)))
            except Refused:
                pass
        elif x < 0.07:
            f.e.reset_loan(loan.id, f.owner(name, s["project"]))
        elif x < 0.12:
            f.e.progress(loan.id)

    def backend(self, trouble):
        f = self.f
        now, self.due = [d for d in self.due if d[0] <= f.t], [d for d in self.due if d[0] > f.t]
        for _, a in now:
            if trouble and self.r.random() < 0.02:
                if a.kind != "stop":
                    f.running.pop(a.phone_id, None)
                f.e.failed(a.phone_id, a.token, "made-up trouble")
            else:
                f.do(a)
                if self.r.random() < 0.05 and a.kind != "stop":
                    f.e.failed(a.phone_id, a.token, "a late repeat")

    def restart(self):
        f = self.f
        for _, a in self.due:                           # what was under way got to some point, and nobody heard of it
            if a.kind == "start" and self.r.random() < 0.5:
                f.pid += 1
                f.running[a.phone_id] = _runtime(f.pid)
            elif a.kind != "start" and self.r.random() < 0.5:
                f.running.pop(a.phone_id, None)
        self.due = []
        before = {x.id for x in f.e.view().loans}
        f.store.close()
        f.store = FastStore(f.path)
        f.e = type(f.e)(f.store, f.settings, lambda: f.t)
        f.e.recover(dict(f.running))
        self.test.assertEqual({x.id for x in f.e.view().loans}, before, "a restart changed the loans")

    def look(self):
        f, test = self.f, self.test
        live = {x.id: x for x in f.check(test).loans}
        for x in live.values():
            if x.id not in self.loans:
                self.loans[x.id] = x.owner.session
                self.fours += len(x.phones) == 4
                for p in x.phones:
                    process = f.running[p.id].process
                    test.assertNotIn(process, self.used, "lent without a reset")
                    self.used.add(process)
        for x in [i for i in self.loans if i not in live and i not in self.over]:
            test.assertTrue(f.e.loan(x).ended, "a loan was lost")
            self.over.add(x)


def _runtime(pid):
    return Runtime(f"emulator-{5586 + 2 * pid}", 5237, 5586 + 2 * pid, ProcessId(pid, 7))


class RandomRuns(unittest.TestCase):
    def test_thousands_of_sessions(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            for seed in range(4):
                with self.subTest(seed=seed):
                    run = Run(self, seed, folder)
                    self.addCleanup(lambda run=run: run.f.store.close())
                    while run.n < SESSIONS:
                        run.step()
                    run.other_gb, run.unmanaged, run.calm = 0, 0, 999
                    run.f.e.set_quiet(False)
                    for _ in range(5000):               # no new ones and no more trouble: everyone who waits is served
                        if not run.live:
                            break
                        run.step(trouble=False)
                    self.assertEqual(run.live, {}, "someone was never served")
                    self.assertGreater(run.served, SESSIONS * 0.8)
                    self.assertGreater(run.failed, 0)
                    for _ in range(5):                  # nobody else is there now, so these get all four
                        before = run.fours
                        run.arrive(four=True)
                        for _ in range(500):
                            if not run.live:
                                break
                            run.step(trouble=False)
                        self.assertEqual((run.live, run.fours), ({}, before + 1))
                    for _ in range(60):
                        run.step(trouble=False)
                    self.assertEqual((run.f.running, run.f.e.view().line, run.f.e.view().loans), ({}, (), ()))


if __name__ == "__main__":
    unittest.main()
