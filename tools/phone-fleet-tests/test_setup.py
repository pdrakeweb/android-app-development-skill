"""`phone setup`: the questions, and answers that are written without harm to the rest of config.toml."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from phonefleet import settings, setup
from phonefleet.cli import Cli
from phonefleet.contracts import Refused

FACTS = {"cpus": 24, "memory_gb": 64, "free_gb": 100, "sdk": "C:\\Sdk", "missing": [], "androids_installed": [12, 17], "androids_possible": [12, 16, 17], "gh": True}


class SetupTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for patch in (mock.patch.dict(os.environ, {"PHONE_FLEET_HOME": folder.name}), mock.patch.object(os, "cpu_count", return_value=24),
                      mock.patch.object(setup, "look", return_value=FACTS)):
            patch.start()
            self.addCleanup(patch.stop)
        self.file = Path(folder.name) / "config.toml"

    def phone(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        return Cli(out=out, err=err).run(list(argv)), out.getvalue(), err.getvalue()

    def test_nothing_runs_before_it_is_set_up(self):
        # Fault: _set_up not called: the service then starts with settings nobody chose.
        for argv in (["borrow"], ["build", "--", "gradlew"], ["test", "--project", "P", "--commit", "abcdef1"]):
            code, _, err = self.phone(*argv)
            self.assertEqual(code % 120, 3, err)
            self.assertIn("phone setup", err)

    def test_it_asks_and_changes_nothing(self):
        code, out, _ = self.phone("setup", "--json")
        data = json.loads(out)
        self.assertEqual((code, data["set_up"], self.file.exists()), (0, False, False))
        self.assertIn("This PC has 24 processors. How many should be reserved for interactive use and not available for emulators?", data["questions"][0]["ask"])
        self.assertEqual(data["questions"][0]["suggested"], 8)
        self.assertIn("1. This PC has 24", self.phone("setup")[1])

    def test_answers_are_saved_and_the_rest_gets_the_suggestion(self):
        code, _, err = self.phone("setup", "--set", 'people_cpus=0-11', "most=3", "gradle=9.6.0", "androids=[12]")
        self.assertEqual(code, 0, err)
        s = settings.load()
        self.assertEqual((s.people_cpus, s.cpus, s.most, s.standard, s.gradle, s.androids, s.default_android, s.builds, s.github_minutes),
                         ("0-11", "12-23", 3, 3, "9.6.0", (12,), 12, 4, 0))

    def test_an_existing_file_keeps_everything_else(self):
        # Fault: the new line put at the end of the file, where it belongs to the last table.
        before = '# mine\nmost = 8\n\n# the pair\n[[kept]]\nproject = "P"\nname = "two"\nandroid = 16\nport = 5676\n'
        self.file.write_text(before, "utf-8")
        setup.write(["most=6", "builds=2"])
        self.assertEqual(self.file.read_text("utf-8").replace("most = 6", "most = 8").replace("builds = 2\n", ""), before)
        self.assertEqual((settings.load().most, settings.load().builds, len(settings.load().kept)), (6, 2, 1))
        self.assertEqual([p.read_text("utf-8") for p in self.file.parent.glob("*.bak")], [before])

    def test_a_wrong_answer_leaves_the_old_file(self):
        # Fault: the check after the file is replaced.
        self.file.write_text("most = 8\n", "utf-8")
        for wrong in ("most=0", "colour=red", "most", "cpus=0-23", "people_cpus=0-23", 'gradle="a\nb"'):
            with self.assertRaises(Refused, msg=wrong):
                setup.write([wrong])
        self.assertEqual(self.file.read_text("utf-8"), "most = 8\n")
        self.assertEqual(list(self.file.parent.glob("config.toml.*")), [])

    def test_a_small_pc_gets_small_suggestions(self):
        s = setup.suggest({**FACTS, "cpus": 8, "memory_gb": 16, "androids_installed": []})
        self.assertEqual((s["people_cpus"], s["most"], s["standard"], s["builds"], s["androids"]), ("0-3", 2, 2, 1, [17]))


if __name__ == "__main__":
    unittest.main()
