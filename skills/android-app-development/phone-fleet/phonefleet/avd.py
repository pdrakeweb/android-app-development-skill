"""The fleet's own phone definitions, and when a snapshot of one is out of date. Only names that start with fleet_ are touched."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .contracts import FleetError, PhoneDef

log = logging.getLogger(__name__)

SNAPSHOT = "fleet-clean"
KEPT = "fleet-kept"         # a project's own saved state, on the phones that keep one
# Their records are beside the snapshots folder: the emulator may clear that folder itself
# Android version: the image's folder, and the least memory in MB it takes (SPEC section 5; the emulator raises less than this)
IMAGES = {12: ("android-31", 2048), 16: ("android-36", 2560), 17: ("android-37.0", 4096)}
KINDS = ("google_apis", "google_apis_playstore")        # the first one that is installed
SCREENS = {"small": (720, 1600, 320), "normal": (1080, 2400, 420), "big": (720, 1600, 320)}      # 360 x 800 dp and 411 x 914 dp
BIG_MB = 8192           # the memory of a "big" phone, for a large on-device model; its disk is bigger too
CORES = 4
_NAME = re.compile(r"fleet_[a-z0-9_]{1,50}")


@dataclass(frozen=True)
class Record:
    """What was true when the snapshot was saved."""
    fingerprint: str
    packages: tuple[str, ...]
    boot_id: str                # Android makes one per boot, and a snapshot keeps it. "" if it couldn't be read
    uptime_s: float
    id: str = ""                # of a kept state: the same on both phones of the pair
    port: int = 0               # where it was saved; on another port its Wi-Fi does not work
    failed: int = 0             # times in a row that a kept state was started and did not work
    tried: bool = False         # it was loaded and used once. About one new state in six stops answering each time (2026-12-31)


def claim_home(avd_home: Path, home: Path) -> None:
    """One manager per PC user: the phone definitions have fixed names, so a second one would stop and wipe the first one's phones."""
    mark = avd_home / "phone-fleet-home.txt"
    try:
        other = mark.read_text("utf-8").strip()
    except FileNotFoundError:
        other = ""
    if other and os.path.normcase(other) != os.path.normcase(str(home)) and Path(other).is_dir():
        raise FleetError(f"The phones in {avd_home} belong to the phone fleet in {other}. Use that one: unset PHONE_FLEET_HOME. "
                         f"If it is gone for good, delete {mark}.")
    if other != str(home):
        avd_home.mkdir(parents=True, exist_ok=True)
        _write(mark, f"{home}\n")


def own_name(name: str) -> str:
    if not _NAME.fullmatch(name or ""):
        raise FleetError(f"{name!r} is not one of the fleet's phone definitions, so it was not touched. Those start with fleet_.")
    return name


def _properties(path: Path) -> dict[str, str]:
    try:
        text = path.read_text("utf-8", errors="replace")
    except OSError as error:
        raise FleetError(f"Cannot read {path}: {error.strerror}. Is that part of the Android SDK installed?") from None
    return {k.strip(): v.strip() for k, _, v in (line.partition("=") for line in text.splitlines()) if _}


def _same(a: str | None, b: str) -> bool:
    """The emulator may rewrite 2048M as 2G, and yes as true."""
    def plain(v: str) -> str:
        v = v.strip().lower().replace("/", "\\").rstrip("\\")
        m = re.fullmatch(r"(\d+)\s*([kmg])b?", v)
        if m:
            return str(int(m[1]) * {"k": 1 << 10, "m": 1 << 20, "g": 1 << 30}[m[2]])
        return {"true": "yes", "false": "no"}.get(v, v)
    return a is not None and plain(a) == plain(b)


class Avds:
    def __init__(self, sdk: Path, home: Path | None = None, compact=None):
        self.sdk, self._compact = Path(sdk), compact or _compact
        self.home = Path(home) if home else Path.home() / ".android" / "avd"

    def folder(self, name: str) -> Path:
        return self.home / f"{own_name(name)}.avd"

    def image(self, android: int) -> Path:
        """The image's folder, from the SDK's."""
        if android not in IMAGES:
            raise FleetError(f"The fleet has no emulator for Android {android}, only for {', '.join(map(str, IMAGES))}.")
        for kind in KINDS:
            part = Path("system-images") / IMAGES[android][0] / kind / "x86_64"
            if (self.sdk / part / "source.properties").is_file():
                return part
        raise FleetError(f"The Android {android} image is not installed. Install system-images;{IMAGES[android][0]};{KINDS[0]};x86_64 "
                         f"with the SDK manager. It is a download, so ask the owner of this PC first.")

    def wanted(self, phone: PhoneDef) -> dict[str, str]:
        own_name(phone.name)
        if phone.screen not in SCREENS:
            raise FleetError(f"{phone.screen!r} is not a screen size. Use small, normal or big.")
        image = self.image(phone.android)
        kind = image.parts[-2]
        width, height, density = SCREENS[phone.screen]
        return {
            "avd.ini.encoding": "UTF-8", "AvdId": phone.name, "avd.ini.displayname": phone.name,
            "PlayStore.enabled": "no", "abi.type": "x86_64", "hw.cpu.arch": "x86_64", "hw.cpu.ncore": str(CORES),
            "image.sysdir.1": str(image).replace("/", "\\") + "\\", "tag.id": kind, "tag.display": kind, "target": IMAGES[phone.android][0],
            "hw.ramSize": f"{BIG_MB if phone.screen == 'big' else IMAGES[phone.android][1]}M", "vm.heapSize": "228M",
            "disk.dataPartition.size": "16G" if phone.screen == "big" else "6G",
            "hw.lcd.width": str(width), "hw.lcd.height": str(height), "hw.lcd.density": str(density), "hw.initialOrientation": "portrait",
            "showDeviceFrame": "no", "hw.keyboard": "yes", "hw.mainKeys": "no", "hw.sdCard": "no",
            "hw.audioInput": "no", "hw.audioOutput": "no", "hw.camera.back": "emulated", "hw.camera.front": "none",
            "hw.gpu.enabled": "yes", "hw.gpu.mode": "lavapipe",
            # Which start is wanted is said on the command line each time, never by the definition.
            "fastboot.forceColdBoot": "no", "fastboot.forceFastBoot": "no", "fastboot.forceChosenSnapshotBoot": "no",
        }

    def ensure(self, phone: PhoneDef) -> None:
        """Makes the definition, or puts back what was changed in it; then its snapshot no longer counts. Not for a running phone."""
        folder, wanted = self.folder(phone.name), self.wanted(phone)
        config, pointer = folder / "config.ini", self.home / f"{phone.name}.ini"
        pointed = _properties(pointer).get("path") if pointer.is_file() else None
        if pointed is not None and os.path.normcase(pointed) != os.path.normcase(str(folder)):
            raise FleetError(f"{pointer} points at {pointed}, not at the fleet's own folder. It was not touched. Move it away.")
        if pointed and config.is_file():
            there = _properties(config)
            if all(_same(there.get(k), v) for k, v in wanted.items()):
                return
        self.forget(phone.name)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            _write(config, "".join(f"{k}={v}\n" for k, v in sorted(wanted.items())))
            _write(pointer, f"avd.ini.encoding=UTF-8\npath={folder}\npath.rel=avd\\{folder.name}\ntarget={wanted['target']}\n")
        except OSError as error:
            raise FleetError(f"The phone definition {phone.name} could not be written: {error}") from None

    def fingerprint(self, phone: PhoneDef) -> str:
        """Changes when the emulator, the image or the definition does. Google says each of those spoils a snapshot."""
        emulator = _properties(self.sdk / "emulator" / "source.properties")
        image = _properties(self.sdk / self.image(phone.android) / "source.properties")
        if not emulator.get("Pkg.Revision") or not image.get("Pkg.Revision"):
            raise FleetError("The version of the emulator or of its Android image could not be read. Reinstall it with the SDK manager.")
        parts = {"emulator": [emulator["Pkg.Revision"], emulator.get("Pkg.BuildId", "")],
                 "image": [image["Pkg.Revision"], image.get("AndroidVersion.ApiLevel", "")], "definition": self.wanted(phone)}
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()

    # ---- the record kept with the snapshot ----

    def record(self, phone: PhoneDef, snapshot: str = SNAPSHOT) -> Record | None:
        """None when there is no usable snapshot: never made, out of date, or not readable. Then it is made again."""
        folder = self.folder(phone.name)
        try:
            raw = json.loads((folder / _record(snapshot)).read_text("utf-8"))
            record = Record(str(raw["fingerprint"]), tuple(map(str, raw["packages"])), str(raw["boot_id"]), float(raw["uptime_s"]),
                            str(raw.get("id", "")), int(raw.get("port", 0)), int(raw.get("failed", 0)), raw.get("tried") is True)
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if record.fingerprint != self.fingerprint(phone) or "android" not in record.packages:
            return None
        if record.port != phone.port or (snapshot == KEPT and not record.id):     # elsewhere its Wi-Fi does not work
            return None
        return record if self.has_snapshot(phone.name, snapshot) else None

    def has_snapshot(self, name: str, snapshot: str = SNAPSHOT) -> bool:
        """A failed save or load can leave a snapshot.pb of a few bytes and no ram.bin."""
        folder = self.folder(name) / "snapshots" / snapshot
        try:
            return (folder / "snapshot.pb").stat().st_size > 50 and (folder / "ram.bin").stat().st_size > 0
        except OSError:
            return False

    def keep(self, phone: PhoneDef, record: Record, snapshot: str = SNAPSHOT) -> None:
        _write(self.folder(phone.name) / _record(snapshot), json.dumps(record.__dict__, indent=1))

    def shrink(self, name: str, snapshot: str) -> None:
        """Gives back disk space of a phone that is off. The emulator makes default_boot/ram.img, as large as the phone's memory, at a
        full boot, and loads of the fleet's own snapshots do without it. The saved memory goes to under half. Tried on 2026-12-31:
        18 loads without the file and 18 with the memory compressed, on Android 12, 16 and 17, were as fast as before."""
        folder = self.folder(name) / "snapshots"
        try:
            self.drop_boot_memory(name)
            self._compact(folder / snapshot / "ram.bin")
        except (OSError, subprocess.SubprocessError) as error:      # it costs space, nothing else
            log.warning("the space of %s could not be given back: %s", name, error)

    def drop_boot_memory(self, name: str) -> None:
        """Only of a phone that is off. 2 to 4 GB for each phone, also one that never got as far as a snapshot."""
        try:
            (self.folder(name) / "snapshots" / "default_boot" / "ram.img").unlink(missing_ok=True)
        except OSError as error:
            log.warning("the space of %s could not be given back: %s", name, error)

    def forget(self, name: str, *snapshots: str) -> None:
        """These no longer count, or all of them. Before anything that changes them, so a crash midway can't leave one looking good."""
        for snapshot in snapshots or (SNAPSHOT, KEPT):
            (self.folder(name) / _record(snapshot)).unlink(missing_ok=True)


def _record(snapshot: str) -> str:
    return f"{snapshot}.json"


def _compact(path: Path) -> None:
    """Windows' own compression for files that are only read. Programs see no difference; a new save replaces it."""
    subprocess.run(["compact", "/c", "/exe:xpress16k", str(path)], stdin=subprocess.DEVNULL, capture_output=True, timeout=300, check=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _write(path: Path, text: str) -> None:
    new = path.with_name(path.name + ".new")
    new.write_text(text, "utf-8", newline="\n")
    os.replace(new, path)
