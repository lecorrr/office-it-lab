"""Asks for the keys to the accounts that the live checks use, and keeps them in .env.live.

make live-keys    What is typed is not shown. Git ignores the file, and only its owner can read it.
"""

import re
from dataclasses import dataclass
from getpass import getpass
from pathlib import Path

ROOT = Path(__file__).parents[2]
KEYS = ROOT / ".env.live"


@dataclass(frozen=True)
class _Question:
    name: str
    text: str
    pattern: str
    hint: str  # what the right answer looks like
    is_secret: bool = True


_QUESTIONS = (
    _Question(
        "LIVE_MANAGER",
        "The email you sign in to NetHunt with",
        r"[^@\s'\"#]+@[^@\s'\"#]+\.\w+",
        "It is an address like name@example.com.",
        is_secret=False,
    ),
    _Question(
        "OFFICEIT_NETHUNT_API_KEY",
        "NetHunt token (Settings, API & MCP, Create token)",
        r"nh_live_(?!.*\.\.)[\w.~+/=-]+",
        "It begins with nh_live_ and has no dots or stars in place of letters. The key under "
        "«Apps and other integrations» is an older one and does not fit.",
    ),
    _Question(
        "OFFICEIT_FINMAP_API_KEY",
        "Finmap API key (Settings, API)",
        r"(?!.*\.\.)[\w.~+/=-]{8,}",
        "It is one long word, without spaces, quotes or stars.",
    ),
    _Question(
        "OFFICEIT_TELEGRAM_BOT_TOKEN",
        "Telegram bot token (from @BotFather, after /newbot)",
        r"\d+:[\w-]{30,}",
        "It is a number, a colon and 35 letters and digits.",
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
    print("Tokens and keys are not shown while you paste them.")
    for question in _QUESTIONS:
        answer = _ask(question, "[kept]" if question.name in keys else "")
        if answer:
            keys[question.name] = answer
            write_keys(keys)
    missing = [question.text for question in _QUESTIONS if question.name not in keys]
    print(f"{KEYS.name} has {len(_QUESTIONS) - len(missing)} of {len(_QUESTIONS)} keys.")
    for text in missing:
        print(f"  missing: {text}")


def _ask(question: _Question, note: str) -> str:
    ask = getpass if question.is_secret else input
    while True:
        answer = ask(f"{' '.join(filter(None, (question.text, note)))}: ").strip()
        if not answer or re.fullmatch(question.pattern, answer):
            return answer
        print(f"  That does not look right: {len(answer)} characters. {question.hint}")


if __name__ == "__main__":
    main()
