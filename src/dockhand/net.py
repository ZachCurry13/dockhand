"""GitHub and container-registry lookups. Every call has a timeout and a size limit."""
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 15
MAX_BYTES = 2 << 20
API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
COMPOSE_RE = re.compile(r"^(docker-)?compose([._-][\w.-]+)?\.ya?ml$", re.I)
SIDE_RE = re.compile(r"(^|[/._-])(tests?|e2e|dev|ci|examples?|hack|rootless|devcontainer|playwright|cypress|suites?"
                     r"|build|scripts|src|internal|benchmarks?)([/._-]|$)", re.I)  # listed last
SETUP_DIRS = re.compile(r"^(docker|deploy(ment)?|compose|install(ation)?|contrib|setup|selfhost(ing|ed)?)$", re.I)


class NetError(Exception):
    pass


class TooBig(NetError):
    pass


_down = False  # after one timeout, stop waiting on the rest


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # the 3xx comes back as a status with its Location header


_no_redirect = urllib.request.build_opener(_NoRedirect)


def request(url, headers=None, method="GET", follow=True):
    """Return (status, headers, body). HTTP errors come back as a status, not an exception."""
    global _down
    if _down:
        raise NetError("skipped: the network timed out earlier")
    if not url.startswith("https://"):
        raise NetError(f"refusing a non-https address: {url}")
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "dockhand", **(headers or {})})
    try:
        with (urllib.request.urlopen if follow else _no_redirect.open)(req, timeout=TIMEOUT) as r:
            body = r.read(MAX_BYTES + 1)
            status, hdrs = r.status, r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.headers, b""
    except (socket.timeout, TimeoutError):
        _down = True
        raise NetError(f"timed out after {TIMEOUT} s: {url}")
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            _down = True
        raise NetError(f"can't reach {url}: {e.reason}")
    if len(body) > MAX_BYTES:
        raise TooBig(f"answer bigger than {MAX_BYTES >> 20} MB: {url}")
    return status, hdrs, body


def get(url, accept=None):
    status, _, body = request(url, {"Accept": accept} if accept else None)
    if status != 200:
        raise NetError(f"GitHub answered {status} for {url}")
    return body


def parse_link(link):
    """github.com/owner/repo[/blob|tree/ref/path] or a raw.githubusercontent.com link -> (owner, repo, ref, path)."""
    u = urllib.parse.urlparse(link.strip() if "://" in link else "https://" + link.strip())
    parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]
    if u.netloc in ("github.com", "www.github.com") and len(parts) >= 2:
        owner, repo = parts[0], parts[1].removesuffix(".git")
        ref = parts[3] if len(parts) >= 4 and parts[2] in ("blob", "tree") else None
        path = "/".join(parts[4:]) or None if ref else None
    elif u.netloc == "raw.githubusercontent.com" and len(parts) >= 4:
        owner, repo, ref, path = parts[0], parts[1], parts[2], "/".join(parts[3:])
    else:
        raise NetError("that is not a GitHub repository link")
    for piece in (owner, repo, ref or "HEAD"):
        if not NAME_RE.match(piece):
            raise NetError(f"unexpected characters in the link: {piece!r}")
    if path and (".." in path.split("/") or any(c in path for c in "\r\n\0")):
        raise NetError("unexpected path in the link")
    return owner, repo, ref, path


def _tree(owner, repo, sha, recursive):
    url = f"{API}/repos/{owner}/{repo}/git/trees/{sha}" + ("?recursive=1" if recursive else "")
    return json.loads(get(url)).get("tree", [])


def find_compose_files(owner, repo, ref):
    try:
        tree = _tree(owner, repo, ref or "HEAD", True)
    except TooBig:  # a huge repository: look at the top folder and the usual setup folders only
        tree = _tree(owner, repo, ref or "HEAD", False)
        for d in [t for t in tree if t.get("type") == "tree" and SETUP_DIRS.match(t["path"])]:
            tree += [{**t, "path": f"{d['path']}/{t['path']}"} for t in _tree(owner, repo, d["sha"], True)]
    paths = [t["path"] for t in tree if t.get("type") == "blob" and COMPOSE_RE.match(t["path"].rsplit("/", 1)[-1])]
    return sorted(paths, key=lambda p: (bool(SIDE_RE.search(p)), p.count("/"), len(p)))



def fetch_file(owner, repo, ref, path):
    return get(f"{RAW}/{owner}/{repo}/{ref or 'HEAD'}/{urllib.parse.quote(path)}").decode("utf-8", "replace")


def releases(owner, repo):
    """The newest releases (tag, date, first line of notes), newest first; None when they can't be read."""
    if not (NAME_RE.match(owner) and NAME_RE.match(repo)):
        return None
    try:
        status, _, body = request(f"{API}/repos/{owner}/{repo}/releases?per_page=30")
        found = json.loads(body) if status == 200 else None
    except (NetError, ValueError):
        return None
    if not isinstance(found, list):
        return None
    return [(str(r.get("tag_name", "")), str(r.get("published_at") or "")[:10],
             next((line.strip("# ").strip() for line in str(r.get("body") or "").splitlines() if line.strip()), ""))
            for r in found if isinstance(r, dict) and not r.get("draft") and not r.get("prerelease")]


def latest_release(owner, repo):
    try:
        status, _, body = request(f"{API}/repos/{owner}/{repo}/releases/latest")
    except NetError:
        return None
    return json.loads(body).get("tag_name") if status == 200 else None
