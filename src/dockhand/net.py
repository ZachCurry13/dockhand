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
MANIFESTS = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
])


class NetError(Exception):
    pass


class TooBig(NetError):
    pass


_down = False  # after one timeout, stop waiting on the rest


def request(url, headers=None, method="GET"):
    """Return (status, headers, body). HTTP errors come back as a status, not an exception."""
    global _down
    if _down:
        raise NetError("skipped: the network timed out earlier")
    if not url.startswith("https://"):
        raise NetError(f"refusing a non-https address: {url}")
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "dockhand", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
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


def published_image(owner, repo):
    """The image a project publishes under its own name, when one exists; None otherwise."""
    for image in (f"ghcr.io/{owner}/{repo}".lower(), f"{owner}/{repo}".lower()):
        if tag_exists(image, "latest"):
            return image
    return None


def fetch_file(owner, repo, ref, path):
    return get(f"{RAW}/{owner}/{repo}/{ref or 'HEAD'}/{urllib.parse.quote(path)}").decode("utf-8", "replace")


def latest_release(owner, repo):
    try:
        status, _, body = request(f"{API}/repos/{owner}/{repo}/releases/latest")
    except NetError:
        return None
    return json.loads(body).get("tag_name") if status == 200 else None


def _registry(repository):
    first, _, rest = repository.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        host, path = first, rest
    else:
        host, path = "registry-1.docker.io", repository if "/" in repository else f"library/{repository}"
    return ("registry-1.docker.io" if host == "docker.io" else host), path


def tag_exists(repository, tag):
    """True or False if the registry says so, None if it can't be checked."""
    host, path = _registry(repository)
    url = f"https://{host}/v2/{path}/manifests/{urllib.parse.quote(tag)}"
    try:
        status, hdrs, _ = request(url, {"Accept": MANIFESTS}, "HEAD")
        if status == 401:
            auth = dict(re.findall(r'(\w+)="([^"]*)"', hdrs.get("WWW-Authenticate", "")))
            if not auth.get("realm", "").startswith("https://"):
                return None
            query = urllib.parse.urlencode({k: auth[k] for k in ("service", "scope") if k in auth})
            s, _, body = request(f"{auth['realm']}?{query}")
            token = json.loads(body or b"{}").get("token") or json.loads(body or b"{}").get("access_token")
            if s != 200 or not token:
                return None
            status, _, _ = request(url, {"Accept": MANIFESTS, "Authorization": f"Bearer {token}"}, "HEAD")
    except (NetError, ValueError):
        return None
    return {200: True, 404: False}.get(status)
