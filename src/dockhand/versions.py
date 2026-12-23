"""dockhand check: newer versions for every app, with release notes where the image comes from GitHub."""
import json
import re

from . import ask, net, registry, truenas, updates
from .apps import installed
from .registry import github_of

NOTES = 5  # releases shown per app


def numbers(tag):
    return tuple(int(n) for n in re.findall(r"\d+", tag))


def notes(repository, current, new):
    """Release lines between current and new (both version-shaped), or the newest few for 'latest'."""
    where = github_of(repository)
    found = net.releases(*where) if where else None
    if not found:
        return []
    if numbers(current) and numbers(new):
        found = [r for r in found if numbers(current) < numbers(r[0]) <= numbers(new)]
    lines = [f"    {tag} ({date}) {first[:70]}".rstrip() for tag, date, first in found[:NOTES]]
    return lines + [f"    more: https://github.com/{where[0]}/{where[1]}/releases"] if lines else []


def custom_finding(app):
    """(text, update) for one Custom App; update is None when there is nothing newer."""
    img = truenas.midclt("app.config", app["name"]).get("image") or {}
    repo, tag = img.get("repository", ""), img.get("tag", "")
    if not any(c.isdigit() for c in tag):
        if not app["image_update"]:
            if app.get("state") in ("STOPPED", "STOPPING", "CRASHED"):  # TrueNAS only checks running apps
                return f"{app['name']}: '{tag}': can't tell while the app is {app['state'].lower()}", None
            return f"{app['name']}: '{tag}' is up to date", None
        return f"{app['name']}: TrueNAS says a newer '{tag}' image is out", {"repo": repo, "from": tag, "to": tag}
    newer, note = registry.newest_tag(repo, tag)
    if note is None:
        return f"{app['name']}: can't read the versions of {repo}", None
    partial = " (the registry lists more tags than Dockhand reads; a newer one may exist)" if note else ""
    if not newer:
        return f"{app['name']}: {tag} is the newest {repo} version like it{partial}", None
    return f"{app['name']}: {repo} {tag} -> {newer}", {"repo": repo, "from": tag, "to": newer}


def check():
    """Report newer versions; returns the Custom Apps that have one: [(name, update)]. Changes nothing."""
    apps, found, catalog_new = installed(), [], []
    for a in (a for a in apps if a["custom"]):
        text, update = custom_finding(a)
        print(text)
        if update:
            print("\n".join(notes(update["repo"], update["from"], update["to"])) or "    (no release notes found)")
            found.append((a["name"], update))
    for a in (a for a in apps if not a["custom"] and a["upgrade"]):
        catalog_new.append(f"{a['name']} (catalog): {a['version']} -> {a['upgrade']}   (update it in TrueNAS)")
    if catalog_new:
        print("\n".join(catalog_new))
    quiet = sum(1 for a in apps if not a["custom"] and not a["upgrade"])
    print(f"{len(found)} Custom App(s) and {len(catalog_new)} catalog app(s) have a newer version"
          f"; {quiet} catalog app(s) are up to date.")
    return found


def offer(found):
    """Ask, app by app, whether to update now: a pinned app moves to the newer tag, a 'latest' app pulls the newer
    image. Its own datasets are snapshotted first; if it doesn't run afterwards, the way back is offered."""
    for name, update in found:
        if update["from"] == update["to"]:
            if ask.yes(f"Pull the newer '{update['to']}' image for {name} and restart it now?", False):
                updates.pull(name)
            continue
        if not ask.yes(f"Update {name} from {update['from']} to {update['to']} now?", False):
            continue
        cfg = truenas.midclt("app.config", name)
        before = json.loads(json.dumps(cfg))
        cfg["image"]["tag"] = update["to"]
        updates.save(name, cfg, before, snapshot=True)
