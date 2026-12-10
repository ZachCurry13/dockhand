"""Dockhand: GitHub link or image name in, TrueNAS Custom App out."""
import argparse
import json
import os
import shutil
import sys

from . import __version__, access, apps, ask, compose, settings, truenas, updater, versions
from .compose import ComposeError
from .net import NetError
from .questions import PORT_START, STORAGE_LABELS, pick_env, pick_limits, pick_ports, pick_storage, pick_tag, setup, summary
from .source import get_compose, use_published_image
from .settings import SettingsError
from .truenas import IX_PREFIX, TrueNASError

DEFAULT_ADVANCED = ["Default settings (ask only what Dockhand can't work out)", "Advanced settings (ask everything)"]
INSTALL, CHANGE = "Install it", "Change answers (shows every question)"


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
    return chosen


def run(args):
    dry = args.dry_run
    if not dry and offline():
        sys.exit("Run Dockhand in the TrueNAS shell (System -> Shell). Use --dry-run elsewhere.")
    if args.setup and not args.link and not args.compose:
        get_settings(args)
        return
    text, default_name, source = get_compose(args)
    services = compose.active(compose.load_services(compose.substitute(text, {})))  # shape only; values asked below
    service = ask.choose("Which service to install", list(services), always=True)
    if len(services) > 1:
        others = ", ".join(s for s in services if s != service)
        ask.say(f"  Not installed: {others}. If {service} needs them, it won't work on its own.")
    needs = compose.companions(services, service)
    if needs:
        raise ComposeError(f"{service} works together with {', '.join(needs)} (depends_on). Dockhand installs one-container "
                           "apps only for now. Look for this app in TrueNAS's own Apps catalog first.")
    prefs = get_settings(args)
    quick = ask.choose(f"{service}: how to set it up", DEFAULT_ADVANCED, always=True) == DEFAULT_ADVANCED[0]
    while True:  # 'Change answers' goes round again with every question shown
        ask.QUICK = quick
        raw = compose.carried_text(compose.load_services(text), service)
        required = compose.required_variables(raw)
        filled = {}
        for var in compose.variables_without_default(raw):
            must = var in required
            question = f"The compose file {'needs' if must else 'uses'} ${{{var}}} with no default; value"
            filled[var] = (ask.secret(question, must) if ask.looks_secret(var) else
                           ask.ask(question, "", (lambda a: None if a else "this value is required") if must else None))
        svc = compose.load_services(compose.substitute(text, filled))[service]
        use_published_image(service, svc, source)
        spec = compose.to_spec(service, svc)

        for item in spec["skipped"]:
            ask.say(f"  NOT APPLIED: {item}. Add it yourself in Edit if the app really needs it.")
        for note in spec["notes"]:
            ask.say(f"  Note: {note}")
        if spec["skipped"] and not ask.yes("Continue without those?", True):
            return

        def name_ok(a):
            return truenas.check_app_name(a) or (None if offline() or not truenas.app_exists(a)
                                                 else f"an app called {a} already exists")
        app = ask.ask("App name", default_name if not name_ok(default_name) else "", name_ok)
        spec["tag"] = pick_tag(spec, source)
        appdir = fastdir = None
        if spec["volumes"]:
            style = ask.choose("Store this app's files as", list(STORAGE_LABELS.values()),
                               default=STORAGE_LABELS[prefs["storage"]])
            if style == STORAGE_LABELS["datasets"]:
                parent = prefs.get("parent") or setup(offline(), {**prefs, "storage": "datasets"})["parent"]
                appdir = ask.ask("App dataset", f"/mnt/{parent}/{app}", truenas.check_host_path)
                fast = prefs.get("folders", {}).get("fast")
                fastdir = f"/mnt/{fast}/{app}" if fast else None
        storage = pick_storage(spec, appdir, prefs.get("folders"), fastdir)
        on_nas = not offline()
        if spec["ports"] and not on_nas:
            ask.say("  Ports are not checked: this isn't the NAS.")
        ports = pick_ports(spec, truenas.used_ports() if on_nas else set(), truenas.port_busy if on_nas else None,
                           prefs.get("port_start", PORT_START))
        uid, gid = prefs["uid"], prefs["gid"]
        tz = "UTC" if offline() else truenas.timezone()
        env = pick_env(spec, tz, uid, gid, {v for v in filled.values() if v})
        # LinuxServer-style images start as root and switch to PUID/PGID themselves; forcing a user breaks them
        image_switches_user = "PUID" in env or "PGID" in env
        if image_switches_user:
            ask.say(f"  The image switches to user {uid}:{gid} itself (PUID/PGID), so TrueNAS's user setting stays off.")
        limits = prefs.get("limits")
        if not ask.QUICK:
            limits = pick_limits(limits, "Cap this app's CPU and RAM? (no limit: it may use all the NAS has)")
        gpu = spec["gpu"] and ask.yes("The app asks for the graphics chip (/dev/dri). Pass the NAS's Intel/AMD GPU to it?", True)
        values = truenas.build_values(spec, tz=tz, uid=uid, gid=gid, ports=ports, storage=storage, env=env,
                                      custom_user=not image_switches_user, limits=limits, gpu=gpu)
        summary(app, spec, values)

        if dry:
            ask.flush()
            print("\n--dry-run: this is what would be sent to TrueNAS:")
            print(json.dumps(truenas.payload(app, ask.hide_secrets(values)), indent=2))
            return
        picked = ask.choose(f"Install {app}?", [INSTALL, CHANGE, "Cancel"], default=INSTALL, always=True)
        if picked == "Cancel":
            return
        if picked == INSTALL:
            break
        quick = False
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
    print("Installing (pulling the image can take a few minutes)...")
    truenas.install(truenas.payload(app, values))
    print(f"Done. {app} is in Apps; change anything with Edit.")
    for p in values["ports"]:
        print(f"  Open http://<this NAS>:{p['port_number']}/")


def auto_update(args):
    """Check for a newer Dockhand at each run on the NAS, unless turned off in setup or with --no-update."""
    if args.no_update or os.environ.get(updater.GUARD) or offline():
        return False
    try:
        return (settings.load() or {}).get("auto_update", True) is not False
    except SettingsError:
        return False  # the run itself reports the damaged file


def main():
    parser = argparse.ArgumentParser(prog="dockhand", description=__doc__,
                                     epilog="Commands: dockhand <link>, dockhand list, dockhand edit <app>, dockhand check, "
                                            "dockhand setup, dockhand update, dockhand version, dockhand help")
    parser.add_argument("link", nargs="?", help="GitHub link or image name (ghcr.io/owner/app), or a command")
    parser.add_argument("target", nargs="?", help="for edit: the app's number from dockhand list, or its name")
    parser.add_argument("--version", action="version", version=f"dockhand {__version__}")
    parser.add_argument("--compose", help="use a local compose file instead of a link")
    parser.add_argument("--dry-run", action="store_true", help="ask everything, install nothing, print the result")
    parser.add_argument("--setup", action="store_true", help="same as: dockhand setup (change saved preferences and folders)")
    parser.add_argument("--no-update", action="store_true", help="don't check for a newer Dockhand this time")
    args = parser.parse_args()
    if args.link == "help":
        parser.print_help()
        return
    if args.link == "setup":  # a word, like "git status"; --setup keeps working
        args.link, args.setup = None, True
    if args.link == "version":
        print(f"dockhand {__version__}")
        return
    if args.link == "update":
        tag = updater.newer()
        if tag:
            updater.update(print, restart=False, tag=tag)
        else:
            print(f"Dockhand {__version__} is the newest release.")
        return
    if auto_update(args):
        updater.update(print)
    try:
        import yaml  # noqa: F401
    except ImportError:
        sys.exit("Python's YAML library (PyYAML) is missing.")
    if args.link in ("list", "edit", "check") and offline():
        sys.exit(f"dockhand {args.link} works on the NAS only.")
    if args.link == "edit" and not args.target:
        sys.exit("Which app? dockhand edit <number or name> (dockhand list shows them)")
    try:
        if args.link == "list":
            apps.listing(args.dry_run)
        elif args.link == "edit":
            apps.edit(args.target, args.dry_run)
        elif args.link == "check":
            versions.check()
        else:
            run(args)
        ask.flush()
    except (ComposeError, NetError, TrueNASError, SettingsError, OSError) as e:
        ask.flush()
        sys.exit(f"Stopped: {e}")
    except (KeyboardInterrupt, EOFError):
        ask.flush()
        sys.exit(f"\nCanceled. Nothing was {'changed' if args.link in ('list', 'edit') else 'installed'}.")


if __name__ == "__main__":
    main()
