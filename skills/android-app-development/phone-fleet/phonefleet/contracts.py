"""The types every part shares. Owned by the coordinator: a worker who needs a change here asks for it.

The engine decides, the backends do. The engine never sleeps, starts a process or reads the real clock: it is told the time and
the room there is, changes its state in one transaction, and hands back actions. The service runs those actions on threads and
reports what came of them.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Callable, Protocol


class Exit(IntEnum):
    OK = 0
    TESTS_FAILED = 1        # `phone test` only
    FLEET_FAILED = 2        # never the app's fault
    REFUSED = 3
    WAITED_TOO_LONG = 4     # the caller's own --wait-at-most


class PhoneState(str, Enum):
    OFF = "off"
    STARTING = "starting"
    READY = "ready"
    HELD = "held"           # kept for a two-phone request at the front; not yet lent
    LENT = "lent"
    RESETTING = "resetting"
    OUT_OF_USE = "out of use"


class Priority(IntEnum):    # lower goes first
    URGENT_RELEASE = 0
    RELEASE = 1
    NORMAL = 2


class FleetError(Exception):
    """The fleet's own failure: exit 2."""


class Refused(Exception):
    """A request that breaks a rule: exit 3. The message is the reason, in plain words."""


@dataclass(frozen=True)
class ProcessId:
    """A process number with its start time, so a reused number is not mistaken for the same process."""
    pid: int
    started: int            # Windows FILETIME ticks


@dataclass(frozen=True)
class Owner:
    project: str            # main repo's folder name; worktrees of one repo are one project
    session: str            # Claude session id, or "pid:<n>" outside one
    process: ProcessId      # the long-lived session process, not the short-lived `phone` command
    session_file: str | None = None     # the desktop app's file for the session, which says if it is archived


@dataclass(frozen=True)
class PhoneDef:
    """A phone that can exist. For an emulator, name is its AVD: fleet_a12_small_1."""
    id: str
    kind: str               # "emulator" | "real"
    android: int
    screen: str             # "small" | "normal"
    slot: int
    name: str
    projects: tuple[str, ...] = ()      # real and kept phones only: who may borrow it
    kept: str = ""          # one of the two phones that keep a project's saved state: that state's name
    port: int = 0           # an emulator's own, always the same: its Wi-Fi hardware address follows from it, and a snapshot keeps that


@dataclass(frozen=True)
class Runtime:
    """A running phone. console_port and process are None for a real phone."""
    serial: str
    adb_server_port: int
    console_port: int | None = None
    process: ProcessId | None = None
    kept: str = ""          # it started from its project's saved state: which one. "" when it is clean


@dataclass(frozen=True)
class Want:
    android: int | None = None
    count: int = 1
    why: str = ""
    minutes: int = 30
    screen: str = "small"
    real: bool = False
    priority: Priority = Priority.NORMAL
    kept: str = ""          # the name of a saved state: its two phones, and with count 4 two clean ones after them
    restarts: bool = False  # the borrower restarts the phone on purpose, so a few minutes without an answer are no loss


@dataclass(frozen=True)
class Room:
    """What the PC has to spare, measured by the service just before each tick."""
    free_gb: float
    cpu_below_70_for_s: float           # how long the whole PC's CPU has stayed under 70%
    unmanaged_emulators: int


@dataclass(frozen=True)
class Action:
    kind: str               # "start" | "reset" | "stop"
    phone_id: str
    token: int              # returned with the report, so a late report of an older action is ignored
    slow: bool = False      # "start" only: it did not fit, but it is the first phone, so it starts anyway
    clean: bool = False     # a kept phone starts clean, not from its project's saved state


@dataclass(frozen=True)
class PhoneView:
    id: str
    kind: str
    android: int
    screen: str
    state: PhoneState
    serial: str | None
    adb_server_port: int | None
    loan_id: str | None
    note: str               # why it is out of use, "slow: ...", or what the backend noticed
    kept: str = ""          # Runtime.kept


@dataclass(frozen=True)
class LoanView:
    id: str
    owner: Owner
    phones: tuple[PhoneView, ...]
    why: str
    priority: Priority
    lent_at: float
    due_at: float
    warned: bool            # inside the last 5 minutes
    ended: str | None       # why it was taken back, or None while it runs
    restarts: bool = False


@dataclass(frozen=True)
class TicketView:
    id: str
    owner: Owner
    want: Want
    asked_at: float
    place: int              # 1 is next; 0 once lent
    estimate_s: float | None            # None: nothing to base one on
    loan: LoanView | None   # set once lent
    ended: str | None       # why it left the line without a loan


@dataclass(frozen=True)
class FleetView:
    phones: tuple[PhoneView, ...]
    loans: tuple[LoanView, ...]
    line: tuple[TicketView, ...]
    quiet: bool


class Engine(Protocol):
    """phonefleet/engine.py: Engine(store, settings, clock). clock() is seconds since 1970; tests pass a made-up one.
    Every method is one transaction, and is safe to call from several threads."""

    def ask(self, owner: Owner, want: Want, waiter: ProcessId) -> TicketView: ...      # raises Refused
    def ticket(self, ticket_id: str) -> TicketView: ...
    def cancel(self, ticket_id: str) -> None: ...
    def loan(self, loan_id: str) -> LoanView: ...                                       # ended loans too, for 24 hours
    def renew(self, loan_id: str, owner: Owner, minutes: int | None) -> LoanView: ...   # raises Refused, names who waits
    def progress(self, loan_id: str) -> None: ...                                       # a release's test got further
    def reset_loan(self, loan_id: str, owner: Owner, clean: bool = False) -> None: ...  # keeps the loan
    def saved(self, phone_id: str, kept: str) -> None: ...                              # its state was saved under this id
    def give_back(self, loan_id: str, owner: Owner) -> None: ...
    def give_back_mine(self, owner: Owner) -> int: ...
    def set_quiet(self, on: bool) -> None: ...
    def view(self) -> FleetView: ...

    def tick(self, room: Room, session_alive: Callable[[Owner], bool], waiter_alive: Callable[[ProcessId], bool]) -> list[Action]: ...
    def started(self, phone_id: str, token: int, runtime: Runtime) -> None: ...         # started or reset, and checked
    def failed(self, phone_id: str, token: int, reason: str) -> None: ...               # out of use
    def stopped(self, phone_id: str, token: int) -> None: ...
    def lost(self, phone_id: str, reason: str) -> None: ...                             # died, or its connection is gone
    def recover(self, running: dict[str, Runtime]) -> None: ...                         # once, before the first tick


class Backend(Protocol):
    """Does the slow work for one kind of phone. Raises FleetError when it fails, after its own retry by full boot."""

    def start(self, phone: PhoneDef, slow: bool) -> Runtime: ...        # returns only when every check has passed
    def reset(self, phone: PhoneDef, runtime: Runtime | None) -> Runtime: ...
    def stop(self, phone: PhoneDef, runtime: Runtime | None) -> None: ...
    def running(self, phones: list[PhoneDef]) -> dict[str, Runtime]: ... # what already runs, matched by process AND name
    def alive(self, phone: PhoneDef, runtime: Runtime) -> bool: ...
    def save_logs(self, phone: PhoneDef, runtime: Runtime, folder: str) -> None: ...

    # Emulators only, for phones with PhoneDef.kept. start and reset then also take clean=True.
    # keep(phone, runtime, id) -> None    saves the state it is in now, for later starts

    # Optional, so callers use getattr. Real phones have both.
    # note(phone) -> str                  what the owner should see in `phone list`, or ""
    # why_unfit(phone) -> str | None      asked while it stands READY: too hot or too empty to lend
