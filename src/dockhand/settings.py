"""Preferences asked once and kept on the NAS: storage style, parent dataset, user ID, shared folders, limits.
Unknown keys are kept and ignored, so older and newer copies can share one file."""
import json
import os

PATH = os.path.expanduser("~/.config/dockhand/settings.json")
STORAGE_CHOICES = ("datasets", "ixvolume")
FORMAT = 1  # raise only when a key changes meaning; files without "format" are format 1


class SettingsError(Exception):
    pass


def load(path=PATH):
    """Return saved settings, or None when there are none yet. A damaged file stops Dockhand."""
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise SettingsError(f"{path} is damaged ({e}). Fix or delete it, then run again.")
    made = data.get("format", 1) if isinstance(data, dict) else 1
    if isinstance(made, int) and made > FORMAT:
        raise SettingsError(f"{path} was written by a newer Dockhand (settings format {made}); "
                            "update Dockhand with: dockhand update")
    problem = check(data)
    if problem:
        raise SettingsError(f"{path} is damaged: {problem}. Fix or delete it, then run again.")
    return data


def check(data):
    if not isinstance(data, dict):
        return "not a settings object"
    if not isinstance(data.get("format", 1), int) or isinstance(data.get("format", 1), bool):
        return "format must be a whole number"
    if data.get("storage") not in STORAGE_CHOICES:
        return "storage must be datasets or ixvolume"
    if not isinstance(data.get("uid"), int) or not isinstance(data.get("gid"), int):
        return "uid and gid must be numbers"
    parent = data.get("parent")
    if data["storage"] == "datasets" and (not isinstance(parent, str) or not parent or parent.startswith("/")
                                          or ".." in parent.split("/") or any(c in parent for c in " \r\n\0\\")):
        return "parent must be a dataset like pool/appdata"
    if not isinstance(data.get("auto_update", True), bool):
        return "auto_update must be true or false"
    if not isinstance(data.get("nightly", False), bool):
        return "nightly must be true or false"
    if data.get("versions", "pin") not in ("pin", "latest"):
        return "versions must be pin or latest"
    start = data.get("port_start", 31000)
    if not isinstance(start, int) or isinstance(start, bool) or not 1024 <= start <= 65000:
        return "port_start must be a port from 1024 to 65000"
    limits = data.get("limits")
    if limits is not None and not (isinstance(limits, dict) and all(
            isinstance(limits.get(k), int) and not isinstance(limits.get(k), bool) and limits[k] > 0
            for k in ("cpus", "memory"))):
        return "limits must be null or whole numbers for cpus and memory"
    shared = data.get("folders", {})
    if not isinstance(shared, dict) or not all(isinstance(v, str) for v in shared.values()):
        return "folders must map names to paths"
    for key, value in shared.items():
        fine = (value.startswith("/mnt/") if key != "fast" else not value.startswith("/"))
        if not fine or ".." in value.split("/") or any(c in value for c in "\r\n\0\\"):
            return f"folder {key} must be a /mnt/... path" if key != "fast" else "fast must be a dataset like pool/fast"
    return None


def save(data, path=PATH):
    data = {**data, "format": FORMAT}
    problem = check(data)
    if problem:
        raise SettingsError(problem)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)  # never leaves a half-written file
