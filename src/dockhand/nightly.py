"""dockhand nightly: run by a TrueNAS cron job (off until turned on in dockhand setup). Updates Custom Apps on a
tag without a version number (latest, stable) when TrueNAS says a newer image exists, with a snapshot first,
then keeps only the newest Dockhand snapshots. Pinned versions and catalog apps are never touched."""
import json
import os
import re
import shlex
import sys
import time

from . import ask, settings, truenas, updater, updates

RESULT = os.path.join(os.path.dirname(settings.PATH), "nightly.json")
CRON = "Dockhand nightly app updates"
KEEP = 7  # Dockhand snapshots kept per dataset
SNAP_RE = re.compile(r"^dockhand-\d{8}-\d{6}$")


def floating(tag):
    """A tag with no version number in it follows the newest image."""
    return not re.search(r"\d", tag or "")


def run(installed):
    """Update what needs it; returns {"time", "updated", "failed", "pruned"} and saves it for list and check."""
    done = {"time": time.strftime("%Y-%m-%d %H:%M"), "updated": [], "failed": [], "skipped": [], "pruned": 0}
    for app in (a for a in installed if a["custom"]):
        cfg = truenas.midclt("app.config", app["name"]) or {}
        tag = (cfg.get("image") or {}).get("tag", "")
        if app["image_update"] and floating(tag) and app.get("state") != "RUNNING":
            done["skipped"].append(app["name"])  # stopped on purpose, maybe: a redeploy would start it
        elif app["image_update"] and floating(tag):
            try:
                updates.snapshot(app["name"], cfg)
                truenas.midclt("app.pull_images", app["name"], {"redeploy": True}, job=True, timeout=1800)
                state = truenas.wait_running(app["name"])
            except truenas.TrueNASError as e:
                state = str(e)
            (done["updated"] if state == "RUNNING" else done["failed"]).append(app["name"])
            if state != "RUNNING":
                print(f"{app['name']} is {state} after its nightly update; see: dockhand logs {app['name']}",
                      file=sys.stderr)  # stderr reaches TrueNAS's alert email, if set up
        for ds in updates.app_datasets(app["name"], cfg):
            done["pruned"] += prune(ds)
    ask.flush()
    os.makedirs(os.path.dirname(RESULT), exist_ok=True)
    with open(RESULT, "w") as f:
        json.dump(done, f)
    print(f"Nightly: {len(done['updated'])} updated, {len(done['failed'])} failed, {done['pruned']} old snapshots removed.")
    return done


def prune(dataset, keep=KEEP):
    """Delete all but the newest `keep` Dockhand snapshots of the dataset (and its children). Returns how many.
    Snapshots not named dockhand-<date>-<time> are never touched."""
    try:
        found = truenas.midclt("pool.snapshot.query", [["dataset", "^", dataset]],
                               {"select": ["id", "dataset", "snapshot_name"]}) or []
    except truenas.TrueNASError:
        return 0
    mine = [s for s in found if SNAP_RE.match(str(s.get("snapshot_name", "")))
            and (s.get("dataset") == dataset or str(s.get("dataset", "")).startswith(dataset + "/"))
            and s.get("id") == f"{s.get('dataset')}@{s.get('snapshot_name')}"]
    old = sorted({s["snapshot_name"] for s in mine}, reverse=True)[keep:]
    gone = 0
    for s in (s for s in mine if s["snapshot_name"] in old):
        truenas.midclt("pool.snapshot.delete", s["id"])
        gone += 1
    return gone


def last():
    """Last night's result line for list and check, or None."""
    try:
        with open(RESULT) as f:
            r = json.load(f)
    except (OSError, ValueError):
        return None
    failed = f"; NOT running after the update: {', '.join(r['failed'])} (dockhand logs <app>)" if r.get("failed") else ""
    skipped = f"; not running, so left alone: {', '.join(r['skipped'])}" if r.get("skipped") else ""
    return f"Nightly updates ({r.get('time')}): {', '.join(r.get('updated') or []) or 'nothing needed'}{failed}{skipped}"


def schedule(on):
    """Add or remove the 3 AM cron job in TrueNAS (System -> Advanced Settings -> Cron Jobs)."""
    jobs = truenas.midclt("cronjob.query", [["description", "=", CRON]]) or []
    path = updater.own_file()
    if on and not jobs:
        if not path or not re.fullmatch(r"/[\w./-]+", path):
            ask.say("  Nightly updates need Dockhand saved as a .pyz file (like /root/dockhand.pyz); not turned on.")
            return
        truenas.midclt("cronjob.create", {
            "enabled": True, "description": CRON, "user": "root", "command": f"python3 {shlex.quote(path)} nightly",
            "schedule": {"minute": "00", "hour": "3", "dom": "*", "month": "*", "dow": "*"},
            "stdout": True, "stderr": False})  # stdout ignored; errors mailed by TrueNAS if email is set up
        ask.say("  Nightly updates are on: 3 AM, in TrueNAS's Cron Jobs list (change the time there).")
    elif not on:
        for job in jobs:
            truenas.midclt("cronjob.delete", job["id"])
        if jobs:
            ask.say("  Nightly updates are off; the cron job is removed.")
