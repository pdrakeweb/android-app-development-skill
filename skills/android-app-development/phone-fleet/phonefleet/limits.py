"""How many phones may run. Only sums: the engine says what runs, the service says what the PC has to spare."""
from __future__ import annotations

from .avd import BIG_MB, IMAGES
from .contracts import Room
from .settings import Settings

BIG_EXTRA_GB = {android: (BIG_MB - ram) / 1024 for android, (_, ram) in IMAGES.items()}


def gb(settings: Settings, android: int, screen: str = "small") -> float:
    return settings.gb_android.get(android, settings.gb_each) + (BIG_EXTRA_GB[android] if screen == "big" else 0)


def most_now(settings: Settings, quiet: bool) -> int:
    """A busy CPU is no reason to hold a phone back."""
    return settings.standard if quiet else settings.most


def ours_allowed(settings: Settings, room: Room, quiet: bool) -> int:
    """Phones of ours that may stay. Never 0, or unmanaged emulators could stop the one phone that is always allowed."""
    return max(1, most_now(settings, quiet) - room.unmanaged_emulators)


def fits(settings: Settings, room: Room, quiet: bool, android: int, running: int, unused_gb: float,
         screen: str = "small") -> bool:
    """running: our emulators. unused_gb: what those still starting will take but free_gb does not show yet."""
    return (running + room.unmanaged_emulators < most_now(settings, quiet)
            and room.free_gb - unused_gb - gb(settings, android, screen) >= settings.gb_free)
