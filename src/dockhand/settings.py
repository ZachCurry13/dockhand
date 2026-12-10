"""Preferences asked once and kept on the NAS: storage style, parent dataset, user ID."""
import json
import os

PATH = os.path.expanduser("~/.config/dockhand/settings.json")
STORAGE_CHOICES = ("datasets", "ixvolume")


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
    problem = check(data)
    if problem:
        raise SettingsError(f"{path} is damaged: {problem}. Fix or delete it, then run again.")
    return data


def check(data):
    if not isinstance(data, dict):
        return "not a settings object"
    if data.get("storage") not in STORAGE_CHOICES:
        return "storage must be datasets or ixvolume"
    if not isinstance(data.get("uid"), int) or not isinstance(data.get("gid"), int):
        return "uid and gid must be numbers"
    parent = data.get("parent")
    if data["storage"] == "datasets" and (not isinstance(parent, str) or not parent or parent.startswith("/")
                                          or ".." in parent.split("/") or any(c in parent for c in " \r\n\0\\")):
        return "parent must be a dataset like pool/appdata"
    return None


def save(data, path=PATH):
    problem = check(data)
    if problem:
        raise SettingsError(problem)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)  # never leaves a half-written file
