"""Can the app's user use a folder, and adding it to the folder's permissions (ACL) when it can't."""
import os
import shutil
import subprocess

from . import ask, truenas

RWX = {"READ": True, "WRITE": True, "EXECUTE": True}


def access(path, uid, gid, run=subprocess.run):
    """What uid:gid, with no other groups (as in a container), can do in a folder, ACLs included:
    'read and write', 'read only' or 'no access'. None when it can't be tested (not root, no setpriv)."""
    if os.geteuid() != 0 or not shutil.which("setpriv"):
        return None

    def can(*test):
        cmd = ["setpriv", f"--reuid={int(uid)}", f"--regid={int(gid)}", "--clear-groups", "test", *test]
        try:
            return run(cmd, capture_output=True, timeout=10).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return None
    read, write = can("-r", path, "-a", "-x", path), can("-w", path)
    if read is None or write is None:
        return None
    return "read and write" if read and write else "read only" if read else "no access"


def with_user(acl, uid):
    """A POSIX ACL with uid given read, write and enter, for the folder and (default) what is made in it.
    Every existing entry is kept; a mask is added or opened so the new entry takes effect."""
    entries = [dict(e) for e in acl]
    for default in sorted({False} | {e.get("default", False) for e in entries}):
        mine = [e for e in entries if e["tag"] == "USER" and e.get("id") == uid and e.get("default", False) == default]
        if mine:
            mine[0]["perms"] = dict(RWX)
        else:
            entries.append({"tag": "USER", "id": uid, "perms": dict(RWX), "default": default})
        mask = [e for e in entries if e["tag"] == "MASK" and e.get("default", False) == default]
        if mask:
            mask[0]["perms"] = dict(RWX)
        else:
            entries.append({"tag": "MASK", "id": -1, "perms": dict(RWX), "default": default})
    return entries


def grant(path, uid):
    """Add uid to the folder's POSIX ACL through TrueNAS. Returns why not, or None when done.
    NFSv4 ACLs are left to TrueNAS's permission editor (their inherit flags aren't confirmed here)."""
    current = truenas.midclt("filesystem.getacl", path)
    if current.get("acltype") != "POSIX1E":
        return f"{path} uses {current.get('acltype')} permissions; change them in TrueNAS: Datasets -> Edit Permissions"
    truenas.midclt("filesystem.setacl", {"path": path, "dacl": with_user(current["acl"], uid), "acltype": "POSIX1E",
                                         "options": {"recursive": False}}, job=True, timeout=600)
    return None


def check_and_offer(path, uid, gid):
    """Say what the app's user can do in an existing folder; offer to add it when it can't read and write."""
    can = access(path, uid, gid)
    if not can or can == "read and write":
        return can
    ask.say(f"  Apps running as {uid}:{gid} have {can} in {path}.")
    if not ask.yes(f"Add user {uid} (read and write) to {path}'s permissions? Existing entries are kept; "
                   "files already inside keep theirs.", True):
        return can
    problem = grant(path, uid)
    if problem:
        ask.say(f"  {problem}")
        return can
    can = access(path, uid, gid)
    ask.say(f"  Now apps running as {uid}:{gid} have {can} in {path}.")
    return can
