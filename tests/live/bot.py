"""One request for help through the real Telegram, with a person on the phone.

make live-bot    Everything but Telegram is a stand-in, so it needs no Docker. Your number is asked
                 for, because the bot serves nobody it does not know; it is kept in memory only.
"""

import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import SecretStr

from officeit.company import load_company
from officeit.core import replies
from officeit.core.company import Company
from officeit.core.phones import to_e164
from officeit.core.tickets import from_html
from officeit.fakes.world import FINMAP_KEY, GLPI_PASSWORD, NETHUNT_KEY, World, serving
from officeit.settings import Settings
from officeit.wiring import Office, set_up_logging
from tests.live.keys import KEYS, ROOT, read_keys

_PERSON = "taras.melnyk"  # who the person on the phone is for this quarter of an hour
_ADMIN = "andrii.kravets"
_ANSWER = "Це перевірка. У Linphone було вибрано вбудований мікрофон, вибрав гарнітуру."
_PATIENCE_S = 600


class Conversation:
    def __init__(self, office: Office, world: World) -> None:
        self.office = office
        self.world = world
        self.ticket = 0

    def step(self, what_to_do: str, is_done: Callable[[], object]) -> None:
        """Tell the person what to do, and answer them until it is done."""
        print(f"\n{what_to_do}", flush=True)
        deadline = time.monotonic() + _PATIENCE_S
        while not is_done():
            if time.monotonic() > deadline:
                sys.exit("FAILED: nothing like that arrived within ten minutes")
            self.round()
        print("  OK", flush=True)

    def round(self) -> None:
        """What the two background threads do."""
        self.office.desk.listen(2)
        self.office.worker.run_due()
        self.office.desk.sync()
        self.office.worker.run_due()
        if failed := self.office.store.jobs.failed():
            sys.exit(f"FAILED: {failed[0].kind}: {failed[0].error}")

    def is_introduced(self) -> bool:
        return self.office.store.desk.chat_of(_PERSON) is not None

    def has_written(self) -> bool:
        found = self.office.store.desk.unfinished(_PERSON)
        self.ticket = found[0].id if found else 0
        return bool(found)

    def has_sent_a_picture(self) -> bool:
        return any(len(item["content"]) > 1000 for item in self.world.glpi.items("Document"))

    def has_confirmed(self) -> bool:
        return not self.office.store.desk.unfinished(_PERSON)


def _with_number(company: Company, number: str) -> Company:
    people = tuple(
        person.model_copy(update={"mobile": number}) if person.login == _PERSON else person
        for person in company.people
        if person.mobile != number or person.login == _PERSON
    )
    return company.model_copy(update={"people": people})


def main() -> None:
    if "OFFICEIT_TELEGRAM_BOT_TOKEN" not in read_keys():
        sys.exit("there is no bot token yet: run `make live-keys` first")
    number = to_e164(input("The phone number of your Telegram, such as 067 123 45 67: "))
    if number is None:
        sys.exit("that is not a phone number")
    set_up_logging()
    company = _with_number(load_company(ROOT / "company"), number)
    world = World(company, lambda: datetime.now(UTC))
    world.populate()
    with TemporaryDirectory() as folder, serving(world.app()) as stand_ins:
        settings = Settings(
            _env_file=KEYS,
            data_dir=Path(folder),
            hook_token=SecretStr("live"),
            nethunt_api_key=SecretStr(NETHUNT_KEY),
            nethunt_url=f"{stand_ins}/nethunt",
            finmap_api_key=SecretStr(FINMAP_KEY),
            finmap_url=f"{stand_ins}/finmap",
            glpi_url=f"{stand_ins}/glpi",
            glpi_password=SecretStr(GLPI_PASSWORD),
        )
        office = Office(settings, company=company)
        try:
            _talk(Conversation(office, world))
        finally:
            office.close()


def _talk(chat: Conversation) -> None:
    chat.office.desk_setup.apply()
    about = chat.office._telegram_api.write("POST", "/getMe", repeatable=True)
    bot = about["result"]["username"]
    print("\nTake your phone. The bot answers in Ukrainian, as it does to the staff.")
    chat.step(
        f"1. Open https://t.me/{bot}, press Start, and then the button «Поділитися своїм номером».",
        chat.is_introduced,
    )
    chat.step("2. Write to it: Клієнт мене не чує, гарнітура нова", chat.has_written)
    chat.step("3. Send it any photo.", chat.has_sent_a_picture)
    chat.world.glpi.solve(chat.ticket, _ADMIN, _ANSWER)
    chat.step(
        f"4. The technician has just solved it. Wait for the answer and press «{replies.WORKS}».",
        chat.has_confirmed,
    )
    notes = [
        note
        for note in chat.world.glpi.items("ITILFollowup")
        if note["items_id"] == chat.ticket and not note["is_private"]
    ]
    print(f"\nPASSED: ticket {chat.ticket} was opened, got {len(notes)} more message(s) and")
    print(f"{len(chat.world.glpi.items('Document'))} file(s), was solved, confirmed and closed.")
    print(f"The first thing you wrote: {from_html(_first_words(chat))}")


def _first_words(chat: Conversation) -> str:
    ticket = next(t for t in chat.world.glpi.items("Ticket") if t["id"] == chat.ticket)
    return str(ticket["content"])


if __name__ == "__main__":
    main()
