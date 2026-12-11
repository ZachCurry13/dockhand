"""Read one service of a compose file into a plain spec, and list what Dockhand won't apply."""
import json
import re

# groups: 1 name, 2 ":", 3 "-" (default) or "?" (required), 4 default or message, 5 bare $NAME
VAR_RE = re.compile(r"\$\$|\$\{(\w+)(?:(:?)([-?])([^}]*))?\}|\$(\w+)")
# the service keys to_spec reads; variables elsewhere (healthcheck, labels...) never reach TrueNAS
CARRIED = ("image", "ports", "volumes", "environment", "command", "entrypoint")
DOCKER_SOCKET = "/var/run/docker.sock"
GPU_DEVICE = "/dev/dri"  # Intel and AMD graphics; TrueNAS passes them with its GPU switch


class ComposeError(Exception):
    pass


from .parse import as_list, parse_env, parse_port, parse_tmpfs, parse_volume, port_number  # noqa: E402,F401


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


ROLES = (("auto-updater, not needed on TrueNAS", ("watchtower", "ouroboros", "diun")),
         ("database", ("postgres", "postgis", "pgvecto", "mysql", "mariadb", "mongo", "couchdb", "influxdb", "timescale")),
         ("cache", ("redis", "valkey", "memcached", "keydb")),
         ("proxy", ("traefik", "caddy", "nginx-proxy", "swag")))


def role(svc):
    image = str((svc or {}).get("image", "")).lower().rsplit("/", 1)[-1]
    return next((label for label, words in ROLES if any(w in image for w in words)), "the app")


def service_menu(services):
    """(question, labels, default label) for choosing which service to install."""
    labels = {f"{name}  ({role(svc)})": name for name, svc in services.items()}
    default = next((label for label, name in labels.items() if label.endswith("(the app)")), next(iter(labels)))
    main = labels[default]
    needs = [n for n in companions(services, main) if not role(services[n]).startswith("auto-updater")]
    question = (f"This project runs as {len(services)} containers. Pick the app itself"
                + (f"; what it needs comes along ({main} needs {', '.join(needs)}), each as its own Custom App."
                   if needs else "."))
    return question, labels, default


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


def as_tmpfs_list(value):
    return [] if not value else [value] if isinstance(value, str) else list(value)


def use_dotenv(services, values):
    """Compose reads .env both for ${VARS} and for `env_file: .env`. Dockhand asked those values, so containers
    that read .env get them as environment variables (Immich's server reads its database password this way)."""
    for svc in services.values():
        files = as_list(svc.get("env_file")) if isinstance(svc, dict) else []
        rest = [f for f in files if (f.get("path") if isinstance(f, dict) else f) not in (".env", "./.env")]
        if len(rest) == len(files):
            continue
        env = svc.get("environment") or {}
        if isinstance(env, list):
            have = {str(e).split("=", 1)[0] for e in env}
            env = env + [f"{k}={v}" for k, v in values.items() if k not in have]
        else:
            env = {**values, **env}  # the compose file's own values win
        svc["environment"], svc["env_file"] = env, rest or None
    return services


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
    gpu = False
    for dev in svc.get("devices") or []:
        if str(dev.get("source", "") if isinstance(dev, dict) else dev).startswith(GPU_DEVICE):
            gpu = True  # offered as TrueNAS's GPU switch instead of a raw device
        else:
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
    for key in ("healthcheck", "labels", "deploy", "extends", "sysctls", "ulimits"):
        if svc.get(key):
            notes.append(f"{key}: is not carried over")

    tmpfs = [parse_tmpfs(t) for t in as_tmpfs_list(svc.get("tmpfs"))]
    volumes = []
    for v in svc.get("volumes") or []:
        if isinstance(v, dict) and v.get("type") == "tmpfs":
            tmpfs.append(parse_tmpfs(v))
            continue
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
        "tmpfs": tmpfs,
        "gpu": gpu,
        "skipped": skipped,
        "notes": notes,
    }
