"""The five checks, with recorded-style answers. "Fault:" says what was broken once to see the test fail."""
import unittest

from phonefleet import checks
from phonefleet.adb import CommandFailed, PhoneLost

SERIAL, NAME = "emulator-5586", "fleet_a12_small_1"
CLEAN = ("android", "com.android.settings", "com.google.android.gms")
POLICY = """WINDOW MANAGER POLICY STATE (dumpsys window policy)
    mSafeMode=false mSystemReady=true
    KeyguardServiceDelegate
      showing=false
      inputRestricted=false
      occluded=false
      secure=false
      deviceHasKeyguard=true
      KeyguardStateMonitor
        mIsShowing=false
        mSimSecure=false
"""


class Phone:
    """Answers by the start of the command. An exception is raised, a list is used up one by one."""

    def __init__(self):
        self.time = 1_800_000_000.0
        self.ahead, self.trips = 0.0, [0.2]         # how far the phone's clock is ahead, and how long each question takes
        self.name = NAME
        self.asked = []
        self.says = {"getprop sys.boot_completed": "1\n", "service check package": "Service package: found\n",
                     "pm path android": "package:/system/framework/framework-res.apk\n",
                     "pm list packages": "".join(f"package:{p}\n" for p in CLEAN), "dumpsys window policy": POLICY + "  mKeyguardShowing=false\n"}

    def now(self):
        return self.time

    def console(self, serial, *args, timeout):
        if isinstance(self.name, Exception):
            raise self.name
        return self.name

    def shell(self, serial, command, timeout):
        self.asked.append(command)
        if command.startswith("date") and "date" not in self.says:
            trip = self.trips.pop(0) if len(self.trips) > 1 else self.trips[0]
            self.time += trip
            return f"{self.time - trip / 2 + self.ahead:.6f}\n"
        answer = next(v for k, v in self.says.items() if command.startswith(k))
        if isinstance(answer, Exception):
            raise answer
        return answer


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.phone = Phone()

    def run_all(self):
        return {c.name: c for c in checks.run_all(self.phone, SERIAL, NAME, CLEAN, self.phone.now)}

    def only_failure(self, name, words):
        result = self.run_all()
        self.assertEqual([n for n, c in result.items() if not c.ok], [name])
        self.assertRegex(result[name].reason, words)
        return result[name]

    def test_a_clean_phone_passes_all_five(self):
        result = self.run_all()
        self.assertEqual(tuple(result), checks.NAMES)
        self.assertEqual(checks.failed(result.values()), "")
        self.assertTrue(all(c.ok for c in result.values()))

    def test_another_phone_on_the_port(self):
        # Fault: check_name compared nothing. The other phone passed the other four checks.
        self.phone.name = "cedar_phone31"
        result = self.run_all()
        self.assertFalse(any(c.ok for c in result.values()))
        self.assertIn("cedar_phone31", result["name"].reason)
        self.assertFalse(result["name"].may_settle)
        self.assertEqual(self.phone.asked, [])          # nothing is asked of someone else's phone

    def test_what_cannot_be_read_fails(self):
        # Fault: each except clause returned a pass.
        lost, refused = PhoneLost("no answer"), CommandFailed("no", 1, "")
        for command, name in (("getprop sys.boot_completed", "up"), ("service check package", "up"), ("pm path android", "up"),
                              ("pm list packages", "packages"), ("date", "clock"), ("dumpsys window policy", "lock screen")):
            for answer in (lost, refused, "", "nonsense\n"):
                with self.subTest(command=command, answer=answer):
                    self.phone = Phone()
                    self.phone.says[command] = answer
                    self.only_failure(name, ".")
        for error in (lost, refused):
            self.phone = Phone()
            self.phone.name = error
            self.assertFalse(any(c.ok for c in self.run_all().values()))

    def test_a_service_that_is_not_found(self):
        # Fault: "found" searched instead of "package: found"; "not found" holds it too.
        self.phone.says["service check package"] = "Service package: not found\n"
        self.only_failure("up", "package service")

    def test_an_app_too_many(self):
        # Fault: the comparison turned round (clean - now).
        self.phone.says["pm list packages"] += "package:com.example.left\n"
        self.assertFalse(self.only_failure("packages", "com.example.left").may_settle)

    def test_no_clean_list_is_no_pass(self):
        self.assertFalse(checks.check_packages(self.phone, SERIAL, ()).ok)

    def test_clock_off_by_six_seconds(self):
        # Fault: CLOCK_LIMIT_S set to 60.
        for ahead, words in ((6, "6 seconds ahead"), (-6, "6 seconds behind")):
            self.phone.ahead = ahead
            self.assertTrue(self.only_failure("clock", words).may_settle)
        for ahead in (4.8, -4.8):
            self.phone.ahead = ahead
            self.assertTrue(self.run_all()["clock"].ok)

    def test_a_slow_answer_does_not_look_like_a_wrong_clock(self):
        # Fault: compared with the time after the answer only; 8 seconds of waiting then looked like a slow clock.
        self.phone.trips = [12, 0.3]
        self.assertTrue(self.run_all()["clock"].ok)

    def test_a_clock_that_was_never_read_closely_is_no_pass(self):
        # Fault: `and` changed to `or` in the pass rule. A clock 6 s off then passed when the answer took 12 s.
        self.phone.trips, self.phone.ahead = [12], 6
        self.only_failure("clock", "closely enough")

    def test_lock_screen(self):
        # Fault: mIsShowing and mKeyguardShowing left out of the search, one at a time.
        full = self.phone.says["dumpsys window policy"]
        for old in ("      showing=false", "mIsShowing=false", "mKeyguardShowing=false"):
            self.phone.says["dumpsys window policy"] = full.replace(old, old.replace("false", "true"))
            with self.subTest(old):
                self.only_failure("lock screen", "showing")
        self.phone.says["dumpsys window policy"] = full.replace("secure=false", "secure=true")
        self.only_failure("lock screen", "PIN")


if __name__ == "__main__":
    unittest.main()
