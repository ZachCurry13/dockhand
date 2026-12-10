"""Build Custom App (ix-app) values and talk to TrueNAS through midclt."""
import json
import os
import re
import socket
import subprocess
import sys
import time

from . import progress

APP_NAME_RE = re.compile(r"^[a-z]([-a-z0-9]{0,38}[a-z0-9])?$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


class TrueNASError(Exception):
    pass


def check_app_name(name):
    if not APP_NAME_RE.match(name):
        return "use 1-40 lowercase letters, digits and dashes, starting with a letter"
    return None


def check_host_path(path):
    """Host folders must sit inside a pool, as plain absolute paths."""
    if not path.startswith("/mnt/") or path.count("/") < 3:
        return "pick a folder inside a pool, like /mnt/<pool>/appdata/<app>"
    if ".." in path.split("/") or any(c in path for c in "\r\n\0\\"):
        return "that path has characters TrueNAS won't accept"
    return None


IX_PREFIX = "ix:"


def storage_item(source, target, ro):
    """source is a /mnt/... host path, or ix:<name> for a TrueNAS-managed ixVolume."""
    if source.startswith(IX_PREFIX):
        return {"type": "ix_volume", "mount_path": target, "read_only": ro,
                "ix_volume_config": {"acl_enable": False, "dataset_name": source[len(IX_PREFIX):]}}
    return {"type": "host_path", "mount_path": target, "read_only": ro,
            "host_path_config": {"acl_enable": False, "path": source}}


def resources(limits=None, gpu=False):
    """limits: {"cpus": n, "memory": MB} or None for no limits (TrueNAS's default). gpu: pass Intel/AMD GPUs."""
    out = {"enable_resource_limits": bool(limits),
           "gpus": {"use_all_gpus": bool(gpu), "kfd_device_exists": False, "nvidia_gpu_selection": {}}}
    if limits:
        out["limits"] = {"cpus": int(limits["cpus"]), "memory": int(limits["memory"])}
    return out


def build_values(spec, *, tz, uid, gid, ports, storage, env, custom_user=True, limits=None, gpu=False):
    """ports: [(host, container, proto)]; storage: [(source, container path, read only)]."""
    return {
        "TZ": tz,
        "image": {"repository": spec["repository"], "tag": spec["tag"], "pull_policy": "missing"},
        "command": spec["command"],
        "entrypoint": spec["entrypoint"],
        "envs": [{"name": k, "value": v} for k, v in env.items()],
        "host_network": False,
        "privileged": False,
        "capabilities": {"add": []},
        "devices": [],
        "ports": [{"bind_mode": "published", "container_port": c, "port_number": h,
                   "protocol": proto, "host_ips": []} for h, c, proto in ports],
        "storage": [storage_item(source, target, ro) for source, target, ro in storage]
        + [{"type": "tmpfs", "mount_path": path, "read_only": False, "tmpfs_config": {"size": size}}
           for path, size in spec.get("tmpfs", [])],
        "resources": resources(limits, gpu),
        "restart_policy": "unless-stopped",
        "run_as_custom_user": custom_user,
        "run_as": {"user": uid, "group": gid},
        "tty": spec["tty"],
        "stdin": spec["stdin"],
    }


def payload(app_name, values):
    return {"app_name": app_name, "catalog_app": "ix-app", "train": "stable", "values": values}


def midclt(method, *params, job=False, timeout=60):
    cmd = ["midclt", "call"] + (["-j"] if job else []) + [method] + [json.dumps(p) for p in params]
    try:
        r = (progress.run_job(cmd, timeout) if job and sys.stdout.isatty()
             else subprocess.run(cmd, capture_output=True, text=True, timeout=timeout))
    except subprocess.TimeoutExpired:
        raise TrueNASError(f"{method} took longer than {timeout} s")
    if r.returncode:
        err = (r.stderr or r.stdout).strip().splitlines()
        raise TrueNASError(err[-1] if err else f"{method} failed")
    lines = r.stdout.strip().splitlines()
    try:
        return json.loads(lines[-1]) if lines else None
    except ValueError:
        return None  # -job prints progress text; only the result line is JSON


def app_exists(name):
    return bool(midclt("app.query", [["name", "=", name]]))


def pools():
    return [p["name"] for p in midclt("pool.query", [], {"select": ["name"]})]


def timezone():
    return midclt("system.general.config")["timezone"]


def nas_address():
    """The address this NAS uses on the local network, or None. A UDP connect only picks a route; nothing is sent."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 9))
            return s.getsockname()[0]
    except OSError:
        return None


def nas_mac(route="/proc/net/route", sysdir="/sys/class/net"):
    """The MAC address of the network card the NAS uses for its default route, or None."""
    try:
        with open(route) as f:
            iface = next((line.split()[0] for line in f.readlines()[1:] if line.split()[1:2] == ["00000000"]), None)
        if not iface or not re.fullmatch(r"[\w.@-]{1,32}", iface):
            return None
        with open(f"{sysdir}/{iface}/address") as f:
            mac = f.read().strip()
    except OSError:
        return None
    return mac if re.fullmatch(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", mac) else None


def port_busy(port, proto):
    """True when something on this machine already listens on the port (system services included).
    Only meaningful when run on the NAS itself."""
    kind = socket.SOCK_STREAM if proto == "tcp" else socket.SOCK_DGRAM
    with socket.socket(socket.AF_INET, kind) as s:
        try:
            s.bind(("0.0.0.0", port))
        except OSError:
            return True
    return False


def used_ports():
    try:
        return set(midclt("app.used_ports") or [])
    except TrueNASError:
        return set()


def top_datasets():
    """Pools and the datasets directly inside them, leaving out TrueNAS's own hidden ones."""
    names = [d["id"] for d in midclt("pool.dataset.query", [], {"select": ["id"]})]
    return sorted(n for n in names if n.count("/") <= 1 and not any(p.startswith((".", "ix-")) for p in n.split("/")))


def dataset_exists(name):
    return bool(midclt("pool.dataset.query", [["id", "=", name]]))


def make_folders(paths, uid, gid):
    """Create missing folders. The app folder becomes a dataset when its parent is one.
    Only folders made here get their owner changed; existing data is never touched."""
    made = []
    for path in sorted(set(paths), key=len):  # parents first
        if os.path.isdir(path):
            continue
        parent_ds, ds = os.path.dirname(path)[len("/mnt/"):], path[len("/mnt/"):]
        if dataset_exists(parent_ds):
            midclt("pool.dataset.create", {"name": ds})
            made.append(path)
        else:
            missing = path
            while not os.path.isdir(os.path.dirname(missing)):
                missing = os.path.dirname(missing)
            os.makedirs(path)
            made.append(missing)
    for top in made:
        for root, dirs, _ in os.walk(top):
            os.chown(root, uid, gid)
    return made


def app_state(name):
    found = midclt("app.query", [["name", "=", name]], {"select": ["name", "state"]}) or []
    return next((a.get("state", "?") for a in found if a.get("name") == name), "MISSING")


def wait_running(name, seconds=90, sleep=time.sleep):
    """Wait while the app deploys; return its last state. A crash loop shows as STOPPED."""
    state = app_state(name)
    for _ in range(seconds // 5):
        if state == "RUNNING":
            break
        sleep(5)
        state = app_state(name)
    return state


def update_app(name, values, sleep=time.sleep):
    """Save new values, then make sure the app runs on them. TrueNAS keeps an old container
    when the app was not running (seen on 25.10), so a stop and start follows when needed."""
    midclt("app.update", name, {"values": values}, job=True, timeout=1800)
    state = wait_running(name, sleep=sleep)
    if state != "RUNNING":
        midclt("app.stop", name, job=True, timeout=600)
        midclt("app.start", name, job=True, timeout=1800)
        state = wait_running(name, sleep=sleep)
    return state


def install(body):
    midclt("app.create", body, job=True, timeout=1800)
