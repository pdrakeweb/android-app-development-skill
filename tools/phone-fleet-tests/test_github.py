"""`phone test` and its GitHub jobs, against a made-up GitHub. Nothing here reaches the real one.
"Fault:" names the change that was made once to see the test fail."""
from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from phonefleet import cli as cli_module, github, testrun
from phonefleet.cli import Cli
from phonefleet.client import Client
from phonefleet.contracts import Exit, FleetError, PhoneState, ProcessId, Refused
from phonefleet.github import GhFailed, GitHub, Jobs, verdict
from tests.test_client import FakeWinproc
from tests.test_service import OWNER, Fleet

SHA = "0123456789abcdef0123456789abcdef01234567"
WAITER = ProcessId(7, 7)
CONFIG = """
[[tests]]
project = "Cedar"
repo = "someone/app"
build = [":ui:assembleDebugAndroidTest"]
run = [":ui:connectedDebugAndroidTest"]
"""


def xml(passed=3, failed=0, skipped=0):
    """As the Android Gradle plugin wrote it in a real run."""
    cases = [f'<testcase name="p{n}" classname="a.b.Ui" time="1"/>' for n in range(passed)]
    cases += [f'<testcase name="f{n}" classname="a.b.Ui" time="1"><failure>no</failure></testcase>' for n in range(failed)]
    cases += [f'<testcase name="s{n}" classname="a.b.Ui" time="1"><skipped/></testcase>' for n in range(skipped)]
    return f'<?xml version="1.0"?><testsuites tests="1"><testsuite name="a.b.Ui">{"".join(cases)}</testsuite></testsuites>'


def log(*started):
    return "".join(f"12-28 02:23:50.1  3253  3532 I TestRunner: run started: {n} tests\n12-28 02:23:56.8  3253  3532 I TestRunner: started: x(a.b.Ui)\n"
                   for n in started)


class Verdict(unittest.TestCase):
    def test_what_counts(self):
        # Faults: each `if` of verdict() taken out in turn.
        for what, args, code in (
                ("all passed", ([xml(17), xml(3)], log(17, 3), 0), 0),
                ("one failed", ([xml(2, 1)], log(3), 1), 1),
                ("stopped early, as in a real run", ([xml(9, 1)], log(17), 1), 2),
                ("one package never reported", ([xml(17)], log(17, 3), 1), 2),
                ("nothing ran", ([], log(3), 1), 2),
                ("an empty result file", ([xml(0)], "", 0), 2),
                ("a damaged file", ([xml(3), "<testsuites><testsu"], log(3), 0), 2),
                ("the log does not say how many", ([xml(3)], "", 0), 2),
                ("but the caller does", ([xml(3)], "", 0, 3), 0),
                ("fewer than the caller expects", ([xml(3)], log(3), 0, 4), 2),
                ("passed, but Gradle failed", ([xml(3)], log(3), 1), 2),
                ("the command never finished", ([xml(3)], log(3), None), 2),
                ("all skipped", ([xml(0, 0, 3)], log(3), 0), 2),
                ("some skipped", ([xml(2, 0, 1)], log(3), 0), 0)):
            with self.subTest(what):
                got, text = verdict(*args)
                self.assertEqual((got, bool(text)), (code, True), text)
        self.assertIn("--expect", verdict([xml(3)], "", 0)[1])
        self.assertIn("Ui.f0", verdict([xml(2, 1)], log(3), 1)[1])


class Caps(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path, self.now, self.gone = Path(folder.name) / "github.json", 1798700000.0, set()      # 31 December 2026
        self.jobs = self.open()

    def open(self, at_once=3, minutes=1800):
        return Jobs(self.path, at_once, minutes, lambda: self.now)

    def start(self, account=None):
        return self.jobs.start("P", WAITER, account)

    def test_only_so_many_at_once(self):
        # Fault: > for >=.
        a, *_ = [self.start() for _ in range(3)]
        with self.assertRaisesRegex(Refused, "3 GitHub jobs run already"):
            self.start()
        self.jobs.done(a, 5)
        self.start()

    def test_the_month(self):
        # Faults: running jobs not reserved; OWN_COUNT_CAP not used; the account's figure not used; _month always the same.
        self.jobs = self.open(at_once=40)
        self.jobs.done(self.start(), 900)
        self.start(), self.start()                      # 900 + 2 x 45, and one more fits in 1,000 no longer
        with self.assertRaisesRegex(Refused, "900 used this month and 90 held"):
            self.start()
        self.start(account=1500.0)                      # the whole account can be read, so the full cap counts
        with self.assertRaisesRegex(Refused, "1700 used"):
            self.start(account=1700.0)
        self.now += 86400
        self.assertEqual(self.jobs.view()["used"], 0)
        self.start()

    def test_it_is_kept_and_a_broken_file_is_not_zero(self):
        # Fault: _load that returns [] without setting _broken.
        self.jobs.done(self.start(), 12)
        self.assertEqual(self.open().view()["used"], 12)
        self.path.write_text("{", "utf-8")
        self.jobs = self.open()
        with self.assertRaisesRegex(Refused, "not known"):
            self.start()
        self.assertIn("cannot be read", self.jobs.words())

    def test_the_job_of_a_killed_phone_test_counts_in_full(self):
        # Faults: sweep() that drops it; one that does not look at the time.
        self.start()
        self.gone.add(WAITER)
        self.jobs.sweep(lambda p: p not in self.gone)
        self.assertEqual(self.jobs.view()["running"], 1)
        self.now += 76 * 60
        self.jobs.sweep(lambda p: p not in self.gone)
        self.assertEqual((self.jobs.view()["running"], self.jobs.view()["used"]), (0, 45))

    def test_a_warning_at_three_quarters(self):
        self.jobs.done(self.start(), 750)
        self.assertIn("Most of this month's", self.jobs.words())


class FakeGh:
    """Answers as `gh` does. Settings say what goes wrong."""

    def __init__(self):
        self.calls, self.runs, self.cancelled = [], {}, []
        self.pushed = self.workflow = True
        self.conclusion, self.refuse, self.lost_answer, self.billing = "success", False, False, None
        self.files = {"tests.log": log(3), "results/ui/build/outputs/androidTest-results/TEST-a.xml": xml(3)}
        self.summary = {"phone_ok": True, "tests_exit": 0}
        self.steps_until_done = 2
        self.sha, self.pulls = SHA, []

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "api":
            return json.dumps(self.api(args[1]))
        if args[:2] == ("workflow", "run"):
            if self.refuse:
                raise GhFailed("HTTP 403: no")
            fields = dict(a.split("=", 1) for a in args if "=" in a)
            number = 100 + len(self.runs)
            self.runs[number] = {"id": number, "display_title": f"Phone test {fields['id']} on Android {fields['android']}", "status": "queued",
                                 "conclusion": None, "html_url": f"https://github.com/x/runs/{number}", "fields": fields, "looks": 0}
            if self.lost_answer:
                raise FleetError("GitHub did not answer: TimeoutExpired.")
            return ""
        if args[:2] == ("run", "cancel"):
            self.cancelled.append(int(args[2]))
            self.runs[int(args[2])].update(status="completed", conclusion="cancelled")
            return ""
        if args[:2] == ("run", "download"):
            if self.files is None:
                raise GhFailed("no artifact matches")
            fields, folder = self.runs[int(args[2])]["fields"], Path(args[args.index("--dir") + 1])
            summary = {"commit": fields["commit"], "android": int(fields["android"]), **self.summary}
            for name, text in {**self.files, "summary.json": json.dumps(summary)}.items():
                (folder / name).parent.mkdir(parents=True, exist_ok=True)
                (folder / name).write_text(text, "utf-8")
            return ""
        raise AssertionError(args)

    def api(self, path):
        if path.endswith("/pulls"):
            return self.pulls
        if "/commits/" in path:
            if not self.pushed:
                raise GhFailed("No commit found (HTTP 422)")
            return {"sha": self.sha}
        if "/billing/" in path:
            if self.billing is None:
                raise GhFailed("Not Found (HTTP 404)")
            return {"usageItems": self.billing}
        if path.endswith("/jobs"):
            return {"jobs": [{"started_at": "2026-12-31T10:00:00Z", "completed_at": "2026-12-31T10:12:10Z", "runner_name": "r",
                              "steps": [{"name": "Build the app and its tests", "conclusion": "failure"}]}]}
        if "/runs?" in path:
            return {"workflow_runs": list(self.runs.values())}
        if "/actions/runs/" in path:
            run = self.runs[int(path.rpartition("/")[2])]
            run["looks"] += 1
            if run["looks"] >= self.steps_until_done and run["status"] != "completed":
                run.update(status="completed", conclusion=self.conclusion)
            return run
        if "/actions/workflows/" in path:
            if not self.workflow:
                raise GhFailed("Not Found (HTTP 404)")
            return {"state": "active"}
        return {"default_branch": "main"}


class PhoneTest(unittest.TestCase):
    def setUp(self):
        self.fleet = Fleet(self, phones=2)
        (self.fleet.home / "config.toml").write_text(CONFIG, "utf-8")
        self.gh, self.now = FakeGh(), 1798700000.0
        self.commands, self.top, self.gradle = [], Path(self.fleet.home) / "app", 0
        self.interrupt = False

        def sleep(seconds):
            if self.interrupt:
                raise KeyboardInterrupt
            self.now += seconds
        real = self.real = testrun.TestRun
        self.patch(testrun, "TestRun", lambda cli, args: real(cli, args, lambda repo, flow: GitHub(repo, flow, self.gh, lambda: self.now, sleep)))
        self.patch(real, "_checkout", lambda run: self.checkout())

    def patch(self, *args):
        patch = mock.patch.object(*args)
        patch.start()
        self.addCleanup(patch.stop)

    def checkout(self):
        return self.top

    def not_here(self):
        def refuse():
            raise Refused("this folder is at another commit.")
        self.checkout = refuse

    def phone(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        owners = SimpleNamespace(current_owner=lambda cwd: OWNER)
        code = Cli(Client(self.fleet.home, FakeWinproc(self.fleet)), owners, out, err, poll_s=0.02, watch_s=0.05).run(
            ["test", "--project", "cedar", "--commit", SHA[:10], *argv, "--json"])
        self.err = err.getvalue()
        return code, json.loads(out.getvalue())

    def github(self):
        return self.fleet.service.github.view()

    def test_on_github(self):
        code, data = self.phone("--where", "github", "--android", "12,17")
        self.assertEqual((code, [(r["android"], r["where"], r["exit"]) for r in data["results"]]), (0, [(12, "GitHub", 0), (17, "GitHub", 0)]), self.err)
        fields = [r["fields"] for r in self.gh.runs.values()]
        self.assertEqual([(f["commit"], f["android"], f["api"], f["run"]) for f in fields],
                         [(SHA, a, api, ":ui:connectedDebugAndroidTest") for a, api in (("12", "android-31"), ("17", "android-37.0"))])
        self.assertEqual((self.github()["running"], self.github()["used"]), (0, 26))        # 12 min 10 s is 13, twice
        self.assertTrue((Path(data["reports"]) / "android-12" / "tests.log").is_file())
        self.assertEqual(self.gh.cancelled, [])

    def test_results_that_do_not_count(self):
        # Faults: each check of GitHub.result() taken out in turn.
        good = dict(files=self.gh.files, summary=self.gh.summary, conclusion="success")
        for what, change, code, text in (
                ("tests failed", dict(files={**good["files"], "results/ui/build/outputs/TEST-b.xml": xml(2, 1), "tests.log": log(6)}, conclusion="failure",
                                      summary={"phone_ok": True, "tests_exit": 1}), 1, "Ui.f0"),
                ("the build failed", dict(files=None, conclusion="failure"), 2, "Build the app"),
                ("the phone was lost", dict(summary={"phone_ok": False, "tests_exit": 0}), 2, "lost"),
                ("the machine was lost", dict(conclusion="cancelled"), 2, "ended the run early"),
                ("out of time", dict(conclusion="timed_out"), 2, "ended the run early"),
                ("another commit", dict(summary={**good["summary"], "commit": "f" * 40}), 2, "not what was asked"),
                ("no summary of the tests", dict(summary={"phone_ok": True}), 2, "did not get to run"),
                ("a later step failed", dict(conclusion="failure"), 2, "calls the run failed"),
                ("no tests ran", dict(files={"tests.log": ""}), 2, "No test|did not get")):
            with self.subTest(what):
                for key, value in {**good, **change}.items():
                    setattr(self.gh, key, value)
                got, data = self.phone("--where", "github", "--android", "12")
                self.assertEqual(got, code, data)
                self.assertRegex(data["results"][0]["text"], text)
                self.assertEqual(self.github()["running"], 0)

    def test_refused_before_a_job_starts(self):
        for what, value, text in (("pushed", False, "Push its branch first"), ("workflow", False, "phone-test.yml there, and merge")):
            with self.subTest(what):
                setattr(self.gh, what, value)
                code, data = self.phone("--where", "github")
                setattr(self.gh, what, True)
                self.assertEqual(code, 3)
                self.assertIn(text, data["error"])
        self.gh.refuse = True
        code, data = self.phone("--where", "github")
        self.assertEqual((code, self.gh.runs, self.github()["running"], self.github()["used"]), (2, {}, 0, 0), data)

    def test_a_job_nobody_waits_for_is_stopped(self):
        # Faults: run() without its finally; _start() without its last except.
        self.gh.steps_until_done, self.interrupt = 99, True
        self.assertEqual(self.phone("--where", "github", "--android", "12,16")[0], cli_module.INTERRUPTED)
        self.assertEqual((self.gh.cancelled, self.github()["running"]), ([100, 101], 0))
        self.interrupt, self.gh.lost_answer = False, True       # GitHub took it, but the answer never came
        self.assertEqual(self.phone("--where", "github", "--android", "12")[0], 2)
        self.assertEqual((self.gh.cancelled[2:], self.github()["running"]), ([102], 0))

    def test_the_caps_hold_across_sessions(self):
        self.fleet.service.github.at_once = 1
        self.fleet.service.github.start("Birch", WAITER, None)
        code, data = self.phone("--where", "github")
        self.assertEqual((code, self.gh.runs), (3, {}))
        self.assertIn("1 GitHub jobs run already", data["error"])

    def test_the_accounts_own_figure(self):
        # Fault: minutes added up without their price: 480 on Windows cost as much as 800 on Linux.
        self.gh.billing = [{"product": "Actions", "unitType": "Minutes", "quantity": 1000, "grossAmount": 6.0}, {"product": "actions", "unitType": "minutes", "quantity": 480, "grossAmount": 4.8},
                           {"product": "Actions", "unitType": "GigabyteHours", "quantity": 9, "grossAmount": 0.003},
                           {"product": "Copilot", "unitType": "minutes", "quantity": 9, "grossAmount": 9.0}]
        code, data = self.phone("--where", "github")
        self.assertEqual(code, 3)
        self.assertIn("1801 used this month", data["error"])

    # auto

    def test_a_long_wait_goes_to_github(self):
        # Fault: `leave` that never says True.
        self.fleet.engine.lending = False               # its tickets say: about 2 minutes
        self.patch(testrun, "LONG_WAIT_S", 60)
        self.here()
        code, data = self.phone("--android", "12")
        self.assertEqual((code, data["results"][0]["where"]), (0, "GitHub"), self.err)
        self.assertFalse([t for t in self.fleet.engine.tickets.values() if not t.ended and not t.loan], "it is still in the line")

    def test_a_short_wait_stays_here(self):
        self.here()
        code, data = self.phone("--android", "12")
        self.assertEqual((code, data["results"][0]["where"], self.gh.runs), (0, "here", {}), self.err)

    def test_a_phone_that_does_not_start_here_sends_the_test_to_github(self):
        # Faults: `failed` left out in leave(); phones that were broken before counted too.
        self.fleet.engine.lending = False
        self.fleet.engine.put("p1", state=PhoneState.OUT_OF_USE, note="it did not boot")     # before this test: no reason to leave
        self.here()
        looks, real = [], self.real._broken

        def broken(run, android):
            looks.append(1)
            if len(looks) == 4:
                self.assertEqual(self.gh.runs, {})
                self.fleet.engine.put("p2", state=PhoneState.OUT_OF_USE, note="it did not boot")
            return real(run, android)
        self.patch(self.real, "_broken", broken)
        code, data = self.phone("--android", "12")
        self.assertEqual((code, data["results"][0]["where"]), (0, "GitHub"), self.err)
        self.assertIn("p2 did not start here", self.err)

    def test_a_phone_lost_here_means_the_test_runs_on_github(self):
        # Fault: the except in _here() without _overflow().
        self.here(lost=True)
        code, data = self.phone("--android", "12")
        self.assertEqual((code, [r["where"] for r in data["results"]]), (0, ["GitHub"]), self.err)

    def test_no_github_means_waiting_here(self):
        # Fault: _overflow() that lets Refused through.
        self.fleet.engine.lending, self.gh.workflow = False, False
        self.patch(testrun, "LONG_WAIT_S", 60)
        self.here()
        real = testrun.GitHub.ready

        def ready(hub, commit):
            self.fleet.engine.lending = True            # a phone comes free after GitHub said no
            return real(hub, commit)
        self.patch(testrun.GitHub, "ready", ready)
        code, data = self.phone("--android", "12")
        self.assertEqual((code, data["results"][0]["where"]), (0, "here"), self.err)
        self.assertEqual(self.err.count("GitHub cannot take this test"), 1)

    def test_a_job_that_may_have_started_is_stopped_before_waiting_here(self):
        # Fault: _start() without its last except: the test then runs here and on GitHub.
        self.fleet.engine.lending, self.gh.lost_answer = False, True
        self.patch(testrun, "LONG_WAIT_S", 60)
        self.here()
        real = testrun.GitHub.cancel

        def cancel(hub, job):
            self.fleet.engine.lending = True
            return real(hub, job)
        self.patch(testrun.GitHub, "cancel", cancel)
        patch = mock.patch.object(testrun.GitHub, "ready", side_effect=lambda commit: (setattr(self.fleet.engine, "lending", True), (SHA, "main"))[1])
        patch.start()
        self.addCleanup(patch.stop)
        code, data = self.phone("--android", "12")
        self.assertEqual((code, [r["where"] for r in data["results"]], self.gh.cancelled), (0, ["here"], [100]), self.err)

    def test_another_commit_here_goes_to_github(self):
        self.not_here()
        self.assertEqual(self.phone("--android", "12")[1]["results"][0]["where"], "GitHub")
        code, data = self.phone("--android", "12", "--where", "local")
        self.assertEqual(code, 3)
        self.assertIn("another commit", data["error"])

    # here

    def here(self, build=0, tests=0, started=(3,), result=None, lost=False):
        """Instead of Gradle and adb: what they would leave behind."""
        folder = self.top / "ui" / "build" / "outputs" / "androidTest-results" / "connected"
        folder.mkdir(parents=True, exist_ok=True)
        old = folder / "TEST-old.xml"
        old.write_text(xml(50), "utf-8")
        os.utime(old, (1, 1))                           # of an earlier run: it must not count
        real = Cli.nested

        def nested(cli, argv, out):
            self.commands.append(argv)
            if argv[0] == "build":
                return build
            if argv[0] == "exec":
                if "logcat" in argv and "-d" in argv:
                    out.write(log(*started))
                    return 0
                if "--continue" in argv:
                    (folder / "TEST-new.xml").write_text(result or xml(3), "utf-8")
                    out.write(json.dumps({"ok": False, "exit": 2, "error": "The phone was lost"} if lost else {"ok": True, "loan": "L", "exit": tests}))
                else:
                    out.write(json.dumps({"ok": True, "loan": "L", "exit": 0}))
                return 0
            return real(cli, argv, out)
        self.patch(Cli, "nested", nested)

    def test_results_from_a_phone_here(self):
        # Faults: the time of the files not looked at; `lost` not looked at.
        for what, args, code in (("passed", {}, 0), ("failed", dict(tests=1, result=xml(2, 1)), 1), ("not whole", dict(tests=1, started=(5,)), 2),
                                 ("not built", dict(build=1), 2), ("the phone was lost", dict(lost=True, tests=1, result=xml(2, 1)), 2)):
            with self.subTest(what):
                self.here(**args)
                self.assertEqual(self.phone("--where", "local", "--android", "12")[0], code, self.err)
                self.assertFalse([l for l in self.fleet.engine.view().loans if not l.ended], "the phone was not given back")

    def test_a_failed_test_is_said_even_when_another_version_has_no_result(self):
        # Fault: the two codes in _report() the other way round.
        run = mock.Mock(results=[{"android": 12, "where": "here", "exit": 1, "text": ""}, {"android": 17, "where": "here", "exit": 2, "text": ""}],
                        androids=(12, 17), folder="", cli=SimpleNamespace(json=False, out=io.StringIO()))
        self.assertEqual(self.real._report(run), 1)
        self.assertIn("Android 17, here: NO RESULT", run.cli.out.getvalue())


class Checkout(unittest.TestCase):
    def test_only_the_very_commit(self):
        # Faults: `status` not looked at; the two commits not compared.
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(folder.name)

        def git(*args):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q")
        Path("gradlew.bat").write_text("")
        git("add", "."), git("commit", "-qm", "one")
        first = git("rev-parse", "HEAD")
        look = lambda commit: testrun.TestRun._checkout(SimpleNamespace(args=SimpleNamespace(commit=commit)))
        self.assertEqual(look(first[:8]).resolve(), Path(folder.name).resolve())
        Path("new.txt").write_text("x")
        with self.assertRaisesRegex(Refused, "changes"):
            look(first)
        git("add", "."), git("commit", "-qm", "two")
        with self.assertRaisesRegex(Refused, "another commit"):
            look(first)
        with self.assertRaisesRegex(Refused, "does not have"):
            look("f" * 40)


class Template(unittest.TestCase):
    def test_the_workflow_file(self):
        text = (Path(__file__).resolve().parent.parent / "templates" / "phone-test.yml").read_text("utf-8")
        self.assertIn(f"timeout-minutes: {github.JOB_MINUTES}\n", text)
        self.assertIn("permissions:\n  contents: read\n", text)
        self.assertNotIn("secrets.", text)
        self.assertEqual({line.split("uses:")[1].strip().split("/")[0] for line in text.splitlines() if "uses:" in line}, {"actions"})
        for part in text.split("run: |")[1:]:           # Fault: an input written straight into a script, which could then be any command
            self.assertNotIn("${{", part.split("\n      - ")[0])


if __name__ == "__main__":
    unittest.main()
