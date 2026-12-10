"""Terminal questions with defaults."""
import getpass

SECRET_WORDS = ("PASS", "SECRET", "TOKEN", "KEY", "SALT")


def ask(question, default="", check=None):
    hint = f" [{default}]" if default != "" else ""
    while True:
        answer = input(f"{question}{hint}: ").strip() or str(default)
        err = check(answer) if check else None
        if not err:
            return answer
        print(f"  {err}")


def secret(question, required=False):
    while True:
        answer = getpass.getpass(f"{question} (hidden{'' if required else ', Enter to leave empty'}): ")
        if answer or not required:
            return answer
        print("  this value is required")


def yes(question, default=False):
    answer = input(f"{question} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not answer else answer in ("y", "yes")


def choose(question, options, default=None):
    if len(options) == 1:
        return options[0]
    for i, option in enumerate(options, 1):
        print(f"  {i}. {option}")
    start = str(options.index(default) + 1) if default in options else "1"
    pick = ask(question, start, lambda a: None if a.isdigit() and 1 <= int(a) <= len(options)
               else f"type a number from 1 to {len(options)}")
    return options[int(pick) - 1]


def looks_secret(name):
    return any(word in name.upper() for word in SECRET_WORDS)
