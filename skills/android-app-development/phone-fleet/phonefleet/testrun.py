"""`phone test`: a project's phone tests at one commit, on the fleet's phones, and on GitHub when those are not free soon."""
from __future__ import annotations

import io
import json
import re
import secrets
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import programs, settings as settings_module
from .contracts import Exit, FleetError, Priority, Refused, Want
from .github import IMAGES, JOB_MINUTES, RESULT, GhFailed, GitHub, silent, verdict

LONG_WAIT_S = 600               # a longer wait for a phone here is worth a job on GitHub
KEEP_DAYS = 7
STOPPED = 130                   # what a command of ours ends with after Ctrl+C
FOLDER = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")


@dataclass
class Job:
    android: int
    id: str


class TestRun:
    def __init__(self, cli: Any, args: Any, github: Any = GitHub):
        self.cli, self.args, self.settings = cli, args, settings_module.load()
        self.suite = next((s for s in self.settings.tests if s.project.lower() == args.project.lower()), None)
        if self.suite is None:
            known = ", ".join(s.project for s in self.settings.tests) or "none yet"
            raise Refused(f"The tests of {args.project} are not set up (set up: {known}). Add a [[tests]] part to {Path(settings_module.HOME) / 'config.toml'}.")
        self.androids = args.android or (self.settings.default_android,)
        if unknown := [a for a in self.androids if a not in self.settings.androids]:
            raise Refused(f"The fleet has no Android {unknown[0]}, only {', '.join(map(str, self.settings.androids))}.")
        self.github = github(self.suite.repo, self.suite.workflow)
        self.on_github: tuple[str, str] | None = None       # (full commit, default branch), once GitHub was asked
        self.no_github = ""                                 # why GitHub is not used any more in this run
        self.jobs: list[Job] = []
        self.results: list[dict] = []
        self.folder = self._new_folder()

    def run(self) -> int:
        where, top, problem = self.args.where, None, ""
        if where != "github":
            try:
                top = self._checkout()
            except Refused as error:
                if where == "local":
                    raise
                problem = str(error)
                self.cli.note(f"Only GitHub can test this: {problem}")
        try:
            here = []
            for android in self.androids:
                if where == "local" or (where == "auto" and top and not (self._long_line() and self._overflow(android))):
                    here.append(android)
                elif where == "github" or not top:
                    self._start(android)
            if here:
                self._here(top, here)
            while self.jobs:
                self._finish(self.jobs[0])
        finally:                    # after an error or Ctrl+C: a job nobody waits for only costs minutes
            for job in list(self.jobs):
                self._give_up(job)
        return self._report()

    # What was asked

    def _checkout(self) -> Path:
        """The project's folder, or Refused: here the tests are built from the caller's own files, so those must be the commit."""
        def git(*args: str) -> str:
            done = subprocess.run([programs.need("git", "Install Git for Windows."), *args], capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=60, stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            if done.returncode:
                raise Refused(f"this folder does not have commit {self.args.commit}. Run `phone test` in the project's folder.")
            return done.stdout.strip()
        full = git("rev-parse", "--verify", self.args.commit + "^{commit}")
        if not full.startswith(self.args.commit):       # a branch or a tag can have a name that looks like a commit
            raise Refused(f"{self.args.commit} is the name of a branch or tag here, not a commit. Give the whole commit.")
        if git("rev-parse", "HEAD") != full:
            raise Refused(f"this folder is at another commit than {self.args.commit}. Check it out first.")
        if git("status", "--porcelain", "--untracked-files=normal"):
            raise Refused("this folder has changes that are not in the commit. Commit them first.")
        top = Path(git("rev-parse", "--show-toplevel"))
        if not (top / "gradlew.bat").is_file():
            raise Refused(f"{top} has no gradlew.bat.")
        return top

    def _new_folder(self) -> Path:
        base = Path(settings_module.HOME) / "tests"
        base.mkdir(parents=True, exist_ok=True)
        for old in base.iterdir():
            if FOLDER.fullmatch(old.name) and old.stat().st_mtime < time.time() - KEEP_DAYS * 86400:
                shutil.rmtree(old, ignore_errors=True)
        folder = base / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        folder.mkdir()
        return folder

    def _add(self, android: int, where: str, code: int, text: str) -> None:
        self.results.append({"android": android, "where": where, "exit": int(code), "text": text})
        self.cli.note(f"Android {android}, {where}: {text}")

    def _report(self) -> int:
        codes = {r["exit"] for r in self.results}
        # A whole run with a failed test is a finding, even when another version could not be tested.
        code = next((c for c in (Exit.TESTS_FAILED, Exit.FLEET_FAILED) if c in codes), Exit.OK if codes else Exit.FLEET_FAILED)
        self.results.sort(key=lambda r: self.androids.index(r["android"]))
        words = {Exit.OK: "PASSED", Exit.TESTS_FAILED: "FAILED", Exit.FLEET_FAILED: "NO RESULT"}
        if self.cli.json:
            print(json.dumps({"ok": code == Exit.OK, "exit": int(code), "commit": self.args.commit, "results": self.results,
                              "reports": str(self.folder)}), file=self.cli.out, flush=True)
        else:
            lines = [f"{words[code]}: {self.suite.project} at {self.args.commit}"]
            lines += [f"  Android {r['android']}, {r['where']}: {words[r['exit']]}. {r['text']}" for r in self.results]
            print("\n".join([*lines, f"Reports, kept for {KEEP_DAYS} days: {self.folder}"]), file=self.cli.out, flush=True)
        return int(code)

    # On GitHub

    def _long_line(self) -> bool:
        line = self.cli.client.call("view")["line"]
        return bool(line) and (line[-1]["estimate_s"] or 0) > LONG_WAIT_S

    def _overflow(self, android: int) -> bool:
        """Starts a GitHub job if that is possible. If not, says why once, and the test waits for a phone here."""
        if self.no_github:
            return False
        try:
            self._start(android)
            return True
        except (Refused, FleetError) as error:
            self.no_github = str(error)
            self.cli.note(f"GitHub cannot take this test, so it waits for a phone here: {error}")
            return False

    def _start(self, android: int) -> None:
        if android not in IMAGES:
            raise Refused(f"There is no GitHub phone for Android {android}, only for {', '.join(map(str, IMAGES))}.")
        if self.on_github is None:
            self.on_github = self.github.ready(self.args.commit)
        me = self.cli.client.winproc.identity(self.cli.pid)
        answer = self.cli.client.call("github_start", project=self.suite.project, waiter=me, account=self.github.account_minutes())
        job = Job(android, answer["job"])
        self.jobs.append(job)
        try:
            self.github.start(job.id, *self.on_github, android, self.suite.build, self.suite.run)
        except GhFailed:                # it was not started, so it used nothing
            self.jobs.remove(job)
            self._used(job, 0)
            raise
        except BaseException:           # it may have been started all the same
            self._give_up(job)
            raise
        self.cli.note(f"Android {android} is tested on GitHub, as job {job.id}. {answer['minutes']}")

    def _finish(self, job: Job) -> None:
        said = None

        def told(run: dict) -> None:
            nonlocal said
            if run["status"] != said:
                said = run["status"]
                self.cli.note(f"GitHub, Android {job.android}: {said.replace('_', ' ')}. {run['html_url']}")
        try:
            run = self.github.wait(job.id, told)
        except FleetError as error:
            self._give_up(job)
            self._add(job.android, "GitHub", Exit.FLEET_FAILED, str(error))
            return
        self.jobs.remove(job)
        self._used(job, self.github.minutes(run["id"]))
        folder = self.folder / f"android-{job.android}"
        self._add(job.android, "GitHub", *self.github.result(run, self.on_github[0], job.android, folder, self.args.expect, self.suite.run))

    def _give_up(self, job: Job) -> None:
        if job in self.jobs:
            self.jobs.remove(job)
        if not self.github.cancel(job.id):
            self.cli.note(f"Could not confirm that GitHub job {job.id} was stopped. Look at https://github.com/{self.suite.repo}/actions")
        self._used(job, JOB_MINUTES)    # what it really used is not known yet, so the most it can be

    def _used(self, job: Job, minutes: int) -> None:
        try:
            self.cli.client.call("github_done", job=job.id, minutes=minutes)
        except (FleetError, Refused) as error:      # it then counts as the longest a job can take
            self.cli.note(f"Could not note the minutes of GitHub job {job.id}: {error}")

    # Here

    def _here(self, top: Path, androids: list[int]) -> None:
        gradle = [str(top / "gradlew.bat"), "-p", str(top)]
        code = self.cli.nested(["build", "--", *gradle, *self.suite.build], self.cli.err)
        if code == STOPPED:
            raise KeyboardInterrupt
        if code:
            for android in androids:
                self._add(android, "here", Exit.FLEET_FAILED, f"The app and its tests could not be built (code {code}), so no test ran.")
            return
        for android in androids:
            try:
                if loan := self._borrow(android):
                    try:
                        code, text = self._on_phone(loan, android, top, gradle)
                    finally:
                        self.cli.nested(["return", loan], io.StringIO())
                    self._still_the_commit()
                    self._add(android, "here", code, text)
            except FleetError as error:     # the phone, not the app
                self.cli.note(f"Android {android}, here: {error}")
                if self.args.where != "auto" or not self._overflow(android):
                    self._add(android, "here", Exit.FLEET_FAILED, str(error))

    def _still_the_commit(self) -> None:
        """Waiting and testing can take hours, and Gradle builds again from the files as they are then."""
        try:
            self._checkout()
        except Refused as error:
            raise FleetError(f"The project's files changed during the tests, so the result does not count: {error}") from None

    def _borrow(self, android: int) -> str | None:
        """A loan, or None when GitHub took the test instead."""
        client, owner, since = self.cli.client, self.cli.owner(), time.monotonic()
        broken = self._broken(android)

        def leave(ticket: dict) -> bool:
            wait = ticket["estimate_s"]
            long = wait > LONG_WAIT_S if wait is not None else False
            if self.args.where != "auto" or self.no_github:
                return False
            if failed := self._broken(android) - broken:
                self.cli.note(f"{', '.join(sorted(failed))} did not start here.")
            return bool(failed or long or time.monotonic() - since > LONG_WAIT_S) and self._overflow(android)
        want = Want(android, 1, f"phone test, {self.args.commit[:12]}", self.settings.loan_minutes, "small", False,
                    Priority.RELEASE if self.args.release else Priority.NORMAL)
        ticket = client.call("ask", owner=owner, want=want, waiter=client.winproc.identity(self.cli.pid))
        try:
            loan = self.cli._wait_in_line(ticket, float("inf"), leave)
            if loan:
                return loan["id"]
        except BaseException:
            self.cli._leave(ticket["id"], owner)
            raise
        self.cli._leave(ticket["id"], owner)
        return None

    def _broken(self, android: int) -> set[str]:
        """The phones with this version that are set aside because they did not work."""
        return {p["id"] for p in self.cli.client.call("view")["phones"] if p["android"] == android and p["state"] == "out of use"}

    def _exec(self, loan: str, *command: str) -> int:
        """The command's own code. FleetError when the phone was lost, or was not the same healthy phone all the time."""
        out = io.StringIO()
        self.cli.nested(["exec", loan, "--json", "--", *command], out)
        answer = json.loads(out.getvalue())
        if answer.get("exit") == STOPPED:       # Ctrl+C is no reason to go on, on GitHub least of all
            raise KeyboardInterrupt
        if "error" in answer:
            raise FleetError(answer["error"])
        return answer["exit"]

    def _on_phone(self, loan: str, android: int, top: Path, gradle: list[str]) -> tuple[Exit, str]:
        folder = self.folder / f"android-{android}"
        (folder / "results").mkdir(parents=True)
        log = io.StringIO()
        self._exec(loan, "adb", "logcat", "-G", "16M")
        before = time.time()
        tests_exit = self._exec(loan, *gradle, "--continue", *self.suite.run)
        code = self.cli.nested(["exec", loan, "--", "adb", "logcat", "-d", "-v", "threadtime", "-s", "TestRunner:I"], log)
        if code == STOPPED:
            raise KeyboardInterrupt
        if code:
            raise FleetError("The phone's log could not be read, so it cannot be said how many tests started.")
        (folder / "tests.log").write_text(log.getvalue(), "utf-8")
        texts, ran = [], set()
        for module in sorted({t.rpartition(":")[0] for t in self.suite.run if not t.startswith("-")}):
            found = top.joinpath(*[p for p in module.split(":") if p], "build", "outputs", "androidTest-results")
            for path in sorted(found.rglob(RESULT)) if found.is_dir() else []:
                if path.stat().st_mtime >= before - 2:      # not one of an earlier run
                    texts.append(path.read_text("utf-8", errors="replace"))
                    if "<testcase" in texts[-1]:
                        ran.add(module)
                    shutil.copy2(path, folder / "results" / f"{len(texts)}-{path.name}")
        return silent(self.suite.run, ran, *verdict(texts, log.getvalue(), tests_exit, self.args.expect))
