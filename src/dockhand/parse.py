"""Small parsers for compose values: ports, volumes, environment, command lists, RAM folders."""
import re
import shlex


def _error(message, ranged=False):
    from .compose import ComposeError, PortRange  # late: compose imports this module
    return (PortRange if ranged else ComposeError)(message)


def port_number(value, what):
    try:
        n = int(str(value).strip())
    except ValueError:
        raise _error(f"{what} {value!r} is not a port number")
    if not 1 <= n <= 65535:
        raise _error(f"{what} {n} is outside 1-65535")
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
        raise _error(f"port range {p} (Dockhand can't set ranges)", ranged=True)
    if proto not in ("tcp", "udp"):
        raise _error(f"port {p} uses protocol {proto}")
    return (port_number(host, "host port") if host else None), port_number(cont, "container port"), proto


def parse_volume(v):
    """Return (source or None, container path, read only). No source means an anonymous volume."""
    if isinstance(v, dict):
        if v.get("type", "volume") not in ("bind", "volume"):
            raise _error(f"volume type {v.get('type')} is not supported")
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
    raise _error("environment: is neither a list nor a map")


def as_list(value):
    if value in (None, ""):
        return []
    return shlex.split(value) if isinstance(value, str) else [str(x) for x in value]


def parse_tmpfs(item):
    """'/tmp/x:size=256M' or {'target':..., 'tmpfs': {'size': bytes}} -> (path, size in MiB; 500 is TrueNAS's default)."""
    if isinstance(item, dict):
        path, size = str(item.get("target", "")), (item.get("tmpfs") or {}).get("size")
    else:
        path, _, opts = str(item).partition(":")
        size = next((o.split("=", 1)[1] for o in opts.split(",") if o.startswith("size=")), None)
    if not path.startswith("/"):
        raise _error(f"RAM folder {item} has no absolute path")
    m = re.fullmatch(r"(\d+)\s*([kmg]?)i?b?", str(size).strip().lower()) if size is not None else None
    if not m:
        return path, 500
    n, unit = int(m.group(1)), m.group(2)
    mib = {"g": n * 1024, "m": n, "k": n // 1024}.get(unit, n // (1024 * 1024))
    return path, max(1, mib)
