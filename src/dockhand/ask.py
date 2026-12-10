"""Questions with defaults: whiptail boxes (like the Proxmox helper scripts) when available, plain prompts otherwise."""
import getpass
import json
import shutil
import subprocess
import sys

SECRET_WORDS = ("PASS", "SECRET", "TOKEN", "KEY", "SALT")
TITLE = "Dockhand"
UI = bool(shutil.which("whiptail")) and sys.stdin.isatty() and sys.stdout.isatty()
QUICK = False  # Default settings: questions with a valid default are not shown
_said = []  # in UI mode, messages wait here and open the next box


def say(*lines):
    if UI:
        _said.extend(str(line).strip("\n") for line in lines)
    else:
        print("\n".join(map(str, lines)))


def flush():
    """Print messages still waiting for a box (before plain output or at exit)."""
    if _said:
        print("\n".join(_said))
        _said.clear()


def _box(kind, text, *args, extra=()):
    """Show one whiptail box. Returns (exit code, answer); None when a value starts with '-' (plain prompt then)."""
    body = "\n".join(_said + [text.strip()])
    if any(str(a).startswith("-") for a in (body, *args)):
        return None  # whiptail would read it as an option
    cols, rows = shutil.get_terminal_size((80, 24))
    if cols < 44 or rows < 16:
        return None  # too small for a box (a phone held upright): plain prompts wrap instead
    width = min(cols - 4, 76)
    lines = sum(1 + len(line) // (width - 8) for line in body.splitlines())  # whiptail wraps a little early
    if kind == "--menu":  # a long list scrolls inside the box instead of overflowing the screen
        args = (max(3, min(int(args[0]), rows - lines - 10)), *args[1:])
    height = min(rows - 2, lines + 8 + (int(args[0]) if kind == "--menu" else 0))
    cmd = ["whiptail", "--title", TITLE, *extra, kind, body, str(height), str(width), *map(str, args)]
    r = subprocess.run(cmd, stderr=subprocess.PIPE, text=True)  # whiptail draws on the terminal, answers on stderr
    _said.clear()
    return r.returncode, r.stderr


def _answer(result):
    code, answer = result
    if code != 0:
        raise KeyboardInterrupt  # Cancel or Esc
    return answer


def ask(question, default="", check=None, always=False):
    default = str(default)
    if QUICK and not always and default != "" and not (check and check(default)):
        return default
    while True:
        boxed = UI and _box("--inputbox", question, default)
        if boxed:
            answer = _answer(boxed).strip() or default
        else:
            flush()
            hint = f" [{default}]" if default != "" else ""
            answer = input(f"{question}{hint}: ").strip() or default
        err = check(answer) if check else None
        if not err:
            return answer
        say(f"  {err}")


def secret(question, required=False):
    while True:
        boxed = UI and _box("--passwordbox", f"{question}{'' if required else chr(10) + '(Enter leaves it empty)'}")
        if boxed:
            answer = _answer(boxed)
        else:
            flush()
            answer = getpass.getpass(f"{question} (hidden{'' if required else ', Enter to leave empty'}): ")
        if answer or not required:
            return answer
        say("  this value is required")


def yes(question, default=False):
    boxed = UI and _box("--yesno", question, extra=() if default else ("--defaultno",))
    if boxed:
        if boxed[0] == 255:
            raise KeyboardInterrupt
        return boxed[0] == 0
    flush()
    answer = input(f"{question.strip()} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not answer else answer in ("y", "yes")


def choose(question, options, default=None, always=False):
    if len(options) == 1:
        return options[0]
    start = options.index(default) + 1 if default in options else 1
    if QUICK and not always:
        return options[start - 1]
    items = [x for i, o in enumerate(options, 1) for x in (str(i), o)]
    boxed = UI and _box("--menu", question, len(options), *items, extra=("--default-item", str(start)))
    if boxed:
        return options[int(_answer(boxed)) - 1]
    for i, option in enumerate(options, 1):
        say(f"  {i}. {option}")
    pick = ask(question, str(start), lambda a: None if a.isdigit() and 1 <= int(a) <= len(options)
               else f"type a number from 1 to {len(options)}", always=True)
    return options[int(pick) - 1]


def looks_secret(name):
    return any(word in name.upper() for word in SECRET_WORDS)


def hide_secrets(values):
    """A copy of TrueNAS values with secret-looking environment values replaced, for printing."""
    shown = json.loads(json.dumps(values))
    for e in shown.get("envs", []):
        if looks_secret(e["name"]) and e["value"]:
            e["value"] = "(hidden)"
    return shown
