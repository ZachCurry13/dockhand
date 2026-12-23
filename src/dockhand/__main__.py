"""Dockhand: GitHub link or image name in, TrueNAS Custom App out."""
import argparse
import json
import secrets
import sys

from . import __version__, ask, commands, companions, compose, net, truenas, updater, updates
from .compose import ComposeError
from .net import NetError
from .questions import PORT_START, host_value, STORAGE_LABELS, pick_env, pick_limits, pick_parent, pick_ports, pick_storage, pick_tag
from .report import summary
from .source import get_compose, use_published_image
from .startup import auto_update, get_settings, offline, truenas_warning
from .settings import SettingsError
from .truenas import TrueNASError

DEFAULT_ADVANCED = ["Default settings (ask only what Dockhand can't work out)", "Advanced settings (ask everything)"]
INSTALL, CHANGE = "Install it", "Change answers (shows every question)"


def run(args):
    dry = args.dry_run
    if not dry and offline():
        sys.exit("Run Dockhand in the TrueNAS shell (System -> Shell). Use --dry-run elsewhere.")
    if args.setup and not args.link and not args.compose:
        get_settings(args)
        return
    text, default_name, source = get_compose(args)
    services = compose.active(compose.load_services(compose.substitute(text, {})))  # shape only; values asked below
    if len(services) > 1:
        question, labels, default = compose.service_menu(services)
        service = labels[ask.choose(question, list(labels), default=default, always=True)]
    else:
        service = next(iter(services))
    needs = companions.find(services, service)
    others = [s for s in services if s != service and s not in needs]
    if needs:
        ask.say(f"  {service} needs {', '.join(needs)}: each becomes its own Custom App, and they share the "
                f"Docker network dockhand-<app> to find each other.")
    if others:
        ask.say(f"  Not installed: {', '.join(others)}.")
    prefs = get_settings(args)
    quick = ask.choose(f"{service}: how to set it up", DEFAULT_ADVANCED, always=True) == DEFAULT_ADVANCED[0]
    while True:  # 'Change answers' goes round again with every question shown
        ask.QUICK = quick
        def name_ok(a):
            return truenas.check_app_name(a) or (None if offline() or not truenas.app_exists(a)
                                                 else f"an app called {a} already exists")
        app = ask.ask("App name", default_name if not name_ok(default_name) else "", name_ok)
        kept = {} if offline() else companions.installed_envs(app, needs)
        for name in kept:
            ask.say(f"  {name} is already installed (an earlier try); Dockhand keeps it and uses its settings.")
        known = {**companions.known_variables(app, kept, compose.load_services(text)),
                 **{k: v for envs in kept.values() for k, v in envs.items()}}
        raw = "\n".join(compose.carried_text(compose.load_services(text), s) for s in [service] + needs)
        required = compose.required_variables(raw)
        filled = {}
        for var in compose.variables_without_default(raw):
            if known.get(var):
                filled[var] = known[var]  # e.g. the database password it was first made with
                continue
            if host_value(var):
                filled[var] = host_value(var)
                ask.say(f"  {var} = {filled[var]} (this NAS)")
                continue
            must = var in required
            question = f"The compose file {'needs' if must else 'uses'} ${{{var}}} with no default; value"
            if ask.looks_secret(var):
                filled[var] = ask.secret(question + (" (Enter: Dockhand makes a strong one)" if must else ""))
                if must and not filled[var]:
                    filled[var] = secrets.token_urlsafe(24)  # shared by every container that uses it
                    ask.say(f"  Dockhand made a strong {var}; it is saved in the apps' settings in TrueNAS.")
            else:
                filled[var] = ask.ask(question, "", (lambda a: None if a else "this value is required") if must else None)
        svc = compose.use_dotenv(compose.load_filled(text, filled), filled)[service]
        use_published_image(service, svc, source)
        spec = compose.to_spec(service, svc)

        for item in spec["skipped"]:
            ask.say(f"  NOT APPLIED: {item}. Add it yourself in Edit if the app really needs it.")
        for note in spec["notes"]:
            ask.say(f"  Note: {note}")
        if spec["skipped"] and not ask.yes("Continue without those?", True):
            return

        spec["tag"] = pick_tag(spec, source, prefs.get("versions", "pin"))
        appdir = fastdir = None
        if spec["volumes"]:
            style = ask.choose("Store this app's files as", list(STORAGE_LABELS.values()),
                               default=STORAGE_LABELS[prefs["storage"]])
            if style == STORAGE_LABELS["datasets"]:
                parent = prefs.get("parent") or pick_parent(offline(), "")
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
        extra = companions.plan(app, compose.use_dotenv(compose.load_filled(text, filled), filled), needs, prefs,
                                (appdir, fastdir), tz, uid, gid, {v for v in filled.values() if v}, kept)
        if needs:
            values["networks"] = companions.joining(app, service)
        for name, cspec, cvalues, _, _ in extra:
            summary(name, cspec, cvalues)
        summary(app, spec, values)
        if dry:
            ask.flush()
            print("\n--dry-run: this is what would be sent to TrueNAS:")
            for name, v in [(e[0], e[2]) for e in extra] + [(app, values)]:
                print(json.dumps(truenas.payload(name, ask.hide_secrets(v)), indent=2))
            return
        picked = ask.choose(f"Install {app}?", [INSTALL, CHANGE, "Cancel"], default=INSTALL, always=True)
        if picked == "Cancel":
            return
        if picked == INSTALL:
            break
        quick = False
    if needs and companions.ensure_network(companions.network(app)):
        ask.say(f"  Made the shared Docker network {companions.network(app)}.")
    for name, _, cvalues, cstorage, cdirs in extra:  # what the app needs runs first
        if updates.install(name, cvalues, cstorage, cdirs, uid, gid) != "RUNNING":
            sys.exit(f"Stopped before installing {app}: {name} isn't running. Remove it in TrueNAS's Apps page.")
    updates.install(app, values, storage, (appdir, fastdir), uid, gid)


def main():
    parser = argparse.ArgumentParser(prog="dockhand", description=__doc__,
                                     epilog="Commands: dockhand <link>, list, edit <app>, check, start <app>, stop <app>, "
                                            "restart <app>, logs <app>, remove <app>, setup, update, version, help. "
                                            "(nightly: run by TrueNAS's cron job)")
    parser.add_argument("link", nargs="?", help="GitHub link or image name (ghcr.io/owner/app), or a command")
    parser.add_argument("target", nargs="?", help="for edit, logs, remove, start, stop and restart: the app's number from dockhand list, or its name")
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
        tag = net.latest_release(*updater.REPO)
        if tag is None:
            print(f"Couldn't reach GitHub to look for a newer release; staying on Dockhand {__version__}.")
        elif updater.is_newer(tag):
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
    if args.link in commands.WORDS and offline():
        sys.exit(f"dockhand {args.link} works on the NAS only.")
    if not offline():
        note = truenas_warning()
        if note:
            print(note, file=sys.stderr)  # stderr: a nightly run's note reaches TrueNAS's email too
    try:
        if args.link in commands.WORDS:
            commands.run(args.link, args.target, args.dry_run)
        else:
            run(args)
        ask.flush()
    except (ComposeError, NetError, TrueNASError, SettingsError, OSError) as e:
        ask.flush()
        sys.exit(f"Stopped: {e}")
    except (KeyboardInterrupt, EOFError):
        ask.flush()
        sys.exit(f"\nCanceled. Nothing was {'changed' if args.link in commands.WORDS else 'installed'}.")


if __name__ == "__main__":
    main()
