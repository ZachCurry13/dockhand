"""Read one service of a compose file into a plain spec, and list what Dockhand won't apply."""
import json
import re
import shlex

# groups: 1 name, 2 ":", 3 "-" (default) or "?" (required), 4 default or message, 5 bare $NAME
VAR_RE = re.compile(r"\$\$|\$\{(\w+)(?:(:?)([-?])([^}]*))?\}|\$(\w+)")
# the service keys to_spec reads; variables elsewhere (healthcheck, labels...) never reach TrueNAS
CARRIED = ("image", "ports", "volumes", "environment", "command", "entrypoint")
DOCKER_SOCKET = "/var/run/docker.sock"


class ComposeError(Exception):
    pass


def variables_without_default(text):
    """Names used as ${X}, $X or ${X:?msg} with no default, in first-seen order."""
    seen = []
    for m in VAR_RE.finditer(text):
        name = m.group(1) or m.group(5)
        if name and m.group(3) != "-" and name not in seen:
            seen.append(name)
    return seen


def required_variables(text):
    """Names the compose file marks as required with ${X:?msg} or ${X?msg}."""
    return {m.group(1) for m in VAR_RE.finditer(text) if m.group(3) == "?"}


def carried_text(services, name):
    """The parts of one service Dockhand carries over, as text to look for variables in."""
    svc = services.get(name) or {}
    return json.dumps({k: svc[k] for k in CARRIED if k in svc})


def substitute(text, values):
    """Fill ${X:-default} / ${X} / $X the way docker compose does; $$ is a literal $."""
    def repl(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(1) or m.group(5)
        if name in values and (values[name] != "" or m.group(2) != ":"):
            return values[name]
        return (m.group(4) or "") if m.group(3) == "-" else ""
    return VAR_RE.sub(repl, text)


def load_services(text):
    import yaml  # PyYAML ships with TrueNAS; __main__ checks for it first
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ComposeError(f"the compose file is not valid YAML: {e}")
    services = doc.get("services") if isinstance(doc, dict) else None
    if not isinstance(services, dict) or not services:
        raise ComposeError("the compose file has no services: section")
    return services


def companions(services, name):
    """Services this one depends on, or that depend on it (depends_on, list or map form)."""
    def deps(s):
        return (services.get(s) or {}).get("depends_on") or []
    return [s for s in services if s != name and (s in deps(name) or name in deps(s))]


def active(services):
    """Services docker compose starts by default: those under profiles: are optional extras."""
    return {n: s for n, s in services.items() if not (isinstance(s, dict) and s.get("profiles"))} or services


def split_image(image):
    image = str(image).strip()
    if "@" in image:
        raise ComposeError(f"image {image} is pinned by digest; give it a tag instead")
    # a registry host can carry a port (host:5000/name), so only the last part holds the tag
    if ":" in image.rsplit("/", 1)[-1]:
        repo, tag = image.rsplit(":", 1)
        return repo, tag
    return image, "latest"


def port_number(value, what):
    try:
        n = int(str(value).strip())
    except ValueError:
        raise ComposeError(f"{what} {value!r} is not a port number")
    if not 1 <= n <= 65535:
        raise ComposeError(f"{what} {n} is outside 1-65535")
    return n


def parse_port(p):
    """Return (host port or None, container port, protocol). A bind address is dropped."""
    if isinstance(p, dict):
        host = p.get("published")
        return (port_number(host, "host port") if host not in (None, "") else None,
                port_number(p.get("target"), "container port"), str(p.get("protocol", "tcp")))
    s, proto = str(p), "tcp"
    if "/" in s:
        s, proto = s.rsplit("/", 1)
    parts = s.split(":")
    host, cont = (None, parts[0]) if len(parts) == 1 else (parts[-2], parts[-1])
    if "-" in cont or (host and "-" in host):
        raise ComposeError(f"port range {p} is not supported; add those ports by hand in Edit")
    if proto not in ("tcp", "udp"):
        raise ComposeError(f"port {p} uses protocol {proto}")
    return (port_number(host, "host port") if host else None), port_number(cont, "container port"), proto


def parse_volume(v):
    """Return (source or None, container path, read only). No source means an anonymous volume."""
    if isinstance(v, dict):
        if v.get("type", "volume") not in ("bind", "volume"):
            raise ComposeError(f"volume type {v.get('type')} is not supported")
        return v.get("source") or None, str(v["target"]), bool(v.get("read_only"))
    parts = str(v).split(":")
    if len(parts) == 1:
        return None, parts[0], False
    return parts[0], parts[1], len(parts) > 2 and "ro" in parts[2].split(",")


def parse_env(env):
    if env is None:
        return {}
    if isinstance(env, list):
        out = {}
        for item in env:
            key, sep, value = str(item).partition("=")
            out[key.strip()] = value if sep else ""
        return out
    if isinstance(env, dict):
        return {str(k): "" if v is None else str(v).lower() if isinstance(v, bool) else str(v)
                for k, v in env.items()}
    raise ComposeError("environment: is neither a list nor a map")


def as_list(value):
    if value in (None, ""):
        return []
    return shlex.split(value) if isinstance(value, str) else [str(x) for x in value]


def to_spec(name, svc):
    """Turn one compose service into a spec. Unsafe or unsupported parts go into 'skipped'."""
    if not isinstance(svc, dict):
        raise ComposeError(f"service {name} is empty")
    if not svc.get("image"):
        raise ComposeError(f"service {name} has no image: (it is built from source); TrueNAS needs a published image")
    skipped, notes = [], []
    image = str(svc["image"]).strip()
    if "@" in image and ":" in image.split("@")[0].rsplit("/", 1)[-1]:
        image = image.split("@")[0]  # a tag pinned by digest: keep the tag, which TrueNAS's form can hold
        notes.append(f"the digest pin is dropped; {image} is used")
    repo, tag = split_image(image)
    if svc.get("privileged"):
        skipped.append("privileged mode (full control of the NAS)")
    for cap in svc.get("cap_add") or []:
        skipped.append(f"extra capability {cap}")
    for dev in svc.get("devices") or []:
        skipped.append(f"device {dev}")
    if svc.get("network_mode") == "host":
        skipped.append("host networking (the app shares the NAS's network)")
    for key in ("pid", "ipc"):
        if svc.get(key) == "host":
            skipped.append(f"{key}: host")
    for p in svc.get("ports") or []:
        addr = p.get("host_ip") if isinstance(p, dict) else (str(p).rsplit(":", 2)[0] if str(p).count(":") >= 2 else None)
        if addr and addr not in ("0.0.0.0", "::"):
            skipped.append(f"bind address {addr} for port {p} (TrueNAS will publish it on every address)")
    for opt in svc.get("security_opt") or []:
        if str(opt).replace("=", ":").removesuffix(":true") == "no-new-privileges":
            notes.append("security_opt no-new-privileges (a hardening setting) is not carried over")
        else:
            skipped.append(f"security option {opt}")
    if str(svc.get("user", "")).split(":")[0] in ("0", "root"):
        notes.append("the compose file runs it as root; Dockhand uses the user you pick instead")
    if svc.get("env_file"):
        notes.append("env_file: values from that file are not included; add them as environment variables")
    for key in ("healthcheck", "labels", "deploy", "extends", "sysctls", "ulimits", "tmpfs"):
        if svc.get(key):
            notes.append(f"{key}: is not carried over")

    volumes = []
    for v in svc.get("volumes") or []:
        source, target, ro = parse_volume(v)
        if source and source.rstrip("/") == DOCKER_SOCKET:
            skipped.append("Docker socket mount (gives the app control of every container)")
            continue
        volumes.append({"source": source, "target": target, "read_only": ro})

    return {
        "name": name,
        "repository": repo,
        "tag": tag,
        "ports": [parse_port(p) for p in svc.get("ports") or []],
        "volumes": volumes,
        "env": parse_env(svc.get("environment")),
        "command": as_list(svc.get("command")),
        "entrypoint": as_list(svc.get("entrypoint")),
        "tty": bool(svc.get("tty")),
        "stdin": bool(svc.get("stdin_open")),
        "skipped": skipped,
        "notes": notes,
    }
