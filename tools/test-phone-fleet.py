"""The phone manager's own tests, plus a check that every settings example in its reference is one the program accepts.

The tests sit outside skills/ so that they are not in anyone's install. They expect to lie beside the program, so both are
copied to a temporary folder first. No emulator, adb server or GitHub run is started, and ~/.config/phone-fleet is not touched.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "android-app-development"
EXAMPLES = r"""
import re, sys
from pathlib import Path
from phonefleet import settings
blocks = re.findall(r"```toml\n(.*?)```", Path(sys.argv[1]).read_text("utf-8"), re.S)
assert len(blocks) >= 3, "the examples are gone"
for block in blocks:
    settings.parse(block, Path("config.toml"))
settings.parse("\n".join(blocks), Path("config.toml"))
print(len(blocks), "settings examples are right")
"""


def main() -> int:
    if sys.platform != "win32" or (os.cpu_count() or 0) < 16 or sys.version_info < (3, 12):
        print("skipped: these tests need Windows, Python 3.12 and 16 processors")
        return 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        shutil.copytree(SKILL / "phone-fleet", folder, dirs_exist_ok=True)
        shutil.copytree(ROOT / "tools" / "phone-fleet-tests", Path(folder) / "tests")
        env = {**os.environ, "PHONE_FLEET_HOME": str(Path(folder) / "home")}
        for command in (["-c", EXAMPLES, str(SKILL / "references" / "phone-fleet.md")], ["-m", "unittest", "discover", "-s", "tests", "-t", ".", "-q"]):
            done = subprocess.run([sys.executable, *command], cwd=folder, env=env, capture_output=True, text=True, errors="replace", timeout=900)
            tail = (done.stdout + done.stderr).strip()
            if done.returncode:
                print(tail[-4000:])
                return 1
            print(re.search(r"Ran \d+ tests|\d+ settings.*", tail)[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
