"""Decides who gets which phone and when. It does nothing itself: tick() hands back actions, the service reports what came of them.

How it works
- Every method is one transaction. The records are changed in memory, then what differs is written. If the write fails, memory
  goes back to what the disk says.
- Each tick plans the whole line again, first to last. An earlier request claims phones, and room for phones, before a later one
  sees them. So two pairs can never each hold what the other needs.
- A phone has at most one unfinished action. Its token changes with every new action, so an old report no longer matches.
- Time is the fleet's own. It moves with the clock, but never back, and at most MAX_STEP_S between two calls. A clock that is
  changed, a PC that slept or a manager that was down can only make a loan longer. What people see is turned back to clock time.
"""
from __future__ import annotations

import json
import os
import threading
from collections import defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass, replace
from statistics import median
from typing import Callable

from . import limits
from .contracts import (Action, FleetView, LoanView, Owner, PhoneDef, PhoneState, PhoneView, Priority, ProcessId, Refused, Room, Runtime,
                        TicketView, Want)
from .settings import SCREENS, Settings, phone_defs
from .store import Store

MAX_STEP_S = 60             # the service ticks far more often, so a longer step is a changed clock or a pause
AGED_S = 60 * 60            # a normal request this old counts as a release
WARN_S = 5 * 60
PROGRESS_S = 10 * 60        # a release keeps its phone at least this long after its test last got further
FOUR_NEEDS = 5              # four are lent only when this many are available, so that one is left for others; else two
RENEWALS = 2                # while someone waits
KEEP_S = 24 * 60 * 60       # how long an ended loan or request can be looked up
COOL_S = 10 * 60            # an out-of-use phone is tried again after this,
COOL_LONG_S = 60 * 60       # or after this once it has failed twice in a row
STUCK_S = 10 * 60           # a pair that is alone with its held phone and cannot get the other lets others pass after this
SAVE_CLOCK_S = 30           # what a crash adds to a loan, at most, besides the time the manager was down

OFF, STARTING, READY, HELD, LENT, RESETTING, OUT = (PhoneState.OFF, PhoneState.STARTING, PhoneState.READY, PhoneState.HELD,
                                                    PhoneState.LENT, PhoneState.RESETTING, PhoneState.OUT_OF_USE)


@dataclass
class Phone:
    d: PhoneDef
    state: PhoneState = OFF
    since: float = 0
    token: int = 0
    job: str | None = None          # the unfinished action: start, reset or stop
    job_at: float = 0
    runtime: Runtime | None = None
    up: bool = False                # an emulator whose process may be there, so it uses room; also a failed one not yet stopped
    loan: str | None = None
    held: str | None = None         # the request it is held for
    fresh: bool = False             # started for someone and not lent yet
    again: bool = False             # its loan ended during a reset, so the owner may have touched it since: reset once more
    slow: bool = False
    clean: bool = False             # a kept phone: start it clean, not from its project's saved state
    fails: int = 0                  # in a row
    retry_at: float = 0
    note: str = ""


@dataclass
class Loan:
    id: str
    owner: Owner
    phones: list[str]
    why: str
    priority: Priority
    lent_at: float
    due: float
    renewed: int = 0                # times renewed while someone waited
    ended: str | None = None
    restarts: bool = False


@dataclass
class Ticket:
    id: str
    owner: Owner
    want: Want
    waiter: ProcessId
    asked_at: float
    n: int
    give: int | None = None         # who asks for four gets 4 or 2: decided at its turn, and never raised again
    pinned: float | None = None     # when this pair reached the front; nothing overtakes it from then on
    stuck: float | None = None      # since when it has been alone with its held phone
    loan: str | None = None
    ended: str | None = None


def _dump(record) -> str:
    return json.dumps(record if isinstance(record, dict) else vars(record), default=vars)


def _owner(d: dict) -> Owner:
    return Owner(**{**d, "process": ProcessId(**d["process"])})


def _phone(d: dict) -> Phone:
    r = d["runtime"]
    if r:
        r = Runtime(**{**r, "process": ProcessId(**r["process"]) if r["process"] else None})
    return Phone(**{**d, "d": PhoneDef(**{**d["d"], "projects": tuple(d["d"]["projects"])}), "state": PhoneState(d["state"]), "runtime": r})


def _loan(d: dict) -> Loan:
    return Loan(**{**d, "owner": _owner(d["owner"]), "priority": Priority(d["priority"])})


def _ticket(d: dict) -> Ticket:
    return Ticket(**{**d, "owner": _owner(d["owner"]), "waiter": ProcessId(**d["waiter"]),
                     "want": Want(**{**d["want"], "priority": Priority(d["want"]["priority"])})})


def same_session(a: Owner, b: Owner) -> bool:
    # A desktop session can get a new id, after /clear for example, and keeps its file.
    if a.session_file and b.session_file and os.path.normcase(a.session_file) == os.path.normcase(b.session_file):
        return True
    # A session keeps its id when it moves to a new process, but "pid:<n>" can come back as another program.
    return a.session == b.session and (not a.session.startswith("pid:") or a.process == b.process)


def _suits(want: Want, project: str, d: PhoneDef) -> bool:
    if want.android not in (None, d.android) or want.kept != d.kept:
        return False
    if d.kept:
        return project in d.projects
    return d.kind == "real" and project in d.projects if want.real else d.kind == "emulator" and d.screen == want.screen


def _size(t: Ticket) -> int:
    """How many phones this request gets, as far as known now."""
    return t.give or min(t.want.count, 2)


def _min(seconds: float) -> str:
    return f"{max(1, round(seconds / 60))} min"


class Engine:
    def __init__(self, store: Store, settings: Settings, clock: Callable[[], float]):
        self._store, self._settings, self._clock = store, settings, clock
        self._lock = threading.RLock()
        self._issued: set[int] = set()          # tokens this process has handed out; empty after a crash, so they go out again
        self._room = Room(0, 0, 0)              # the last one seen, for estimates
        self._forgot_at: float | None = None
        self._past = defaultdict(lambda: deque(maxlen=50))      # seconds, newest last
        self._usuals: dict = {}
        for what in ("boot", "reset", "loan"):
            for row in store.history(what, 200):
                self._learn(row)
        self._saved = store.live()              # {(kind, id): JSON}: what the disk says
        self._restore()
        self._wall = self._meta.get("wall", clock())
        self._now = self._saved_now = self._meta.get("now", self._wall)

    # ---- one transaction ----

    @contextmanager
    def _change(self):
        with self._lock:
            self._advance()
            try:
                yield
                self._save()
            except BaseException:
                self._restore()
                raise

    def _advance(self) -> None:
        wall = self._clock()
        self._now += min(max(wall - self._wall, 0), MAX_STEP_S)
        self._wall = wall

    def _restore(self) -> None:
        rows = defaultdict(dict)
        for (kind, i), data in self._saved.items():
            rows[kind][i] = json.loads(data)
        self._meta = rows["meta"].get("fleet") or {"last": 0, "token": 0, "quiet": False}
        self._loans = {i: _loan(d) for i, d in rows["loans"].items()}
        self._tickets = {i: _ticket(d) for i, d in rows["tickets"].items()}
        old = {i: _phone(d) for i, d in rows["phones"].items()}
        defs = {d.id: d for d in phone_defs(self._settings)}
        # A phone that left the settings may still be running or lent: it is kept until it has stopped.
        self._retired = {i for i in old if i not in defs}
        self._phones = {i: old.get(i) or Phone(d) for i, d in defs.items()} | {i: old[i] for i in self._retired}
        for i, d in defs.items():
            self._phones[i].d = d
        self._done: list[tuple[str, Loan | Ticket]] = []
        self._history: list[dict] = []

    def _save(self) -> None:
        gone = [i for i in self._retired if self._phones[i].state == OFF or self._phones[i].state == OUT and not self._phones[i].up]
        for i in gone:
            del self._phones[i]
        live = {("phones", i): _dump(p) for i, p in self._phones.items()}
        live |= {("loans", i): _dump(x) for i, x in self._loans.items()}
        live |= {("tickets", i): _dump(t) for i, t in self._tickets.items()}
        rows = [(*key, data, None) for key, data in live.items() if self._saved.get(key) != data]
        rows += [(kind, x.id, _dump(x), self._now) for kind, x in self._done]
        meta = {k: v for k, v in self._meta.items() if k not in ("now", "wall")}
        old_meta = json.loads(self._saved.get(("meta", "fleet"), "{}"))
        changed = rows or gone or self._history or any(old_meta.get(k) != v for k, v in meta.items())
        busy = self._loans or self._tickets or any(p.state != OFF for p in self._phones.values())
        if not changed and not (busy and self._now - self._saved_now >= SAVE_CLOCK_S):
            return
        live["meta", "fleet"] = _dump(meta | {"now": self._now, "wall": self._wall})
        rows.append(("meta", "fleet", live["meta", "fleet"], None))
        forget = self._forgot_at is None or self._now - self._forgot_at >= 3600
        self._store.write(rows, [("phones", i) for i in gone], self._history, self._now - KEEP_S if forget else None)
        self._saved, self._saved_now = live, self._now
        self._retired -= set(gone)
        if forget:
            self._forgot_at = self._now
        for row in self._history:
            self._learn(row)
        self._history, self._done = [], []

    def _log(self, what: str, **more) -> None:
        self._history.append({"at": self._wall, "what": what, **more})

    def _learn(self, row: dict) -> None:
        if row["what"] in ("boot", "reset", "loan"):
            self._past[row["what"]].append(row["seconds"])
            self._past[row["what"], row.get("android")].append(row["seconds"])
            self._usuals.clear()

    def _next(self, what: str) -> int:
        self._meta[what] += 1
        return self._meta[what]

    # ---- phones ----

    def _state(self, p: Phone, new: PhoneState, note: str = "") -> None:
        if p.state != new:
            self._log("state", phone=p.d.id, loan=p.loan, android=p.d.android,
                      note=f"{p.state.value} > {new.value}" + (f": {note}" if note else ""))
            p.state, p.since = new, self._now
        p.note = note
        if new != HELD:
            p.held = None

    def _job(self, p: Phone, job: str) -> None:
        p.job, p.job_at, p.token = job, self._now, self._next("token")

    def _start(self, p: Phone, slow: bool) -> None:
        self._state(p, STARTING)
        self._job(p, "start")
        p.up, p.fresh, p.slow, p.clean = p.d.kind == "emulator", True, slow, False
        self._log("start", phone=p.d.id, android=p.d.android, free_gb=self._room.free_gb, cpu_below_70_s=self._room.cpu_below_70_for_s,
                  note="slow" if slow else "")

    def _reset(self, p: Phone, clean: bool = False) -> None:
        self._state(p, RESETTING)
        self._job(p, "reset")
        p.fresh = p.again = False
        p.clean = clean

    def _stop(self, p: Phone, why: str) -> None:
        # There is no "stopping" state. This one is the closest: busy, and not to be lent.
        self._state(p, RESETTING, f"stopping: {why}")
        self._job(p, "stop")

    def _out(self, p: Phone, reason: str) -> None:
        loan = self._loans.get(p.loan)
        p.fails += 1
        self._state(p, OUT, reason)
        p.loan, p.again, p.retry_at = None, False, self._now + self._cool(p)
        self._job(p, "stop")            # it may still run and use memory
        if loan:
            self._end(loan, f"The fleet failed, not your app. {p.d.name}: {reason}. Borrow again.")

    def _cool(self, p: Phone) -> float:
        # A real phone is mostly out of use because its battery is low or it is unplugged, which passes.
        return COOL_S if p.fails < 2 or p.d.kind == "real" else COOL_LONG_S

    def _end(self, loan: Loan, reason: str) -> None:
        for i in loan.phones:
            p = self._phones.get(i)
            if p and p.loan == loan.id:
                p.loan = None
                if p.state == LENT:
                    self._reset(p)
                else:
                    p.again = True
        loan.ended = reason
        del self._loans[loan.id]
        self._done.append(("loans", loan))
        self._log("loan", loan=loan.id, project=loan.owner.project, seconds=self._now - loan.lent_at, note=reason)

    def _close(self, t: Ticket, ended: str | None = None, loan: str | None = None) -> None:
        t.ended, t.loan = ended, loan
        del self._tickets[t.id]
        self._done.append(("tickets", t))

    def _lend(self, t: Ticket, phones: list[Phone]) -> None:
        minutes = min(t.want.minutes, self._settings.loan_minutes)
        loan = Loan(f"L{self._next('last')}", t.owner, [p.d.id for p in phones], t.want.why, t.want.priority, self._now, self._now + minutes * 60,
                    restarts=t.want.restarts)
        self._loans[loan.id] = loan
        for p in phones:
            p.loan, p.fresh = loan.id, False
            self._state(p, LENT)
        self._close(t, loan=loan.id)
        self._log("wait", loan=loan.id, ticket=t.id, project=t.owner.project, android=phones[0].d.android, seconds=self._now - t.asked_at)

    # ---- asking ----

    def _never(self, owner: Owner, want: Want) -> str | None:
        """Why this request can never be served, or None."""
        fit = sum(_suits(want, owner.project, p.d) for i, p in self._phones.items() if i not in self._retired)
        if want.kept and fit < 2:
            return (f"The fleet keeps no state named {want.kept!r} for {owner.project}"
                    + (f" on Android {want.android}" if want.android else "") + ". A new one is added under [[kept]] in config.toml; ask the owner of this PC.")
        if fit >= min(want.count, 2):       # who asks for four also takes two
            return None
        android = f"Android {want.android} " if want.android else ""
        if want.real:
            return (f"Only {fit} {android}real phone is registered for {owner.project}. Ask for one." if fit else
                    f"No {android}real phone is registered for {owner.project}. Borrow an emulator, or ask the owner of this PC to register one.")
        if want.android not in (None, *self._settings.androids):
            return f"The fleet has no Android {want.android}. It has {', '.join(map(str, self._settings.androids))}."
        return f"The fleet can never run {want.count} {android}phones at once. Ask for one."

    def _came_back(self, owner: Owner) -> None:
        """Keeps the newest id and process of a session, so that session_alive is asked about the live one. Its own transaction,
        because it holds even when the request itself is refused."""
        with self._lock:
            old = [x for x in (*self._loans.values(), *self._tickets.values()) if x.owner != owner and same_session(x.owner, owner)]
            if old:
                with self._change():
                    for x in old:
                        x.owner = owner

    def ask(self, owner: Owner, want: Want, waiter: ProcessId) -> TicketView:
        self._came_back(owner)
        with self._change():
            if want.count not in (1, 2, 4):
                raise Refused("Ask for 1, 2 or 4 phones. Who asks for 4 gets 2 when fewer than 5 are available.")
            if want.count == 4 and want.real:
                raise Refused("Four phones are emulators only. Ask for 1 or 2 real ones.")
            if want.kept and (want.count == 1 or want.real):
                raise Refused("A kept state is on a pair of emulators. Ask for 2 or 4 phones.")
            if want.count > 1 and not want.why.strip():
                raise Refused('More than one phone needs a reason. Add --why "what the others are for".')
            if want.minutes < 1:
                raise Refused("A loan lasts at least 1 minute.")
            if want.restarts and want.real:
                raise Refused("A real phone is never restarted by a test. Borrow an emulator.")
            if want.screen not in SCREENS:
                raise Refused(f"The screen is {' or '.join(SCREENS)}, not {want.screen}.")
            for loan in self._loans.values():
                if same_session(loan.owner, owner):
                    raise Refused(f"This session already has loan {loan.id}. Return it first. If you need two phones, ask for both at once.")
            for t in self._tickets.values():
                if same_session(t.owner, owner):
                    raise Refused(f"This session is already waiting, with request {t.id}. Wait for that one or cancel it.")
            if why := self._never(owner, want):
                raise Refused(why)
            n = self._next("last")
            t = self._tickets[f"T{n}"] = Ticket(f"T{n}", owner, want, waiter, self._now, n)
            view = self._ticket_view(t)
        return view

    def _find(self, kind: str, id: str, live: dict, decode, name: str):
        if id in live:
            return live[id]
        data = self._store.get(kind, id)
        if data is None:
            raise Refused(f"There is no {name} {id}. An ended one is kept for 24 hours.")
        return decode(json.loads(data))

    def _find_loan(self, id: str) -> Loan:
        return self._find("loans", id, self._loans, _loan, "loan")

    def _find_ticket(self, id: str) -> Ticket:
        return self._find("tickets", id, self._tickets, _ticket, "request")

    def ticket(self, ticket_id: str) -> TicketView:
        with self._lock:
            self._advance()
            return self._ticket_view(self._find_ticket(ticket_id))

    def cancel(self, ticket_id: str) -> None:
        with self._change():
            t = self._find_ticket(ticket_id)
            if t.id in self._tickets:
                self._close(t, "Cancelled.")
            elif t.loan in self._loans:         # lent just as the caller gave up, so nobody knows of it
                self._end(self._loans[t.loan], "Cancelled.")

    # ---- loans ----

    def loan(self, loan_id: str) -> LoanView:
        with self._lock:
            self._advance()
            return self._loan_view(self._find_loan(loan_id))

    def _mine(self, loan_id: str, owner: Owner) -> Loan:
        loan = self._find_loan(loan_id)
        if not same_session(loan.owner, owner):
            raise Refused(f"Loan {loan_id} belongs to another session, of {loan.owner.project}.")
        return loan

    def _live(self, loan_id: str, owner: Owner) -> Loan:
        loan = self._mine(loan_id, owner)
        if loan.ended:
            raise Refused(f"Loan {loan_id} has ended: {loan.ended}")
        return loan

    def renew(self, loan_id: str, owner: Owner, minutes: int | None) -> LoanView:
        self._came_back(owner)
        with self._change():
            loan = self._live(loan_id, owner)
            if minutes is not None and minutes < 1:
                raise Refused("Renew for at least 1 minute.")
            # Any emulator that comes back makes room for another, so everyone who waits for an emulator counts.
            mine = [self._phones[i].d for i in loan.phones]
            real = mine[0].kind == "real"
            waiting = [t for t in self._line() if t.want.real == real and (not real or any(_suits(t.want, t.owner.project, d) for d in mine))]
            if waiting:
                if loan.renewed >= RENEWALS:
                    who = ", ".join(f"{t.owner.project} (for {_min(self._now - t.asked_at)})" for t in waiting[:3])
                    who += f" and {len(waiting) - 3} more" if len(waiting) > 3 else ""
                    raise Refused(f"Not renewed: it was renewed {RENEWALS} times while others waited. Waiting now: {who}. "
                                  f"You have {_min(loan.due - self._now)} left. Return it, then ask again.")
                loan.renewed += 1
            longest = self._settings.loan_minutes
            loan.due = max(loan.due, self._now + min(minutes or longest, longest) * 60)
            view = self._loan_view(loan)
        return view

    def progress(self, loan_id: str) -> None:
        with self._change():
            loan = self._find_loan(loan_id)
            if not loan.ended and loan.priority <= Priority.RELEASE:
                loan.due = max(loan.due, self._now + PROGRESS_S)

    def reset_loan(self, loan_id: str, owner: Owner, clean: bool = False) -> None:
        """clean: also the phones of a kept pair, which otherwise go back to their project's saved state."""
        self._came_back(owner)
        with self._change():
            for i in self._live(loan_id, owner).phones:
                if self._phones[i].state == LENT:
                    self._reset(self._phones[i], clean)

    def saved(self, phone_id: str, kept: str) -> None:
        with self._change():
            p = self._phones[phone_id]
            if p.state == LENT and p.runtime:
                p.runtime = replace(p.runtime, kept=kept)

    def give_back(self, loan_id: str, owner: Owner) -> None:
        self._came_back(owner)
        with self._change():
            loan = self._mine(loan_id, owner)
            if not loan.ended:                  # returning twice does no harm
                self._end(loan, "Returned.")

    def give_back_mine(self, owner: Owner) -> int:
        """How many loans ended."""
        self._came_back(owner)
        with self._change():
            mine = [x for x in self._loans.values() if same_session(x.owner, owner)]
            for loan in mine:
                self._end(loan, "Returned.")
        return len(mine)

    def set_quiet(self, on: bool) -> None:
        with self._change():
            self._meta["quiet"] = bool(on)

    # ---- the line ----

    def _line(self) -> list[Ticket]:
        holds = defaultdict(int)
        for loan in self._loans.values():
            holds[loan.owner.project] += len(loan.phones)

        def key(t: Ticket):
            if t.pinned is not None:
                return 0, t.pinned, 0, 0, t.n
            aged = t.want.priority == Priority.NORMAL and self._now - t.asked_at >= AGED_S
            return 1, Priority.RELEASE if aged else t.want.priority, holds[t.owner.project], t.asked_at, t.n
        return sorted(self._tickets.values(), key=key)

    def tick(self, room: Room, session_alive: Callable[[Owner], bool], waiter_alive: Callable[[ProcessId], bool]) -> list[Action]:
        with self._lock:
            owners = {x.owner for x in (*self._loans.values(), *self._tickets.values())}
            waiters = {t.waiter for t in self._tickets.values()}
        # These look at processes and files, so they run outside the lock.
        dead = {o for o in owners if not session_alive(o)}
        gone = {w for w in waiters if not waiter_alive(w)}
        with self._lock:
            with self._change():
                self._room = room
                for t in list(self._tickets.values()):
                    if t.waiter in gone or t.owner in dead:
                        self._close(t, "The session has ended." if t.owner in dead else "The command that was waiting has gone.")
                for loan in list(self._loans.values()):
                    if loan.owner in dead:
                        self._end(loan, "The session has ended or was archived.")
                    elif self._now >= loan.due:
                        self._end(loan, "Its time ran out.")
                self._cool_off()
                self._drop_extras()
                self._plan()
                self._stop_idle()
                for p in self._phones.values():
                    if p.slow and p.state != STARTING and room.free_gb >= self._settings.gb_free:
                        p.slow = False
            # Only now is it on disk. Unfinished actions from before a crash are not in _issued either, so they go out again.
            busy = [p for p in self._phones.values() if p.job]
            actions = [Action(p.job, p.d.id, p.token, p.slow and p.job == "start", p.clean and p.job == "reset") for p in busy if p.token not in self._issued]
            self._issued = {p.token for p in busy}
        return actions

    def _cool_off(self) -> None:
        for p in self._phones.values():
            if p.state == OUT and not p.job and self._now >= p.retry_at:
                if p.up:                        # it could not be stopped: try that again first
                    self._job(p, "stop")
                    p.retry_at = self._now + self._cool(p)
                else:
                    self._state(p, OFF)

    def _emulators(self) -> list[Phone]:
        return [p for p in self._phones.values() if p.up]

    def _idle(self, taken=()) -> list[Phone]:
        """Emulators that can be stopped now: nobody has them, and the service is not busy with them."""
        return [p for p in self._emulators() if p.d.id not in taken and not p.loan and
                (p.state in (READY, HELD) or p.state == RESETTING and p.job == "reset" and p.token not in self._issued)]

    def _wanted(self, p: Phone) -> bool:
        return any(_suits(t.want, t.owner.project, p.d) for t in self._tickets.values())

    def _drop_extras(self) -> None:
        for i in self._retired:
            if self._phones[i].state in (READY, HELD):
                self._stop(self._phones[i], "no longer in the settings")
        serving = [p for p in self._emulators() if p.state != OUT and p.job != "stop"]
        over = len(serving) - limits.ours_allowed(self._settings, self._room, self._meta["quiet"])
        if over <= 0:
            return
        # A phone just started for someone who waits is still lent once, unless the PC must be quiet. Otherwise it
        # could be stopped before anyone had it, again and again.
        idle = [p for p in self._idle() if self._meta["quiet"] or not (p.fresh and self._wanted(p))]
        for p in sorted(idle, key=lambda p: (p.state == HELD, self._wanted(p), p.since))[:over]:
            self._stop(p, "the extra phones are not allowed now")

    def _fits(self, d: PhoneDef, after_stops: bool = False) -> bool:
        """after_stops: whether it would fit once every stop and reset that is under way has finished."""
        def gb(phones):
            return sum(limits.gb(self._settings, p.d.android, p.d.screen) for p in phones)

        up, room = self._emulators(), self._room
        starting = [p for p in up if p.job == "start"]
        if after_stops:
            stopping = [p for p in up if p.job == "stop"]
            room = replace(room, free_gb=room.free_gb + gb(stopping))
            up = [p for p in up if p.job != "stop"]
        else:
            starting += [p for p in up if p.job == "reset"]     # about to give its memory back and take it again
        return limits.fits(self._settings, room, self._meta["quiet"], d.android, len(up), gb(starting), d.screen)

    def _plan(self) -> None:
        taken: set[str] = set()                 # phones an earlier request in the line has claimed
        full = False                            # an earlier request waits for room, so nobody behind it may use any
        line, first = self._line(), {}
        for t in line:
            first.setdefault(t.want.real, t)
        later = [t for t in line if t.stuck is not None and self._now - t.stuck >= STUCK_S]
        line = [t for t in line if t not in later]
        while line or later:
            loans = len(self._loans)
            full = self._serve((line or later).pop(0), taken, full)
            if len(self._loans) > loans:        # its project now holds more phones
                order = {t.id: n for n, t in enumerate(self._line())}
                line.sort(key=lambda t: order[t.id])
        for t in first.values():
            if t.want.count > 1 and t.pinned is None and t.id in self._tickets:
                t.pinned = self._now
        for p in self._phones.values():
            if p.state == HELD and p.d.id not in taken:
                self._state(p, READY)

    def _available(self, android: int, taken: set[str]) -> int:
        """Phones that nobody has and that may run now: those that are up, and those there is still room for."""
        up = self._emulators()
        idle = [p for p in up if not p.loan and p.state != OUT and p.job != "stop" and p.d.id not in taken]
        unused = sum(limits.gb(self._settings, p.d.android, p.d.screen) for p in up if p.job in ("start", "reset"))
        more, each = 0, limits.gb(self._settings, android)
        while limits.fits(self._settings, self._room, self._meta["quiet"], android, len(up) + more, unused + more * each):
            more += 1
        return len(idle) + more

    def _parts(self, t: Ticket, count: int) -> list[tuple[Want, int]]:
        """Which phones, and how many of each. A kept pair comes first, and only with four phones two clean ones after it."""
        want = t.want
        if not want.kept or count == 2:
            return [(want, count)]
        d = next(p.d for i, p in self._phones.items() if i not in self._retired and _suits(want, t.owner.project, p.d))
        return [(want, 2), (replace(want, kept="", android=d.android, screen=d.screen), count - 2)]

    def _pool(self, t: Ticket, want: Want, taken: set[str]) -> list[Phone]:
        default = self._settings.default_android
        pool = [p for i, p in self._phones.items() if i not in taken and i not in self._retired and _suits(want, t.owner.project, p.d)]
        return sorted(pool, key=lambda p: (p.held != t.id, want.android is None and p.d.android != default, p.d.slot))

    def _startable(self, t: Ticket, want: Want, pool: list[Phone]) -> list[Phone]:
        off, default = [p for p in pool if p.state == OFF], self._settings.default_android
        if want.android is None and not want.real and not want.kept:
            usable = any(p.d.android == default and p.state != OUT and _suits(want, t.owner.project, p.d) for p in self._phones.values())
            off = [p for p in off if p.d.android == default or not usable]
        return off

    def _serve(self, t: Ticket, taken: set[str], full: bool) -> bool:
        """Lends to this request, or claims what it waits for. Returns whether this one, or an earlier one, waits for room."""
        want = t.want
        if want.count == 4 and t.give != 2 and not (t.give is None and full):
            parts = [(self._pool(t, w, taken), n) for w, n in self._parts(t, 4)]
            enough = t.give or self._available(self._parts(t, 4)[-1][0].android or self._settings.default_android, taken) >= FOUR_NEEDS
            t.give = 4 if enough and all(sum(not p.loan and p.state != OUT for p in pool) >= n for pool, n in parts) else 2
        ready, coming, off, short = [], [], [], 0
        for w, n in self._parts(t, _size(t)):
            pool = self._pool(t, w, taken)
            here = [p for p in pool if p.state in (READY, HELD)][:n]
            if w.kept and len({p.runtime and p.runtime.kept for p in here}) > 1:
                for p in here:                  # one from the saved state and one not: of no use together, so both start clean
                    self._reset(p, clean=True)
                here = []
            # Someone who named no version gets any that is on its way already. A new one is the default version.
            soon = [p for p in pool if not p.loan and p.job in ("start", "reset")][:n - len(here)]
            off += self._startable(t, w, pool)[:n - len(here) - len(soon)]
            here.sort(key=lambda p: p.d.slot)       # the first phone of a kept pair is always the first of the loan
            ready, coming, short = ready + here, coming + soon, short + n - len(here)
        if not short:
            self._lend(t, ready)
            return full
        for p in ready:
            self._state(p, HELD)
            p.held = t.id
        taken.update(p.d.id for p in ready + coming)
        for p in off:
            if want.real or not full and self._fits(p.d):
                self._start(p, slow=False)
            elif not full and not any(x.state != OUT for x in self._emulators()):
                self._start(p, slow=True)       # the first phone is never refused
            else:
                if not full:
                    self._make_room(p, taken)
                    if t.give == 4 and not self._fits(p.d, after_stops=True):       # the room has gone since
                        t.give = 2
                        taken.difference_update(p.d.id for p in ready + coming)
                        return self._serve(t, taken, full)
                full = True
                break
            coming.append(p)
            taken.add(p.d.id)
        mine = {p.d.id for p in ready + coming}
        others = any(p.state not in (OFF, OUT) and (p.d.kind == "real") == want.real for i, p in self._phones.items() if i not in mine)
        t.stuck = None if not ready or coming or others else self._now if t.stuck is None else t.stuck
        return full

    def _make_room(self, want: Phone, taken: set[str]) -> None:
        # Even when this is not enough: otherwise later requests keep those phones busy, and this one never gets its turn.
        idle = sorted(self._idle(taken), key=lambda p: (self._wanted(p), p.since))
        while idle and not self._fits(want.d, after_stops=True):
            self._stop(idle.pop(0), f"making room for Android {want.d.android}")

    def _stop_idle(self) -> None:
        for p in self._phones.values():
            if p.state == READY and self._now - p.since >= self._settings.idle_stop_s:
                self._stop(p, "nobody used it")

    # ---- reports ----

    def _reported(self, phone_id: str, token: int, *jobs: str) -> Phone | None:
        p = self._phones.get(phone_id)
        return p if p and p.job in jobs and p.token == token else None

    def started(self, phone_id: str, token: int, runtime: Runtime) -> None:
        with self._change():
            p = self._reported(phone_id, token, "start", "reset")
            if not p:
                return
            if p.d.android not in self._meta.get("worked", []):
                self._meta["worked"] = [*self._meta.get("worked", []), p.d.android]
            self._log("boot" if p.job == "start" else "reset", phone=p.d.id, android=p.d.android, loan=p.loan, seconds=self._now - p.job_at)
            if p.job == "reset":
                p.fails = 0                     # it was used, came back and is clean again
            p.job, p.runtime = None, runtime
            if p.again:
                self._reset(p)
            else:
                self._state(p, LENT if p.loan else READY)

    def failed(self, phone_id: str, token: int, reason: str) -> None:
        with self._change():
            p = self._reported(phone_id, token, "start", "reset", "stop")
            if not p:
                return
            if p.job != "stop":
                self._out(p, reason)
                return
            self._log("stop failed", phone=p.d.id, note=reason)
            if p.state != OUT:
                self._out(p, reason)
            p.job = None                        # tried again after the cool-off

    def stopped(self, phone_id: str, token: int) -> None:
        with self._change():
            p = self._reported(phone_id, token, "stop")
            if not p:
                return
            p.job, p.runtime, p.up, p.slow = None, None, False, False
            if p.state != OUT:
                p.fails = 0
                self._state(p, OFF)

    def failing(self, ticket_id: str) -> tuple[str, bool]:
        """Why the last phone that suits this request did not start, and whether waiting is useless: none that suits is up or
        starting, two have failed, and no phone with this Android has ever started here. A real phone may just be unplugged."""
        with self._lock:
            t = self._tickets.get(ticket_id)
            if t is None or t.ended or t.loan:
                return "", False
            mine = [p for p in self._phones.values() if _suits(t.want, t.owner.project, p.d)]
            out = [p for p in mine if p.state == OUT]
            if not out:
                return "", False
            last = max(out, key=lambda p: p.since)
            worked = self._meta.get("worked", [])
            hopeless = (not t.want.real and len(out) >= 2 and all(p.state in (OUT, OFF) for p in mine)
                        and not any(p.d.android in worked for p in mine))
            return last.note, hopeless

    def lost(self, phone_id: str, reason: str) -> None:
        with self._change():
            p = self._phones.get(phone_id)
            # During a start or a reset the process comes and goes, and the backend reports that itself.
            if p and p.state in (READY, HELD, LENT):
                self._out(p, reason)

    def recover(self, running: dict[str, Runtime]) -> None:
        """Matches what runs to what the disk says. A phone is the same one only with the same process and serial."""
        with self._change():
            self._issued = set()
            for i, p in self._phones.items():
                now, emulator = running.get(i), p.d.kind == "emulator"
                same = now is not None and p.runtime is not None and (now.process, now.serial) == (p.runtime.process, p.runtime.serial)
                if p.state in (READY, HELD, LENT):
                    if same:                    # what runs can't say which state it came from
                        p.runtime = replace(now, kept=p.runtime.kept)
                        continue
                    p.runtime = now
                    loan, p.loan, p.up = self._loans.get(p.loan), None, bool(now) and emulator
                    if now:                     # not the process we knew, so perhaps not clean
                        self._reset(p)
                    else:                       # the PC restarted, or it was unplugged: nothing is known to be wrong with it
                        self._state(p, OFF)
                    if loan:
                        self._end(loan, f"The fleet failed, not your app. {p.d.name} was gone when the manager came back. Borrow again.")
                elif p.state == STARTING and now and emulator:
                    p.runtime = now             # a second start of the same phone would fail
                    self._reset(p)
                elif p.state == RESETTING:
                    p.runtime = now
                elif p.state == OUT and emulator:
                    p.runtime, p.up = now, bool(now)
                    if now and not p.job:
                        self._job(p, "stop")
                elif p.state == OFF and now and emulator:
                    p.runtime, p.up = now, True
                    self._stop(p, "it ran without the manager knowing")
            for t in list(self._tickets.values()):
                if why := self._never(t.owner, t.want):         # the settings changed
                    self._close(t, why)

    # ---- what others see ----

    def runtime(self, phone_id: str) -> Runtime | None:
        """Not in the contract: a phone's process, which the backends need and PhoneView leaves out."""
        with self._lock:
            p = self._phones.get(phone_id)
            return p.runtime if p else None

    def defs(self) -> list[PhoneDef]:
        """Not in the contract: also the phones that left the settings but may still run. Look for all of these before recover()."""
        with self._lock:
            return [p.d for p in self._phones.values()]

    def view(self) -> FleetView:
        with self._lock:
            self._advance()
            line, estimates = self._line(), self._estimates()
            return FleetView(tuple(map(self._phone_view, self._phones.values())), tuple(map(self._loan_view, self._loans.values())),
                             tuple(self._ticket_view(t, n, estimates) for n, t in enumerate(line, 1)), self._meta["quiet"])

    def _phone_view(self, p: Phone) -> PhoneView:
        r = p.runtime
        slow = "slow: the PC had no room for it, and it was started anyway because it was the first" if p.slow else ""
        return PhoneView(p.d.id, p.d.kind, p.d.android, p.d.screen, p.state, r and r.serial, r and r.adb_server_port, p.loan, p.note or slow,
                         r.kept if r else "")

    def _loan_view(self, x: Loan) -> LoanView:
        phones = tuple(self._phone_view(self._phones[i]) for i in x.phones if i in self._phones)
        if x.ended:         # the phone may be someone else's by now: no serial, so nobody uses it by mistake
            phones = tuple(replace(p, serial=None, adb_server_port=None, loan_id=None, note="") for p in phones)
        shift = self._wall - self._now
        return LoanView(x.id, x.owner, phones, x.why, x.priority, x.lent_at + shift, x.due + shift,
                        not x.ended and x.due - self._now <= WARN_S, x.ended, x.restarts)

    def _ticket_view(self, t: Ticket, place: int = 0, estimates: dict | None = None) -> TicketView:
        if t.id in self._tickets and not place:
            place, estimates = [x.id for x in self._line()].index(t.id) + 1, self._estimates()
        return TicketView(t.id, t.owner, t.want, t.asked_at + self._wall - self._now, place, estimates[t.id] if estimates else None,
                          self._loan_view(self._find_loan(t.loan)) if t.loan else None, t.ended)

    def _usual(self, what: str, android: int | None = None) -> float | None:
        if (what, android) not in self._usuals:
            past = self._past[what, android] or self._past[what]
            self._usuals[what, android] = median(past) if past else None
        return self._usuals[what, android]

    def _estimates(self) -> dict[str, float | None]:
        """Plays the line forward with the usual times. A slot is [seconds until it is free, the phone in it or None]."""
        if not self._tickets:
            return {}
        usual_loan, slots = self._usual("loan"), []

        def add(*times):
            return None if None in times else sum(times)

        def left(usual, since):
            return None if usual is None else max(usual - (self._now - since), 0)

        for i, p in self._phones.items():
            boot, reset = self._usual("boot", p.d.android), self._usual("reset", p.d.android)
            if i in self._retired or p.state == OUT or p.state == OFF and p.d.kind == "emulator":
                continue
            if p.state == OFF:
                slots.append([boot, p.d])
            elif p.loan:
                loan = self._loans[p.loan]
                rest = left(usual_loan, loan.lent_at)
                slots.append([None if rest is None else add(min(rest, max(loan.due - self._now, 0)), reset), p.d])
            elif p.job == "stop":
                slots.append([0, p.d if p.d.kind == "real" else None])
            else:
                slots.append([left(boot if p.job == "start" else reset, p.job_at) if p.job else 0, p.d])
        up = len(self._emulators())
        spare = limits.most_now(self._settings, self._meta["quiet"]) - self._room.unmanaged_emulators - up
        slots += [[0, None] for _ in range(max(spare, 0 if up else 1))]
        out = {}
        for t in self._line():
            android, options = t.want.android or self._settings.default_android, []
            boot = self._usual("boot", android)
            for slot in slots:
                free, d = slot
                if d and _suits(t.want, t.owner.project, d):
                    options.append((free, slot, d))
                elif not t.want.real and not (d and d.kind == "real"):
                    options.append((add(free, boot), slot, None))
            known = sorted((o for o in options if o[0] is not None), key=lambda o: o[0])[:_size(t)]
            out[t.id] = known[-1][0] if len(known) == _size(t) else None
            for _, slot, d in known:
                d = d or next((p.d for p in self._phones.values() if p.d.android == android and _suits(t.want, t.owner.project, p.d)), None)
                slot[:] = [add(out[t.id], usual_loan, self._usual("reset", android)), d]
        return out
