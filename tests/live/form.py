"""Sends three leads to the website form in Make, and looks in NetHunt for what became of them.

make live-form    Run it once the scenario is switched on. See makecom/README.md.
"""

import secrets
import sys
import time
from getpass import getpass
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from pydantic import SecretStr

from officeit.adapters.http import PATIENT
from officeit.settings import Settings
from officeit.wiring import Office
from tests.live.keys import KEYS, ROOT

CONTACTS, PHONE = "Контакти", "Телефон"
# What Make itself answers while something is not set up yet.
_HINTS = {
    "Unauthorized": "Make has another key for this webhook. Credentials, Keys, Edit replaces it.",
    "Accepted": "The scenario stopped on its way, and its incomplete executions in Make say where. "
    "With 401 from NetHunt the keychain is wrong: it has to be «Bearer nh_live_...».",
}


def main() -> None:
    url = input("The address of the webhook, https://hook....make.com/...: ").strip()
    if not url.startswith("https://hook."):
        sys.exit("that is not the address of a webhook in Make")
    key = getpass("The API key you gave to the webhook: ").strip()
    if not key:
        sys.exit("nothing was pasted; in most terminals that is Ctrl+Shift+V")
    number = f"044 000 {secrets.randbelow(10_000):04}"  # no subscriber's number begins with a zero
    lead = {"name": "Перевірка форми", "phone": number, "message": "Потрібен автовоз"}
    if not (
        _send("without the key", url, "", lead, 401, "Unauthorized")
        and _send("a new client", url, key, lead, 201, "created")
    ):
        sys.exit("FAILED")
    ok = [
        _send("the same client again", url, key, lead, 200, "known"),
        _send("without a phone", url, key, {"name": "Перевірка форми"}, 422, "errors"),
    ]
    with TemporaryDirectory() as folder:
        settings = Settings(
            _env_file=KEYS,
            data_dir=Path(folder),
            company_dir=ROOT / "company",
            hook_token=SecretStr("live"),
        )
        office = Office(settings, pace=PATIENT)
        try:
            ok.append(_look(office, f"+38{number.replace(' ', '')}"))
        finally:
            office.close()
    if not all(ok):
        sys.exit("FAILED")
    print("PASSED")


def _send(what: str, url: str, key: str, lead: dict[str, str], status: int, word: str) -> bool:
    headers = {"x-make-apikey": key} if key else {}
    answer = httpx.post(url, json=lead, headers=headers, timeout=60)
    is_right = answer.status_code == status and word in answer.text
    print(f"{'OK    ' if is_right else 'WRONG '} {what}: {answer.status_code} {answer.text[:300]}")
    if not is_right:
        print(*(f"       {hint}" for said, hint in _HINTS.items() if said in answer.text), sep="\n")
    return is_right


def _look(office: Office, number: str) -> bool:
    """One contact with two comments, which is deleted again."""
    deadline = time.monotonic() + 120  # one of the two minutes may go on NetHunt's limit
    found = office.nethunt.find(CONTACTS, PHONE, number)
    while not found and time.monotonic() < deadline:
        time.sleep(3)
        found = office.nethunt.find(CONTACTS, PHONE, number)
    for record in found:
        path = office.nethunt._timeline(CONTACTS, record.id)
        events = office._nethunt_api.get(path, {"types": "comment"})["events"]
        said = [event["text"] for event in events]
        print(f"In NetHunt: {dict(record.fields)}, comments: {said}")
        office.nethunt.delete_record(CONTACTS, record.id)
    if len(found) != 1:
        print(f"WRONG  NetHunt has {len(found)} contacts with the number {number}")
    return len(found) == 1


if __name__ == "__main__":
    main()
