"""Start-up helpers: are we on the NAS, saved settings, and whether to look for a newer Dockhand."""
import os
import re
import shutil

from . import ask, settings, updater
from .questions import setup
from .settings import SettingsError


def offline():
    """True when not running on the NAS; read-only NAS checks are skipped only then."""
    return not shutil.which("midclt")


def get_settings(args):
    saved = settings.load()
    if saved and not args.setup:
        return saved
    chosen = setup(offline(), saved)
    if args.dry_run:
        ask.say("  (--dry-run: setup not saved)")
    else:
        settings.save(chosen)
        ask.say(f"  Saved to {settings.PATH}")
        if not offline():
            from . import nightly  # late: nightly loads the updater and TrueNAS helpers
            nightly.schedule(chosen.get("nightly", False))
    return chosen


def auto_update(args):
    """Check for a newer Dockhand at each run on the NAS, unless turned off in setup or with --no-update."""
    if args.no_update or os.environ.get(updater.GUARD) or offline():
        return False
    try:
        return (settings.load() or {}).get("auto_update", True) is not False
    except SettingsError:
        return False  # the run itself reports the damaged file


TESTED = ("25.10",)  # TrueNAS versions whose field names Dockhand was checked against


def truenas_warning(midclt=None):
    """A warning when this TrueNAS isn't a version Dockhand was checked on, else None. Never stops Dockhand."""
    from . import truenas  # late: only on the NAS
    try:
        version = str((midclt or truenas.midclt)("system.version") or "")
    except truenas.TrueNASError:
        return None
    m = re.search(r"(\d+)\.(\d+)", version)
    if not m or f"{m.group(1)}.{m.group(2)}" in TESTED:
        return None
    return (f"Note: this NAS runs {version}; Dockhand was checked on TrueNAS {', '.join(TESTED)}. If a change "
            "fails with an unknown-field error, run: dockhand update")
