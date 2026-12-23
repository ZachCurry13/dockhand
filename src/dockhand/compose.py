"""Read one service of a compose file into a plain spec, and list what Dockhand won't apply."""
DOCKER_SOCKET = "/var/run/docker.sock"
GPU_DEVICE = "/dev/dri"  # Intel and AMD graphics; TrueNAS passes them with its GPU switch
TIME_FILES = ("/etc/localtime", "/etc/timezone")  # the time zone comes in as TZ instead
# NAS system paths: a folder made for them would be mounted over a file or hide the real thing
SYSTEM_PATHS = ("/etc/", "/proc", "/sys", "/dev", "/run", "/var/run", "/usr", "/lib", "/boot", "/root", "/home",
                "/var/log", "/var/lib/docker")


class ComposeError(Exception):
    pass


class PortRange(ComposeError):
    pass


from .parse import as_list, parse_env, parse_port, parse_tmpfs, parse_volume, port_number  # noqa: E402,F401
from .variables import (carried_text, put_in, required_variables, substitute, use_dotenv,  # noqa: E402,F401
                        variables_without_default)


def load_services(text):
    import yaml  # PyYAML ships with TrueNAS; __main__ checks for it first
    from .yamlload import Loader
    try:
        doc = yaml.load(text, Loader=Loader)
    except yaml.YAMLError as e:
        raise ComposeError(f"the compose file is not valid YAML: {e}")
    services = doc.get("services") if isinstance(doc, dict) else None
    if not isinstance(services, dict) or not services:
        raise ComposeError("the compose file has no services: section")
    return services


def load_filled(text, values):
    """The services with the values typed for ${VARS} put in. They go in after the YAML is read, so a password
    stays exactly as typed: 0123456 isn't turned into a number and 'a #b' keeps its #b."""
    typed = []
    return put_in(load_services(substitute(text, values, typed)), typed)


def needs(services, name):
    """Services this one depends on (depends_on, list or map form). Services that depend on it are not its needs."""
    return [d for d in (services.get(name) or {}).get("depends_on") or [] if d in services]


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
    wanted = [n for n in needs(services, main) if not role(services[n]).startswith("auto-updater")]
    question = (f"This project runs as {len(services)} containers. Pick the app itself"
                + (f"; what it needs comes along ({main} needs {', '.join(wanted)}), each as its own Custom App."
                   if wanted else "."))
    return question, labels, default


def active(services):
    """Services docker compose starts by default: those under profiles: are optional extras."""
    return {n: s for n, s in services.items() if not (isinstance(s, dict) and s.get("profiles"))} or services


def drop_digest(image):
    """repo:tag@sha256:... -> repo:tag (TrueNAS's form holds a tag, not a digest); a digest with no tag is left."""
    image = str(image).strip()
    if "@" in image and ":" in image.split("@")[0].rsplit("/", 1)[-1]:
        return image.split("@")[0]
    return image


def flag(value):
    """A compose true/false; a value typed for a ${VAR} arrives as text."""
    return value.strip().lower() in ("true", "yes", "on", "1") if isinstance(value, str) else bool(value)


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


def to_spec(name, svc):
    """Turn one compose service into a spec. Unsafe or unsupported parts go into 'skipped'."""
    if not isinstance(svc, dict):
        raise ComposeError(f"service {name} is empty")
    if not svc.get("image"):
        raise ComposeError(f"service {name} has no image: (it is built from source); TrueNAS needs a published image")
    skipped, notes = [], []
    image = str(svc["image"]).strip()
    if drop_digest(image) != image:
        image = drop_digest(image)  # a tag pinned by digest: keep the tag, which TrueNAS's form can hold
        notes.append(f"the digest pin is dropped; {image} is used")
    repo, tag = split_image(image)
    if flag(svc.get("privileged")):
        skipped.append("privileged mode (full control of the NAS)")
    for cap in svc.get("cap_add") or []:
        skipped.append(f"extra capability {cap}")
    gpu = False
    for dev in svc.get("devices") or []:
        if str(dev.get("source", "") if isinstance(dev, dict) else dev).startswith(GPU_DEVICE):
            gpu = True  # offered as TrueNAS's GPU switch instead of a raw device
        else:
            skipped.append(f"device {dev}")
    mode = str(svc.get("network_mode") or "")
    if mode == "host":
        skipped.append("host networking (the app shares the NAS's network)")
    elif mode and mode not in ("bridge", "default"):
        skipped.append(f"network mode {mode} (the app would use the NAS's normal network instead; a VPN or proxy "
                       "container it was meant to go through would be bypassed)")
    for key in ("pid", "ipc"):
        if svc.get(key) == "host":
            skipped.append(f"{key}: host")
    for p in svc.get("ports") or []:
        addr = p.get("host_ip") if isinstance(p, dict) else (str(p).rsplit(":", 2)[0] if str(p).count(":") >= 2 else None)
        if addr in ("127.0.0.1", "::1", "localhost"):
            skipped.append(f"bind address {addr} for port {p}: the project keeps it private to the computer it runs "
                           "on, but TrueNAS publishes it on every address, so anyone on your network can reach it")
        elif addr and addr not in ("0.0.0.0", "::"):
            skipped.append(f"bind address {addr} for port {p} (TrueNAS will publish it on every address)")
    for opt in svc.get("security_opt") or []:
        if str(opt).replace("=", ":").removesuffix(":true") == "no-new-privileges":
            notes.append("security_opt no-new-privileges (a hardening setting) is not carried over")
        else:
            skipped.append(f"security option {opt}")
    if str(svc.get("user", "")).split(":")[0] in ("0", "root"):
        notes.append("the compose file runs it as root; Dockhand uses the user you pick instead")
    if svc.get("env_file"):
        notes.append("env_file: values from that file are not included (a project often lists them in a file named "
                     ".env.example); add them as environment variables with dockhand edit")
    for key in ("healthcheck", "labels", "deploy", "extends", "sysctls", "ulimits"):
        if svc.get(key):
            notes.append(f"{key}: is not carried over")

    ports = []
    for p in svc.get("ports") or []:
        try:
            ports.append(parse_port(p))
        except PortRange as e:
            skipped.append(str(e))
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
        if source and source.rstrip("/") in TIME_FILES:
            notes.append(f"{source} is not mounted; the NAS's time zone reaches the app as TZ")
            continue
        if source and (source == "/" or source.startswith(SYSTEM_PATHS)):
            skipped.append(f"mount of the NAS's own path {source} (system files stay out of apps)")
            continue
        volumes.append({"source": source, "target": target, "read_only": ro})

    return {
        "name": name,
        "repository": repo,
        "tag": tag,
        "ports": ports,
        "volumes": volumes,
        "env": parse_env(svc.get("environment")),
        "command": as_list(svc.get("command")),
        "entrypoint": as_list(svc.get("entrypoint")),
        "tty": flag(svc.get("tty")),
        "stdin": flag(svc.get("stdin_open")),
        "tmpfs": tmpfs,
        "gpu": gpu,
        "skipped": skipped,
        "notes": notes,
    }
