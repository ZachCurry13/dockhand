"""Dockhand updates itself from its GitHub releases: checked each run, checked against SHA256SUMS, old copy kept."""
import hashlib
import os
import re
import shutil
import subprocess
import sys

from . import __version__, net

REPO = ("ZachCurry13", "dockhand")
DOWNLOAD = "https://github.com/{}/{}/releases/download/{}/{}"
VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
GUARD = "DOCKHAND_JUST_UPDATED"  # set for the restarted copy, so one run never updates twice


def parse(version):
    m = VERSION_RE.match(str(version or ""))
    return tuple(int(x) for x in m.groups()) if m else None


def own_file():
    """The dockhand.pyz this runs from, when it can be replaced; None when run from source."""
    path = os.path.realpath(sys.argv[0])
    if path.endswith(".pyz") and os.path.isfile(path) and os.access(os.path.dirname(path), os.W_OK):
        return path
    return None


def is_newer(tag):
    return bool(parse(tag) and parse(__version__) and parse(tag) > parse(__version__))


def newer():
    """The newest release tag when it is newer than this copy, else None."""
    tag = net.latest_release(*REPO)
    return tag if is_newer(tag) else None


def expected_sum(sums_text, name="dockhand.pyz"):
    for line in sums_text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            return parts[0]
    return None


def update(say, restart=True, tag=None):
    """Swap in a newer release if there is one. Returns the new tag or None; never stops Dockhand."""
    path = own_file()
    if not path:
        say("Dockhand isn't running from a dockhand.pyz it can replace; nothing to update.")
        return None
    tag = tag or newer()
    if not tag:
        return None
    tmp = path + ".new"
    try:
        want = expected_sum(net.get(DOWNLOAD.format(*REPO, tag, "SHA256SUMS")).decode("utf-8", "replace"))
        body = net.get(DOWNLOAD.format(*REPO, tag, "dockhand.pyz"))
        if not want or hashlib.sha256(body).hexdigest() != want:
            raise ValueError("the download doesn't match its checksum")
        with open(tmp, "wb") as f:
            f.write(body)
        check = subprocess.run([sys.executable, tmp, "--version"], capture_output=True, text=True, timeout=30)
        if check.stdout.strip() != f"dockhand {tag.lstrip('v')}":
            raise ValueError("the new copy didn't start")
        with open(path, "rb") as old, open(path + ".old", "wb") as keep:
            keep.write(old.read())
        shutil.copymode(path, tmp)  # keep the executable bit when it was run as ./dockhand.pyz
        os.replace(tmp, path)  # one step: a failed run leaves the old copy in place
    except (net.NetError, OSError, ValueError, subprocess.SubprocessError) as e:
        if os.path.exists(tmp):
            os.remove(tmp)
        say(f"Couldn't update Dockhand to {tag} ({e}); carrying on with {__version__}.")
        return None
    say(f"Updated Dockhand {__version__} -> {tag.lstrip('v')}. The old copy is {path}.old")
    if restart:
        sys.stdout.flush()
        os.execve(sys.executable, [sys.executable, path, *sys.argv[1:]], {**os.environ, GUARD: "1"})
    return tag
