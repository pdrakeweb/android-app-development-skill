"""Every `phone` command. The result goes to stdout, everything else to stderr. Exit codes are in contracts.Exit."""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, NoReturn

from . import builds, programs
from .client import Client
from .contracts import Exit, FleetError, Priority, Refused, Want
from .service import find_unmanaged

BUILD_LINE = 120                # added to our own codes for `phone build`: 122 failed, 123 refused, 124 waited too long
INTERRUPTED = 130               # Ctrl+C, as shells have it
RESET_SECONDS = 45 * 60         # a full boot took 16 minutes on a busy day
# These would send a bare `adb` to another server than the loan's.
OTHER_ADB = ("ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_ADDRESS", "ANDROID_ADB_SERVER_PORT", "ANDROID_SERIAL",
             "ADB_LOCAL_TRANSPORT_MAX_PORT")
INSIDE_BUILD = "PHONE_BUILD"    # set for a build's command, so that a `phone build` inside it does not wait for its own place


class BadArguments(Exception):
    pass


class Parser(argparse.ArgumentParser):
    """argparse ends with code 2, which here means that the fleet failed."""

    def error(self, message: str) -> NoReturn:
        raise BadArguments(f"{message[:1].upper()}{message[1:]}. See `{self.prog} --help`.")


def _seconds(text: str) -> float:
    found = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smh]?)", text.strip().lower())
    if not found:
        raise argparse.ArgumentTypeError(f"{text!r} is not a time; use minutes, or 90s, 10m, 1h")
    return float(found[1]) * {"s": 1, "": 60, "m": 60, "h": 3600}[found[2]]


def _above_zero(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number above 0")
    return int(text)


def _commit(text: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", text):
        raise argparse.ArgumentTypeError(f"{text!r} is not a commit; give 7 to 40 of its digits")
    return text.lower()


def _androids(text: str) -> tuple[int, ...]:
    return tuple(dict.fromkeys(_above_zero(part.strip()) for part in text.split(",")))


def build_parser() -> Parser:
    parser = Parser(prog="phone", description="Borrow an Android test phone, use it, and give it back.", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    def add(name: str, text: str, **more: Any) -> Parser:
        command = commands.add_parser(name, help=text, description=text, allow_abbrev=False, **more)
        command.add_argument("--json", action="store_true", help="print one JSON object")
        return command

    p = add("borrow", "Wait for a phone and borrow it.")
    p.add_argument("--android", type=_above_zero, metavar="N", help="Android version")
    p.add_argument("--count", type=_above_zero, default=1, metavar="1|2|4", help="2 and 4 need --why. 4 gives 4 when 5 are available, else 2")
    p.add_argument("--why", default="", metavar="TEXT")
    p.add_argument("--minutes", type=_above_zero, metavar="N", help="how long you need it (30)")
    p.add_argument("--screen", choices=("small", "normal", "big"), default="small", help="big: 8 GB of memory, for a large on-device model")
    p.add_argument("--restarts", action="store_true", help="your test restarts the phone on purpose, so that is not a loss")
    p.add_argument("--real", action="store_true", help="a real phone, not an emulator")
    p.add_argument("--kept", default="", metavar="NAME", help="the pair that keeps your project's saved state NAME; with --count 2 or 4")
    p.add_argument("--release", action="store_true", help="for a release: goes before other requests")
    p.add_argument("--urgent", action="store_true", help="goes before everything; only when the owner said so")
    p.add_argument("--wait-at-most", type=_seconds, metavar="TIME", help="minutes, or 90s, 10m, 1h; then exit code 4")

    p = add("exec", "Run a command on a borrowed phone.", usage="phone exec LOAN [--json] -- COMMAND ...")
    p.add_argument("loan", metavar="LOAN")

    p = add("build", "Wait for a place in the build line, then run a build.", usage="phone build [--wait-at-most TIME] [--json] -- COMMAND ...")
    p.add_argument("--wait-at-most", type=_seconds, metavar="TIME", help="minutes, or 90s, 10m, 1h; then exit code 124")

    p = add("renew", "Keep a phone longer.")
    p.add_argument("loan", metavar="LOAN")
    p.add_argument("--minutes", type=_above_zero, metavar="N")

    p = add("reset", "Put a borrowed phone back to clean, and keep it.")
    p.add_argument("loan", metavar="LOAN")

    p.add_argument("--clean", action="store_true", help="a kept pair too, which otherwise goes back to its saved state")

    p = add("keep", "Save the state of a kept pair as it is now, for later loans.")
    p.add_argument("loan", metavar="LOAN")

    p = add("return", "Give phones back.")
    p.add_argument("loan", metavar="LOAN", nargs="?")
    p.add_argument("--mine", action="store_true", help="everything this session has")

    add("list", "Phones, loans and the line.")
    p = add("quiet", "Allow fewer phones at once for a while, such as during a game.")
    p.add_argument("state", choices=("on", "off"))
    add("doctor", "Check the setup.")
    p = add("setup", "Show what this PC has and what to ask its owner, or write the answers.")
    p.add_argument("--set", nargs="+", action="extend", default=[], metavar="KEY=VALUE", help="write these settings to config.toml")
    p = add("test", "Run a project's phone tests at one commit, here or on GitHub.")
    p.add_argument("--project", required=True, metavar="P")
    p.add_argument("--commit", required=True, type=_commit, metavar="SHA")
    p.add_argument("--android", type=_androids, metavar="N,N", help="Android versions, such as 12,17")
    p.add_argument("--where", choices=("auto", "local", "github"), default="auto", help="auto: on GitHub when no phone here is free within 10 minutes")
    p.add_argument("--expect", type=_above_zero, metavar="N", help="how many tests must run on each version, when the phone's log cannot say it")
    p.add_argument("--release", action="store_true", help="for a release: goes before other requests")
    add("install", "Copy this program to a place of its own, with a `phone` command.")
    add("stop-service", "Stop the background process. Lent phones keep running.")
    return parser


class Cli:
    def __init__(self, client: Client | None = None, owners: Any = None, out: Any = None, err: Any = None,
                 poll_s: float = 1.0, watch_s: float = 5.0):
        self._client, self._owners = client, owners
        self.out, self.err = out or sys.stdout, err or sys.stderr
        self.poll_s, self.watch_s = poll_s, watch_s
        self.json = self.building = False
        self.pid = os.getpid()

    def nested(self, argv: list[str], out: Any) -> int:
        """Another command of this program, with its result written to out."""
        return Cli(self.client, self._owners, out, self.err, self.poll_s, self.watch_s).run(argv)

    @property
    def client(self) -> Client:
        if self._client is None:
            from .settings import HOME
            self._client = Client(Path(HOME))
        return self._client

    def owner(self) -> Any:
        if self._owners is None:
            from . import owners
            self._owners = owners
        return self._owners.current_owner(Path.cwd())

    # Output

    def note(self, text: str) -> None:
        print(text, file=self.err, flush=True)

    def result(self, text: str, data: dict) -> None:
        print(json.dumps({"ok": True, **data}) if self.json else text, file=self.out, flush=True)

    def fail(self, code: int, text: str, **data: Any) -> int:
        if self.building and code in tuple(Exit):       # a build has its own 2, 3 and 4, so ours must not look like them
            code += BUILD_LINE
            text = f"The build line, not the build: {text}"
        try:
            if self.json:
                print(json.dumps({"ok": False, "exit": int(code), "error": text, **data}), file=self.out, flush=True)
            else:
                self.note(text)
        except (OSError, ValueError):       # nobody reads it any more; the code still has to be right
            pass
        return int(code)

    # Running a command

    def run(self, argv: list[str]) -> int:
        mine, command = argv, None
        if "--" in argv:
            cut = argv.index("--")
            mine, command = argv[:cut], argv[cut + 1:]
        self.json = "--json" in mine
        mine = [a for a in mine if a != "--json"]
        self.building = mine[:1] == ["build"]
        try:
            args = build_parser().parse_args(mine)
            if command is not None and args.command not in ("exec", "build"):
                raise BadArguments("Only `phone exec` and `phone build` take a command after --.")
            args.run = command
            if args.command in ("borrow", "build", "test"):
                self._set_up()
            return int(getattr(self, "do_" + args.command.replace("-", "_"))(args))
        except (BadArguments, Refused) as error:
            return self.fail(Exit.REFUSED, str(error))
        except FleetError as error:
            return self.fail(Exit.FLEET_FAILED, str(error))
        except KeyboardInterrupt:
            return self.fail(INTERRUPTED, "Stopped.")
        except Exception as error:      # a mistake in this program is not the app's fault either
            return self.fail(Exit.FLEET_FAILED, f"`phone` had an error of its own: {type(error).__name__}: {error}")

    def _set_up(self) -> None:
        from . import settings
        if not (settings.home() / "config.toml").exists():
            raise Refused("The phone fleet is not set up on this PC yet. Run `phone setup`: it says what to ask the owner, and how to save the answers.")

    def do_setup(self, args: argparse.Namespace) -> int:
        from . import settings, setup
        if args.set:
            path = setup.write(args.set)
            self.result(f"Saved in {path}. Now run `phone doctor`. If the phone service runs, `phone stop-service` makes it read them; "
                        "lent phones keep running.", {"file": str(path)})
            return Exit.OK
        facts, done = setup.look(), (settings.home() / "config.toml").exists()
        asked = setup.questions(facts)
        lines = ["Already set up. The questions again, if something should change:" if done else "Not set up yet. Ask the owner of this PC:"]
        lines += [f"{n}. {q['ask']}\n   Suggested: {q['suggested']}. Setting: {q['sets']} ({q['how']})." for n, q in enumerate(asked, 1)]
        lines += [f"Missing: {what}. Install it with the SDK manager into {facts['sdk']}, or set sdk." for what in facts["missing"]]
        lines += ["Save the answers:  phone setup --set most=4 builds=2 ...",
                  "What is not given " + ("stays as it is." if done else "gets the suggested value.")]
        self.result("\n".join(lines), {"set_up": done, "facts": facts, "suggested": setup.suggest(facts), "questions": asked})
        return Exit.OK

    def do_install(self, args: argparse.Namespace) -> int:
        from . import install, settings
        folder, text = install.install(settings.home(), self.client)
        self.result(f"{text} The command is {folder / 'phone'}. To type only `phone`, add {folder} to your PATH.", {"folder": str(folder), "text": text})
        return Exit.OK

    # borrow

    def do_borrow(self, args: argparse.Namespace) -> int:
        if args.count not in (1, 2, 4):
            raise Refused("Ask for 1, 2 or 4 phones. Who asks for 4 gets 2 when fewer than 5 are available.")
        if args.count > 1 and not args.why.strip():
            raise Refused("More than one phone needs a reason: add --why \"...\".")
        priority = Priority.URGENT_RELEASE if args.urgent else Priority.RELEASE if args.release else Priority.NORMAL
        minutes = args.minutes if args.minutes is not None else self._loan_minutes()
        want = Want(args.android, args.count, args.why, minutes, args.screen, args.real, priority, args.kept, args.restarts)
        until = time.monotonic() + args.wait_at_most if args.wait_at_most is not None else math.inf
        owner = self.owner()
        ticket = self.client.call("ask", owner=owner, want=want, waiter=self.client.winproc.identity(os.getpid()))
        try:
            loan = self._wait_in_line(ticket, until, self._hint(args, owner))
            if loan is not None:
                if len(loan["phones"]) < args.count:
                    self.note(f"{len(loan['phones'])} phones, not {args.count}: fewer than 5 were available. Run the pairs in turn.")
                self._print_loan(loan)
                return Exit.OK
        except BaseException:       # Ctrl+C, a closed output or a failed service: nobody would know about the loan
            self._leave(ticket["id"], owner)
            raise
        self._leave(ticket["id"], owner)
        return self.fail(Exit.WAITED_TOO_LONG, "No phone was free in the time you gave with --wait-at-most. The request is out of the line.")

    def _loan_minutes(self) -> int:
        from . import settings
        return settings.load().loan_minutes

    def _hint(self, args: argparse.Namespace, owner: Any) -> Any:
        """Says once that `phone test` can use GitHub, when the wait is long and the project's tests are set up."""
        from . import settings
        from .testrun import LONG_WAIT_S
        said = args.count > 1 or args.real or owner.project.lower() not in {t.project.lower() for t in settings.load().tests}

        def look(ticket: dict) -> bool:
            nonlocal said
            if not said and (ticket["estimate_s"] or 0) > LONG_WAIT_S:
                said = True
                self.note("If this is to run the project's phone tests: `phone test` can do that on GitHub sooner.")
            return False
        return look

    def _wait_in_line(self, ticket: dict, until: float, leave: Any = lambda ticket: False) -> dict | None:
        """The loan, or None when the time is over or leave(ticket) says to stop waiting."""
        said = trouble = failing = None
        while True:
            if ticket["loan"]:
                if ticket["loan"]["ended"]:
                    raise FleetError(f"The loan ended before it could be used: {_bare(ticket['loan']['ended'])}.")
                return ticket["loan"]
            if ticket["ended"]:
                raise FleetError(f"The request left the line: {_bare(ticket['ended'])}.")
            if ticket.get("failing") != failing:
                failing = ticket.get("failing")
                if failing:
                    self.note(f"A phone did not start: {failing}")
            if ticket.get("hopeless"):
                raise FleetError("No phone that suits has ever started on this PC, so waiting would not help. Run `phone doctor`. "
                                 f"The last one said: {failing}")
            now_said = _place(ticket)
            if now_said != said:
                said = now_said
                self.note(said)
            if ticket.get("trouble") != trouble:
                trouble = ticket.get("trouble")
                if trouble:
                    self.note(f"The phone service has a problem and keeps trying: {trouble}")
            left = until - time.monotonic()
            if left <= 0 or leave(ticket):
                return None
            time.sleep(min(self.poll_s, left))
            ticket = self.client.call("ticket", ticket=ticket["id"])

    def _leave(self, ticket_id: str, owner: Any) -> None:
        """If this does not get through, the service sees that this process is gone and does it itself."""
        try:
            self.client.call("leave", start=False, ticket=ticket_id, owner=owner)
        except (FleetError, Refused, KeyboardInterrupt):
            pass

    def _print_loan(self, loan: dict) -> None:
        lines = [f"Loan {loan['id']}, until {_clock(loan['due_at'])}:"]
        for phone in loan["phones"]:
            lines.append(f"  {_kind(phone)}, serial {phone['serial']}, adb port {phone['adb_server_port']}"
                         + (f" ({phone['note']})" if phone["note"] else ""))
            if phone["kind"] == "real":
                lines.append(f"  Install only: {', '.join(phone['app_ids']) or 'nothing, no app ids are registered'}")
        if any(p.get("keeps") for p in loan["phones"]):
            lines.append(f"  Started from the kept state saved as {_kept(loan)}." if _kept(loan) else
                         "  No kept state was loaded: the phones are clean. Set them up, then: phone keep " + loan["id"])
        lines += [f"Use it:       phone exec {loan['id']} -- adb shell ...", f"Give it back: phone return {loan['id']}"]
        self.result("\n".join(lines), _loan_data(loan))

    # exec

    def do_exec(self, args: argparse.Namespace) -> int:
        if not args.run:
            raise BadArguments("Say what to run: phone exec LOAN -- COMMAND")
        owner = self.owner()
        before = self._ready_loan(args.loan, owner)
        env = self._phone_env(before)
        if len(before["phones"]) > 1:
            self.note(f"A bare `adb` goes to {before['phones'][0]['id']}. For the others, use PHONE_SERIAL_2 and PHONE_ADB_PORT_2, and so on.")
        program = programs.find(args.run[0], env["PATH"]) or shutil.which(args.run[0], path=env["PATH"])
        if program is None:
            raise BadArguments(f"There is no program {args.run[0]!r}")
        programs.check_batch(program, args.run[1:])

        warned = self._warn(before, False)
        releases = before["priority"] != Priority.NORMAL
        code, ended = self._run_and_watch([program, *args.run[1:]], env, args.loan, owner, warned, releases)

        lost = ended or self._what_changed(before, owner)
        if lost:
            return self.fail(Exit.FLEET_FAILED, f"The phone was lost while the command ran, so its result does not count: {_bare(lost)}. "
                             f"The command {'was stopped' if ended else f'ended with code {code}'}.", loan=args.loan,
                             command_exit=None if ended else code)
        if self.json:
            print(json.dumps({"ok": code == 0, "loan": args.loan, "exit": code}), file=self.out, flush=True)
        return code

    def _ready_loan(self, loan_id: str, owner: Any) -> dict:
        """Waits for a phone that is being reset."""
        until, said = time.monotonic() + RESET_SECONDS, False
        while True:
            loan = self.client.call("loan", loan=loan_id, owner=owner)
            if loan["ended"]:
                logs = f" Its logs are in {loan['logs']} for 24 hours." if loan["logs"] else ""
                raise FleetError(f"Loan {loan_id} has ended: {_bare(loan['ended'])}.{logs} Borrow again with `phone borrow`.")
            states = {p["state"] for p in loan["phones"]}
            if states == {"lent"} and all(p["serial"] for p in loan["phones"]):
                return loan
            if "out of use" in states:
                notes = "; ".join(f"{p['id']}: {p['note']}" for p in loan["phones"] if p["state"] == "out of use")
                raise FleetError(f"A phone of loan {loan_id} is out of use: {_bare(notes)}. Give it back with `phone return {loan_id}` and borrow again.")
            if time.monotonic() > until:
                raise FleetError(f"The phone of loan {loan_id} was not ready within {RESET_SECONDS // 60} minutes. See `phone list`.")
            if not said:
                self.note("The phone is being reset; waiting for it.")
                said = True
            time.sleep(self.poll_s)

    def _phone_env(self, loan: dict) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k.upper() not in OTHER_ADB}
        env.update(loan["phones"][0]["env"])
        for number, phone in enumerate(loan["phones"], 1):
            env[f"PHONE_SERIAL_{number}"] = phone["serial"]
            env[f"PHONE_ADB_PORT_{number}"] = str(phone["adb_server_port"])
        path = next((k for k in env if k.upper() == "PATH"), "PATH")
        old = env.pop(path, "")
        env["PATH"] = os.pathsep.join(p for p in (str(Path(loan["sdk"]) / "platform-tools") if loan["sdk"] else "", old) if p)
        return env

    def _warn(self, loan: dict, before: bool) -> bool:
        if loan["warned"] and not before:
            self.note(f"This loan ends at {_clock(loan['due_at'])}. For more time: phone renew {loan['id']}")
        return loan["warned"]

    def _run_and_watch(self, command: list[str], env: dict, loan_id: str, owner: Any, warned: bool, releases: bool) -> tuple[int, str | None]:
        """The command's exit code, or why the loan ended while it ran.

        A release's loan renews while its test makes progress, and output is the only sign of that. So its output goes
        through here; otherwise the command writes to the caller's own output directly."""
        process, me, copies, heard = self._start(command, env, releases)
        look_at, unreachable = time.monotonic() + self.watch_s, False
        try:
            while True:
                try:
                    code = process.wait(timeout=min(0.5, self.watch_s))
                    break
                except subprocess.TimeoutExpired:
                    pass
                if time.monotonic() < look_at:
                    continue
                try:
                    if releases and heard.is_set():
                        heard.clear()
                        self.client.call("progress", loan=loan_id)
                    loan = self.client.call("loan", loan=loan_id, owner=owner)
                    unreachable = False
                except (FleetError, Refused) as error:
                    if not unreachable:
                        self.note(f"Could not check the loan; the command goes on: {error}")
                    unreachable = True
                else:
                    if loan["ended"]:       # the phone is someone else's now, or soon
                        self._end_tree(process, me)
                        return -1, loan["ended"]
                    warned = self._warn(loan, warned)
                look_at = time.monotonic() + self.watch_s
        except KeyboardInterrupt:
            self._interrupted(process, me)
            raise
        return _finish(code, copies), None

    def _start(self, command: list[str], env: dict, copied: bool = False) -> tuple[subprocess.Popen, Any, list, threading.Event]:
        """copied: its output goes through here even when it could go straight to ours."""
        to = self.err if self.json else self.out        # stdout is for the JSON object
        copied = copied or not (_is_file(to) and _is_file(self.err))
        self.out.flush(), self.err.flush()
        try:
            process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE if copied else to,
                                       stderr=subprocess.PIPE if copied else self.err)
        except OSError as error:
            raise BadArguments(f"Could not run {command[0]}: {error}") from error
        me = self.client.winproc.identity(process.pid)
        heard = threading.Event()
        copies = [threading.Thread(target=_copy, args=pair, daemon=True)
                  for pair in ((process.stdout, to, heard), (process.stderr, self.err, heard)) if copied]
        for copy in copies:
            copy.start()
        return process, me, copies, heard

    def _interrupted(self, process: subprocess.Popen, me: Any) -> None:
        """Ctrl+C reaches the command too, so it gets a moment to stop by itself."""
        try:
            process.wait(timeout=10)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            self._end_tree(process, me)

    def _end_tree(self, process: subprocess.Popen, me: Any) -> None:
        if me:
            builds.end_tree(self.client.winproc, me, lambda child, error: self.note(
                f"Could not end process {child.pid}, which may still run: {error}"))
        process.kill()
        process.wait(timeout=10)

    def _what_changed(self, before: dict, owner: Any) -> str | None:
        """Why the phone was not the same, healthy, borrowed phone all the time. None is the only proof that it was."""
        try:
            now = self.client.call("check", loan=before["id"], owner=owner)
            while now.get("restarting") and not now["ended"]:       # the service gives up after some minutes
                time.sleep(self.poll_s)
                now = self.client.call("check", loan=before["id"], owner=owner)
        except (FleetError, Refused) as error:
            return f"could not confirm that the phone was still there ({error})"
        if now["ended"]:
            return now["ended"]
        if now["problems"]:
            return "; ".join(now["problems"])
        for old, new in zip(before["phones"], now["phones"]):
            if new["state"] != "lent":
                return f"{new['id']} is {new['state']}" + (f" ({new['note']})" if new["note"] else "")
            if new["serial"] != old["serial"] or (now["service"] == before["service"] and new["turn"] != old["turn"]):
                return f"{new['id']} was reset or started again"
            if old["adb_server"] and new["adb_server"] != old["adb_server"]:
                return f"the adb server of {new['id']} stopped, and the connection with it"
        return None

    # build

    def do_build(self, args: argparse.Namespace) -> int:
        if not args.run:
            raise BadArguments("Say what to run: phone build -- gradlew assembleDebug")
        # In the current folder only when the PATH has none: that is where a project's own gradlew is.
        program = programs.find(args.run[0]) or shutil.which(args.run[0])
        if program is None:
            raise BadArguments(f"There is no program {args.run[0]!r}")
        programs.check_batch(program, args.run[1:])
        self._warn_about_gradle(program, args.run[1:])
        command = [program, *args.run[1:]]
        if self._inside_a_build():
            return self._build_result(self._run_build(command, dict(os.environ), None))
        until = time.monotonic() + args.wait_at_most if args.wait_at_most is not None else math.inf
        build = self.client.call("build_ask", owner=self.owner(), waiter=self.client.winproc.identity(os.getpid()), program=Path(args.run[0]).name)
        try:
            if not self._wait_for_place(build, until):
                return self.fail(Exit.WAITED_TOO_LONG, "No build finished in the time you gave with --wait-at-most. The request is out of the line.")
            code = self._run_build(command, {**os.environ, INSIDE_BUILD: build["id"]}, build["id"])
        finally:
            try:
                self.client.call("build_done", start=False, build=build["id"])
            except (FleetError, Refused, KeyboardInterrupt):
                pass                        # the service sees that this process is gone
        return self._build_result(code)

    def _build_result(self, code: int) -> int:
        if self.json:
            print(json.dumps({"ok": code == 0, "exit": code}), file=self.out, flush=True)
        return code

    def _inside_a_build(self) -> bool:
        """Something a build started can outlive it, so the mark counts only while that build has its place."""
        mark = os.environ.get(INSIDE_BUILD)
        if not mark:
            return False
        try:
            return self.client.call("build_ticket", build=mark)["place"] == 0
        except Refused:
            return False

    def _wait_for_place(self, build: dict, until: float) -> bool:
        said = trouble = None
        while build["place"]:
            now_said = f"{'You are next' if build['place'] == 1 else 'You are number ' + str(build['place'])} in the build line. Building now: " \
                       + ", ".join(f"{b['project']} since {_clock(b['started_at'])}" for b in build["running"]) + "."
            if now_said != said:
                said = now_said
                self.note(said)
            if build.get("trouble") != trouble:
                trouble = build.get("trouble")
                if trouble:
                    self.note(f"The build line has a problem and keeps trying: {trouble}")
            left = until - time.monotonic()
            if left <= 0:
                return False
            time.sleep(min(self.poll_s, left))
            build = self.client.call("build_ticket", build=build["id"])
        return True

    def _run_build(self, command: list[str], env: dict, build_id: str | None) -> int:
        process, me, copies, _ = self._start(command, env)
        try:
            if build_id and me:
                try:
                    self.client.call("build_child", build=build_id, child=me)
                except (FleetError, Refused) as error:      # the place is still held by this process
                    self.note(f"Could not tell the build line about process {me.pid}; the build goes on: {error}")
            while True:
                try:
                    return _finish(process.wait(timeout=0.5), copies)
                except subprocess.TimeoutExpired:           # in short waits, or Windows does not let Ctrl+C through
                    pass
        except KeyboardInterrupt:
            self._interrupted(process, me)
            raise

    def _warn_about_gradle(self, program: str, args: list[str]) -> None:
        from . import settings
        wanted, found = settings.load().gradle, builds.gradle_version(program, args, Path.cwd())
        if wanted and found and found != wanted:
            self.note(f"This project uses Gradle {found}; the others should share {wanted}. It cannot use their idle build program, so it "
                      f"starts one of its own, which holds gigabytes. Move it to {wanted} when you can: gradlew wrapper --gradle-version {wanted}")

    # test

    def do_test(self, args: argparse.Namespace) -> int:
        from .testrun import TestRun
        return TestRun(self, args).run()

    # The short ones

    def do_renew(self, args: argparse.Namespace) -> int:
        loan = self.client.call("renew", loan=args.loan, owner=self.owner(), minutes=args.minutes)
        self.result(f"Loan {loan['id']} now ends at {_clock(loan['due_at'])}.", _loan_data(loan))
        return Exit.OK

    def do_reset(self, args: argparse.Namespace) -> int:
        owner = self.owner()
        self.client.call("reset", loan=args.loan, owner=owner, clean=args.clean)
        loan = self._ready_loan(args.loan, owner)
        pair = [p["kept"] for p in loan["phones"] if p.get("keeps")]
        if len(set(pair)) > 1:          # one phone could not load it, and one from it and one clean are of no use together
            self.note("One phone could not load its kept state, so both are made clean.")
            self.client.call("reset", loan=args.loan, owner=owner, clean=True)
            loan = self._ready_loan(args.loan, owner)
        what = f"is back at the kept state saved as {_kept(loan)}" if _kept(loan) else "is clean again"
        self.result(f"The phone of loan {loan['id']} {what}. The loan ends at {_clock(loan['due_at'])}.", _loan_data(loan))
        return Exit.OK

    def do_keep(self, args: argparse.Namespace) -> int:
        loan = self.client.call("keep", loan=args.loan, owner=self.owner())
        self.result(f"Kept, as {loan['kept']}. The next loan with --kept starts from it.", _loan_data(loan))
        return Exit.OK

    def do_return(self, args: argparse.Namespace) -> int:
        if bool(args.loan) == args.mine:
            raise BadArguments("Say which: phone return LOAN, or phone return --mine")
        if args.mine:
            count = self.client.call("return_mine", owner=self.owner())["returned"]
            self.result(f"Gave back {_count(count, 'phone')}." if count else "This session has no phones.", {"returned": count})
        else:
            count = self.client.call("return", loan=args.loan, owner=self.owner())["returned"]
            self.result(f"Gave back loan {args.loan}.", {"returned": count})
        return Exit.OK

    def do_quiet(self, args: argparse.Namespace) -> int:
        on = self.client.call("quiet", on=args.state == "on")["quiet"]
        self.result("Quiet is on: phones 5 to 8 do not start. A running test finishes." if on else
                    "Quiet is off: phones 5 to 8 start when there is room.", {"quiet": on})
        return Exit.OK

    def do_stop_service(self, args: argparse.Namespace) -> int:
        answer = self.client.stop_service()
        if answer is None:
            self.result("The phone service was not running.", {"stopped": False})
        else:
            phones = answer.get("running", 0)
            self.result("Stopped the phone service. " + (f"{_count(phones, 'phone')} kept running. " if phones else "")
                        + "The next `phone` command starts it again.", {"stopped": True, "phones_running": phones})
        return Exit.OK

    def do_list(self, args: argparse.Namespace) -> int:
        view = self.client.call("view")
        loans = {loan["id"]: loan for loan in view["loans"]}
        lines = []
        off = 0
        for phone in view["phones"]:
            if phone["state"] == "off":
                off += 1
                continue
            loan = loans.get(phone["loan_id"])
            text = f"  {phone['id']}  {_kind(phone)}  {phone['state']}"
            if loan:
                text += f" to {loan['owner']['project']}, loan {loan['id']}, until {_clock(loan['due_at'])}"
                text += " (ends soon)" if loan["warned"] else ""
            if phone["serial"]:
                text += f"  {phone['serial']}"
            lines.append(text + (f"  ({phone['note']})" if phone["note"] else ""))
        lines = [f"Phones: {len(lines)} in use or running, {off} off", *lines]
        if view["line"]:
            lines.append(f"Line: {len(view['line'])} waiting")
            for ticket in view["line"]:
                want = ticket["want"]
                lines.append(f"  {ticket['place']}. {ticket['owner']['project']}, {_count(want['count'], 'phone')}"
                             + (f", Android {want['android']}" if want["android"] else "")
                             + ("" if want["priority"] == Priority.NORMAL else ", release" if want["priority"] == Priority.RELEASE else ", urgent release")
                             + f": {_estimate(ticket['estimate_s'])}" + (f" ({want['why']})" if want["why"] else ""))
        else:
            lines.append("Line: nobody waits")
        line = view["builds"]
        lines.append(f"Builds: {len(line['running'])} of {line['most']} places used, {len(line['waiting'])} waiting")
        lines += [f"  {b['project']}, {b['program']}, since {_clock(b['started_at'])}" for b in line["running"]]
        lines += [f"  {n}. {b['project']}, {b['program']}, waiting since {_clock(b['asked_at'])}" for n, b in enumerate(line["waiting"], 1)]
        if view["unmanaged"]:
            lines.append(f"Emulators the fleet did not start: {len(view['unmanaged'])}. They count towards the limits.")
            lines += [f"  {_emulator(e)}" for e in view["unmanaged"]]
        if view["quiet"]:
            lines.append("Quiet is on: phones 5 to 8 do not start.")
        lines.append(view["github"]["words"])
        if view["trouble"]:
            lines.append(f"The phone service has a problem: {view['trouble']}")
        self.result("\n".join(lines), {**view, "github_minutes": view["github"]["used"]})
        return Exit.OK

    # doctor

    def do_doctor(self, args: argparse.Namespace) -> int:
        """Looks only. It does not start the service, and works when the service cannot run."""
        checks = doctor_checks(self.client)
        bad = [c for c in checks if c["state"] == "bad"]
        words = {"ok": "OK   ", "note": "NOTE ", "bad": "WRONG"}
        lines = ["Nothing to fix." if not bad else f"{_count(len(bad), 'thing')} to fix."]
        lines += [f"  {words[c['state']]} {c['name']}: {c['text']}" + (f" {c['do']}" if c["do"] else "") for c in checks]
        text = "\n".join(lines)
        if self.json:
            print(json.dumps({"ok": not bad, "checks": checks}), file=self.out, flush=True)
        else:
            print(text, file=self.out, flush=True)
        return Exit.FLEET_FAILED if bad else Exit.OK


def doctor_checks(client: Client) -> list[dict]:
    """Each: name, state ("ok", "note" or "bad"), text, and what to do. One that cannot be made does not stop the others."""
    checks: list[dict] = []

    def add(name: str, state: str, text: str, do: str = "") -> None:
        checks.append({"name": name, "state": state, "text": text, "do": do})

    def attempt(name: str, look: Any) -> None:
        try:
            look()
        except Exception as error:
            add(name, "bad", f"could not check: {_bare(str(error)) or type(error).__name__}.", "Fix that, then run `phone doctor` again.")

    from . import settings as settings_module
    try:
        settings = settings_module.load()
    except (Refused, FleetError) as error:
        add("settings", "bad", str(error), "Correct that line.")
        return checks
    add("settings", "ok", f"{client.home / 'config.toml'}" + ("" if (client.home / "config.toml").exists() else " is not there yet. Run `phone setup`."))
    phones = settings_module.phone_defs(settings)
    view: dict = {}

    def service() -> None:
        nonlocal view
        if client.state() is None:
            add("service", "note", "not running.", "Nothing to do: the next `phone borrow` or `phone list` starts it.")
            return
        view = client.call("view", start=False)
        if view["trouble"]:
            add("service", "bad", f"running, with a problem: {view['trouble']}", f"See {client.home / 'service.log'}.")
        else:
            add("service", "ok", "running.")
        for phone in view["phones"]:
            if phone["state"] == "out of use":
                add(phone["id"], "bad", f"out of use: {_bare(phone['note'])}.", f"See {client.home / 'service.log'}.")

    def tools() -> None:
        for name, path in (("adb", Path("platform-tools", "adb.exe")), ("emulator", Path("emulator", "emulator.exe"))):
            full = Path(settings.sdk) / path
            if full.is_file():
                add(name, "ok", f"{full}.")
            else:
                add(name, "bad", f"{full} is not there.", "Install it with Android Studio's SDK Manager, or set `sdk` in config.toml.")

    def snapshots() -> None:
        from .avd import Avds
        avds = Avds(settings.sdk)
        for android in settings.androids:
            mine = [p for p in phones if p.kind == "emulator" and p.android == android]
            try:
                avds.image(android)
                ready = sum(avds.record(p) is not None for p in mine)
            except FleetError as error:
                add(f"Android {android}", "bad", str(error), "Until then, no phone with this version can start.")
                continue
            if ready:
                add(f"Android {android} snapshots", "ok", f"{ready} of {len(mine)} phones have a clean snapshot that fits this emulator and image.")
            else:
                add(f"Android {android} snapshots", "note", "none yet.", "Nothing to do: the first start makes one, and takes longer.")

    def ports() -> None:
        from . import ports as ports_module
        low, high = settings.ports
        with ports_module.claim(low, high) as claimed:
            add("phone ports", "ok", f"free ones between {low} and {high}, {claimed.port} for example.")
        port = settings.adb_server_port
        ours = any(re.search(rf"\b{port}\b", line) for _, line in client.winproc.processes("adb"))
        with socket.socket() as probe:
            probe.settimeout(1)
            used = probe.connect_ex(("127.0.0.1", port)) == 0
        if used and not ours:
            add("adb port", "bad", f"another program uses {port}.", "Close it, or set another `adb_server_port` in config.toml.")
        else:
            add("adb port", "ok", f"{port}, " + ("the fleet's adb server runs on it." if used else "free."))

    def memory() -> None:
        from .limits import gb
        free, need = client.winproc.free_gb(), gb(settings, settings.default_android) + settings.gb_free
        if free >= need:
            add("memory", "ok", f"{free:.0f} GB free, page file included.")
        else:
            add("memory", "note", f"{free:.0f} GB free, page file included; a phone needs {need:.0f} GB.",
                "Close something large. The first phone starts anyway, slowly; more have to wait.")

    def this_pc() -> None:
        emulator = Path(settings.sdk) / "emulator" / "emulator.exe"
        if emulator.is_file():
            done = subprocess.run([str(emulator), "-accel-check"], capture_output=True, text=True, errors="replace", timeout=60, stdin=subprocess.DEVNULL,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
            if done.returncode:
                add("virtualization", "bad", "the emulator cannot use it, so no phone can start.",
                    "Switch virtualization on in the BIOS, and \"Windows Hypervisor Platform\" in Windows' optional features; that needs a restart.")
            else:
                add("virtualization", "ok", "on.")
        disk = shutil.disk_usage(Path.home()).free / 2**30
        add("disk", "ok" if disk >= 30 else "note", f"{disk:.0f} GB free.", "" if disk >= 30 else "Each phone takes 2 to 10 GB. Make room before you use several.")
        if not programs.find("git"):
            add("git", "note", "not on the PATH.", "Install Git for Windows: without it, each worktree counts as a project of its own, and `phone test` cannot run.")
        if settings.tests and not (programs.find("java") or os.environ.get("JAVA_HOME")):
            add("Java", "bad", "not found, so Gradle cannot build.", "Install a JDK, or set JAVA_HOME.")

    def unmanaged() -> None:
        found = view["unmanaged"] if view else find_unmanaged(client.winproc.processes("qemu-system"), phones, set())
        if found:
            add("other emulators", "note", f"{len(found)} not started by the fleet: {'; '.join(_emulator(e) for e in found)}.",
                "They count towards the limits. The sessions that started them should use `phone borrow`.")
        else:
            add("other emulators", "ok", "none.")

    def real_phones() -> None:
        count = len(settings.real_phones)
        if not count:
            return
        if not view:
            add("real phones", "note", f"{_count(count, 'phone')} registered, not checked: the service is not running.",
                "Run `phone list`, then `phone doctor` again.")
            return
        for line in client.call("real_phones", start=False)["lines"]:
            mark, _, text = line.partition(": ")
            add("real phones", "ok" if mark == "ok" else "note", text)

    for name, look in (("service", service), ("tools", tools), ("snapshots", snapshots), ("ports", ports), ("memory", memory), ("this PC", this_pc),
                       ("other emulators", unmanaged), ("real phones", real_phones)):
        attempt(name, look)
    if not settings.tests:
        add("GitHub", "note", "no project's tests are set up.", "Add a [[tests]] part to config.toml when a project wants `phone test`.")
    elif settings.github_minutes and not programs.find("gh"):
        add("GitHub", "bad", "the program `gh` is not on the PATH.", "Install GitHub's command line program and sign in with `gh auth login`.")
    else:
        add("GitHub", "ok", f"tests are set up for {', '.join(t.project for t in settings.tests)}.")
    return checks


# --- Words -------------------------------------------------------------------------------------------------------------

def _count(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def _bare(text: str) -> str:
    return text.rstrip(". ")


def _clock(at: float) -> str:
    return time.strftime("%H:%M", time.localtime(at))


def _kind(phone: dict) -> str:
    return f"Android {phone['android']} {'real phone' if phone['kind'] == 'real' else 'emulator'}"


def _emulator(emulator: dict) -> str:
    return f"{emulator['name']}, " + (f"port {emulator['port']}, " if emulator["port"] else "") + f"process {emulator['pid']}"


def _estimate(seconds: float | None) -> str:
    if seconds is None:
        return "no estimate yet"
    return "less than a minute" if seconds < 60 else f"about {_count(math.ceil(seconds / 60), 'minute')}"


def _place(ticket: dict) -> str:
    place = "You are next" if ticket["place"] <= 1 else f"You are number {ticket['place']} in the line"
    return f"{place}: {_estimate(ticket['estimate_s'])}."


def _kept(loan: dict) -> str:
    """The id of the kept state that both phones of the pair hold, or "" when they are clean."""
    pair = {p["kept"] for p in loan["phones"] if p.get("keeps")}
    return pair.pop() if len(pair) == 1 else ""


def _loan_data(loan: dict) -> dict:
    return {"loan": loan["id"], "kept": _kept(loan), "due_at": loan["due_at"],
            "due": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(loan["due_at"])),
            "phones": [{k: p[k] for k in ("id", "kind", "android", "screen", "serial", "adb_server_port", "note", "env", "app_ids")}
                       for p in loan["phones"]]}


# --- Output of a command -----------------------------------------------------------------------------------------------

def _is_file(stream: Any) -> bool:
    try:
        return stream.fileno() >= 0
    except (AttributeError, OSError, ValueError):
        return False


def _finish(code: int, copies: list) -> int:
    for copy in copies:
        copy.join(timeout=2)                # a background process of the command may keep its output open
    return code - 2 ** 32 if code > 0x7FFFFFFF else code


def _copy(source: Any, to: Any, heard: threading.Event) -> None:
    binary = getattr(to, "buffer", None)
    try:
        with source:
            while data := source.read1(65536):
                heard.set()
                if binary is not None:
                    binary.write(data)
                    binary.flush()
                else:
                    to.write(data.decode(errors="replace"))
    except (OSError, ValueError):       # our own output is closed; the command then sees a closed pipe too
        pass


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["run-service"]:
        from .service import main as service_main
        return service_main()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    def interrupted(*_: Any) -> NoReturn:
        raise KeyboardInterrupt
    signal.signal(signal.SIGBREAK, interrupted)
    return Cli().run(argv)
