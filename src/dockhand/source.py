"""Where the app comes from: a local compose file, a GitHub repository, or a container image."""
import json

from . import ask, compose, net, registry
from .net import NetError
from .questions import slug

KEEP_ENV = ("PUID", "PGID", "TZ", "UMASK")  # image defaults Dockhand fills in itself; the rest stay in the image


def get_compose(args):
    """Return (compose text, default app name, owner/repo or None)."""
    if args.compose:
        with open(args.compose, encoding="utf-8") as f:
            return f.read(), slug(args.compose.rsplit("/", 1)[-1].split(".")[0]), None
    link = args.link or ask.ask("GitHub link or image name (github.com/owner/repo or ghcr.io/owner/app)", always=True)
    try:
        owner, repo, ref, path = net.parse_link(link)
    except NetError:
        repository, tag = registry.parse_image(link)
        parts = repository.split("/")
        source = tuple(parts[-2:]) if len(parts) >= 2 else None  # GitHub releases, for a version to pin
        return from_image(repository, tag), slug(parts[-1]), source
    if not path:
        found = net.find_compose_files(owner, repo, ref)
        if not found:
            image = registry.published_image(owner, repo)
            if not image:
                raise NetError("no compose file in that repository, and no image published under its name")
            ask.say(f"{owner}/{repo} has no compose file; it publishes the image {image}.")
            return from_image(image, "latest"), slug(repo), (owner, repo)
        labels = [f"{f}  ({'for developers or tests' if net.SIDE_RE.search(f) else 'to run the app'})" for f in found]
        picked = ask.choose(f"{owner}/{repo} has {len(found)} compose files, setups for running it different ways. "
                            "Pick the one to run the app (usually the first).", labels, default=labels[0], always=True)
        path = found[labels.index(picked)]
    ask.say(f"Reading {owner}/{repo}: {path}")
    if net.SIDE_RE.search(path):
        ask.say("  This looks like a developer or test file. Check the project's README for its real setup.")
    return net.fetch_file(owner, repo, ref, path), slug(repo), (owner, repo)


def from_image(repository, tag):
    """A one-service compose file built from the image's own settings (JSON, which YAML reads)."""
    config = registry.image_config(repository, tag)
    if config is None:
        raise NetError(f"can't read the settings of the image {repository}:{tag} (is the name right and public?)")
    ports = sorted(config.get("ExposedPorts") or {})
    volumes = sorted(v for v in config.get("Volumes") or {} if ":" not in v)
    env = {k: v for k, _, v in (str(e).partition("=") for e in config.get("Env") or []) if k in KEEP_ENV}
    if any(str(e).startswith("S6_") for e in config.get("Env") or []):
        env.setdefault("PUID", "")  # s6-overlay images (LinuxServer, hotio) start as root and switch to PUID/PGID
        env.setdefault("PGID", "")
    for p in [p for p in ports if "-" in p]:
        ports.remove(p)
        ask.say(f"  Port range {p} is not supported; add it by hand in Edit.")
    ask.say(f"Reading the image {repository}:{tag}: ports and folders come from the image itself.",
            "  Settings the image doesn't declare (more folders, environment variables) can be added in Edit.")
    service = {"image": f"{repository}:{tag}", "ports": ports, "volumes": volumes, "environment": env}
    return json.dumps({"services": {slug(repository.rsplit("/", 1)[-1]): service}}).replace("$", "$$")


def use_published_image(name, svc, source):
    """A service whose image name only exists locally (built from source, or a name no registry has): use the
    image the project publishes. Stops with the reason when the compose file's own image is confirmed missing."""
    if not (isinstance(svc, dict) and source):
        return
    image, tag, missing = svc.get("image"), "latest", False
    if image:
        repo, tag = compose.split_image(compose.drop_digest(image))
        exists = registry.tag_exists(repo, tag)
        if exists is True or (exists is None and not svc.get("build")):
            return  # it is published, or can't be checked: leave it
        missing = exists is False
    elif not svc.get("build"):
        return
    found = registry.published_image(*source, tag)
    if found:
        ask.say(f"  {image or name} is not in any registry; using the project's published image {found}.")
        svc["image"] = found
    elif missing:
        owner, project = source
        looked = f"ghcr.io/{owner}/{project}:{tag}".lower()
        raise compose.ComposeError(
            f"{image} is not on any registry, and no published image of {owner}/{project} was found (looked for "
            f"{looked}). If the project publishes when a version tag is pushed, push the tag and make the package "
            "public.")
