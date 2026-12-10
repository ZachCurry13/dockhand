"""Download an app's image through Docker before TrueNAS installs it, with a real progress bar.
TrueNAS only says "pulling images"; Docker reports how many bytes of each layer have arrived.
Any problem (no Docker socket, a private image) just returns False: TrueNAS then pulls the image itself."""
import http.client
import json
import re
import socket
import sys
import urllib.parse

from .progress import show

SOCKET = "/var/run/docker.sock"
REPO_RE = re.compile(r"^[a-z0-9][a-z0-9._/:-]{0,254}$")
TAG_RE = re.compile(r"^[\w][\w.-]{0,127}$")
QUIET = 60  # seconds without a word from Docker before giving up
MAX_LINE = 65536
DONE = ("Download complete", "Pull complete", "Already exists", "Extracting")


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=QUIET)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(QUIET)
        self.sock.connect(self.path)


class Bar:
    """Turns Docker's per-layer messages into one line; the bar never goes backwards."""

    def __init__(self, out):
        self.out, self.layers, self.shown = out, {}, 0

    def update(self, msg):
        layer, status = msg.get("id"), msg.get("status", "")
        detail = msg.get("progressDetail") or {}
        if layer and status == "Downloading" and detail.get("total"):
            self.layers[layer] = [detail.get("current", 0), detail["total"]]
        elif layer and status in DONE and layer in self.layers:
            self.layers[layer][0] = self.layers[layer][1]
        have = sum(c for c, _ in self.layers.values())
        total = sum(t for _, t in self.layers.values())
        if total:
            self.shown = max(self.shown, int(100 * have / total))
        filled = self.shown * 30 // 100
        show(f"[{'#' * filled}{'-' * (30 - filled)}] {self.shown:3d}%  {have / 1e6:,.0f} / {total / 1e6:,.0f} MB  "
             f"{status}", self.out)


def pull(repository, tag, out=sys.stdout, connect=_UnixConnection):
    """Pull repository:tag through Docker. True when the image is now on the NAS."""
    if not (REPO_RE.match(repository) and TAG_RE.match(tag)):
        return False
    query = urllib.parse.urlencode({"fromImage": repository, "tag": tag})
    out.write(f"Downloading {repository}:{tag}\n")
    bar = Bar(out)
    try:
        conn = connect(SOCKET)
        conn.request("POST", f"/images/create?{query}")
        resp = conn.getresponse()
        if resp.status != 200:
            return False
        while True:
            line = resp.readline(MAX_LINE)
            if not line:
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("error"):
                return False  # e.g. a private image: TrueNAS pulls it and reports the real reason
            bar.update(msg)
        return True
    except (OSError, http.client.HTTPException):
        return False
    finally:
        show("", out)
        out.write("\r")
