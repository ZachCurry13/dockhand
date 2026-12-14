"""The commands that work on installed apps: list, edit, check, remove, logs and nightly."""
import sys

from . import apps, companions, manage, nightly, versions

WORDS = ("list", "edit", "check", "remove", "logs", "nightly")
NEEDS_APP = ("edit", "remove", "logs")


def run(word, target, dry):
    if word in NEEDS_APP and not target:
        sys.exit(f"Which app? dockhand {word} <number or name> (dockhand list shows them)")
    if word in ("list", "check", "nightly"):
        companions.repair_all()
    if word == "check" and nightly.last():
        print(nightly.last())
    if word == "list":
        apps.listing(dry, nightly.last())
    elif word == "edit":
        apps.edit(target, dry)
    elif word == "remove":
        manage.remove(target)
    elif word == "logs":
        manage.logs(target)
    elif word == "nightly":
        nightly.run(apps.installed())
    elif word == "check":
        found = versions.check()
        if found and sys.stdin.isatty():
            versions.offer(found)
