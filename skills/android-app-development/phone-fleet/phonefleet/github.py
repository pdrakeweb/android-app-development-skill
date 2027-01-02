"""Phone tests on GitHub's machines (SPEC 7): starting a job, its results, the caps, and what counts as passed.

Everything goes through the `gh` program, which is signed in already, so no key is read or kept here.
"""
from __future__ import annotations

import calendar
import json
import logging
import math
import os
import re
import secrets
import subprocess
import threading
import time
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterable

from .contracts import Exit, FleetError, ProcessId, Refused

log = logging.getLogger("phonefleet.github")

JOB_MINUTES = 45                # the workflow file has the same limit
QUEUE_MINUTES = 30              # GitHub can take a while to find a machine
OWN_COUNT_CAP = 1000            # a month, when the account's real use cannot be read: other repos may use the allowance too
DOLLARS_A_MINUTE = 0.006        # a Linux machine. The allowance is money, and a Windows minute costs more
IMAGES = {12: "android-31", 16: "android-36", 17: "android-37.0"}
ARTIFACT = "phone-test"
TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "phone-test.yml"
RESULT = "TEST-*.xml"


# --- The caps ----------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Job:
    id: str
    project: str
    waiter: ProcessId               # the `phone test` process
    started_at: float
    minutes: int | None = None      # None while it runs. Then what it used


class Jobs:
    """This month's jobs, on disk. Only the service uses it, so sessions cannot go over a cap together."""

    def __init__(self, path: Path, at_once: int, minutes: int, clock: Callable[[], float] = time.time):
        self.path, self.at_once, self.minutes, self.clock = path, at_once, minutes, clock
        self._lock = threading.RLock()
        self._broken = ""
        self._account: tuple[tuple[int, int], float] | None = None      # what GitHub last said, and for which month
        self._jobs: list[Job] = self._load()

    def _load(self) -> list[Job]:
        try:
            return [Job(j["id"], j["project"], ProcessId(*j["waiter"]), j["started_at"], j["minutes"]) for j in json.loads(self.path.read_text("utf-8"))]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError) as error:     # unknown use must not look like no use
            log.exception("%s cannot be read", self.path)
            self._broken = f"{self.path} cannot be read ({type(error).__name__}), so this month's GitHub minutes are not known. Delete it to count from 0."
            return []

    def _save(self, jobs: list[Job]) -> None:
        month = _month(self.clock())
        jobs = [j for j in jobs if j.minutes is None or _month(j.started_at) == month]
        if jobs == self._jobs:
            return
        new = self.path.with_name(self.path.name + ".new")
        try:
            new.write_text(json.dumps([{"id": j.id, "project": j.project, "waiter": [j.waiter.pid, j.waiter.started],
                                        "started_at": j.started_at, "minutes": j.minutes} for j in jobs]), "utf-8")
            for attempt in range(20):
                try:
                    os.replace(new, self.path)
                    break
                except PermissionError:             # a virus scanner can hold it for a moment
                    if attempt == 19:
                        raise
                    time.sleep(0.05)
        except OSError as error:
            raise FleetError(f"Cannot write {self.path}: {error}. Check that the disk is not full.") from error
        self._jobs = jobs

    def start(self, project: str, waiter: ProcessId, account: float | None) -> str:
        """Takes a place for one job. account: the minutes the whole account used this month, None when it cannot be read.
        A job that runs counts as its longest possible time until it says otherwise."""
        with self._lock:
            if self._broken:
                raise Refused(self._broken)
            self._account = (_month(self.clock()), account) if account is not None else None
            view = self.view()
            if view["running"] >= self.at_once:
                raise Refused(f"{view['running']} GitHub jobs run already, and {self.at_once} is the most.")
            if view["used"] + view["reserved"] + JOB_MINUTES > view["cap"]:
                raise Refused(f"GitHub minutes: {view['used']} used this month and {view['reserved']} held for running jobs, of {view['cap']}. "
                              f"A job can take {JOB_MINUTES}.")
            job = Job("G" + secrets.token_hex(4), project, waiter, self.clock())
            self._save([*self._jobs, job])
            return job.id

    def done(self, job_id: str, minutes: int) -> None:
        with self._lock:
            self._save([replace(j, minutes=max(0, minutes)) if j.id == job_id else j for j in self._jobs])

    def sweep(self, alive: Callable[[ProcessId], bool]) -> None:
        """Nobody can say what the job of a killed `phone test` used, and it may still run. So it keeps its place for the
        longest it can take, and then counts as that."""
        with self._lock:
            late = self.clock() - (JOB_MINUTES + QUEUE_MINUTES) * 60
            self._save([replace(j, minutes=JOB_MINUTES) if j.minutes is None and j.started_at < late and not alive(j.waiter) else j
                        for j in self._jobs])

    def view(self) -> dict:
        with self._lock:
            month = _month(self.clock())
            account = self._account[1] if self._account and self._account[0] == month else None
            own = sum(j.minutes or 0 for j in self._jobs if _month(j.started_at) == month)
            running = sum(j.minutes is None for j in self._jobs)
            return {"running": running, "at_once": self.at_once, "used": max(own, math.ceil(account or 0)), "reserved": running * JOB_MINUTES,
                    "cap": self.minutes if account is not None else min(self.minutes, OWN_COUNT_CAP), "whole_account": account is not None,
                    "trouble": self._broken}


    def words(self) -> str:
        v = self.view()
        if v["trouble"]:
            return f"GitHub: {v['trouble']}"
        text = f"GitHub: {v['running']} of {v['at_once']} jobs running, {v['used']} of {v['cap']} minutes used this month"
        text += "." if v["whole_account"] else ", counting only the fleet's own jobs."
        return text + (" Most of this month's minutes are gone." if v["used"] >= 0.75 * v["cap"] else "")


def _month(at: float) -> tuple[int, int]:
    return time.gmtime(at)[:2]          # GitHub counts in UTC


# --- What counts as passed ---------------------------------------------------------------------------------------------

def verdict(results: Iterable[str], phone_log: str, tests_exit: int | None, expect: int | None = None) -> tuple[Exit, str]:
    """0 only when as many tests reported back as the phone started, and all passed. 1 only when the run was whole and a
    test failed. Everything else is 2: a run that stopped early says nothing about the app."""
    ran, skipped, failed = 0, 0, []
    for text in results:
        try:
            cases = list(ElementTree.fromstring(text).iter("testcase"))
        except ElementTree.ParseError as error:
            return Exit.FLEET_FAILED, f"A result file is damaged ({error}), so the results do not count."
        ran += len(cases)
        for case in cases:
            if case.find("failure") is not None or case.find("error") is not None:
                failed.append(f"{case.get('classname', '').rpartition('.')[2]}.{case.get('name')}")
            skipped += case.find("skipped") is not None
    names = f" Failed: {', '.join(failed[:20])}{f' and {len(failed) - 20} more' if len(failed) > 20 else ''}." if failed else ""
    runs = [int(n) for n in re.findall(r"\bTestRunner\s*: run started: (\d+) tests?\b", phone_log)]
    started = expect if expect is not None else sum(runs) if runs else None
    if expect is not None and runs and sum(runs) != expect:
        return Exit.FLEET_FAILED, f"--expect says {expect} tests, but the phone's log says that {sum(runs)} started.{names}"
    if not ran:
        return Exit.FLEET_FAILED, "No test ran, so this says nothing about the app."
    if tests_exit is None:
        return Exit.FLEET_FAILED, f"The test command did not finish; {ran} tests had reported back.{names}"
    if started is None:
        return Exit.FLEET_FAILED, f"{ran} tests reported back, but the phone's log does not say how many started. Say it with --expect N.{names}"
    if ran != started:
        return Exit.FLEET_FAILED, f"{started} tests should have run and {ran} reported back, so the run is not whole.{names}"
    if failed:
        return Exit.TESTS_FAILED, f"{len(failed)} of {ran} tests failed.{names}"
    if tests_exit:
        return Exit.FLEET_FAILED, f"All {ran} tests passed, but the test command ended with code {tests_exit}. See its output."
    if skipped == ran:
        return Exit.FLEET_FAILED, f"All {ran} tests were skipped, so this says nothing about the app."
    return Exit.OK, f"All {ran - skipped} tests passed{f', {skipped} skipped' if skipped else ''}."


def silent(tasks: Iterable[str], ran: Iterable[str], code: Exit, text: str) -> tuple[Exit, str]:
    """A pass becomes "no result" when a module that was asked for reported no test at all. ran: modules such as ":ui"."""
    asked = {t.rpartition(":")[0] for t in tasks if not t.startswith("-")} - {""}
    if code == Exit.OK and (missing := sorted(asked - set(ran))):
        return Exit.FLEET_FAILED, f"{text} But no test ran in {', '.join(missing)}. Take it out of [[tests]] if it has none."
    return code, text


# --- One repo on GitHub ------------------------------------------------------------------------------------------------

def _gh(*args: str) -> str:
    try:
        done = subprocess.run([programs.need("gh", "Install GitHub's program from cli.github.com, then run `gh auth login`."), *args], capture_output=True, timeout=300, stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    except FileNotFoundError as error:
        raise FleetError("The GitHub program `gh` is not installed or not on the PATH.") from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise FleetError(f"GitHub did not answer: {type(error).__name__}.") from error
    if done.returncode:
        raise GhFailed((done.stderr or done.stdout).decode(errors="replace").strip()[-300:])
    return done.stdout.decode("utf-8", errors="replace")


class GhFailed(FleetError):
    def __init__(self, text: str):
        super().__init__(f"GitHub said no: {text or 'it gave no reason'}")
        self.missing = "HTTP 404" in text or "HTTP 422" in text


class GitHub:
    def __init__(self, repo: str, workflow: str, gh: Callable[..., str] = _gh, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, poll_s: float = 20.0):
        self.repo, self.workflow, self.gh, self.clock, self.sleep, self.poll_s = repo, workflow, gh, clock, sleep, poll_s

    def _api(self, path: str) -> Any:
        try:
            return json.loads(self.gh("api", path))
        except ValueError as error:
            raise FleetError("GitHub's answer could not be read.") from error

    def account_minutes(self) -> float | None:
        """What the whole account used this month, as Linux minutes of the same cost. Public repos cost nothing but are listed
        too, so this can be too high, never too low. None when they cannot be read: that needs a right `gh` may lack."""
        year, month = _month(self.clock())
        try:
            items = self._api(f"users/{self.repo.partition('/')[0]}/settings/billing/usage?year={year}&month={month}")["usageItems"]
            return sum(i["grossAmount"] for i in items if i["product"].lower() == "actions") / DOLLARS_A_MINUTE
        except (FleetError, KeyError, TypeError, AttributeError):
            return None

    def ready(self, commit: str) -> tuple[str, str]:
        """(the full commit, the default branch), or Refused with what is missing."""
        try:
            full = self._api(f"repos/{self.repo}/commits/{commit}")["sha"]
        except GhFailed as error:
            if error.missing:
                raise Refused(f"Commit {commit} is not on GitHub in {self.repo}. Push its branch first; `phone test` never pushes.") from error
            raise
        if not full.startswith(commit):
            raise Refused(f"{commit} is the name of a branch or tag in {self.repo}, not a commit. Give the whole commit.")
        self._refuse_a_stranger(full)
        branch = self._api(f"repos/{self.repo}")["default_branch"]
        try:
            state = self._api(f"repos/{self.repo}/actions/workflows/{self.workflow}")["state"]
        except GhFailed as error:
            if error.missing:
                raise Refused(f"{self.repo} has no .github/workflows/{self.workflow} on {branch}. Copy {TEMPLATE} there, and merge it.") from error
            raise
        if state != "active":
            raise Refused(f"The workflow {self.workflow} of {self.repo} is switched off ({state}).")
        return full, branch

    def _refuse_a_stranger(self, commit: str) -> None:
        """GitHub shows the commits of every fork here too. Their code must not run with this repo's rights."""
        pulls = self._api(f"repos/{self.repo}/commits/{commit}/pulls")
        for pull in pulls:
            home = ((pull.get("head") or {}).get("repo") or {}).get("full_name") or "a deleted fork"
            if home.lower() != self.repo.lower() and not pull.get("merged_at"):
                raise Refused(f"Commit {commit[:12]} comes from {home}, not from {self.repo}. Read it first, then push it to a branch of your own.")

    def start(self, job: str, commit: str, branch: str, android: int, build: Iterable[str], run: Iterable[str]) -> None:
        self.gh("workflow", "run", self.workflow, "--repo", self.repo, "--ref", branch, "-f", f"id={job}", "-f", f"commit={commit}",
                "-f", f"android={android}", "-f", f"api={IMAGES[android]}", "-f", f"build={' '.join(build)}", "-f", f"run={' '.join(run)}")

    def find(self, job: str) -> dict | None:
        """The run with this job's id in its title: starting one does not say which run it became."""
        runs = self._api(f"repos/{self.repo}/actions/workflows/{self.workflow}/runs?event=workflow_dispatch&per_page=50")["workflow_runs"]
        return next((r for r in runs if job in (r.get("display_title") or "").split()), None)

    def wait(self, job: str, told: Callable[[dict], None] = lambda run: None) -> dict:
        """The finished run. A bad connection is tried again for ten minutes."""
        start = heard = self.clock()
        run = None
        while True:
            try:
                run = self._api(f"repos/{self.repo}/actions/runs/{run['id']}") if run else self.find(job)
                heard = self.clock()
            except FleetError:
                if self.clock() - heard > 600:
                    raise
            if run:
                told(run)
                if run["status"] == "completed":
                    return run
            elif self.clock() - start > 300:
                raise FleetError(f"GitHub took the job, but no run with id {job} appeared within 5 minutes. See https://github.com/{self.repo}/actions")
            if self.clock() - start > (JOB_MINUTES + QUEUE_MINUTES) * 60:
                raise FleetError(f"The GitHub run did not finish within {JOB_MINUTES + QUEUE_MINUTES} minutes: {run['html_url']}")
            self.sleep(self.poll_s)

    def jobs(self, run_id: int) -> list[dict]:
        return self._api(f"repos/{self.repo}/actions/runs/{run_id}/jobs")["jobs"]

    def minutes(self, run_id: int) -> int:
        """As GitHub counts them: each job rounded up. What cannot be read counts as the longest."""
        try:
            return sum(max(1, math.ceil((_when(j["completed_at"]) - _when(j["started_at"])) / 60)) for j in self.jobs(run_id)
                       if j.get("runner_name") or j.get("steps"))
        except (FleetError, KeyError, TypeError, ValueError):
            return JOB_MINUTES

    def cancel(self, job: str) -> bool:
        """Only a run this program started: the one with this job's id. True when none runs any more."""
        for attempt in range(6):
            try:
                if run := self.find(job):
                    if run["status"] != "completed":
                        self.gh("run", "cancel", str(run["id"]), "--repo", self.repo)
                    return True
            except FleetError:
                pass
            if attempt < 5:
                self.sleep(5)           # one that was just started takes a moment to appear
        return False

    def result(self, run: dict, commit: str, android: int, folder: Path, expect: int | None = None,
               tasks: Iterable[str] = ()) -> tuple[Exit, str]:
        """Downloads the reports into this folder, and judges them."""
        link = run["html_url"]
        if run["conclusion"] not in ("success", "failure"):
            return Exit.FLEET_FAILED, f"GitHub ended the run early ({run['conclusion']}), so it says nothing about the app: {link}"
        try:
            self.gh("run", "download", str(run["id"]), "--repo", self.repo, "--name", ARTIFACT, "--dir", str(folder))
            summary = json.loads((folder / "summary.json").read_text("utf-8"))
            commit_was, android_was, phone_ok, tests_exit = (summary[k] for k in ("commit", "android", "phone_ok", "tests_exit"))
            phone_log = (folder / "tests.log").read_text("utf-8", errors="replace")
            files = sorted((folder / "results").rglob(RESULT))
            texts = [p.read_text("utf-8", errors="replace") for p in files]
        except (FleetError, OSError, ValueError, KeyError, TypeError):
            return Exit.FLEET_FAILED, f"The tests did not get to run on GitHub{self._where(run['id'])}. See {link}"
        if commit_was != commit or android_was != android:
            return Exit.FLEET_FAILED, f"GitHub tested commit {str(commit_was)[:12]} on Android {android_was}, not what was asked: {link}"
        if not phone_ok:
            return Exit.FLEET_FAILED, f"The phone on GitHub was lost during the tests, so the results do not count: {link}"
        code, text = verdict(texts, phone_log, tests_exit, expect)
        ran = {_module(p.relative_to(folder / "results")) for p, t in zip(files, texts) if "<testcase" in t}
        code, text = silent(tasks, ran, code, text)
        if code == Exit.OK and run["conclusion"] != "success":
            return Exit.FLEET_FAILED, f"{text} But GitHub calls the run failed{self._where(run['id'])}: {link}"
        return code, f"{text} {link}"

    def _where(self, run_id: int) -> str:
        try:
            step = next(s["name"] for j in self.jobs(run_id) for s in j["steps"] if s["conclusion"] == "failure")
        except (FleetError, StopIteration, KeyError, TypeError):
            return ""
        return f": the step \"{step}\" failed"


def _module(path: Path) -> str:
    """":app:ui" for app/ui/build/outputs/..."""
    parts = path.parts
    return "".join(f":{p}" for p in (parts[:parts.index("build")] if "build" in parts else ()))


def _when(text: str) -> int:
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))
