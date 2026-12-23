"""dockhand start, stop and restart: an app together with its companions, clearing a stuck job first."""
import sys
import time

from . import ask, truenas
from .apps import installed
from .manage import helpers_of, pick

DOING = {"start": "Starting", "stop": "Stopping"}


def running_jobs(name):
    """TrueNAS jobs still working on this app, found by their first argument or their status text."""
    jobs = truenas.midclt("core.get_jobs", [["state", "=", "RUNNING"]]) or []
    return [j for j in jobs if str(j.get("method", "")).startswith("app.")
            and ((j.get("arguments") or [None])[0] == name
                 or f"'{name}' app" in str((j.get("progress") or {}).get("description")))]


def clear_stuck(names, sleep=time.sleep):
    """True when nothing else is working on these apps (after canceling it, if the answer is yes)."""
    for name in names:
        for job in running_jobs(name):
            percent = (job.get("progress") or {}).get("percent")
            ask.say(f"  TrueNAS is still running {job['method']} for {name} ({percent}% done).")
            if not ask.yes("Cancel that job? Say No to leave it and wait; a slow download can look stuck.", False):
                return False
            truenas.midclt("core.job_abort", job["id"])
            for _ in range(12):
                if job["id"] not in [j["id"] for j in running_jobs(name)]:
                    break
                sleep(5)
            else:
                raise truenas.TrueNASError(f"TrueNAS did not cancel {job['method']} for {name} within a minute")
    return True


def step(action, name):
    print(f"{DOING[action]} {name}...")
    truenas.midclt(f"app.{action}", name, job=True, timeout=1800 if action == "start" else 600)


def run(action, target, dry=False):
    apps = installed()
    app = pick(target, apps)
    name = app["name"]
    helpers = helpers_of(name, apps) if app["custom"] else []
    if dry:
        ask.say(f"--dry-run: would {action} {' and '.join([name] + helpers)}. Nothing changed.")
        return
    try:
        if not clear_stuck([name] + helpers):
            ask.say("  Nothing changed.")
            return
        if action != "start":
            for n in [name] + helpers:  # the app before what it depends on
                step("stop", n)
        if action != "stop":
            for n in helpers + [name]:  # databases and the like before the app
                step("start", n)
                print(f"  Checking that {n} stays up...")  # takes a few seconds: a crash loop shows up late
                state = truenas.wait_running(n)
                if state != "RUNNING":
                    sys.exit(f"{n} is {state.lower()}, not running. See why: dockhand logs {n}")
    except KeyboardInterrupt:
        sys.exit(f"\nStopped waiting. TrueNAS may still be working on it: dockhand {action} {name} shows the job "
                 "and can cancel it.")
    ask.say(f"Done. {name} is {'stopped' if action == 'stop' else 'running'}.")
