"""Changing an installed app safely: snapshot its own datasets, apply, check it runs, offer the way back."""
import os
import socket
import sys
import time

from . import access, ask, dockerpull, settings, truenas
from .truenas import IX_PREFIX

LOGS = "docker logs --tail 30 $(docker ps -aq --filter name={0} | head -1)"


def app_datasets(name, cfg):
    """The app's own datasets (/mnt/<parent>/<name>, /mnt/<fast>/<name>), never shared folders like Movies:
    not even for an app named like one (a rollback would take the whole shared folder back in time)."""
    shared = {p.rstrip("/") for p in ((settings.load() or {}).get("folders") or {}).values()}
    found = set()
    for s in cfg.get("storage", []):
        path = (s.get("host_path_config") or {}).get("path", "") if s.get("type") == "host_path" else ""
        for c in (path, os.path.dirname(path)):
            if c.startswith("/mnt/") and os.path.basename(c) == name and c.rstrip("/") not in shared:
                found.add(c[len("/mnt/"):])
    return sorted(d for d in found if truenas.dataset_exists(d))


def snapshot(name, cfg, stamp=None):
    """Snapshot the app's datasets (children included). Returns 'dataset@snap' names; [] when there are none."""
    sets = app_datasets(name, cfg)
    if not sets:
        ask.say(f"  {name} keeps no data in a dataset of its own here, so there is no snapshot to go back to.")
        return []
    snap = stamp or time.strftime("dockhand-%Y%m%d-%H%M%S")
    for ds in sets:
        truenas.midclt("pool.snapshot.create", {"dataset": ds, "name": snap, "recursive": True})
    ask.say(f"  Snapshot {snap} of {', '.join(sets)} taken; delete it in TrueNAS when no longer needed.")
    return [f"{ds}@{snap}" for ds in sets]


def fetch(values):
    """Download the image first with a real progress bar (terminal only); TrueNAS then finds it already there."""
    image = (values or {}).get("image") or {}
    if sys.stdout.isatty() and dockerpull.pull(image.get("repository", ""), image.get("tag", "")):
        print(f"  Downloaded {image['repository']}:{image['tag']}.")


def restore(name, before, snaps):
    """Old settings back (when there are any: a 'latest' app has none), data rolled back to the snapshots while
    the app is stopped, then started."""
    if before:
        truenas.midclt("app.update", name, {"values": before}, job=True, timeout=1800)
    truenas.midclt("app.stop", name, job=True, timeout=600)
    for snap in snaps:
        truenas.midclt("pool.snapshot.rollback", snap, {"recursive_rollback": True})
    truenas.midclt("app.start", name, job=True, timeout=1800)
    return truenas.wait_running(name)


def went_wrong(name, state, before, snaps):
    """After a failed change: show why, offer the way back. True when the change was undone."""
    ask.say(f"{name} is {state} after the change. Why: {LOGS.format(name)}")
    if snaps and ask.yes(("Put the old settings back and roll" if before else "Roll")
                         + " the app's data back to the snapshot?", True):
        ask.say(f"{name} is {restore(name, before, snaps)} with " + ("the old settings and data." if before
                                                                     else "its data rolled back."))
        return True
    if before and ask.yes("Put the old settings back?", True):
        ask.say(f"{name} is {truenas.update_app(name, before)} with the old settings.")
        return True
    return False


def after_error(name, error, before, snaps):
    """TrueNAS failed the change. An app that still runs was not touched; one that doesn't may already have the new
    settings, so the way back is offered. True when the (broken) change is kept."""
    state = truenas.app_state(name)
    if state == "RUNNING":
        ask.say(f"TrueNAS did not apply the change ({error}); {name} is unchanged and running.")
        return False
    ask.say(f"TrueNAS failed half-way ({error}).")
    return not went_wrong(name, state, before, snaps)


def save(name, cfg, before, snapshot=False):
    """Send new settings, check the app runs on them, offer the way back if not. True when the change is kept."""
    snaps = globals()["snapshot"](name, before) if snapshot else []
    ask.flush()
    if (cfg.get("image") or {}) != ((before or {}).get("image") or {}):
        fetch(cfg)
    ask.say(f"Saving; TrueNAS restarts {name} and Dockhand waits for it (up to a few minutes)...")
    ask.flush()
    try:
        state = truenas.update_app(name, cfg)
    except truenas.TrueNASError as e:
        return after_error(name, e, before, snaps)
    if state == "RUNNING":
        ask.say(f"{name} is updated and running.")
        return True
    return not went_wrong(name, state, before, snaps)


def pull(name):
    """Pull a newer image for the same tag ('latest') and redeploy, with a snapshot first."""
    cfg = truenas.midclt("app.config", name)
    snaps = snapshot(name, cfg)
    ask.flush()
    fetch(cfg)
    ask.say(f"Restarting {name} on the newer image...")
    ask.flush()
    try:
        truenas.midclt("app.pull_images", name, {"redeploy": True}, job=True, timeout=1800)
    except truenas.TrueNASError as e:
        return after_error(name, e, None, snaps)
    state = truenas.wait_running(name)
    if state == "RUNNING":
        ask.say(f"{name} is updated and running.")
        return True
    ask.say("  The old image can't be put back for a 'latest' app; rolling the data back may still help.")
    return not went_wrong(name, state, None, snaps)


def install(app, values, storage, own_dirs, uid, gid):
    """Create missing folders (asked), check access to existing ones, install, then report."""
    appdir, fastdir = own_dirs
    folders = [s for s, _, _ in storage if not s.startswith(IX_PREFIX)]
    missing = [f for f in folders if not os.path.isdir(f)]
    for own in (appdir, fastdir):
        if own and any(f.startswith(own + "/") for f in missing) and not os.path.isdir(own):
            missing.append(own)  # becomes the app's own dataset, created first
    if missing and ask.yes(f"Create missing datasets ({', '.join(sorted(missing))}), owned by {uid}:{gid}?", True):
        truenas.make_folders(missing, uid, gid)
    for path in (f for f in folders if os.path.isdir(f) and f not in missing):
        access.check_and_offer(path, uid, gid)
    ask.flush()
    fetch(values)
    print("Installing...")
    truenas.install(truenas.payload(app, values))
    return after_install(app, values)


def after_install(name, values):
    """Say whether the new app came up, and where to open it."""
    print(f"  Checking that {name} stays up...")
    state = truenas.wait_running(name)
    if state == "RUNNING":
        print(f"Done. {name} is running; change it with: dockhand edit {name}")
    else:
        print(f"{name} is installed but {state}. Why: {LOGS.format(name)}")
    where = [a for a in (truenas.nas_address(), f"{socket.gethostname()}.local") if a]
    for p in values["ports"]:
        print("  Open " + "  or  ".join(f"http://{a}:{p['port_number']}/" for a in where))
    return state
