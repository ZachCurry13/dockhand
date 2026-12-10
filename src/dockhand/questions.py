"""The questions Dockhand asks: setup once, then per app."""
import re

from . import ask, net, registry, truenas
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
    ask.say("\nDockhand setup. Saved for next time; change it later with --setup.")
    labels = list(STORAGE_LABELS.values())
    picked = ask.choose("Where should apps keep their files by default", labels,
                        default=STORAGE_LABELS.get(cur.get("storage")))
    storage = list(STORAGE_LABELS)[labels.index(picked)]
    parent = cur.get("parent", "")
    if storage == "datasets":
        parent = pick_parent(offline, parent)
    uid = int(ask.ask("Run apps as user ID (568 is TrueNAS's apps user)", str(cur.get("uid", 568)), number))
    gid = int(ask.ask("Group ID", str(cur.get("gid", uid)), number))
    return {"storage": storage, "parent": parent, "uid": uid, "gid": gid}


OTHER = "Another dataset (type its name)"


def pick_parent(offline, saved):
    """Pick the dataset each app's own dataset goes inside, from a list of pools and their top datasets."""
    def exists(a):
        err = truenas.check_host_path(f"/mnt/{a}/x")
        if err or offline or truenas.dataset_exists(a):
            return err
        return f"there is no dataset {a}; make it in Datasets first, or pick another"
    question = "Parent dataset for app files (each app gets its own dataset inside)"
    if offline:
        return ask.ask(question, saved or "pool/appdata", exists)
    found = truenas.top_datasets()
    likely = [d for d in found if d.rsplit("/", 1)[-1].lower() in ("config", "appdata", "apps")]
    default = saved if saved in found else (likely[0] if likely else None)
    picked = ask.choose(question, found + [OTHER], default=default)
    return ask.ask("Dataset", saved, exists) if picked == OTHER else picked


def pick_tag(spec, source):
    default = spec["tag"]
    if default == "latest" and source:
        release = net.latest_release(*source)
        for candidate in [release, release.lstrip("v")] if release else []:
            if registry.tag_exists(spec["repository"], candidate):
                default = candidate
                break
    if default == "latest":
        ask.say("  No version number found to pin; 'latest' updates whenever the image does.")

    def check(tag):
        if not re.match(r"^\w[\w.-]{0,127}$", tag):
            return "not a valid tag"
        if tag != default and registry.tag_exists(spec["repository"], tag) is False:
            return f"{spec['repository']} has no tag {tag}"
        return None
    return ask.ask(f"Version tag for {spec['repository']}", default, check)


def pick_storage(spec, appdir):
    """appdir is /mnt/<parent>/<app> for datasets, or None for ixVolumes."""
    if spec["volumes"] and appdir is None:
        ask.say("  Enter keeps an ixVolume; type a /mnt/... path to use an existing folder instead.")
    storage, used = [], set()
    for v in spec["volumes"]:
        name = slug(v["target"].rstrip("/").rsplit("/", 1)[-1])
        base = f"{appdir}/{name}" if appdir else f"{IX_PREFIX}{name}"
        default, n = base, 2
        while default in used:
            default, n = f"{base}-{n}", n + 1
        from_file = f" (compose file: {v['source']})" if v["source"] else ""
        answer = ask.ask(f"Folder for {v['target']}{from_file}", default,
                         lambda a, d=default: None if a == d else truenas.check_host_path(a))
        used.add(answer)
        storage.append((answer, v["target"], v["read_only"]))
    return storage


def pick_ports(spec, taken, busy=None):
    """taken: ports other apps publish. busy(port, proto): is anything else listening there."""
    ports = []
    for host, container, proto in spec["ports"]:
        def check(a):
            if not a.isdigit() or not 1 <= int(a) <= 65535:
                return "type a port number"
            if int(a) in taken:
                return f"port {a} is already used by another app"
            if busy and busy(int(a), proto):
                return f"port {a} is already in use on the NAS"
            return None
        chosen = int(ask.ask(f"NAS port for container port {container}/{proto}", host or container, check))
        taken.add(chosen)
        ports.append((chosen, container, proto))
    return ports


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
        elif value == "":
            env[name] = ask.ask(f"{name} (empty in the compose file)", "")
        else:
            env[name] = value
    return env
