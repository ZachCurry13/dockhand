"""Installed apps: dockhand list, edit and check. Only Custom Apps (TrueNAS's ix-app) are changed."""
import json
import sys

from . import ask, companions, registry, truenas, updates
from .questions import pick_limits, pick_ports

CUSTOM = "ix-app"  # app.query metadata.name of apps made with the Custom App form


def installed():
    """All apps, sorted by name, so the numbers in list and edit stay the same between runs."""
    found = truenas.midclt("app.query", [], {"select": ["name", "state", "metadata", "human_version",
                                                         "image_updates_available", "upgrade_available",
                                                         "latest_version"]}) or []
    return sorted(({"name": a["name"], "state": a.get("state", "?"),
                    "image_update": bool(a.get("image_updates_available")),
                    "upgrade": a.get("latest_version") if a.get("upgrade_available") else None,
                    "custom": (a.get("metadata") or {}).get("name") == CUSTOM,
                    "version": a.get("human_version", "")} for a in found), key=lambda a: a["name"])


def image(cfg):
    i = cfg.get("image") or {}
    return f"{i.get('repository', '?')}:{i.get('tag', '?')}"


def listing(dry=False, note=None):
    """note: a line shown above the apps (last night's update result); inside the box, so nothing covers it."""
    apps = installed()
    if not apps:
        print("No apps installed yet. Install one with: dockhand <GitHub link or image>")
        return
    ip = truenas.nas_address()
    rows = rows_for(apps)
    if not sys.stdin.isatty():  # piped or scripted: print and stop
        print((note + "\n" if note else "") + "\n".join(f"{n:>3}. {r}" for n, r in enumerate(rows, 1))
              + (f"\nOpen an app at http://{ip}:<port>." if ip else ""))
        return
    leave = "Leave"
    while True:
        picked = ask.choose((note + "\n\n" if note else "") + "ix-app = Custom App, editable here; :tag = its image tag (:latest follows the newest "
                            "image, :2 stays on version 2). catalog = TrueNAS catalog app, edit it in TrueNAS."
                            + (f" Open an app at http://{ip}:<port>." if ip else ""),
                            rows + [leave], default=leave, always=True)
        if picked == leave:
            return
        app = apps[rows.index(picked)]
        if app["custom"]:
            edit(app["name"], dry, apps)
            return
        ask.say(f"{app['name']} is a catalog app: change it with its Edit page in TrueNAS.")


def rows_for(apps):
    """One short line per app (it must fit a phone): name, kind and tag, its port, and the state only when it
    isn't running. A companion says which app it belongs to."""
    cols = []
    for a in apps:
        cfg = (truenas.midclt("app.config", a["name"]) or {}) if a["custom"] else {}
        kind = f"ix-app :{(cfg.get('image') or {}).get('tag', '?')}" if a["custom"] else "catalog"
        ports = cfg.get("ports") or []
        owner = companions.part_of(a["name"], cfg)
        state = "" if a["state"] == "RUNNING" else a["state"].lower()
        where = f"for {owner}" if owner else f":{ports[0]['port_number']}" if ports else ""
        cols.append((("└ " if owner else "") + a["name"], kind, " ".join(x for x in (where, state) if x)))
    widths = [max((len(c[i]) for c in cols), default=0) for i in range(2)]
    return [f"{n:<{widths[0]}}  {k:<{widths[1]}}  {w}".rstrip() for n, k, w in cols]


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
    return changes if updates.save(name, cfg, before, snapshot=any(c.startswith("Version") for c in changes)) else None


def edit_tag(name, cfg):
    img = cfg["image"]
    newer, _ = registry.newest_tag(img["repository"], img["tag"])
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
    if entry and ask.choose(picked, ["Change its value", "Remove it"], default="Change its value",
                            always=True) == "Remove it":
        envs.remove(entry)  # an empty answer can't mean "remove": it gives the current value back
        return [f"Env       {picked} removed"]
    secret = ask.looks_secret(picked)
    value = ask.secret(f"{picked} (Enter keeps it)") if secret else ask.ask(
        f"{picked}", entry["value"] if entry else "", always=True)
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
