"""Installed apps: dockhand list, edit and check. Only Custom Apps (TrueNAS's ix-app) are changed."""
import json
import socket
import sys

from . import ask, registry, truenas
from .questions import pick_limits, pick_ports

CUSTOM = "ix-app"  # app.query metadata.name of apps made with the Custom App form


def installed():
    """All apps, sorted by name, so the numbers in list and edit stay the same between runs."""
    found = truenas.midclt("app.query", [], {"select": ["name", "state", "metadata", "human_version",
                                                         "image_updates_available"]}) or []
    return sorted(({"name": a["name"], "state": a.get("state", "?"),
                    "image_update": bool(a.get("image_updates_available")),
                    "custom": (a.get("metadata") or {}).get("name") == CUSTOM,
                    "version": a.get("human_version", "")} for a in found), key=lambda a: a["name"])


def image(cfg):
    i = cfg.get("image") or {}
    return f"{i.get('repository', '?')}:{i.get('tag', '?')}"


def listing(dry=False):
    apps = installed()
    width = max((len(a["name"]) for a in apps), default=0)
    rows = []
    for a in apps:
        kind = (f"ix-app :{(truenas.midclt('app.config', a['name']).get('image') or {}).get('tag', '?')}"
                if a["custom"] else "catalog")
        rows.append(f"{a['name']:<{width}}  {kind}{'' if a['state'] == 'RUNNING' else '  ' + a['state'].lower()}")
    if not sys.stdin.isatty():  # piped or scripted: print and stop
        print("\n".join(f"{n:>3}. {r}" for n, r in enumerate(rows, 1)))
        return
    leave = "Leave"
    while True:
        picked = ask.choose("ix-app = Custom App, editable here; :tag = its image tag (:latest follows the newest "
                            "image, :2 stays on version 2). catalog = TrueNAS catalog app, edit it in TrueNAS.",
                            rows + [leave], default=leave, always=True)
        if picked == leave:
            return
        app = apps[rows.index(picked)]
        if app["custom"]:
            edit(app["name"], dry, apps)
            return
        ask.say(f"{app['name']} is a catalog app: change it with its Edit page in TrueNAS.")


def find(pick, apps):
    if pick.isdigit() and 1 <= int(pick) <= len(apps):
        return apps[int(pick) - 1]
    return next((a for a in apps if a["name"] == pick), None)


def edit(pick, dry=False, apps=None):
    app = find(pick, apps or installed())
    if not app:
        raise truenas.TrueNASError(f"no app {pick!r}; dockhand list shows the numbers and names")
    if not app["custom"]:
        raise truenas.TrueNASError(f"{app['name']} is a catalog app; change it with its Edit page in TrueNAS")
    name = app["name"]
    cfg = truenas.midclt("app.config", name)  # the whole form, sent back whole: changes never drop other settings
    before = json.loads(json.dumps(cfg))
    changes = []
    while True:
        res = cfg.setdefault("resources", {"enable_resource_limits": False})
        lim = res.get("limits") if res.get("enable_resource_limits") else None
        menu = {
            f"Version: {image(cfg)}": edit_tag,
            f"Ports: {', '.join(str(p['port_number']) for p in cfg.get('ports', [])) or 'none'}": edit_ports,
            f"Environment: {len(cfg.get('envs', []))} variables": edit_env,
            "CPU and RAM: " + (f"{lim['cpus']} CPUs, {lim['memory']} MB" if lim else "no limit"): edit_limits,
            f"GPU (Intel/AMD): {'on' if (res.get('gpus') or {}).get('use_all_gpus') else 'off'}": edit_gpu,
        }
        done, cancel = f"Save {len(changes)} change(s) and restart {name}", "Leave without saving"
        picked = ask.choose(f"Edit {name}. Folders are changed in TrueNAS's Edit page.",
                            list(menu) + [done, cancel], default=done if changes else cancel, always=True)
        if picked == cancel:
            return None
        if picked == done:
            break
        changes += menu[picked](name, cfg)
    if not changes:
        return None
    ask.say(f"\n=== {name}: changes ===", *changes)
    if dry:
        ask.flush()
        print("\n--dry-run: this is what would be sent to TrueNAS:")
        print(json.dumps({"app_name": name, "values": ask.hide_secrets(cfg)}, indent=2))
        return changes
    if not ask.yes("Save and restart the app?", True):
        return None
    ask.say(f"Saving; TrueNAS restarts {name} and Dockhand waits for it (up to a few minutes)...")
    ask.flush()
    state = truenas.update_app(name, cfg)
    if state == "RUNNING":
        ask.say(f"{name} is updated and running.")
        return changes
    ask.say(f"{name} is {state} with the new settings. Why: docker logs --tail 30 "
            f"$(docker ps -aq --filter name={name} | head -1)")
    if ask.yes("Put the old settings back?", True):
        ask.say(f"{name} is {truenas.update_app(name, before)} with the old settings.")
        return None
    return changes


def edit_tag(name, cfg):
    img = cfg["image"]
    newer = registry.newer_tag(img["tag"], registry.tags(img["repository"]) or [])
    if newer:
        ask.say(f"  Newest version like this one: {newer}")

    def check(tag):
        if not registry.TAG_RE.match(tag):
            return "not a valid tag"
        if tag != img["tag"] and registry.tag_exists(img["repository"], tag) is False:
            return f"{img['repository']} has no tag {tag}"
        return None
    tag = ask.ask(f"Version tag for {img['repository']}", newer or img["tag"], check, always=True)
    if tag == img["tag"]:
        return []
    old, img["tag"] = img["tag"], tag
    ask.say(f"  Note: {tag} may be a different version that starts differently. After saving, Dockhand checks "
            f"that {name} runs and offers to put {old} back if it doesn't.")
    return [f"Version   {old} -> {tag}"]


def edit_ports(name, cfg):
    own = {p["port_number"] for p in cfg.get("ports", [])}
    spec = {"ports": [(p["port_number"], p["container_port"], p["protocol"]) for p in cfg.get("ports", [])]}
    picked = pick_ports(spec, truenas.used_ports() - own,
                        lambda port, proto: port not in own and truenas.port_busy(port, proto))
    out = []
    for p, (host, _, _) in zip(cfg.get("ports", []), picked):
        if host != p["port_number"]:
            out.append(f"Port      {p['port_number']} -> {host} (container {p['container_port']})")
            p["port_number"] = host
    return out


def edit_env(name, cfg):
    envs = cfg.setdefault("envs", [])
    add = "Add a variable"
    picked = ask.choose("Which variable?", [e["name"] for e in envs] + [add], default=add, always=True)
    if picked == add:
        def valid(a):
            return None if truenas.ENV_NAME_RE.match(a) else "letters, digits and _ only"
        picked = ask.ask("Variable name", "", valid, always=True)
    entry = next((e for e in envs if e["name"] == picked), None)
    secret = ask.looks_secret(picked)
    value = ask.secret(f"{picked} (Enter keeps it)") if secret else ask.ask(
        f"{picked} (empty to remove it)", entry["value"] if entry else "", always=True)
    if secret and not value:
        return []
    if entry and not value and ask.yes(f"Remove {picked}?", False):
        envs.remove(entry)
        return [f"Env       {picked} removed"]
    if not value or (entry and entry["value"] == value):
        return []
    if entry:
        entry["value"] = value
    else:
        envs.append({"name": picked, "value": value})
    return [f"Env       {picked}={'(hidden)' if secret else value}"]


def edit_limits(name, cfg):
    res = cfg["resources"]
    old = res.get("limits") if res.get("enable_resource_limits") else None
    new = pick_limits(old, f"Cap {name}'s CPU and RAM?")
    if new == old:
        return []
    res["enable_resource_limits"] = bool(new)
    if new:
        res["limits"] = new
    return ["Limits    " + (f"{new['cpus']} CPUs, {new['memory']} MB RAM" if new else "none")]


def edit_gpu(name, cfg):
    gpus = cfg["resources"].setdefault("gpus", {"use_all_gpus": False, "kfd_device_exists": False,
                                                 "nvidia_gpu_selection": {}})
    on = ask.yes(f"Pass the NAS's Intel/AMD GPU to {name}?", gpus.get("use_all_gpus", False))
    if on == gpus.get("use_all_gpus", False):
        return []
    gpus["use_all_gpus"] = on
    return [f"GPU       {'on' if on else 'off'}"]


def after_install(name, values):
    """Say whether the new app came up, and where to open it."""
    state = truenas.wait_running(name)
    if state == "RUNNING":
        print(f"Done. {name} is running; change it with: dockhand edit {name}")
    else:
        print(f"{name} is installed but {state}. Why: docker logs --tail 30 "
              f"$(docker ps -aq --filter name={name} | head -1)")
    where = [a for a in (truenas.nas_address(), f"{socket.gethostname()}.local") if a]
    for p in values["ports"]:
        print("  Open " + "  or  ".join(f"http://{a}:{p['port_number']}/" for a in where))
