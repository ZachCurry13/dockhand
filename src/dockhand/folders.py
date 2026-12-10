"""Shared folders picked once in setup (movies, downloads...) and which app folders they fill in."""
import os

from . import access, ask, browse, truenas

# key: (label, container folder names it fills in). Names come from a survey of ~200 self-hosted setups.
SHARED = {
    "downloads": ("Downloads", ("downloads",)),
    "movies": ("Movies", ("movies",)),
    "tv": ("TV", ("tv", "tvshows", "tvseries", "shows", "series")),
    "music": ("Music", ("music",)),
    "books": ("Books", ("books",)),
    "comics": ("Comics", ("comics",)),
    "audiobooks": ("Audiobooks", ("audiobooks",)),
    "podcasts": ("Podcasts", ("podcasts",)),
    "photos": ("Photos", ("photos",)),
    "backups": ("Backups", ("backups",)),
}
SHARED_PARENTS = ("", "/data", "/media")  # /movies, /data/movies and /media/movies all mean the movies folder
ALWAYS_ASK = ("/data", "/media")  # an app's own storage as often as your media: never filled in silently
FAST = ("cache", "transcode")
FAST_PATHS = ("/var/lib/postgresql/data", "/var/lib/postgresql", "/var/lib/mysql")
DONE = "Done"
# extra folder names to look for in setup, beyond the container names above
SEARCH = {"data": ("data", "media"), "movies": ("films",), "tv": ("tv shows", "tv-shows", "tv_shows"),
          "photos": ("pictures",), "books": ("ebooks",), "downloads": ("download",)}


def shared_for(target, saved):
    """(label, folder) when the target is a shared kind you set in setup, else None."""
    parent, _, name = target.rstrip("/").rpartition("/")
    if parent not in SHARED_PARENTS:
        return None
    for key, (label, names) in SHARED.items():
        if name.lower() in names and saved.get(key):
            return label, saved[key]
    return None


def is_fast(target):
    t = target.rstrip("/")
    return t in FAST_PATHS or t.rsplit("/", 1)[-1].lower() in FAST


def path_check(offline):
    def check(a):
        if a in ("", "none"):
            return None
        err = truenas.check_host_path(a)
        if err or offline or os.path.isdir(a):
            return err
        return f"there is no folder {a}; make it first, or type another"
    return check


def pick_folders(offline, saved, pick_dataset, uid=568, gid=568):
    """The setup menu. pick_dataset(question, saved) picks a dataset, for fast storage."""
    create = None if offline else (lambda path: truenas.make_folders([path], uid, gid))
    folders = dict(saved or {})
    rows = [("data", "Data (one folder holding your media)")] + [(k, label) for k, (label, _) in SHARED.items()]
    while True:
        shown = [f"{label}: {folders.get(k) or 'not set'}" for k, label in rows]
        shown.append(f"Fast storage for caches and databases: {folders.get('fast') or 'not set'}")
        picked = ask.choose("Shared folders apps can use. Pick one to set or change", shown + [DONE],
                            default=DONE, always=True)
        if picked == DONE:
            return {k: v for k, v in folders.items() if v}
        i = shown.index(picked)
        if i == len(rows):
            folders["fast"] = pick_dataset("Fast-pool dataset for caches and databases (each app gets its own inside)",
                                           folders.get("fast", ""))
            continue
        key, label = rows[i]
        default = folders.get(key) or (f"{folders['data']}/{key}" if folders.get("data") and key != "data" else "")
        names = SHARED.get(key, ("", ()))[1] + SEARCH.get(key, ())
        folders[key] = browse.pick_folder(label, names, folders.get(key, ""), default, path_check(offline),
                                          create, folders.get("data") or browse.ROOT)
        if folders[key] and not offline and access.check_and_offer(folders[key], uid, gid) == "read and write":
            ask.say(f"  {label}: apps running as {uid}:{gid} can read and write there.")
