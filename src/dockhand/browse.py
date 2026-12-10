"""Picking folders under /mnt without typing paths: matching folders found for you, or a folder browser."""
import os

from . import ask, truenas

ROOT = "/mnt"
SKIP = (".", "ix-")  # TrueNAS's own folders: .system, .ix-apps, ix-applications
BROWSE, TYPE, CREATE, CLEAR = "Browse folders...", "Type a path", "Create a new folder...", "Not set"


def subfolders(path):
    try:
        with os.scandir(path) as entries:
            return sorted((e.path for e in entries if e.is_dir(follow_symlinks=False)
                           and not e.name.startswith(SKIP)), key=str.lower)
    except OSError:
        return []


def find(names, root=None, depth=3, limit=8):
    """Folders up to `depth` levels below root named like one of `names` (case ignored), nearest first.
    Only folder names are read; /mnt/<pool>/media/movies is 3 levels deep."""
    wanted = {n.lower() for n in names}
    found, level = [], [root or ROOT]
    for _ in range(depth):
        below = []
        for path in level:
            for sub in subfolders(path):
                if os.path.basename(sub).lower() in wanted:
                    found.append(sub)
                below.append(sub)
        level = below
    return found[:limit]


def browse(start=""):
    """A menu of folders: pick one to go inside, '..' to go up, 'Use' to take it. None when backed out."""
    path = start if start.startswith(ROOT) and os.path.isdir(start) else ROOT
    while True:
        use, up, back = f"Use {path}", ".. (up one folder)", "Back"
        options = ([use, up] if path != ROOT else []) + [os.path.basename(s) + "/" for s in subfolders(path)] + [back]
        picked = ask.choose(f"Folders in {path}", options, default=options[0], always=True)
        if picked == back:
            return None
        if picked == use:
            return path
        path = os.path.dirname(path) if picked == up else os.path.join(path, picked.rstrip("/"))


def pick_folder(label, names, current="", suggested="", check=None, create=None, near=""):
    """Matching folders first, then Browse, Type a path, Create (when create(path) is given) and Not set.
    Returns a path, or '' for not set."""
    paths = []
    for p in [current] + ([suggested] if suggested and os.path.isdir(suggested) else []) + find(names):
        if p and p not in paths:
            paths.append(p)
    while True:
        shown = [f"{p}  (current)" if p == current else p for p in paths]
        picked = ask.choose(f"{label} folder. Found these; or browse, or type a path.",
                            shown + [BROWSE, TYPE] + ([CREATE] if create else []) + [CLEAR],
                            default=(shown or [BROWSE])[0], always=True)
        if picked == CLEAR:
            return ""
        if picked == TYPE:
            typed = ask.ask(f"{label} folder (/mnt/...)", current or suggested, check, always=True)
            return "" if typed == "none" else typed
        if picked == CREATE:
            made = new_folder(label, near, create)
            if made:
                return made
            continue
        if picked == BROWSE:
            chosen = browse(current or ROOT)
            if chosen and not (check and check(chosen)):
                return chosen
            if chosen:
                ask.say(f"  {check(chosen)}")
            continue
        return paths[shown.index(picked)]


def new_folder(label, near, create):
    """Pick where, name it, confirm, create. None when backed out."""
    parent = browse(near)
    if not parent:
        return None
    name = ask.ask(f"Name of the new {label} folder in {parent}", label.split(" ")[0].lower(),
                   lambda a: None if a and "/" not in a and not a.startswith((".", "-")) else "a plain folder name",
                   always=True)
    path = os.path.join(parent, name)
    problem = f"{path} already exists" if os.path.exists(path) else truenas.check_host_path(path)
    if problem:
        ask.say(f"  {problem}")
        return None
    if not ask.yes(f"Create {path}? It becomes a dataset when {parent} is one.", True):
        return None
    create(path)
    return path
