"""dockhand remove and dockhand logs: take an app away (with its companions), or see why it doesn't run."""
import subprocess
import time

from . import ask, companions, truenas
from .apps import find, installed

LIFECYCLE = "/var/log/app_lifecycle.log"
TAIL_BYTES = 16 << 20  # read only the end of TrueNAS's log
SHOWN = 400  # characters of each TrueNAS error; image pulls make lines megabytes long


def helpers_of(name, apps):
    """Installed companions of the app: Custom Apps named <app>-... that join its shared network."""
    return [a["name"] for a in apps if a["custom"] and a["name"].startswith(name + "-")
            and companions.part_of(a["name"], truenas.midclt("app.config", a["name"]) or {}) == name]


def folders(cfg):
    return [(s.get("host_path_config") or {}).get("path") for s in cfg.get("storage", []) if s.get("type") == "host_path"]


def pick(target, apps):
    app = find(target, apps)
    if not app:
        raise truenas.TrueNASError(f"no app {target!r}; dockhand list shows the numbers and names")
    return app


def remove(target, dry=False):
    apps = installed()
    app = pick(target, apps)
    name = app["name"]
    if not app["custom"]:
        raise truenas.TrueNASError(f"{name} is a catalog app; remove it in TrueNAS's Apps page")
    owner = companions.part_of(name, truenas.midclt("app.config", name) or {})
    if owner:
        ask.say(f"  {name} is part of {owner}; {owner} won't work without it. dockhand remove {owner} removes both.")
    names = [name] + helpers_of(name, apps)
    kept = [f for n in names for f in folders(truenas.midclt("app.config", n) or {}) if f]
    question = f"Remove {' and '.join(names)}?"
    if kept:
        question += f" Their folders stay, with the data: {', '.join(kept)}."
    if dry:
        ask.say(f"--dry-run: {question} Nothing removed.")
        return
    if not ask.yes(question, False):
        ask.say("  Nothing removed.")
        return
    for n in names:
        print(f"Removing {n}...")
        truenas.midclt("app.delete", n, job=True, timeout=900)
    if not owner:
        subprocess.run(["docker", "network", "rm", companions.network(name)], capture_output=True, timeout=30)
    ask.say(f"Removed {', '.join(names)}." + (" Delete the folders in TrueNAS's Datasets page if you don't need "
                                             "the data." if kept else ""))


def logs(target):
    app = pick(target, installed())
    name = app["name"]
    print(f"{name} is {app['state'].lower()}.")
    try:
        found = containers(name)
        for c in found[:5]:
            out = subprocess.run(["docker", "logs", "--tail", "30", c], capture_output=True, text=True,
                                 errors="replace", timeout=30)  # a log may hold bytes that aren't text
            print(f"\n--- last lines from {c} ---\n{(out.stdout + out.stderr)[-8000:].rstrip() or '(nothing)'}")
        if not found:
            print("\nTrueNAS is still starting it, perhaps downloading the image. Give it a few minutes."
                  if app["state"] == "DEPLOYING" else "\nNo container: TrueNAS couldn't create it. Its reason is below.")
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"Docker didn't answer: {e}")
    errors = lifecycle_errors(name)
    if errors:
        print(f"\n--- TrueNAS's last errors for {name} (older ones may be fixed already) ---")
        print("\n".join(errors))


def containers(name):
    """The app's containers: found by TrueNAS's compose label, or by their name (a leftover has no label)."""
    found = []
    for flt in (f"label=com.docker.compose.project=ix-{name}", f"name=^ix-{name}-{name}-"):
        out = subprocess.run(["docker", "ps", "-a", "--filter", flt, "--format", "{{.Names}}"],
                             capture_output=True, text=True, timeout=30).stdout.split()
        found += [c for c in out if c not in found]
    return found


def aged(line, now):
    """Put how old a log entry is in front of it: the log keeps entries long after they were fixed."""
    try:
        then = time.mktime(time.strptime(line[1:20], "%Y/%m/%d %H:%M:%S"))
    except ValueError:
        return line
    hours = int((now - then) // 3600)
    if hours < 1:
        return line
    return f"({hours} hours ago) {line}" if hours < 48 else f"({hours // 24} days ago, probably fixed since) {line}"


def lifecycle_errors(name, path=LIFECYCLE, count=3, now=None):
    """The last few errors TrueNAS logged for this app, each cut to its end, where the reason is."""
    marker, hits = f"'{name}' app".encode(), []
    try:
        with open(path, "rb") as f:
            f.seek(max(0, f.seek(0, 2) - TAIL_BYTES))
            if f.tell():
                f.readline()  # the rest of a line cut in the middle
            for raw in f:  # one line at a time: a failed image pull is a single line of megabytes
                if marker in raw:
                    hits = (hits + [raw])[-count:]
    except OSError:
        return []
    now = now or time.time()
    lines = [raw.decode("utf-8", "replace").rstrip("\n") for raw in hits]
    return [aged((line[:22] + " ..." + line[-SHOWN:]) if len(line) > SHOWN + 30 else line, now) for line in lines]
