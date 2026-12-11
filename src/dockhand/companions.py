"""Apps that need other containers beside them (a database, a cache): each becomes its own Custom App,
and all of them join one Docker network that Dockhand makes, so they find each other by service name."""
import subprocess

from . import ask, compose, truenas
from .questions import pick_env, pick_storage

PREFIX = "dockhand-"  # networks Dockhand makes: dockhand-<app>


def find(services, main):
    """Every service the main one needs, directly or through others; auto-updaters are left out."""
    found, todo = [], [main]
    while todo:
        for dep in compose.companions(services, todo.pop()):
            if dep != main and dep not in found and not compose.role(services[dep]).startswith("auto-updater"):
                found.append(dep)
                todo.append(dep)
    return found


def app_name(app, dep):
    return f"{app}-{dep}"[:40].rstrip("-")


def installed_envs(app, needs):
    """Companions already installed (an earlier try stopped half-way): {app name: {env name: value}}.
    They are kept as they are, and their settings (the database password) are reused."""
    out = {}
    for dep in needs:
        name = app_name(app, dep)
        if truenas.app_exists(name):
            envs = (truenas.midclt("app.config", name) or {}).get("envs") or []
            out[name] = {e["name"]: e.get("value", "") for e in envs if "name" in e}
    return out


def part_of(name, cfg):
    """The app this one is a companion of (it joins dockhand-<app>), else None."""
    for n in cfg.get("networks") or []:
        owner = str(n.get("name", "")).removeprefix(PREFIX)
        if str(n.get("name", "")).startswith(PREFIX) and owner != name and name.startswith(owner + "-"):
            return owner
    return None


def network(app):
    return PREFIX + app


def joining(app, alias):
    """The Custom App form's networks entry: join the shared network, answering to the service's compose name."""
    return [{"name": network(app), "config": {"aliases": [alias]}}]


def ensure_network(name, run=subprocess.run):
    """Create the shared network when it is missing. Returns True when it was created."""
    if not truenas.APP_NAME_RE.match(name.removeprefix(PREFIX)):
        raise truenas.TrueNASError(f"refusing network name {name!r}")
    try:
        if run(["docker", "network", "inspect", name], capture_output=True, timeout=30).returncode == 0:
            return False
        made = run(["docker", "network", "create", "--label", "dockhand=1", name],
                   capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise truenas.TrueNASError(f"can't make the Docker network {name}: {e}")
    if made.returncode:
        raise truenas.TrueNASError(f"can't make the Docker network {name}: {(made.stderr or '').strip()}")
    return True


def repair_all():
    """repair() for every Custom App on this NAS."""
    from .apps import installed  # late: apps loads the question helpers this module also uses
    repair([truenas.midclt("app.config", a["name"]) or {} for a in installed() if a["custom"]])


def repair(apps_configs):
    """Recreate shared networks that Custom Apps join but that are gone (after an update, say)."""
    for name in sorted({n["name"] for cfg in apps_configs for n in cfg.get("networks") or []
                        if str(n.get("name", "")).startswith(PREFIX)}):
        if ensure_network(name):
            ask.say(f"  The shared network {name} was missing; Dockhand made it again. "
                    "Restart apps that use it if they are stopped.")


def plan(app, services, needs, prefs, own_dirs, tz, uid, gid, typed=frozenset(), skip=()):
    """Questions for each companion; returns [(name, spec, values, storage, own dirs)]. No ports are published:
    companions are reached over the shared network only. typed: values already given (not asked again)."""
    appdir, fastdir = own_dirs
    out = []
    for dep in needs:
        name = app_name(app, dep)
        if name in skip:
            continue
        spec = compose.to_spec(dep, services[dep])
        for item in (i for i in spec["skipped"] if not i.startswith("bind address")):  # companions publish no ports
            ask.say(f"  {name}: NOT APPLIED: {item}.")
        dirs = (appdir and appdir.rsplit("/", 1)[0] + "/" + name, fastdir and fastdir.rsplit("/", 1)[0] + "/" + name)
        storage = pick_storage(spec, dirs[0], prefs.get("folders"), dirs[1])
        env = pick_env(spec, tz, uid, gid, set(typed))
        values = truenas.build_values(spec, tz=tz, uid=uid, gid=gid, ports=[], storage=storage, env=env,
                                      custom_user="PUID" not in env and "PGID" not in env, limits=prefs.get("limits"))
        values["networks"] = joining(app, dep)
        out.append((name, spec, values, storage, dirs))
    return out
