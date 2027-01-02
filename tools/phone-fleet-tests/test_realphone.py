"""Real phones, with a made-up adb and made-up phones. No adb command is run and no phone is touched.

"Fault:" in a test says what was broken on purpose in realphone.py to see that test fail."""
from __future__ import annotations

import re
import tempfile
import traceback
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from phonefleet import realphone
from phonefleet.contracts import FleetError, PhoneDef, Runtime
from phonefleet.realphone import (Difference, PhoneCommands, RealPhoneBackend, compare, keep_log_lines, may_borrow, parse_packages,
                                  registered_app_ids, unfit, valid_app_id)

SERIAL = "MADEUP0SERIAL1"
ALBUM = "org.example.album"
ALBUM_TEST = "org.example.album.test"
BAD_IDS = ["", "*", ".", "..", "com", "com.", ".com", "com..x", "com.x; rm -rf /", "com.x/../..", "com.x/*", "com.*", "com.x y",
           "com.x'", 'com.x"', "com.x\n", "com.x$(reboot)", "com.x`reboot`", "com.x&&reboot", "com.1x", "-rf.x", "com.\u0445",
           "a." + "b" * 300, None, 7]

BATTERY = """Current Battery Service state:
  AC powered: false
  USB powered: true
  Max charging current: 500000
  status: 2
  health: 2
  present: true
  level: {level}
  scale: 100
  voltage: 4123
  temperature: {tenths}
  technology: Li-ion
"""
THERMAL = """IsStatusOverride: false
ThermalEventListeners:
\tcallbacks: 2
Thermal Status: {status}
Cached temperatures:
\tTemperature{{mValue=31.2, mType=3, mName=VIRTUAL-SKIN, mStatus=0}}
HAL Ready: true
"""


@dataclass
class RegisteredPhone:      # the shape of settings.RealPhone
    name: str = "Old Phone"
    serial: str = SERIAL
    android: int = 16
    projects: tuple = ("Cedar",)
    app_ids: dict = field(default_factory=lambda: {"Cedar": (ALBUM, ALBUM_TEST)})


class FakeAdb:
    """Answers as one phone would. `sent` holds every shell command; `cut_at` drops the connection at that command."""

    def __init__(self):
        self.apps = {"android": ("36", "1000"), "com.android.settings": ("36", "1000"), "com.bank.app": ("70", "10101"),
                     "com.google.android.webview": ("6400", "10102")}
        self.files: set[str] = set()
        self.state = "device"
        self.serialno = SERIAL
        self.level, self.tenths, self.heat = 80, 290, 0
        self.release = "16"
        self.log = ""
        self.sent: list[str] = []
        self.asked: list[str] = []
        self.cut_at: str | None = None
        self.on_uninstall = lambda: None
        self.uninstall_answer: str | None = None

    def install(self, *names):
        for name in names:
            self.apps[name] = ("1", str(10200 + len(self.apps)))
            self.files.add(f"/sdcard/Android/data/{name}")

    def ensure_server(self):
        pass

    def _reach(self, serial):
        self.asked.append(serial)
        if self.state == "unauthorized":
            raise FleetError(f"adb -s {serial}: error: device unauthorized.\nThis adb server's $ADB_VENDOR_KEYS is not set")
        if self.state == "gone":
            raise FleetError(f"adb: device '{serial}' not found")

    def run(self, serial, *args, timeout=0):
        assert args == ("get-state",), args
        self._reach(serial)
        return self.state + "\n"

    def shell(self, serial, command, timeout=0):
        self._reach(serial)
        if self.state != "device":
            raise FleetError(f"adb: device {serial} {self.state}")
        self.sent.append(command)
        if self.cut_at and command.startswith(self.cut_at):
            self.state = "gone"
            self._reach(serial)
        return self._answer(command)

    def _answer(self, command):
        if command == "getprop ro.serialno":
            return self.serialno + "\n"
        if command == "getprop ro.build.version.release":
            return self.release + "\n"
        if command == "dumpsys battery":
            return BATTERY.format(level=self.level, tenths=self.tenths)
        if command == "dumpsys thermalservice":
            return THERMAL.format(status=self.heat)
        if command.startswith("pm list packages"):
            return "".join(f"package:{n} versionCode:{v} uid:{u}\n" for n, (v, u) in self.apps.items()) + "fleet-done\n"
        if command.startswith("logcat"):
            return self.log
        if found := re.fullmatch(r"pm uninstall '([\w.]+)'", command):
            if self.uninstall_answer is not None:
                return self.uninstall_answer
            self.apps.pop(found[1])
            self.on_uninstall()
            return "Success\n"
        if command.startswith("rm -rf "):
            self.files -= set(re.findall(r"'([^']+)'", command))
            return "fleet-done\n"
        return ""

    def changes(self):
        return [c for c in self.sent if not re.match(r"getprop |dumpsys |pm list |logcat -d ", c)]


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.adb = FakeAdb()
        self.real = RegisteredPhone()
        self.settings = SimpleNamespace(real_phones=(self.real,), adb_server_port=5237)
        self.phone = PhoneDef("real_1", "real", 16, "normal", 1, "Old Phone", ("Cedar",))
        self.now = 1_800_000_000.0
        self.backend = self.new_backend()

    def new_backend(self):
        return RealPhoneBackend(self.settings, self.adb, self.folder / "notes", clock=lambda: self.now)

    def fails(self, call, *args) -> str:
        """The call raises FleetError. Returns its message, after checking that no error in the chain has the serial number."""
        with self.assertRaises(FleetError) as caught:
            call(*args)
        error = caught.exception
        self.assertNotIn(SERIAL.lower(), "".join(traceback.format_exception(error)).lower())
        while error:
            self.assertNotIn(SERIAL.lower(), str(error).lower())
            error = error.__context__
        return str(caught.exception)

    def lent(self) -> Runtime:
        runtime = self.backend.start(self.phone, False)
        self.adb.install(ALBUM, ALBUM_TEST)
        self.adb.sent.clear()
        return runtime


class AppIds(unittest.TestCase):
    def test_only_full_ids(self):
        # Fault: fullmatch became match in valid_app_id.
        for bad in BAD_IDS:
            with self.subTest(bad):
                self.assertFalse(valid_app_id(bad))
        for good in (ALBUM, ALBUM_TEST, "com.Example_2.App"):
            self.assertTrue(valid_app_id(good))

    def test_one_bad_id_stops_every_command(self):
        # Fault: registered_app_ids skipped the check.
        for bad in BAD_IDS:
            with self.subTest(bad):
                adb = FakeAdb()
                with self.assertRaises(FleetError):
                    PhoneCommands(adb, RegisteredPhone(app_ids={"Cedar": (ALBUM, bad)}))
                self.assertEqual(adb.asked, [])

    def test_a_plain_text_instead_of_a_list(self):
        with self.assertRaises(FleetError):
            registered_app_ids(RegisteredPhone(app_ids={"Cedar": ALBUM}))


class MayBorrow(unittest.TestCase):
    def test_a_registered_project(self):
        self.assertEqual(may_borrow(RegisteredPhone(), "Cedar").app_ids, (ALBUM, ALBUM_TEST))

    def test_everyone_else_is_refused(self):
        # Fault: the check of phone.projects was removed.
        phone = RegisteredPhone(app_ids={"Cedar": (ALBUM,), "Birch": ("org.example.birch",)})
        for project in ("Birch", "cedar", ""):
            answer = may_borrow(phone, project)
            self.assertFalse(answer.allowed)
            self.assertEqual(answer.app_ids, ())
            self.assertIn("owner of this PC", answer.reason)

    def test_no_ids_or_a_bad_one(self):
        self.assertIn("no app ids", may_borrow(RegisteredPhone(app_ids={}), "Cedar").reason)
        for bad in BAD_IDS:
            self.assertFalse(may_borrow(RegisteredPhone(app_ids={"Cedar": (bad,)}), "Cedar").allowed)


class Allowlist(Case):
    def test_nothing_outside_the_list_is_sent(self):
        # Fault: change() no longer checked that the id is registered for this phone.
        commands = PhoneCommands(self.adb, self.real)
        for what, app_id in (("uninstall", "com.bank.app"), ("remove files", "com.bank.app"), ("uninstall", "*"), ("uninstall", ""),
                             ("clear", ALBUM), ("pm uninstall", ALBUM), ("reboot", ALBUM)):
            with self.subTest(what=what, app_id=app_id), self.assertRaises(FleetError):
                commands.change(what, app_id)
        for what in ("reboot", "settings put global x 1", "uninstall", "getprop"):
            with self.subTest(what), self.assertRaises(FleetError):
                commands.read(what)
        self.assertEqual(self.adb.sent, [])

    def test_a_whole_loan_sends_only_these(self):
        # Fault: "am force-stop" was added to the allowed changes and used in the reset.
        runtime = self.lent()
        self.backend.save_logs(self.phone, runtime, str(self.folder / "logs"))
        self.backend.reset(self.phone, runtime)
        self.backend.doctor_lines()
        expected = []
        for app_id in (ALBUM, ALBUM_TEST):
            expected += [f"pm uninstall '{app_id}'", f"rm -rf '/sdcard/Android/data/{app_id}' '/sdcard/Android/media/{app_id}' "
                                                     f"'/sdcard/Android/obb/{app_id}' && echo fleet-done"]
        self.assertEqual(self.adb.changes(), expected)

    def test_adb_is_used_in_one_place(self):
        # Fault: stop() called self._adb.shell itself.
        source = Path(realphone.__file__).read_text("utf-8")
        inside = source[source.index("class PhoneCommands"):source.index("def without_serial")]
        uses = r"_adb\.\w+|\badb\.(?:run|shell)\("
        self.assertEqual(re.findall(uses, source), re.findall(uses, inside))
        self.assertNotRegex(source, r"import subprocess|os\.system")


class Start(Case):
    def test_ready(self):
        self.assertEqual(self.backend.start(self.phone, False), Runtime(SERIAL, 5237))
        self.assertEqual(self.adb.changes(), [])

    def test_not_registered_is_never_touched(self):
        # Fault: a phone that is not registered was taken for the first registered one.
        stranger = PhoneDef("real_9", "real", 16, "normal", 9, "Everyday Pixel")
        emulator = PhoneDef("e", "emulator", 16, "small", 1, "Old Phone")
        for phone in (stranger, emulator):
            for call in (lambda: self.backend.start(phone, False), lambda: self.backend.reset(phone, None),
                         lambda: self.backend.save_logs(phone, Runtime(SERIAL, 5237), str(self.folder))):
                self.assertIn("not a registered", self.fails(call))
            self.assertFalse(self.backend.alive(phone, Runtime(SERIAL, 5237)))
            self.assertEqual(self.backend.running([phone]), {})
        self.assertEqual(self.adb.asked, [])

    def test_registered_twice(self):
        # Fault: the check for a second registration was removed.
        self.settings.real_phones += (RegisteredPhone(name="Second"),)
        self.assertIn("twice", self.fails(self.backend.start, self.phone, False))
        self.assertEqual(self.adb.asked, [])

    def test_not_a_usb_phone(self):
        # Fault: the check of the serial number's shape was removed.
        for serial in ("192.0.2.4:5555", "emulator-5586", "", "-s x", "*"):
            with self.subTest(serial), self.assertRaises(FleetError):
                PhoneCommands(self.adb, RegisteredPhone(serial=serial))

    def test_not_connected(self):
        # Fault: any state was accepted.
        for state, words in (("unauthorized", "tap Allow"), ("offline", "Unplug it"), ("gone", "Check the cable"),
                             ("recovery", "not ready: recovery")):
            with self.subTest(state):
                self.adb.state = state
                self.assertIn(words, self.fails(self.backend.start, self.phone, False))
        self.assertEqual(self.adb.sent, [])

    def test_another_phone_answers(self):
        # Fault: the comparison with ro.serialno was removed.
        for other in ("OTHER2", ""):
            self.adb.serialno = other
            self.assertIn("not Old Phone", self.fails(self.backend.start, self.phone, False))
        self.assertEqual(set(self.adb.sent), {"getprop ro.serialno"})

    def test_battery_and_heat(self):
        # Faults: 30% itself was refused; 40 C itself was accepted; Android's heat level was not looked at.
        for level, tenths, heat, words in ((29, 290, 0, "29%"), (30, 290, 0, ""), (80, 400, 0, "40 C"), (80, 399, 0, ""),
                                           (80, 290, 1, "slowing"), (80, 290, 3, "slowing")):
            with self.subTest(level=level, tenths=tenths, heat=heat):
                self.adb.level, self.adb.tenths, self.adb.heat = level, tenths, heat
                if words:
                    self.assertIn(words, self.fails(self.backend.start, self.phone, False))
                    self.assertIn(words, self.backend.why_unfit(self.phone))
                else:
                    self.backend.start(self.phone, False)
                    self.assertEqual(self.backend.why_unfit(self.phone), "")

    def test_what_cannot_be_read_is_not_fit(self):
        # Fault: a missing heat level counted as cool.
        good_battery, good_thermal = BATTERY.format(level=80, tenths=290), THERMAL.format(status=0)
        self.assertEqual(unfit(good_battery, good_thermal), "")
        for battery, thermal in (("", good_thermal), (good_battery, ""), ("Can't find service: battery", good_thermal),
                                 (good_battery, "Can't find service: thermalservice")):
            self.assertTrue(unfit(battery, thermal))

    def test_an_app_that_was_there_first_is_kept(self):
        # Fault: the check for apps that were there first was removed.
        for name in (ALBUM, "org.example.Album"):       # the phone's storage does not tell upper from lower case
            with self.subTest(name):
                self.adb = FakeAdb()
                self.backend = self.new_backend()
                self.adb.install(name)
                self.assertIn(f"{name} was on Old Phone before", self.fails(self.backend.start, self.phone, False))
                self.fails(self.backend.reset, self.phone, None)
                self.assertIn(name, self.adb.apps)
                self.assertEqual(self.adb.changes(), [])

    def test_a_system_app_registered_by_mistake(self):
        self.real.app_ids = {"Cedar": ("com.android.settings",)}
        self.fails(self.backend.start, self.phone, False)
        self.assertEqual(self.adb.changes(), [])


class Reset(Case):
    def test_removes_the_registered_apps_and_files_only(self):
        self.adb.files = {"/sdcard/Android/data/com.bank.app", "/sdcard/DCIM/1.jpg"}
        before = dict(self.adb.apps)
        runtime = self.lent()
        self.assertEqual(self.backend.reset(self.phone, runtime), runtime)
        self.assertEqual(self.adb.apps, before)
        self.assertEqual(self.adb.files, {"/sdcard/Android/data/com.bank.app", "/sdcard/DCIM/1.jpg"})
        self.assertEqual(self.backend.note(self.phone), "")

    def test_disconnect_at_every_step_is_never_success(self):
        # Faults: an adb error in the middle was taken as a good answer, and the answers were not checked; adb's own error was
        # passed on, or stayed attached, with the serial number in it (fails() saw it).
        for step in ("getprop ro.serialno", "pm list packages", "pm uninstall", "rm -rf", f"pm uninstall '{ALBUM_TEST}'",
                     "dumpsys battery"):
            with self.subTest(step):
                self.adb = FakeAdb()
                self.folder = self.folder / "next"
                self.backend = self.new_backend()
                runtime = self.lent()
                self.adb.cut_at = step
                self.fails(self.backend.reset, self.phone, runtime)
                # Plugged in again, with the manager restarted: the clean-up is finished against the same list.
                self.adb.cut_at, self.adb.state = None, "device"
                self.backend = self.new_backend()
                self.backend.start(self.phone, False)
                self.assertNotIn(ALBUM, self.adb.apps)
                self.assertNotIn(ALBUM_TEST, self.adb.apps)

    def test_a_list_cut_short(self):
        # Fault: the check for the last line was removed.
        whole = "package:android versionCode:36 uid:1000\npackage:com.bank.app versionCode:70 uid:10101\n"
        self.assertEqual(set(parse_packages(whole + "fleet-done\n")), {"android", "com.bank.app"})
        for bad in ("", whole, "fleet-done\n", "package:com.bank.app versionCode:70 uid:10101\nfleet-done\n"):
            with self.assertRaises(FleetError):
                parse_packages(bad)

    def test_android_refuses_to_remove(self):
        # Fault: the check for apps still there after the reset was removed; the false "Success" was believed.
        runtime = self.lent()
        for answer in ("Failure [DELETE_FAILED_DEVICE_POLICY_MANAGER]\n", "", "Success"):
            with self.subTest(answer):
                self.adb.uninstall_answer = answer
                self.fails(self.backend.reset, self.phone, runtime)

    def test_without_a_list_nothing_is_removed(self):
        # Fault: a missing list was taken as an empty one.
        runtime = self.lent()
        for path in (self.folder / "notes").iterdir():
            path.write_text("{", "utf-8")
        self.assertIn("can't be read", self.fails(self.backend.reset, self.phone, runtime))
        for path in (self.folder / "notes").iterdir():
            path.unlink()
        self.assertIn("nothing was removed", self.fails(self.backend.reset, self.phone, runtime))
        self.assertEqual(self.adb.changes(), [])

    def test_an_id_registered_during_the_loan(self):
        # Fault: the reset did not compare the ids with the list from before the loan.
        runtime = self.lent()
        self.real.app_ids = {"Cedar": (ALBUM, ALBUM_TEST, "com.bank.app")}
        self.assertIn("com.bank.app was on", self.fails(self.backend.reset, self.phone, runtime))
        self.assertEqual(self.adb.changes(), [])

    def test_not_ready_again_with_a_low_battery(self):
        # Fault: the reset did not look at the battery.
        runtime = self.lent()
        self.adb.level = 12
        self.assertIn("12%", self.fails(self.backend.reset, self.phone, runtime))
        self.assertNotIn(ALBUM, self.adb.apps)      # it was cleaned first


class OtherApps(Case):
    def test_an_app_that_disappears_is_reported_and_the_phone_stays_in_use(self):
        # Fault: the new list was saved without comparing.
        runtime = self.lent()
        self.adb.on_uninstall = lambda: self.adb.apps.pop("com.bank.app", None)
        self.assertEqual(self.backend.reset(self.phone, runtime), runtime)
        self.assertIn("gone: com.bank.app", self.backend.note(self.phone))
        self.adb.state = "gone"         # unplugged: it must still be told
        lines = self.new_backend().doctor_lines()
        self.assertTrue(any(line.startswith("look:") and "gone: com.bank.app" in line for line in lines), lines)
        self.assertTrue(any("not connected" in line for line in lines), lines)
        self.now += 8 * 24 * 3600
        self.assertEqual(self.backend.note(self.phone), "")

    def test_android_updating_its_apps_is_only_told_in_doctor(self):
        # Fault: an update counted as something to look at.
        runtime = self.lent()
        self.adb.apps["com.google.android.webview"] = ("6500", "10102")
        self.backend.reset(self.phone, runtime)
        self.assertEqual(self.backend.note(self.phone), "")
        self.assertTrue(any(line.startswith("ok:") and "webview" in line for line in self.backend.doctor_lines()))

    def test_each_difference_is_told_once(self):
        runtime = self.lent()
        self.adb.install("com.new.app")
        self.backend.reset(self.phone, runtime)
        self.backend.reset(self.phone, runtime)
        self.assertEqual(sum("com.new.app" in line for line in self.backend.doctor_lines()), 1)

    def test_updates_do_not_push_out_a_lost_app(self):
        # Fault: only the newest five differences were kept, of any sort.
        runtime = self.lent()
        del self.adb.apps["com.bank.app"]
        self.backend.reset(self.phone, runtime)
        for version in range(6500, 6510):
            self.adb.apps["com.google.android.webview"] = (str(version), "10102")
            self.backend.reset(self.phone, runtime)
        self.assertIn("com.bank.app", self.backend.note(self.phone))

    def test_compare(self):
        self.assertEqual(compare({"a": "1", "b": "2", "c": "3", "d": "4"}, {"b": "3", "c": "2", "d": "4", "e": "1"}),
                         Difference(missing=("a",), added=("e",), updated=("b",), changed=("c",)))
        self.assertFalse(compare({"a": "1"}, {"a": "1"}))


class Connection(Case):
    def test_running_needs_start_and_a_connection(self):
        # Fault: a phone that was only plugged in, and never checked, counted as running after a stop.
        self.assertEqual(self.backend.running([self.phone]), {})
        self.lent()
        self.assertEqual(self.new_backend().running([self.phone]), {"real_1": Runtime(SERIAL, 5237)})
        self.adb.state = "offline"
        self.assertEqual(self.backend.running([self.phone]), {})
        self.adb.state = "device"
        self.backend.stop(self.phone, None)
        self.assertEqual(self.backend.running([self.phone]), {})

    def test_stop_sends_nothing(self):
        # Fault: a reset after stop() was allowed.
        runtime = self.lent()
        asked = len(self.adb.asked)
        self.backend.stop(self.phone, runtime)
        self.assertEqual(len(self.adb.asked), asked)
        self.assertIn(ALBUM, self.adb.apps)
        # After stop() the phone is its owner's again, so what is on it is not the fleet's to remove.
        self.fails(self.backend.reset, self.phone, runtime)
        self.fails(self.backend.start, self.phone, False)
        self.assertIn(ALBUM, self.adb.apps)

    def test_alive(self):
        # Fault: any answer from adb counted as alive.
        runtime = self.lent()
        self.assertTrue(self.backend.alive(self.phone, runtime))
        self.assertFalse(self.backend.alive(self.phone, Runtime("OTHER2", 5237)))
        for state in ("offline", "unauthorized", "gone"):
            self.adb.state = state
            self.assertFalse(self.backend.alive(self.phone, runtime))


class Logs(Case):
    def save(self) -> str:
        self.backend.save_logs(self.phone, Runtime(SERIAL, 5237), str(self.folder / "logs"))
        return (self.folder / "logs" / "Old_Phone-logcat.txt").read_text("utf-8")

    def test_only_the_registered_apps_lines(self):
        # Fault: the whole log was written.
        self.lent()
        uid = self.adb.apps[ALBUM][1]
        self.adb.log = ("--------- beginning of main\n"
                        f"12-27 20:14:01.123 {uid}  5123  5140 I Album   : opened on {SERIAL}\n"
                        "12-27 20:14:01.124 10101  5200  5200 D Bank    : balance 12\n"
                        "12-27 20:14:01.125  1000  1500  1500 I Notify  : message from Sam\n"
                        "12-27 20:14:01.126  root     1     1 I init    : private\n"
                        f"a line in another shape {uid} private\n")
        text = self.save()
        self.assertIn("Album   : opened on Old Phone", text)
        for private in ("balance", "Sam", "private", SERIAL):
            self.assertNotIn(private, text)

    def test_a_user_number_shared_with_another_app(self):
        # Fault: numbers shared with other apps were kept.
        self.lent()
        self.adb.apps[ALBUM] = self.adb.apps[ALBUM_TEST] = ("1", "10101")
        self.adb.log = "12-27 20:14:01.124 10101  5200  5200 D Bank    : balance 12\n"
        self.assertNotIn("balance", self.save())

    def test_capped(self):
        # Fault: the cut to LOG_BYTES was removed.
        self.lent()
        line = f"12-27 20:14:01.123 {self.adb.apps[ALBUM][1]}  5123  5140 I Album   : {'x' * 1000}\n"
        self.adb.log = line * (realphone.LOG_BYTES // len(line) + 50) + line.replace("xxx", "last", 1)
        text = self.save()
        self.assertLess(len(text), realphone.LOG_BYTES + 1000)
        self.assertIn("last", text)

    def test_a_line_that_cannot_be_read_is_dropped(self):
        self.assertEqual(keep_log_lines("10200 text\n\n", {10200}), "")


class Doctor(Case):
    def test_no_phone(self):
        self.settings.real_phones = ()
        self.assertEqual(self.backend.doctor_lines(), ["ok: no real phone is registered"])

    def test_good(self):
        self.assertEqual(realphone.doctor_lines(self.settings, self.adb, self.folder / "notes"),
                         ["ok: Old Phone is connected, charged and cool"])

    def test_faults_are_told_without_the_serial_number(self):
        self.real.projects = ("Cedar", "Birch")
        self.adb.release = "17"
        self.adb.install(ALBUM)
        text = "\n".join(self.backend.doctor_lines())
        for words in ("Birch has no app ids", "has Android 17", f"{ALBUM} was on"):
            self.assertIn(words, text)
        for state in ("unauthorized", "offline", "gone"):
            self.adb.state = state
            text += "\n".join(self.backend.doctor_lines())
        self.assertNotIn(SERIAL, text)
        self.assertEqual(self.adb.changes(), [])


if __name__ == "__main__":
    unittest.main()
