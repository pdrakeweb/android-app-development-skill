"""avd.py in a temp folder with a made-up SDK. "Fault:" says what was broken once to see the test fail."""
import tempfile
import unittest
from pathlib import Path

from phonefleet.avd import SNAPSHOT, Avds, Record
from phonefleet.contracts import FleetError, PhoneDef

IMAGES = {"android-31/google_apis": "12", "android-36/google_apis": "7", "android-37.0/google_apis_playstore": "7"}


def make_sdk(sdk: Path) -> None:
    for image, revision in IMAGES.items():
        folder = sdk / "system-images" / image / "x86_64"
        folder.mkdir(parents=True)
        (folder / "source.properties").write_text(f"Pkg.Desc=System Image\nPkg.Revision={revision}\nAndroidVersion.ApiLevel=31\n")
    (sdk / "emulator").mkdir()
    (sdk / "emulator" / "source.properties").write_text("Pkg.Revision=37.2.13\nPkg.BuildId=16740729")


def phone(android=12, screen="small", name=None):
    name = name or f"fleet_a{android}_{screen}_1"
    return PhoneDef(name, "emulator", android, screen, 1, name)


def save_snapshot(folder: Path) -> None:
    where = folder / "snapshots" / SNAPSHOT
    where.mkdir(parents=True, exist_ok=True)
    (where / "snapshot.pb").write_bytes(b"x" * 1000)
    (where / "ram.bin").write_bytes(b"x")


class AvdTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.sdk, self.home = Path(temp.name) / "sdk", Path(temp.name) / "avd"
        make_sdk(self.sdk)
        self.avds = Avds(self.sdk, self.home)

    def config(self, p):
        return dict(line.split("=", 1) for line in (self.avds.folder(p.name) / "config.ini").read_text().splitlines())

    def test_definitions(self):
        for android, folder, memory in ((12, "android-31\\google_apis", "2048M"), (16, "android-36\\google_apis", "2560M"),
                                        (17, "android-37.0\\google_apis_playstore", "4096M")):
            p = phone(android)
            self.avds.ensure(p)
            config = self.config(p)
            self.assertEqual(config["image.sysdir.1"], f"system-images\\{folder}\\x86_64\\")
            self.assertEqual(config["hw.ramSize"], memory)
            self.assertLessEqual(int(config["hw.cpu.ncore"]), 4)
            self.assertEqual((config["hw.lcd.width"], config["hw.lcd.height"], config["hw.lcd.density"]), ("720", "1600", "320"))
            self.assertIn(f"path={self.avds.folder(p.name)}\n", (self.home / f"{p.name}.ini").read_text())
        self.avds.ensure(phone(screen="normal"))
        self.assertEqual(self.config(phone(screen="normal"))["hw.lcd.width"], "1080")

    def test_other_definitions_are_never_touched(self):
        # Fault: own_name returned every name.
        for name in ("cedar_phone31", "Fleet_a", "fleet_", "fleet_..\\birch_a", "fleet_a/../../x", "", "xfleet_a"):
            for do in (lambda: self.avds.ensure(phone(name=name)), lambda: self.avds.forget(name), lambda: self.avds.folder(name)):
                with self.subTest(name), self.assertRaisesRegex(FleetError, "not one of the fleet's"):
                    if not name:
                        self.avds.folder(name)
                    do()
        self.assertFalse(self.home.exists())

    def test_a_pointer_to_someone_elses_folder(self):
        self.home.mkdir()
        (self.home / "fleet_a12_small_1.ini").write_text("path=C:\\elsewhere\\birch_a.avd\n")
        with self.assertRaisesRegex(FleetError, "not touched"):
            self.avds.ensure(phone())

    def kept(self, p):
        self.avds.ensure(p)
        save_snapshot(self.avds.folder(p.name))
        self.avds.keep(p, Record(self.avds.fingerprint(p), ("android", "a.b"), "id", 90.5))

    def test_the_record_is_kept_until_something_changes(self):
        p = phone()
        self.kept(p)
        self.avds.ensure(p)
        self.assertEqual(self.avds.record(p), Record(self.avds.fingerprint(p), ("android", "a.b"), "id", 90.5))

    def test_a_new_emulator_or_image_means_rebuild(self):
        # Fault: the emulator's, then the image's version left out of the fingerprint.
        for path in ("emulator/source.properties", "system-images/android-31/google_apis/x86_64/source.properties"):
            p = phone()
            self.kept(p)
            file = self.sdk / path
            file.write_text(file.read_text().replace("Pkg.Revision=", "Pkg.Revision=9"))
            with self.subTest(path):
                self.assertIsNone(self.avds.record(p))

    def test_a_changed_definition_is_put_back_and_means_rebuild(self):
        # Fault: forget() left out of ensure().
        p = phone()
        self.kept(p)
        config = self.avds.folder(p.name) / "config.ini"
        config.write_text(config.read_text().replace("hw.lcd.width=720", "hw.lcd.width=1440"))
        self.avds.ensure(p)
        self.assertEqual(self.config(p)["hw.lcd.width"], "720")
        self.assertIsNone(self.avds.record(p))

    def test_the_emulators_own_rewriting_changes_nothing(self):
        p = phone()
        self.kept(p)
        config = self.avds.folder(p.name) / "config.ini"
        config.write_text(config.read_text().replace("2048M", "2G").replace("showDeviceFrame=no", "showDeviceFrame=false") + "avd.id=<build>\n")
        self.avds.ensure(p)
        self.assertIsNotNone(self.avds.record(p))

    def test_a_missing_or_broken_snapshot_is_none(self):
        p = phone()
        self.avds.ensure(p)
        self.assertIsNone(self.avds.record(p))
        self.kept(p)
        snapshot = self.avds.folder(p.name) / "snapshots" / SNAPSHOT
        (snapshot / "ram.bin").unlink()             # what a failed save left in birch_a's folder: no ram.bin and an 11 byte snapshot.pb
        self.assertIsNone(self.avds.record(p))
        self.kept(p)
        (self.avds.folder(p.name) / "fleet-clean.json").write_text('{"fingerprint": "')
        self.assertIsNone(self.avds.record(p))

    def test_a_missing_image_says_what_to_install(self):
        with self.assertRaisesRegex(FleetError, "ask the owner"):
            Avds(self.home, self.home).ensure(phone())
        with self.assertRaisesRegex(FleetError, "no emulator for Android 9"):
            self.avds.ensure(phone(9))


if __name__ == "__main__":
    unittest.main()
