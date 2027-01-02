"""config.toml: the defaults, and a wrong file is refused with its line."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from phonefleet import settings
from phonefleet.contracts import Refused


class SettingsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.dict(os.environ, {"PHONE_FLEET_HOME": folder.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.home = Path(folder.name)
        patch = mock.patch.object(os, "cpu_count", return_value=24)
        patch.start()
        self.addCleanup(patch.stop)

    def load(self, text):
        (self.home / "config.toml").write_text(text, "utf-8")
        return settings.load()

    def test_defaults_without_a_file(self):
        self.assertEqual(settings.HOME, self.home)
        s = settings.load()
        self.assertEqual((s.standard, s.most, s.gb_android, s.gb_free, s.cpus, s.ports, s.default_android, s.real_phones),
                         (4, 8, {17: 6.5}, 10.0, "8-23", (5586, 5680), 17, ()))
        self.assertEqual(self.load(""), s)

    def test_a_full_file(self):
        s = self.load("""\ufeff
standard = 2
gb_android = { "17" = 6, "16" = 4.5 }
ports = [5600, 5620]
sdk = 'C:\\Sdk'
[[real_phones]]
name = "old phone"
serial = "ABC"
android = 13
projects = ["Cedar"]
app_ids = { Cedar = ["com.example.a", "com.example.b"] }
""")
        self.assertEqual((s.standard, s.gb_android, s.ports, s.sdk), (2, {17: 6.0, 16: 4.5}, (5600, 5620), Path("C:\\Sdk")))
        self.assertEqual(s.real_phones[0].app_ids, {"Cedar": ("com.example.a", "com.example.b")})
        real = settings.phone_defs(s)[-1]
        self.assertEqual((real.id, real.kind, real.name, real.projects), ("real_old phone", "real", "old phone", ("Cedar",)))

    def test_a_wrong_file_names_the_line(self):
        # Planted fault: each check removed in turn from load().
        phone = '[[real_phones]]\nname = "a"\nserial = "S"\nandroid = 13\nprojects = ["P"]\n'
        for text, error in (("standard = 4\nmost = = 8", "line 2"), ("\nstandrad = 4", "line 2: standrad is not a setting"),
                            ("standard = true", "line 1: standard must be a whole"), ("standard = 0", "from 1"), ("gb_free = -1", "0 or more"),
                            ("standard = 9", "line 1.*at least"), ("most = 2", "line 1.*at least"), ('cpus = "0-23"', "line 1: cpus.*0-7"), ('people_cpus = "0-9"\ncpus = "8-23"', "line 2: cpus.*0-9"), ('people_cpus = "0-23"', "no CPU"), ('cpus = "8-31"', "only 0-23"), ('people_cpus = "few"', "people_cpus must"),
                            ('cpus = "all"', "8-23"), ("ports = [5587, 5600]", "even"), ("ports = [5586, 6000]", "5682"),
                            ("ports = 5586", "two numbers"), ("androids = [12]", "default_android"), ("default_android = 11", "androids"),
                            ("androids = []", "list"), ("gb_android = { a = 1 }", "gb_android"), ("idle_stop_s = 0", "1 or more"),
                            ("sdk = 4", "text"), ('[[real_phones]]\nname = "a"', "without android, projects, serial"),
                            (phone + "colour = 1", "line 6: colour"), ("real_phones = 3", r"\[\[real_phones\]\]"), (phone + "app_ids = 3", "app_ids must look"), (phone + phone, "line 2: name is used by two"),
                            (phone + 'app_ids = { Q = ["x"] }', "Q has app_ids"), (phone + 'app_ids = { P = "x" }', "list of texts")):
            with self.subTest(text), self.assertRaisesRegex(Refused, error):
                self.load(text)

    def test_a_projects_tests(self):
        # Planted fault: the check of the task names removed. They end up in a command on GitHub's machine.
        good = '[[tests]]\nproject = "P"\nrepo = "a/b"\nbuild = [":x:assemble"]\nrun = [":x:connected", "-Pa.b=c.D#e"]\n'
        s = self.load(good)
        self.assertEqual((s.tests[0].repo, s.tests[0].run, s.tests[0].workflow), ("a/b", (":x:connected", "-Pa.b=c.D#e"), "phone-test.yml"))
        for text, error in ((good.replace("a/b", "https://x/a/b"), "line 3: repo"), (good.replace(":x:assemble", "x; rm"), "line 4: build"),
                            (good.replace('[":x:assemble"]', "[]"), "build must be Gradle tasks"), (good + 'workflow = "../x.yml"', "line 6: workflow"),
                            (good + "colour = 1", "colour is not"), (good + good, "same project twice"), ('[[tests]]\nproject = "P"', "without build, repo, run"),
                            ("tests = 3", r"\[\[tests\]\]"), ("github_jobs = 0", "from 1")):
            with self.subTest(text), self.assertRaisesRegex(Refused, error):
                self.load(text)

    def test_phone_definitions(self):
        defs = settings.phone_defs(settings.Settings())
        self.assertEqual(defs[0].id, "fleet_a12_small_1")
        self.assertEqual(len({d.id for d in defs}), len(defs))
        for android in (12, 16, 17):
            for screen, count in (("small", 8), ("normal", 2)):         # a pair needs two of its own
                self.assertEqual(sum(d.android == android and d.screen == screen for d in defs), count)

    def test_how_many_processors_stay_free_for_people(self):
        # Fault: always 8, as it once was: a PC with 8 has none left for a phone.
        self.assertEqual({n: settings.people_count(n) for n in (1, 2, 4, 8, 12, 16, 24, 32, 64)},
                         {1: 1, 2: 1, 4: 2, 8: 4, 12: 4, 16: 6, 24: 8, 32: 12, 64: 22})
        self.assertEqual(self.load('people_cpus = "0-11"').cpus, "12-23")
        with mock.patch.object(os, "cpu_count", return_value=8):
            self.assertEqual(self.load("").cpus, "4-7")


if __name__ == "__main__":
    unittest.main()
