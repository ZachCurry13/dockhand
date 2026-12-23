"""Container-registry lookups: does a tag exist, which image a project publishes, and an image's own settings."""
import json
import re
import urllib.parse

from .net import NetError, latest_release, request

MANIFESTS = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
])
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
PART = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
IMAGE_RE = re.compile(rf"^(?:[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::\d+)?/)?{PART}(?:/{PART})*$")
TAG_RE = re.compile(r"^\w[\w.-]{0,127}$")


def _registry(repository):
    first, _, rest = repository.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        host, path = first, rest
    else:
        host, path = "registry-1.docker.io", repository if "/" in repository else f"library/{repository}"
    return ("registry-1.docker.io" if host == "docker.io" else host), path


def parse_image(text):
    """'ghcr.io/owner/app[:tag]' (also with https:// or 'docker pull') -> (repository, tag)."""
    s = text.strip().removeprefix("docker pull ").strip()
    s = s.split("://", 1)[-1].rstrip("/")
    repo, tag = s, "latest"
    if ":" in s.rsplit("/", 1)[-1]:
        repo, tag = s.rsplit(":", 1)
    repo = repo.lower()  # registry names are lowercase; links often aren't
    if not IMAGE_RE.match(repo) or not TAG_RE.match(tag):
        raise NetError("that is neither a GitHub link nor an image name like ghcr.io/owner/app")
    return repo, tag


def _call(repository, what, accept, method="GET"):
    """One registry call, answering the token challenge once. Redirects (blob storage) are followed without the token."""
    host, path = _registry(repository)
    url = f"https://{host}/v2/{path}/{what}"
    headers = {"Accept": accept}
    status, hdrs, body = request(url, headers, method, follow=False)
    if status == 401:
        auth = dict(re.findall(r'(\w+)="([^"]*)"', hdrs.get("WWW-Authenticate", "")))
        if not auth.get("realm", "").startswith("https://"):
            return status, hdrs, body
        query = urllib.parse.urlencode({k: auth[k] for k in ("service", "scope") if k in auth})
        s, _, answer = request(f"{auth['realm']}?{query}")
        got = json.loads(answer or b"{}")
        token = got.get("token") or got.get("access_token")
        if s != 200 or not token:
            return status, hdrs, body
        status, hdrs, body = request(url, {**headers, "Authorization": f"Bearer {token}"}, method, follow=False)
    if status in (301, 302, 303, 307, 308) and str(hdrs.get("Location", "")).startswith("https://"):
        status, hdrs, body = request(hdrs["Location"], method=method)
    return status, hdrs, body


def tag_exists(repository, tag):
    """True or False if the registry says so, None if it can't be checked."""
    try:
        status, _, _ = _call(repository, f"manifests/{urllib.parse.quote(tag)}", MANIFESTS, "HEAD")
    except (NetError, ValueError):
        return None
    if status == 401 and "/" not in repository:
        return False  # Docker Hub's official images are all public: no access means there is no such image
    return {200: True, 404: False}.get(status)


def published_image(owner, repo, tag="latest"):
    """'image:tag' the project publishes under its own name, when one exists; None otherwise. The tag the compose
    file asks for is tried first (projects often publish only version tags), then latest."""
    for image in (f"ghcr.io/{owner}/{repo}".lower(), f"{owner}/{repo}".lower()):
        for t in dict.fromkeys((tag, "latest")):
            if tag_exists(image, t):
                return f"{image}:{t}"
    return None


def image_config(repository, tag):
    """The image's own settings (ExposedPorts, Volumes, Env, User) for linux/amd64, or None if unreadable."""
    try:
        status, _, body = _call(repository, f"manifests/{urllib.parse.quote(tag)}", MANIFESTS)
        manifest = json.loads(body) if status == 200 else None
        if manifest and "manifests" in manifest:  # a multi-platform index: take the NAS's platform
            digest = next((m.get("digest") for m in manifest["manifests"]
                           if (m.get("platform") or {}).get("os") == "linux"
                           and (m.get("platform") or {}).get("architecture") == "amd64"), "")
            if not DIGEST_RE.match(str(digest)):
                return None
            status, _, body = _call(repository, f"manifests/{digest}", MANIFESTS)
            manifest = json.loads(body) if status == 200 else None
        digest = ((manifest or {}).get("config") or {}).get("digest", "")
        if not DIGEST_RE.match(str(digest)):
            return None
        status, _, body = _call(repository, f"blobs/{digest}", "application/json, */*")
        return (json.loads(body).get("config") or {}) if status == 200 else None
    except (NetError, ValueError, AttributeError, TypeError):
        return None


PAGES = 5  # pages of 1000 tags read when looking for a newer version (ghcr.io rate-limits near 15)


def github_of(repository):
    """ghcr.io/owner/repo or a Docker Hub owner/repo -> (owner, repo) to try on GitHub, else None."""
    parts = repository.split("/")
    if len(parts) == 3 and parts[0] == "ghcr.io":
        return parts[1], parts[2]
    if len(parts) == 2 and "." not in parts[0]:
        return parts[0], parts[1]
    return None


def tag_pages(repository, pages=1):
    """(tags, more): the tags a registry lists, up to `pages` pages of 1000, and whether it has more than were read.
    tags is None when none could be read."""
    found, what, more = [], "tags/list?n=1000", False
    for _ in range(pages):
        try:
            status, hdrs, body = _call(repository, what, "application/json")
            page = json.loads(body).get("tags") if status == 200 else None
        except (NetError, ValueError, AttributeError):
            page = None
        if not isinstance(page, list):
            more = bool(found)  # cut off part-way (a rate limit, a timeout)
            break
        found += [t for t in page if isinstance(t, str)]
        link = re.search(r'<[^>]*[?&]last=([^&>]+)[^>]*>\s*;\s*rel="?next"?', hdrs.get("Link", "") or "")
        more = bool(link)
        if not link:
            break
        what = f"tags/list?n=1000&last={link.group(1)}"
    return (found or None), more


def newest_tag(repository, current):
    """(newer tag or None, note): the highest tag shaped like the current one above it. note is '' when the whole
    list was read; 'partial' when the registry has more (Docker Hub and ghcr.io list in their own order, so the newest
    can be past what was read; GitHub's newest release is tried then); None when the list can't be read."""
    listed, more = tag_pages(repository, PAGES)
    if listed is None:
        return None, None
    newer = newer_tag(current, listed)
    if not more:
        return newer, ""
    where = github_of(repository)
    release = latest_release(*where) if where else None
    for candidate in ({release, release.lstrip("v")} if release else ()):
        if newer_tag(current, [t for t in (newer, candidate) if t]) == candidate and tag_exists(repository, candidate):
            newer = candidate
    return newer, "partial"


def newer_tag(current, available):
    """The highest tag shaped like the current one (v1.2.3 vs v1.10.0, 2.1-alpine vs 2.3-alpine) above it, or None."""
    shape = re.sub(r"\d+", "N", current)
    if "N" not in shape:
        return None  # 'latest', 'stable' and the like have no order

    def key(tag):
        return tuple(int(n) for n in re.findall(r"\d+", tag))
    same = [t for t in available if re.sub(r"\d+", "N", t) == shape and key(t) > key(current)]
    return max(same, key=key, default=None)
