"""One working day at Autolan, played against the stand-ins. Nothing outside is touched."""

import tempfile
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import SecretStr

from officeit.adapters.finmap import LIST_DELAY
from officeit.adapters.http import Pace
from officeit.core.calls import Call, Direction
from officeit.core.company import Company
from officeit.core.tickets import from_html
from officeit.fakes.hooks import http_hook
from officeit.fakes.pbx import FakePbx
from officeit.fakes.world import (
    FINMAP_KEY,
    GLPI_PASSWORD,
    GOOGLE_TOKEN,
    NETHUNT_KEY,
    TELEGRAM_CHAT,
    TELEGRAM_TOKEN,
    World,
    serving,
)
from officeit.services.status import describe
from officeit.settings import Settings
from officeit.web.app import create_app
from officeit.wiring import Office

_TOKEN = "demo"  # noqa: S105 - the servers live for a few seconds, on the loopback address
_CLIENT = "+380670001101"
_STRANGER = "+380501112233"
_ADMIN = "andrii.kravets"
_SELLER = "taras.melnyk"


class _Day:
    """Tells the time and what happens, and moves the clock on."""

    def __init__(self, start: datetime, say: Callable[[str], None]) -> None:
        self.time = start
        self._say = say

    def __call__(self) -> datetime:
        return self.time

    def at(self, clock: str, title: str) -> None:
        hour, minute = map(int, clock.split(":"))
        self.time = self.time.replace(hour=hour, minute=minute)
        self._say(f"\n{clock}  {title}")

    def go_on(self, passed: timedelta) -> None:
        self.time += passed

    def say(self, *lines: str) -> None:
        for line in lines:
            self._say(f"       {line}")


def run(company: Company, say: Callable[[str], None]) -> None:
    zone = company.telephony.schedule.zone
    day = _Day(datetime(2026, 12, 21, 8, 30, tzinfo=zone), say)
    world = World(company, day)
    world.populate()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        pbx = FakePbx(root / "office")
        with serving(world.app()) as fakes_url, serving(pbx.app()) as pbx_url:
            office = Office(
                _settings(root, fakes_url, pbx_url),
                company=company,
                now=day,
                pace=Pace(sleep=lambda seconds: day.go_on(timedelta(seconds=seconds))),
            )
            with serving(create_app(office, background=False)) as url:
                world.nethunt.hook = world.finmap.hook = http_hook(url, _TOKEN)
                _play(office, world, day)
            office.close()


def _settings(root: Path, fakes_url: str, pbx_url: str) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=root / "data",
        hook_token=SecretStr(_TOKEN),
        nethunt_api_key=SecretStr(NETHUNT_KEY),
        nethunt_url=f"{fakes_url}/nethunt",
        finmap_api_key=SecretStr(FINMAP_KEY),
        finmap_url=f"{fakes_url}/finmap",
        google_token=SecretStr(GOOGLE_TOKEN),
        google_url=f"{fakes_url}/google",
        telegram_bot_token=SecretStr(TELEGRAM_TOKEN),
        telegram_chat_id=TELEGRAM_CHAT,
        telegram_url=f"{fakes_url}/telegram",
        glpi_url=f"{fakes_url}/glpi",
        glpi_password=SecretStr(GLPI_PASSWORD),
        pbx_url=pbx_url,
        pbx_password=SecretStr("demo"),
        pbx_office_dir=root / "office",
        pbx_spool_dir=root / "calls",
        pbx_recordings_dir=root / "recordings",
    )


def _play(office: Office, world: World, day: _Day) -> None:
    _morning(office, world, day)
    _phones(office, world, day)
    _support(office, world, day)
    _payments(office, world, day)
    day.at("18:00", "Підсумок дня")
    day.say(*describe(office.status()).splitlines())


def _last_friday(office: Office, world: World, day: _Day) -> None:
    """Everybody who worked last week has what they need, confirmed by the administrator."""
    office.crm.refresh()
    office.desk_setup.apply()
    office.people.apply(office.today - timedelta(days=3), _ADMIN)
    for task in office.store.access.tasks():
        office.store.access.close_task(task.id, _ADMIN, day())
    world.telegram.share_number(_SELLER)
    _hear(office)


def _morning(office: Office, world: World, day: _Day) -> None:
    _last_friday(office, world, day)
    day.at("08:30", "Перевірка доступів перед початком тижня")
    for finding in office.people.review(office.today):
        day.say(f"[{finding.severity}] {finding.login}: {finding.text}")

    day.at("08:35", "Одна команда закриває доступ Дмитра, який пішов, і готує все для Максима")
    for step in office.people.apply(office.today, _ADMIN).steps:
        day.say(f"{step.login}: {step}")

    day.at("08:45", "Що не так із комп'ютерами")
    for computer, problems in office.computers.review():
        if problems:
            day.say(f"{office.computers.label(computer)}: {'; '.join(problems)}")

    day.at("08:50", "Що не так із даними в NetHunt")
    for issue in office.crm.audit(office.today):
        day.say(f"{issue.problem}: {issue.title}, {issue.text}")
    office.money.reconcile(office.today)
    office.worker.run_due()


def _phones(office: Office, world: World, day: _Day) -> None:
    day.at("09:12", "Телефонує клієнт, якого знає CRM")
    day.say(
        f"АТС питає, кому дзвонити, і чує відповідь: {office.calls.route(_CLIENT, office.today)}"
    )
    _call(office, day, "1", _CLIENT, talked_s=192, extension="202")
    day.say(f"У картці клієнта: {world.nethunt.call_logs[-1]['text']}")

    day.at("10:05", "Новий номер. Ніхто не встиг відповісти")
    _call(office, day, "2", _STRANGER)
    (callback,) = office.store.calls.open_callbacks()
    due = callback.due_at.astimezone(day.time.tzinfo)
    day.say(f"Створено контакт, передзвонити треба до {due:%H:%M}")

    day.at("10:25", "Минуло 15 хвилин, а клієнту не передзвонили")
    office.calls.alert_overdue(day())
    day.say(f"Telegram: {world.messages[-1]}")

    day.at("10:31", "Ірина передзвонює")
    _call(office, day, "3", _STRANGER, talked_s=95, extension="203", direction=Direction.OUT)
    day.say(f"Відкритих передзвонів: {len(office.store.calls.open_callbacks())}")


def _support(office: Office, world: World, day: _Day) -> None:
    chat, glpi = world.telegram.chat(_SELLER), world.glpi
    day.at("11:05", "Тарас пише боту: «Клієнт мене не чує, гарнітура нова»")
    world.telegram.write(_SELLER, "Клієнт мене не чує, гарнітура нова")
    _hear(office)
    day.say(*chat.said[-1].splitlines())
    (ticket,) = (known.id for known in office.store.desk.unfinished(_SELLER))
    card = next(note for note in glpi.items("ITILFollowup") if note["items_id"] == ticket)
    day.say("У GLPI поруч зі зверненням видно:", *from_html(card["content"]).split("\n\n"))

    day.at("11:18", "Андрій підключився через RustDesk і написав у GLPI, що зробив")
    glpi.solve(ticket, _ADMIN, "У Linphone було вибрано вбудований мікрофон. Вибрав гарнітуру.")
    _hear(office)
    day.say(*filter(None, chat.said[-1].splitlines()))
    world.telegram.press(_SELLER, "Працює")
    _hear(office)
    day.say("Тарас натискає «Працює».", chat.said[-1])


def _hear(office: Office) -> None:
    """What happens every few seconds: the bot's messages, GLPI's changes, the queued work."""
    office.desk.listen(0)
    office.worker.run_due()
    office.desk.sync()
    office.worker.run_due()


def _payments(office: Office, world: World, day: _Day) -> None:
    day.at("11:40", "Банк передав у Finmap оплату: «Оплата зг. рах. № АЛ-1042, без ПДВ»")
    world.finmap.receive(94500, "Оплата зг. рах. № АЛ-1042, без ПДВ")
    day.go_on(LIST_DELAY)
    office.worker.run_due()
    crm = office.company.crm
    title = crm.field("deals", "title")
    deal = next(
        r for r in office.store.crm.all("deals") if r.fields[title] == "Автовоз на березень"
    )
    stage, paid = (deal.fields[crm.field("deals", key)] for key in ("stage", "paid"))
    day.say(f"Угода «Автовоз на березень»: стадія «{stage}», сплачено {paid} грн")

    day.at("14:20", "Ще одна оплата, з призначенням «За послуги»")
    world.finmap.receive(47000, "За послуги")
    day.go_on(LIST_DELAY)
    office.worker.run_due()
    day.say(f"Програма не вгадує, а питає: {world.messages[-1]}")


def _call(
    office: Office,
    day: _Day,
    number: str,
    client: str,
    *,
    talked_s: int = 0,
    extension: str | None = None,
    direction: Direction = Direction.IN,
) -> None:
    ended = day() + timedelta(seconds=talked_s + 20)
    call = Call(
        source="pbx",
        id=f"demo.{number}",
        direction=direction,
        client=client,
        started=day(),
        answered=ended - timedelta(seconds=talked_s) if talked_s else None,
        ended=ended,
        extension=extension,
        queue="sales",
    )
    office.calls.take(call, ended)
    day.time = ended
    office.worker.run_due()
