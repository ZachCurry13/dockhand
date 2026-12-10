"""Dockhand: GitHub link in, TrueNAS Custom App out."""
import argparse
import json
import os
import shutil
import sys

from . import ask, compose, net, settings, truenas
from .compose import ComposeError
from .net import NetError
from .questions import STORAGE_LABELS, pick_env, pick_ports, pick_storage, pick_tag, setup, slug
from .settings import SettingsError
from .truenas import IX_PREFIX, TrueNASError

DEFAULT_ADVANCED = ["Default settings (ask only what Dockhand can't work out)", "Advanced settings (ask everything)"]


def get_compose(args):
    """Return (compose text, default app name, owner/repo or None)."""
    if args.compose:
        with open(args.compose, encoding="utf-8") as f:
            return f.read(), slug(args.compose.rsplit("/", 1)[-1].split(".")[0]), None
    link = args.link or ask.ask("GitHub link of the app (github.com/owner/repo)", always=True)
    owner, repo, ref, path = net.parse_link(link)
    if not path:
        found = net.find_compose_files(owner, repo, ref)
        if not found:
            raise NetError("no compose file found in that repository")
        path = ask.choose("Which compose file", found, always=True)
    ask.say(f"Reading {owner}/{repo}: {path}")
    if net.SIDE_RE.search(path):
        ask.say("  This looks like a developer or test file. Check the project's README for its real setup.")
    return net.fetch_file(owner, repo, ref, path), slug(repo), (owner, repo)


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


def summary(app, spec, values):
    ask.say(f"\n=== {app} ===")
    ask.say(f"Image     {spec['repository']}:{spec['tag']}")
    for p in values["ports"]:
        ask.say(f"Port      NAS {p['port_number']} -> container {p['container_port']}/{p['protocol']}")
    for s in values["storage"]:
        where = (s["host_path_config"]["path"] if s["type"] == "host_path"
                 else f"ixVolume {s['ix_volume_config']['dataset_name']}")
        ask.say(f"Folder    {where} -> {s['mount_path']}{' (read-only)' if s['read_only'] else ''}")
    for e in values["envs"]:
        shown = "(hidden)" if ask.looks_secret(e["name"]) and e["value"] else e["value"]
        ask.say(f"Env       {e['name']}={shown}")
    who = f"{values['run_as']['user']}:{values['run_as']['group']}"
    if not values["run_as_custom_user"]:
        who = f"set by the image from PUID/PGID ({who})"
    ask.say(f"User      {who}   Restart: unless stopped")


def hide_secrets(values):
    shown = json.loads(json.dumps(values))
    for e in shown["envs"]:
        if ask.looks_secret(e["name"]) and e["value"]:
            e["value"] = "(hidden)"
    return shown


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
    ask.QUICK = ask.choose(f"{service}: how to set it up", DEFAULT_ADVANCED, always=True) == DEFAULT_ADVANCED[0]
    raw = compose.carried_text(compose.load_services(text), service)
    required = compose.required_variables(raw)
    filled = {}
    for var in compose.variables_without_default(raw):
        must = var in required
        question = f"The compose file {'needs' if must else 'uses'} ${{{var}}} with no default; value"
        filled[var] = (ask.secret(question, must) if ask.looks_secret(var) else
                       ask.ask(question, "", (lambda a: None if a else "this value is required") if must else None))
    svc = compose.load_services(compose.substitute(text, filled))[service]
    if isinstance(svc, dict) and svc.get("build") and not svc.get("image") and source:
        svc["image"] = net.published_image(*source)
        if svc["image"]:
            ask.say(f"  The compose file builds {service} from source; using the published image {svc['image']}.")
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
    appdir = None
    if spec["volumes"]:
        style = ask.choose("Store this app's files as", list(STORAGE_LABELS.values()),
                           default=STORAGE_LABELS[prefs["storage"]])
        if style == STORAGE_LABELS["datasets"]:
            parent = prefs.get("parent") or setup(offline(), {**prefs, "storage": "datasets"})["parent"]
            appdir = ask.ask("App dataset", f"/mnt/{parent}/{app}", truenas.check_host_path)
    storage = pick_storage(spec, appdir)
    on_nas = not offline()
    if spec["ports"] and not on_nas:
        ask.say("  Ports are not checked: this isn't the NAS.")
    ports = pick_ports(spec, truenas.used_ports() if on_nas else set(), truenas.port_busy if on_nas else None)
    uid, gid = prefs["uid"], prefs["gid"]
    tz = "UTC" if offline() else truenas.timezone()
    env = pick_env(spec, tz, uid, gid, {v for v in filled.values() if v})
    # LinuxServer-style images start as root and switch to PUID/PGID themselves; forcing a user breaks them
    image_switches_user = "PUID" in env or "PGID" in env
    if image_switches_user:
        ask.say(f"  The image switches to user {uid}:{gid} itself (PUID/PGID), so TrueNAS's user setting stays off.")
    values = truenas.build_values(spec, tz=tz, uid=uid, gid=gid, ports=ports, storage=storage, env=env,
                                  custom_user=not image_switches_user)
    summary(app, spec, values)

    if dry:
        ask.flush()
        print("\n--dry-run: this is what would be sent to TrueNAS:")
        print(json.dumps(truenas.payload(app, hide_secrets(values)), indent=2))
        return
    if not ask.yes("\nInstall it?"):
        return
    folders = [s for s, _, _ in storage if not s.startswith(IX_PREFIX)]
    missing = [f for f in folders if not os.path.isdir(f)]
    if appdir and any(f.startswith(appdir + "/") for f in missing) and not os.path.isdir(appdir):
        missing.append(appdir)  # becomes the app's own dataset, created first
    if missing and ask.yes(f"Create missing datasets ({', '.join(sorted(missing))}), owned by {uid}:{gid}?", True):
        truenas.make_folders(missing, uid, gid)
    for path in truenas.wrong_owner(folders, uid):
        ask.say(f"  Warning: {path} isn't owned by user {uid}; the app may not be able to write there.")
    ask.flush()
    print("Installing (pulling the image can take a few minutes)...")
    truenas.install(truenas.payload(app, values))
    print(f"Done. {app} is in Apps; change anything with Edit.")
    for p in values["ports"]:
        print(f"  Open http://<this NAS>:{p['port_number']}/")


def main():
    parser = argparse.ArgumentParser(prog="dockhand", description=__doc__)
    parser.add_argument("link", nargs="?", help="GitHub repository or compose file link")
    parser.add_argument("--compose", help="use a local compose file instead of a link")
    parser.add_argument("--dry-run", action="store_true", help="ask everything, install nothing, print the result")
    parser.add_argument("--setup", action="store_true", help="change the saved preferences")
    args = parser.parse_args()
    try:
        import yaml  # noqa: F401
    except ImportError:
        sys.exit("Python's YAML library (PyYAML) is missing.")
    try:
        run(args)
        ask.flush()
    except (ComposeError, NetError, TrueNASError, SettingsError, OSError) as e:
        ask.flush()
        sys.exit(f"Stopped: {e}")
    except (KeyboardInterrupt, EOFError):
        ask.flush()
        sys.exit("\nCanceled. Nothing was installed.")


if __name__ == "__main__":
    main()
