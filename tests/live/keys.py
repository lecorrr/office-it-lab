"""Asks for the keys to the accounts that the live checks use, and keeps them in .env.live.

make live-keys    What is typed is not shown. Git ignores the file, and only its owner can read it.
"""

import re
from getpass import getpass
from pathlib import Path

ROOT = Path(__file__).parents[2]
KEYS = ROOT / ".env.live"

# Name, what to ask for, what it looks like, and whether it is a secret.
_QUESTIONS = (
    (
        "LIVE_MANAGER",
        "The email you sign in to NetHunt with",
        r"[^@\s'\"#]+@[^@\s'\"#]+\.\w+",
        False,
    ),
    (
        "OFFICEIT_NETHUNT_API_KEY",
        "NetHunt token (Settings, API & MCP, Create token)",
        r"nh_live_[\w.~+/=-]+",
        True,
    ),
    (
        "OFFICEIT_FINMAP_API_KEY",
        "Finmap API key (Settings, API)",
        r"[\w.~+/=-]{8,}",
        True,
    ),
    (
        "OFFICEIT_TELEGRAM_BOT_TOKEN",
        "Telegram bot token (from @BotFather, after /newbot)",
        r"\d+:[\w-]{30,}",
        True,
    ),
)


def read_keys(path: Path = KEYS) -> dict[str, str]:
    if not path.exists():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


def write_keys(keys: dict[str, str], path: Path = KEYS) -> None:
    text = "# Written by `make live-keys`. Delete it once the live checks are done.\n"
    text += "".join(f"{name}={value}\n" for name, value in keys.items())
    path.unlink(missing_ok=True)
    path.touch(mode=0o600)
    path.write_text(text, encoding="utf-8")


def main() -> None:
    keys = read_keys()
    print("Press Enter to skip a question, or to keep the answer that is there already.")
    for name, question, pattern, is_secret in _QUESTIONS:
        there = " [kept]" if name in keys else ""
        while True:
            ask = getpass if is_secret else input
            answer = ask(f"{question}{there}: ").strip()
            if not answer or re.fullmatch(pattern, answer):
                break
            print("  That does not look right. Copy it again, without quotes or spaces.")
        if answer:
            keys[name] = answer
            write_keys(keys)
    names = [name for name, *_ in _QUESTIONS]
    missing = [question for name, question, *_ in _QUESTIONS if name not in keys]
    print(f"{KEYS.name} has {len([name for name in names if name in keys])} of {len(names)} keys.")
    for question in missing:
        print(f"  missing: {question}")


if __name__ == "__main__":
    main()
