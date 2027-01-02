"""The service with a made-up engine and made-up phones, over real loopback connections. The fakes here also serve
test_client.py and test_cli.py.

Each "Fault:" comment names the change that was made once to see the test fail."""
from __future__ import annotations

import dataclasses
import io
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from phonefleet import service as service_module
from phonefleet.contracts import (Action, FleetError, FleetView, LoanView, Owner, PhoneDef, PhoneState, PhoneView, ProcessId,
                                  Refused, Runtime, TicketView, Want)
from phonefleet.service import MAX_REQUEST, PROTOCOL, STATE_FILE, Lock, Parts, Service

ME = ProcessId(os.getpid(), 7)
OWNER = Owner("Cedar", "session-1", ProcessId(100, 1))
OTHER = Owner("Birch", "session-2", ProcessId(200, 2))
WAITER = ProcessId(300, 3)
SERIAL = "MADEUP123"            # of the made-up real phone
S = PhoneState

logging.getLogger("phonefleet").addHandler(logging.NullHandler())
logging.getLogger("phonefleet").propagate = False


def until(condition, seconds: float = 15.0):
    """Waits for something another thread does. Long, because this PC is often busy; a pass does not take that long."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = condition()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError("it did not happen in time")


class FakeEngine:
    """Just enough of the line: a request gets any phone that is ready, and a returned phone is reset."""

    def __init__(self, phones):
        self.lock = threading.RLock()
        self.phones = {p.id: PhoneView(p.id, p.kind, p.android, p.screen, S.OFF, None, None, None, "") for p in phones}
        self.loans, self.tickets, self.todo = {}, {}, []
        self.token = 0
        self.lending = True
        self.estimate = 120.0
        self.quiet = False
        self.calls, self.rooms, self.recovered = [], [], None
        self.tick_error = None
        self.why_not = ("", False)

    def put(self, phone_id, **changes):
        self.phones[phone_id] = dataclasses.replace(self.phones[phone_id], **changes)

    def act(self, kind, phone_id, state):
        self.token += 1
        self.put(phone_id, state=state)
        self.todo.append(Action(kind, phone_id, self.token))

    def recover(self, running):
        self.recovered = running
        for phone_id, runtime in running.items():
            self.put(phone_id, state=S.READY, serial=runtime.serial, adb_server_port=runtime.adb_server_port)

    def ask(self, owner, want, waiter):
        with self.lock:
            if want.why == "refuse":
                raise Refused("You hold a phone already.")
            ticket = TicketView(f"T{len(self.tickets) + 1}", owner, want, 0.0, 1, self.estimate, None, None)
            self.tickets[ticket.id] = ticket
            return ticket

    def failing(self, ticket_id):
        return self.why_not

    def ticket(self, ticket_id):
        with self.lock:
            ticket = self.tickets[ticket_id]
            return dataclasses.replace(ticket, loan=self.loan(ticket.loan.id)) if ticket.loan else ticket

    def cancel(self, ticket_id):
        with self.lock:
            self.calls.append(("cancel", ticket_id))
            self.tickets[ticket_id] = dataclasses.replace(self.tickets[ticket_id], ended="Cancelled.")

    def loan(self, loan_id):
        with self.lock:
            if loan_id not in self.loans:
                raise Refused(f"There is no loan {loan_id}.")
            loan = self.loans[loan_id]
            return dataclasses.replace(loan, phones=tuple(self.phones[p.id] for p in loan.phones))

    def change(self, loan_id, **changes):
        with self.lock:
            self.loans[loan_id] = dataclasses.replace(self.loans[loan_id], **changes)

    def end(self, loan_id, reason):
        with self.lock:
            self.change(loan_id, ended=reason)
            for phone in self.loans[loan_id].phones:
                self.put(phone.id, loan_id=None)
                if self.phones[phone.id].state == S.LENT:
                    self.act("reset", phone.id, S.RESETTING)

    def renew(self, loan_id, owner, minutes):
        with self.lock:
            if minutes == 99:
                raise Refused("Birch waits for this phone.")
            self.change(loan_id, due_at=self.loans[loan_id].due_at + 60 * (minutes or 30))
            return self.loan(loan_id)

    def progress(self, loan_id):
        self.calls.append(("progress", loan_id))

    def reset_loan(self, loan_id, owner):
        with self.lock:
            for phone in self.loan(loan_id).phones:
                self.act("reset", phone.id, S.RESETTING)

    def give_back(self, loan_id, owner):
        with self.lock:
            self.loan(loan_id)
            self.calls.append(("give_back", loan_id))
            self.end(loan_id, "Returned.")

    def give_back_mine(self, owner):
        with self.lock:
            mine = [i for i, loan in self.loans.items() if loan.owner.session == owner.session and not loan.ended]
            for i in mine:
                self.end(i, "Returned.")
            return len(mine)

    def set_quiet(self, on):
        self.quiet = on

    def view(self):
        with self.lock:
            return FleetView(tuple(self.phones.values()), tuple(self.loan(i) for i, l in self.loans.items() if not l.ended),
                             tuple(t for t in self.tickets.values() if not t.loan and not t.ended), self.quiet)

    def tick(self, room, session_alive, waiter_alive):
        with self.lock:
            self.rooms.append(room)
            if self.tick_error:
                raise self.tick_error
            for loan in list(self.loans.values()):
                if not loan.ended and not session_alive(loan.owner):
                    self.end(loan.id, "The session has ended.")
            for ticket in self.view().line if self.lending else ():
                ready = [p.id for p in self.phones.values() if p.state == S.READY][:ticket.want.count]
                if len(ready) == ticket.want.count:
                    loan_id = f"L{len(self.loans) + 1}"
                    for i in ready:
                        self.put(i, state=S.LENT, loan_id=loan_id)
                    self.loans[loan_id] = LoanView(loan_id, ticket.owner, tuple(self.phones[i] for i in ready), ticket.want.why,
                                                   ticket.want.priority, time.time(), time.time() + 1800, False, None)
                    self.tickets[ticket.id] = dataclasses.replace(ticket, loan=self.loans[loan_id], place=0)
                else:
                    for phone in [p.id for p in self.phones.values() if p.state == S.OFF]:
                        self.act("start", phone, S.STARTING)
            actions, self.todo = self.todo, []
            return actions

    def started(self, phone_id, token, runtime):
        with self.lock:
            self.calls.append(("started", phone_id, token))
            self.put(phone_id, state=S.LENT if self.phones[phone_id].loan_id else S.READY, serial=runtime.serial,
                     adb_server_port=runtime.adb_server_port)

    def failed(self, phone_id, token, reason):
        with self.lock:
            self.calls.append(("failed", phone_id, token, reason))
            self.put(phone_id, state=S.OUT_OF_USE, note=reason)

    def stopped(self, phone_id, token):
        with self.lock:
            self.calls.append(("stopped", phone_id, token))
            self.put(phone_id, state=S.OFF, serial=None)

    def lost(self, phone_id, reason):
        with self.lock:
            self.calls.append(("lost", phone_id, reason))
            loan_id = self.phones[phone_id].loan_id
            self.put(phone_id, state=S.OUT_OF_USE, note=reason, loan_id=None)
            if loan_id:
                self.end(loan_id, reason)

    def called(self, name):
        return [c for c in self.calls if c[0] == name]


class FakeBackend:
    def __init__(self):
        self.calls, self.dead, self.already = [], set(), {}
        self.error = self.alive_error = None
        self.hold: threading.Event | None = None        # start and reset wait for it
        self.port = 5586

    def _run(self, kind, phone):
        self.calls.append((kind, phone.id))
        if self.hold:
            self.hold.wait(20)
        if self.error:
            raise self.error
        self.port += 2
        return Runtime(f"emulator-{self.port}", 5237, self.port, ProcessId(self.port, 1))

    def start(self, phone, slow):
        return self._run("start", phone)

    def reset(self, phone, runtime):
        return self._run("reset", phone)

    def stop(self, phone, runtime):
        self.calls.append(("stop", phone.id))

    def running(self, phones):
        return self.already

    def alive(self, phone, runtime):
        if self.alive_error:
            raise self.alive_error
        return phone.id not in self.dead

    def save_logs(self, phone, runtime, folder):
        self.calls.append(("save_logs", phone.id))
        Path(folder, "logcat.txt").write_text("log")


class FakeRealPhone(FakeBackend):
    unfit = ""

    def _run(self, kind, phone):
        super()._run(kind, phone)
        return Runtime(SERIAL, 5238)

    def note(self, phone):
        return "other apps changed: gone: a.b"

    def why_unfit(self, phone):
        return self.unfit


class Fleet:
    """A service that runs in this process, in a folder of its own."""

    def __init__(self, test: unittest.TestCase, phones: int = 1, start: bool = True, real: bool = False, defs=None, **parts):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        test.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        (self.home / "config.toml").write_text("")        # set up, with every default
        patch = mock.patch.dict(os.environ, {"PHONE_FLEET_HOME": folder.name})
        patch.start()
        test.addCleanup(patch.stop)
        self.defs = defs or [PhoneDef(f"p{n}", "emulator", 12, "small", n, f"fleet_a12_small_{n}") for n in range(1, phones + 1)]
        if real:
            self.defs = [PhoneDef("real_old", "real", 13, "normal", 1, "old", ("Cedar",))]
            parts = {"names": {SERIAL: "old"}, "lending": lambda phone, project:
                     (("com.example.test",), "") if project == "Cedar" else ((), f"{project} may not borrow old."), **parts}
        self.engine, self.backend = FakeEngine(self.defs), FakeRealPhone() if real else FakeBackend()
        self.sessions_gone, self.gone, self.adb_server = set(), set(), ProcessId(50, 1)
        self.parts = Parts(**{**dict(
            engine=self.engine, backends={"real" if real else "emulator": self.backend}, phones=self.defs, me=ME,
            free_gb=lambda: 40.0, cpu=lambda: 10.0,
            session_alive=lambda owner: owner.session not in self.sessions_gone, process_alive=lambda p: p not in self.gone,
            adb_env=lambda phone, serial: {"ANDROID_SERIAL": serial, "ANDROID_ADB_SERVER_PORT": "5237"},
            adb_server=lambda phone: self.adb_server, sdk=r"C:\sdk"), **parts})
        self.service = Service(self.home, self.parts, tick_s=0.02, alive_s=1000, retry_s=0.01, read_s=5)
        if start:
            self.start()
            test.addCleanup(self.stop)

    def start(self):
        self.lock = Lock(self.home / service_module.LOCK_FILE)
        assert self.lock.acquire()
        self.service.start()

        def run():
            self.service.run()
            self.lock.release()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def stop(self):
        if self.backend.hold:
            self.backend.hold.set()
        self.service._stopping.set()
        self.service._wake.set()
        self.thread.join(20)

    def send(self, do, secret=None, version=PROTOCOL, raw=None, **args):
        state = json.loads((self.home / STATE_FILE).read_text())
        with socket.create_connection(("127.0.0.1", state["port"]), timeout=20) as conn:
            conn.sendall(raw or json.dumps({"version": version, "secret": secret or state["secret"], "do": do,
                                            "args": service_module.plain(args)}).encode() + b"\n")
            with conn.makefile("rb") as answer:
                return json.loads(answer.readline())

    def lend(self, owner=OWNER, **want) -> dict:
        ticket = self.send("ask", owner=owner, want=Want(**want), waiter=WAITER)["result"]["id"]
        return until(lambda: self.send("ticket", ticket=ticket)["result"]["loan"])

    def some_ticks(self):
        ticks = len(self.engine.rooms)
        until(lambda: len(self.engine.rooms) > ticks + 3)


class Requests(unittest.TestCase):
    def setUp(self):
        self.fleet = Fleet(self)

    def test_borrow_and_return(self):
        loan = self.fleet.lend(why="a test")
        self.assertEqual(loan["phones"][0]["serial"], "emulator-5588")
        self.assertEqual(loan["phones"][0]["env"]["ANDROID_SERIAL"], "emulator-5588")
        self.assertEqual(self.fleet.send("return", loan=loan["id"], owner=OWNER)["result"], {"returned": 1})
        until(lambda: ("reset", "p1") in self.fleet.backend.calls)

    def test_wrong_secret(self):
        # Fault: the comparison in _answer always true.
        for do in ("view", "shutdown", "ping"):
            answer = self.fleet.send(do, secret="0" * 64)
            self.assertEqual((answer["ok"], answer.get("kind")), (False, "secret"))
            self.assertNotIn(self.fleet.service.secret, json.dumps(answer))
        self.assertFalse(self.fleet.service._stopping.is_set())

    def test_other_version_says_what_to_do_and_can_still_stop_it(self):
        # Fault: the version check removed.
        answer = self.fleet.send("view", version=PROTOCOL + 1)
        self.assertEqual(answer.get("kind"), "version")
        self.assertIn("phone stop-service", answer["error"])
        self.assertTrue(self.fleet.send("shutdown", version=PROTOCOL + 1)["ok"])

    def test_oversized_request(self):
        # Fault: the size check in read_line removed.
        big = self.fleet.send("view", padding="x" * MAX_REQUEST)
        self.assertFalse(big["ok"])
        self.assertIn("over 64 KB", big["error"])
        self.assertTrue(self.fleet.send("ping")["ok"])

    def test_broken_requests_do_not_stop_it(self):
        for raw in (b"\n", b"[]\n", b"{\n", b"\xff\xfe\n", b'{"secret": 1, "do": "view"}\n', b"[" * 50000 + b"\n"):
            self.assertFalse(self.fleet.send("", raw=raw)["ok"], raw[:20])
        self.assertIn("does not know", self.fleet.send("nonsense")["error"])
        self.assertFalse(self.fleet.send("view", wrong=1)["ok"])
        self.assertTrue(self.fleet.send("ping")["ok"])

    def test_a_slow_client_blocks_nobody(self):
        # Fault: _accept calling _serve itself instead of on a thread.
        stuck = [socket.create_connection(("127.0.0.1", self.fleet.service.port)) for _ in range(5)]
        for conn in stuck:
            self.addCleanup(conn.close)
            conn.sendall(b'{"secret"')
        began = time.monotonic()
        self.assertTrue(self.fleet.send("ping")["ok"])
        self.assertLess(time.monotonic() - began, 4)        # they are cut off after 5 seconds each

    def test_a_dripping_client_is_cut_off(self):
        # Fault: a time limit for each recv instead of for the whole request.
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        stop = threading.Event()

        def drip():
            for _ in range(200):
                if stop.wait(0.05):
                    return
                ours.sendall(b"x")
        thread = threading.Thread(target=drip, daemon=True)
        thread.start()
        try:
            with self.assertRaises(TimeoutError):
                service_module.read_line(theirs, 100, time.monotonic() + 0.4)
        finally:
            stop.set()
            thread.join()

    def test_two_clients_at_once(self):
        # Fault: the same as for the slow client.
        meet = threading.Barrier(2, timeout=10)
        real = self.fleet.service.do_view

        def view():
            meet.wait()             # passes only when both requests are inside at the same time
            return real()
        self.fleet.service.do_view = view
        answers = []
        threads = [threading.Thread(target=lambda: answers.append(self.fleet.send("view"))) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual([a["ok"] for a in answers], [True, True])

    def test_refusals_and_failures_are_told_apart(self):
        self.assertEqual(self.fleet.send("ask", owner=OWNER, want=Want(why="refuse"), waiter=WAITER)["kind"], "refused")
        self.fleet.engine.set_quiet = mock.Mock(side_effect=FleetError("disk full"))
        self.assertEqual(self.fleet.send("quiet", on=True), {"ok": False, "kind": "failed", "error": "disk full"})
        self.fleet.engine.set_quiet = mock.Mock(side_effect=ZeroDivisionError("oops"))
        self.assertEqual(self.fleet.send("quiet", on=True)["kind"], "failed")

    def test_another_sessions_loan(self):
        # Fault: the session comparison in _own_loan removed.
        loan = self.fleet.lend()
        answer = self.fleet.send("loan", loan=loan["id"], owner=OTHER)
        self.assertEqual(answer.get("kind"), "refused")
        self.assertIn("Cedar", answer["error"])

    def test_a_session_with_a_new_id_returns_its_own_loan(self):
        """/clear gives a desktop session a new id, and it keeps its file. Planted fault: comparing only `session`."""
        old, new, other = (Owner("Cedar", s, ProcessId(100, 1), f) for s, f in (("a", "one.json"), ("b", "one.json"), ("c", "two.json")))
        loan = self.fleet.lend(owner=old)["id"]
        self.assertEqual(self.fleet.send("loan", loan=loan, owner=other)["kind"], "refused")
        self.assertTrue(self.fleet.send("loan", loan=loan, owner=new)["ok"])

    def test_leaving_as_the_loan_comes_gives_it_back(self):
        # Fault: do_leave without the give_back.
        ticket = self.fleet.send("ask", owner=OWNER, want=Want(), waiter=WAITER)["result"]["id"]
        until(lambda: self.fleet.engine.ticket(ticket).loan)
        self.assertTrue(self.fleet.send("leave", ticket=ticket, owner=OWNER)["ok"])
        self.assertIn(("give_back", "L1"), self.fleet.engine.calls)

    def test_a_killed_borrow_gives_its_loan_back(self):
        # Fault: _take_back_unclaimed not called.
        self.fleet.gone.add(WAITER)
        ticket = self.fleet.send("ask", owner=OWNER, want=Want(), waiter=WAITER)["result"]["id"]
        until(lambda: ("give_back", "L1") in self.fleet.engine.calls)
        self.assertTrue(self.fleet.engine.ticket(ticket).loan.ended)

    def test_a_loan_that_was_told_stays_when_borrow_ends(self):
        # Fault: do_ticket not marking the loan as told.
        self.fleet.lend()
        time.sleep(0.1)
        self.fleet.gone.add(WAITER)
        self.fleet.some_ticks()
        self.assertNotIn(("give_back", "L1"), self.fleet.engine.calls)


class Loop(unittest.TestCase):
    def test_a_failing_backend_is_reported_and_the_service_lives(self):
        # Fault: _do catching only FleetError.
        fleet = Fleet(self)
        fleet.backend.error = RuntimeError("no such image")
        fleet.send("ask", owner=OWNER, want=Want(), waiter=WAITER)
        failed = until(lambda: fleet.engine.called("failed"))
        self.assertEqual(failed[0][1:3], ("p1", 1))
        self.assertIn("no such image", failed[0][3])
        self.assertTrue(fleet.send("ping")["ok"])

    def test_a_failing_tick_is_told_and_goes_away(self):
        # Fault: tick without its except.
        fleet = Fleet(self)
        fleet.engine.tick_error = FleetError("disk full")
        until(lambda: fleet.send("ping")["result"]["trouble"] == "disk full")
        fleet.engine.tick_error = None
        until(lambda: fleet.send("ping")["result"]["trouble"] is None)

    def test_a_report_is_tried_again(self):
        # Fault: _report giving up after the first try.
        fleet = Fleet(self)
        real, tries = fleet.engine.started, []

        def started(*args):
            tries.append(1)
            if len(tries) < 3:
                raise FleetError("disk full")
            real(*args)
        fleet.engine.started = started
        self.assertEqual(fleet.lend()["id"], "L1")

    def test_one_action_at_a_time_for_a_phone(self):
        # Fault: a new thread for every action.
        fleet = Fleet(self)
        fleet.backend.hold = threading.Event()
        with fleet.engine.lock:
            fleet.engine.act("start", "p1", S.STARTING)
            fleet.engine.act("stop", "p1", S.RESETTING)
        until(lambda: fleet.backend.calls)
        time.sleep(0.1)
        self.assertEqual(fleet.backend.calls, [("start", "p1")])
        fleet.backend.hold.set()
        until(lambda: ("stop", "p1") in fleet.backend.calls)

    def test_a_dead_phone_is_reported_lost(self):
        # Fault: _check_phones not called.
        fleet = Fleet(self)
        fleet.service.alive_s = 0.05
        fleet.lend()
        time.sleep(0.2)
        self.assertFalse(fleet.engine.called("lost"))
        fleet.backend.dead.add("p1")
        until(lambda: fleet.engine.called("lost"))

    def test_a_phone_is_attached_again_before_it_is_called_lost(self):
        # Fault: _attach not called.
        fleet = Fleet(self)
        fleet.lend()
        fleet.backend.dead.add("p1")            # what a restarted adb server that knows no phones looks like
        attached = []

        def attach(phone, runtime):
            attached.append(runtime.console_port)
            fleet.backend.dead.clear()
        fleet.parts.attach = attach
        self.assertIsNone(fleet.service._check(fleet.service.phones["p1"]))
        self.assertEqual((attached, fleet.engine.called("lost")), ([5588], []))
        fleet.backend.dead.add("p1")
        fleet.parts.attach = mock.Mock(side_effect=FleetError("no server"))
        self.assertIn("stopped", fleet.service._check(fleet.service.phones["p1"]))
        self.assertTrue(fleet.engine.called("lost"))

    def test_owner_records(self):
        # Fault: _keep_records not called.
        records, said = {}, []

        def write(phone, runtime, owner):
            said.append((runtime.serial, owner and owner.project))
            records[runtime.serial] = phone.name
            return True
        fleet = Fleet(self, write_record=write, remove_record=lambda serial: bool(records.pop(serial, None)))
        loan = fleet.lend()
        until(lambda: said and said[-1] == ("emulator-5588", "Cedar"))
        self.assertEqual(records, {"emulator-5588": "fleet_a12_small_1"})
        fleet.send("return", loan=loan["id"], owner=OWNER)
        until(lambda: said[-1] == ("emulator-5590", None))          # the made-up reset takes another port
        self.assertEqual(records, {"emulator-5590": "fleet_a12_small_1"})
        with fleet.engine.lock:
            fleet.engine.act("stop", "p1", S.RESETTING)
        until(lambda: not records)

    def test_someone_elses_record_does_no_harm(self):
        # Fault: _keep_records without its except.
        for result in ({"return_value": False}, {"side_effect": OSError("denied")}):
            write = mock.Mock(**result)
            fleet = Fleet(self, start=False, write_record=write)
            fleet.service.phones["p1"].runtime = Runtime("emulator-5588", 5237, 5588, ProcessId(5588, 1))
            fleet.service._keep_records()
            fleet.service._keep_records()
            self.assertEqual(write.call_count, 1)       # not every second

    def test_a_check_from_before_a_reset_says_nothing(self):
        # Fault: the turn comparison in _check removed.
        fleet = Fleet(self)
        fleet.lend()
        phone = fleet.service.phones["p1"]

        def alive(*_):
            phone.turn += 1             # as if a reset began while the check looked
            return False
        fleet.backend.alive = alive
        fleet.service._check(phone)
        self.assertFalse(fleet.engine.called("lost"))

    def test_one_error_of_a_check_is_not_a_loss(self):
        # Fault: the first error counted as a loss.
        fleet = Fleet(self)
        fleet.lend()
        fleet.backend.alive_error = OSError("busy")
        phone = fleet.service.phones["p1"]
        self.assertIn("could not check", fleet.service._check(phone))
        self.assertFalse(fleet.engine.called("lost"))
        fleet.service._check(phone)
        fleet.service._check(phone)
        self.assertTrue(fleet.engine.called("lost"))

    def test_an_error_about_a_session_takes_no_phone(self):
        # Fault: _session_alive returning False on an error.
        fleet = Fleet(self, session_alive=mock.Mock(side_effect=OSError("file busy")))
        loan = fleet.lend()
        fleet.some_ticks()
        self.assertIsNone(fleet.engine.loan(loan["id"]).ended)

    def test_logs_only_of_a_loan_that_was_taken_back(self):
        # Fault: the check for returned loans in _save_logs removed.
        fleet = Fleet(self)
        fleet.send("return", loan=fleet.lend()["id"], owner=OWNER)
        loan = fleet.lend()                             # the reset is over by now
        self.assertNotIn(("save_logs", "p1"), fleet.backend.calls)
        fleet.sessions_gone.add(OWNER.session)
        until(lambda: fleet.backend.calls.count(("reset", "p1")) == 2)
        self.assertEqual(fleet.backend.calls[-2:], [("save_logs", "p1"), ("reset", "p1")])
        self.assertTrue((fleet.home / "logs" / loan["id"] / "p1" / "logcat.txt").exists())

    def test_logs_go_after_24_hours(self):
        # Faults: the age check removed; the name not looked at.
        fleet = Fleet(self, start=False)
        for name, hours in (("L1", 25), ("L2", 23), ("mine", 99)):
            (fleet.home / "logs" / name).mkdir(parents=True)
            os.utime(fleet.home / "logs" / name, (time.time() - hours * 3600,) * 2)
        fleet.service._purge_logs()
        self.assertEqual([p.name for p in (fleet.home / "logs").iterdir()], ["L2", "mine"])

    def test_room(self):
        # Fault: a busy moment not ending the quiet time.
        cpu = [10.0]
        fleet = Fleet(self, start=False, cpu=lambda: cpu[0], emulators=lambda: [
            (ProcessId(1, 1), "qemu-system-x86_64.exe -avd fleet_a12_small_1 -port 5586"),
            (ProcessId(2, 1), "qemu-system-x86_64.exe -avd fleet_a12_small_10 -port 5566"),
            (ProcessId(3, 1), "qemu-system-x86_64.exe @cedar_12")])
        fleet.service.tick()
        time.sleep(0.05)
        fleet.service.tick()
        self.assertGreater(fleet.engine.rooms[-1].cpu_below_70_for_s, 0.03)
        self.assertEqual(fleet.engine.rooms[-1].unmanaged_emulators, 2)
        self.assertEqual([e["name"] for e in fleet.service.unmanaged], ["fleet_a12_small_10", "cedar_12"])
        time.sleep(0.05)
        cpu[0] = 70.0
        fleet.service.tick()
        self.assertEqual(fleet.engine.rooms[-1].cpu_below_70_for_s, 0)


class RealPhones(unittest.TestCase):
    def setUp(self):
        self.fleet = Fleet(self, real=True)

    def test_the_serial_is_only_in_the_borrowers_answer(self):
        # Fault: _phone not leaving it out.
        loan = self.fleet.lend(real=True)
        self.assertEqual(loan["phones"][0]["serial"], SERIAL)
        self.assertEqual(loan["phones"][0]["app_ids"], ["com.example.test"])
        self.assertNotIn(SERIAL, json.dumps(self.fleet.send("view")))

    def test_the_serial_is_in_no_message_and_no_log(self):
        # Fault: hide() returning the text as it is.
        self.fleet.backend.error = RuntimeError(f"device '{SERIAL.lower()}' not found")
        self.fleet.send("ask", owner=OWNER, want=Want(real=True), waiter=WAITER)
        reason = until(lambda: self.fleet.engine.called("failed"))[0][3]
        self.assertIn("device 'old' not found", reason)
        formatter = service_module._Formatter("%(message)s")
        formatter.names = self.fleet.parts.names
        out = io.StringIO()
        handler = logging.StreamHandler(out)
        handler.setFormatter(formatter)
        service_module.log.addHandler(handler)
        self.addCleanup(service_module.log.removeHandler, handler)
        try:
            raise self.fleet.backend.error
        except RuntimeError:
            service_module.log.exception("start %s", SERIAL)
        self.assertIn("Traceback", out.getvalue())
        self.assertNotIn(SERIAL, out.getvalue().upper())

    def test_notes_are_merged(self):
        self.fleet.lend(real=True)
        self.fleet.engine.put("real_old", note="slow")
        view = self.fleet.send("view")["result"]
        self.assertEqual(view["phones"][0]["note"], "slow; other apps changed: gone: a.b")
        self.assertEqual(view["loans"][0]["phones"][0]["note"], view["phones"][0]["note"])

    def test_a_hot_phone_is_not_lent_but_a_lent_one_stays(self):
        # Fault: both READY checks in _check_fit removed.
        loan = self.fleet.lend(real=True)
        phone = self.fleet.service.phones["real_old"]
        self.fleet.backend.unfit = "old is not lent now: its battery is at 20%."
        self.assertIsNone(self.fleet.service._check(phone))
        self.assertFalse(self.fleet.engine.called("lost"))
        self.fleet.send("return", loan=loan["id"], owner=OWNER)
        until(lambda: self.fleet.engine.phones["real_old"].state == S.READY and not phone.waiting)
        self.fleet.service._check(phone)
        self.assertEqual(self.fleet.engine.called("lost"), [("lost", "real_old", "old is not lent now: its battery is at 20%")])

    def test_a_phone_that_is_lent_while_it_is_checked_stays_lent(self):
        # Fault: the second READY check in _check_fit removed.
        self.fleet.send("return", loan=self.fleet.lend(real=True)["id"], owner=OWNER)
        phone = self.fleet.service.phones["real_old"]
        until(lambda: self.fleet.engine.phones["real_old"].state == S.READY and not phone.waiting)

        def why_unfit(_):
            self.fleet.lend(real=True)
            return "too hot"
        self.fleet.backend.why_unfit = why_unfit
        self.fleet.service._check(phone)
        self.assertEqual(self.fleet.engine.called("lost"), [])

    def test_a_project_that_may_not_borrow_it(self):
        # Fault: the lending check in do_ask removed.
        answer = self.fleet.send("ask", owner=OTHER, want=Want(real=True), waiter=WAITER)
        self.assertEqual((answer["ok"], answer.get("error")), (False, "Birch may not borrow old."))


class StartAndStop(unittest.TestCase):
    def test_running_phones_are_found_first(self):
        fleet = Fleet(self, start=False)
        runtime = Runtime("emulator-5600", 5237, 5600, ProcessId(9, 9))
        fleet.backend.already = {"p1": runtime}
        fleet.start()
        self.addCleanup(fleet.stop)
        self.assertEqual(fleet.engine.recovered, {"p1": runtime})
        self.assertEqual(fleet.lend()["phones"][0]["serial"], "emulator-5600")
        self.assertNotIn(("start", "p1"), fleet.backend.calls)

    def test_it_does_not_run_without_that_list(self):
        # Fault: the error only logged. A phone could then be started twice.
        fleet = Fleet(self, start=False)
        fleet.backend.running = mock.Mock(side_effect=OSError("no"))
        self.addCleanup(fleet.service.close)
        with self.assertRaisesRegex(FleetError, "which emulator phones are running"):
            fleet.service.start()
        self.assertFalse((fleet.home / STATE_FILE).exists())

    def test_shutdown_leaves_phones_running(self):
        fleet = Fleet(self)
        fleet.lend()
        self.assertEqual(fleet.send("shutdown")["result"]["running"], 1)
        fleet.thread.join(20)
        self.assertFalse(fleet.thread.is_alive())
        self.assertNotIn(("stop", "p1"), fleet.backend.calls)
        self.assertFalse((fleet.home / STATE_FILE).exists())

    def main(self, home, build):
        back = os.getcwd()
        try:
            return service_module.main(home, build)
        finally:
            os.chdir(back)          # main goes to its own folder, which the test has to delete

    def test_a_second_service_exits_quietly(self):
        # Fault: main going on when the lock is taken.
        fleet = Fleet(self)
        build = mock.Mock(side_effect=FleetError("it was started"))
        self.assertEqual(self.main(fleet.home, build), 0)
        build.assert_not_called()
        self.assertFalse((fleet.home / service_module.LOG_FILE).exists())

    def test_a_crash_releases_the_lock(self):
        fleet = Fleet(self, start=False)
        code = ("import sys, time; from pathlib import Path; from phonefleet.service import Lock\n"
                "lock = Lock(Path(sys.argv[1])); print(lock.acquire(), flush=True); time.sleep(60)")
        path = fleet.home / service_module.LOCK_FILE
        holder = subprocess.Popen([sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE,
                                  cwd=Path(__file__).parent.parent)
        try:
            self.assertEqual(holder.stdout.readline().strip(), b"True")
            self.assertTrue(service_module.lock_is_held(fleet.home))
            self.assertFalse(Lock(path).acquire(0))
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()
        until(lambda: not service_module.lock_is_held(fleet.home))

    def test_main_says_why_it_cannot_run(self):
        fleet = Fleet(self, start=False)
        self.assertEqual(self.main(fleet.home, mock.Mock(side_effect=Refused("config.toml, line 3: cpus"))), 2)
        self.assertIn("cannot run: config.toml, line 3: cpus", (fleet.home / service_module.LOG_FILE).read_text())
        self.assertFalse(service_module.lock_is_held(fleet.home))


class PrivateFile(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "service.json"

    def test_only_this_user_can_read_it(self):
        service_module.write_private(self.path, "secret")
        self.assertEqual(self.path.read_text(), "secret")
        self.assertTrue(service_module.only_this_user(service_module.read_access(self.path), service_module.current_sid()))
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["service.json"])

    def test_refuses_when_the_limit_did_not_take(self):
        # Fault: the verification in write_private removed. icacls is real; only the change is left out.
        with self.assertRaisesRegex(FleetError, "could not be limited"):
            service_module.write_private(self.path, "secret", restrict=lambda path, sid: None)
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_access_lists(self):
        ok = service_module.only_this_user
        self.assertTrue(ok("x\r\nD:PAI(A;;FA;;;S-1-5-21-1)\r\n", "S-1-5-21-1"))
        self.assertFalse(ok("D:AI(A;;FA;;;S-1-5-21-1)", "S-1-5-21-1"))                       # takes the folder's list too
        self.assertFalse(ok("D:PAI(A;;FA;;;S-1-5-21-1)(A;;FR;;;WD)", "S-1-5-21-1"))         # and everyone
        self.assertFalse(ok("D:PAI(A;;FA;;;S-1-5-21-2)", "S-1-5-21-1"))
        self.assertFalse(ok("", "S-1-5-21-1"))


if __name__ == "__main__":
    unittest.main()
