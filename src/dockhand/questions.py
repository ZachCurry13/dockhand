"""The questions Dockhand asks: setup once, then per app."""
import re

from . import ask, folders, net, registry, truenas
from .compose import ComposeError
from .truenas import IX_PREFIX

PLACEHOLDER_RE = re.compile(r"change|your|example|secret|password|^<.*>$|^x+$", re.I)
STORAGE_LABELS = {
    "datasets": "Datasets: Dockhand makes <parent>/<app>/<folder>, owned by the app's user",
    "ixvolume": "ixVolume: TrueNAS creates and manages them",
}


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "app"


def number(a):
    return None if a.isdigit() else "type a number"


def setup(offline, current=None):
    """offline: not on the NAS, so nothing can be looked up there."""
    cur = current or {}
    ask.say("\nDockhand setup. Saved for next time; change it later with: dockhand setup")
    labels = list(STORAGE_LABELS.values())
    picked = ask.choose("Where should apps keep their files by default", labels,
                        default=STORAGE_LABELS.get(cur.get("storage")))
    storage = list(STORAGE_LABELS)[labels.index(picked)]
    parent = cur.get("parent", "")
    if storage == "datasets":
        parent = pick_parent(offline, parent)
    uid = int(ask.ask("Run apps as user ID (568 is TrueNAS's apps user)", str(cur.get("uid", 568)), number))
    gid = int(ask.ask("Group ID", str(cur.get("gid", uid)), number))
    port_start = int(ask.ask("New apps get NAS ports from (common ports like 8080 stay free)",
                             str(cur.get("port_start", PORT_START)),
                             lambda a: None if a.isdigit() and 1024 <= int(a) <= 65000 else "a port from 1024 to 65000"))
    shared = folders.pick_folders(offline, cur.get("folders"), lambda q, saved: pick_parent(offline, saved, q), uid, gid)
    limits = pick_limits(cur.get("limits"), "Cap CPU and RAM for every new app? (TrueNAS's default is no limit)")
    auto = ask.yes("Update Dockhand automatically when a new release is out?", cur.get("auto_update", True))
    versions = "latest" if ask.choose("New apps whose compose file says 'latest':", [PIN, FOLLOW],
                                      default=FOLLOW if cur.get("versions") == "latest" else PIN) == FOLLOW else "pin"
    night = ask.yes("Update apps on 'latest' every night at 3 AM? (snapshot first; pinned versions are left alone)",
                    cur.get("nightly", False))
    return {"storage": storage, "parent": parent, "uid": uid, "gid": gid, "folders": shared, "auto_update": auto,
            "limits": limits, "port_start": port_start, "nightly": night, "versions": versions}


def pick_limits(current, question):
    """None (no limits) or {"cpus": n, "memory": MB}; TrueNAS's form suggests 2 CPUs and 4096 MB."""
    if not ask.yes(question, bool(current)):
        return None
    cur = current or {"cpus": 2, "memory": 4096}
    cpus = int(ask.ask("CPU limit (whole CPUs)", str(cur["cpus"]), positive, always=True))
    memory = int(ask.ask("RAM limit in MB (an app that goes over it is stopped and restarted)",
                         str(cur["memory"]), positive, always=True))
    return {"cpus": cpus, "memory": memory}


def positive(a):
    return None if a.isdigit() and int(a) > 0 else "type a whole number above 0"


OTHER = "Another dataset (type its name)"


def pick_parent(offline, saved, question="Parent dataset for app files (each app gets its own dataset inside)"):
    """Pick the dataset each app's own dataset goes inside, from a list of pools and their top datasets."""
    def exists(a):
        err = truenas.check_host_path(f"/mnt/{a}/x")
        if err or offline or truenas.dataset_exists(a):
            return err
        return f"there is no dataset {a}; make it in Datasets first, or pick another"
    if offline:
        return ask.ask(question, saved or "pool/appdata", exists)
    found = truenas.top_datasets()
    likely = [d for d in found if d.rsplit("/", 1)[-1].lower() in ("config", "appdata", "apps")]
    default = saved if saved in found else (likely[0] if likely else None)
    picked = ask.choose(question, found + [OTHER], default=default)
    return ask.ask("Dataset", saved, exists) if picked == OTHER else picked


PIN, FOLLOW = "Pin the current release (updates shown by dockhand check)", "Follow latest (nightly updates keep it current)"


def pick_tag(spec, source, versions="pin"):
    """versions: 'pin' turns a compose file's latest into the newest release number; 'latest' keeps latest."""
    default = spec["tag"]
    if default == "latest" and source and versions != "latest":
        release = net.latest_release(*source)
        for candidate in [release, release.lstrip("v")] if release else []:
            if registry.tag_exists(spec["repository"], candidate):
                default = candidate
                break
    if default == "latest" and versions != "latest":
        ask.say("  No version number found to pin; 'latest' updates whenever the image does.")

    def check(tag):
        if not re.match(r"^\w[\w.-]{0,127}$", tag):
            return "not a valid tag"
        if tag != default and registry.tag_exists(spec["repository"], tag) is False:
            return f"{spec['repository']} has no tag {tag}"
        return None
    return ask.ask(f"Version tag for {spec['repository']}", default, check)


def pick_storage(spec, appdir, shared=None, fastdir=None):
    """appdir is /mnt/<parent>/<app> for datasets, or None for ixVolumes. shared: the setup's folders.
    fastdir: /mnt/<fast dataset>/<app> for caches and databases, or None."""
    shared = shared or {}
    if spec["volumes"] and appdir is None:
        ask.say("  Enter keeps an ixVolume; type a /mnt/... path to use an existing folder instead.")
    storage, used = [], set()
    for v in spec["volumes"]:
        name = slug(v["target"].rstrip("/").rsplit("/", 1)[-1])
        own = fastdir if fastdir and folders.is_fast(v["target"]) else appdir
        base = f"{own}/{name}" if own else f"{IX_PREFIX}{name}"
        default, n = base, 2
        while default in used:
            default, n = f"{base}-{n}", n + 1
        from_file = f" (compose file: {v['source']})" if v["source"] else ""
        question, always = f"Folder for {v['target']}{from_file}", False
        match = folders.shared_for(v["target"], shared)
        if match:
            default = match[1]
            ask.say(f"  {v['target']} uses your {match[0]} folder {default}.")
        elif v["target"].rstrip("/") in folders.ALWAYS_ASK:
            hint = f"your Data folder is {shared['data']}" if shared.get("data") else "or a /mnt/... path"
            question, always = f"{question}: this app's own folder, or your media? ({hint})", True
        answer = ask.ask(question, default, lambda a, d=default: None if a == d else truenas.check_host_path(a),
                         always=always)
        used.add(answer)
        storage.append((answer, v["target"], v["read_only"]))
    return storage


PORT_START = 31000  # away from common ports (80, 443, 8080...) and TrueNAS's own catalog defaults


def free_port(start, taken, proto, busy=None):
    port = start
    while port in taken or (busy and busy(port, proto)):
        port += 1
    return port


def pick_ports(spec, taken, busy=None, start=None):
    """taken: ports other apps publish. busy(port, proto): is anything else listening there.
    start: hand out NAS ports from here (new apps); None keeps the current ones as defaults (edit)."""
    ports, mine = [], set()  # mine: (number, protocol) given in this app; 53 may serve tcp and udp both
    for host, container, proto in spec["ports"]:
        if start is not None:
            host = free_port(max(start, 1024), taken, proto, busy)
            if host > 65535:
                raise ComposeError(f"no free NAS port from {start} up")
        def check(a, proto=proto):
            if not a.isdigit() or not 1 <= int(a) <= 65535:
                return "type a port number"
            if int(a) in taken:
                return f"port {a} is already used by another app"
            if (int(a), proto) in mine:
                return f"port {a}/{proto} is already used by this app"
            if busy and busy(int(a), proto):
                return f"port {a} is already in use on the NAS"
            return None
        chosen = int(ask.ask(f"NAS port for container port {container}/{proto}", host or container, check))
        mine.add((chosen, proto))
        if start is not None:
            taken.add(chosen)  # new apps get a different number for each port
        ports.append((chosen, container, proto))
    return ports


def host_value(name):
    """What Dockhand knows about this NAS for a setting named like HOST_MAC or HOST_IP, else None."""
    if name.upper().endswith("HOST_MAC"):
        return truenas.nas_mac()
    if name.upper().endswith("HOST_IP"):
        return truenas.nas_address()
    return None


def pick_env(spec, tz, uid, gid, typed_already):
    env, auto = {}, {"PUID": str(uid), "PGID": str(gid), "TZ": tz}
    for name, value in spec["env"].items():
        if not truenas.ENV_NAME_RE.match(name):
            raise ComposeError(f"environment variable name {name!r} is not valid")
        if name in auto:
            env[name] = auto[name]
        elif ask.looks_secret(name) and not (value and value in typed_already):
            typed = ask.secret(name)
            if not typed and value and PLACEHOLDER_RE.search(value):
                ask.say(f"  {name} keeps the compose file's placeholder {value!r}; change it in Edit.")
            env[name] = typed or value
        elif value == "" and host_value(name):
            env[name] = host_value(name)
            ask.say(f"  {name} = {env[name]} (this NAS)")
        elif value == "":  # left empty on purpose in the compose file: optional, so Default settings keep it empty
            env[name] = "" if ask.QUICK else ask.ask(f"{name} (optional: empty in the compose file; Enter keeps it empty)",
                                                    "", always=True)
        else:
            env[name] = value
    return env
