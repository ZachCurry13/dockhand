"""The commands that work on installed apps: list, edit, check, start/stop/restart, remove, logs and nightly."""
import sys

from . import apps, companions, control, manage, nightly, versions

CONTROL = ("start", "stop", "restart")
WORDS = ("list", "edit", "check", "remove", "logs", "nightly") + CONTROL
NEEDS_APP = ("edit", "remove", "logs") + CONTROL


def run(word, target, dry):
    if word in NEEDS_APP and not target:
        sys.exit(f"Which app? dockhand {word} <number or name> (dockhand list shows them)")
    if word in ("list", "check", "nightly", "start", "restart"):
        companions.repair_all()
    if word == "check" and nightly.last():
        print(nightly.last())
    if word == "list":
        apps.listing(dry, nightly.last())
    elif word == "edit":
        apps.edit(target, dry)
    elif word in CONTROL:
        control.run(word, target, dry)
    elif word == "remove":
        manage.remove(target, dry)
    elif word == "logs":
        manage.logs(target)
    elif word == "nightly":
        nightly.run(apps.installed(), dry)
    elif word == "check":
        found = versions.check()
        if found and sys.stdin.isatty():
            versions.offer(found)
