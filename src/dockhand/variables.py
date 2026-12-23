"""${VARIABLES} in a compose file: which ones need an answer, and putting the answers in."""
import json
import re

from .parse import as_list

# groups: 1 name, 2 ":", 3 "-" (default), "?" (required) or "+" (this text when it is set), 4 that text, 5 bare $NAME
VAR_RE = re.compile(r"\$\$|\$\{(\w+)(?:(:?)([-?+])([^}]*))?\}|\$(\w+)")
# the service keys to_spec reads; variables elsewhere (healthcheck, labels...) never reach TrueNAS
CARRIED = ("image", "ports", "volumes", "environment", "command", "entrypoint")
MARK = "DOCKHANDVALUE{}X"
MARK_RE = re.compile(r"DOCKHANDVALUE(\d+)X")


def variables_without_default(text):
    """Names used as ${X}, $X or ${X:?msg} with no default, in first-seen order. ${X-d} and ${X+text} need no answer."""
    seen = []
    for m in VAR_RE.finditer(text):
        name = m.group(1) or m.group(5)
        if name and m.group(3) not in ("-", "+") and name not in seen:
            seen.append(name)
    return seen


def required_variables(text):
    """Names the compose file marks as required with ${X:?msg} or ${X?msg}."""
    return {m.group(1) for m in VAR_RE.finditer(text) if m.group(3) == "?"}


def carried_text(services, name):
    """The parts of one service Dockhand carries over, as text to look for variables in."""
    svc = services.get(name) or {}
    return json.dumps({k: svc[k] for k in CARRIED if k in svc})


def substitute(text, values, typed=None):
    """Fill ${X:-default} / ${X+text} / ${X} / $X the way docker compose does; $$ is a literal $. With `typed` (a
    list), each value in `values` is left as a marker and appended to it: put_in() swaps it in after the YAML is read."""
    def repl(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(1) or m.group(5)
        is_set = name in values and (values[name] != "" or m.group(2) != ":")
        if m.group(3) == "+":  # ${X+text}: the text when X is set (${X:+text}: and not empty), else nothing
            return (m.group(4) or "") if is_set else ""
        if is_set:
            if typed is None or values[name] == "":
                return values[name]
            typed.append(values[name])
            return MARK.format(len(typed) - 1)
        return (m.group(4) or "") if m.group(3) == "-" else ""
    return VAR_RE.sub(repl, text)


def put_in(node, typed):
    """Swap the markers in every text of a loaded compose file for the values typed."""
    if isinstance(node, str):
        return MARK_RE.sub(lambda m: typed[int(m.group(1))], node)
    if isinstance(node, list):
        return [put_in(x, typed) for x in node]
    if isinstance(node, dict):
        return {put_in(k, typed): put_in(v, typed) for k, v in node.items()}
    return node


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
