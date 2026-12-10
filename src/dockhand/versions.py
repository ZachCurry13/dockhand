"""dockhand check: newer versions for Custom Apps. Changes nothing."""
from . import registry, truenas
from .apps import installed


def check():
    """Newer versions for Custom Apps: a higher pinned version, or (for 'latest' and the like) TrueNAS's own
    note that the image changed since it was pulled. Changes nothing."""
    found = 0
    for a in (a for a in installed() if a["custom"]):
        img = truenas.midclt("app.config", a["name"]).get("image") or {}
        if not any(c.isdigit() for c in img.get("tag", "")):
            if a["image_update"]:
                found += 1
                print(f"{a['name']}: TrueNAS says a newer '{img.get('tag')}' image is out")
            else:
                print(f"{a['name']}: '{img.get('tag')}' is up to date")
            continue
        listed = registry.tags(img.get("repository", ""))
        newer = registry.newer_tag(img.get("tag", ""), listed or [])
        if listed is None:
            print(f"{a['name']}: can't read the versions of {img.get('repository')}")
        elif not newer:
            print(f"{a['name']}: {img['tag']} is the newest {img['repository']} version like it")
        else:
            found += 1
            print(f"{a['name']}: {img['repository']} {img['tag']} -> {newer}   (dockhand edit {a['name']})")
    print(f"{found} Custom App(s) have a newer version." if found else "No newer versions found.")
