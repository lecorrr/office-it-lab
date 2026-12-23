"""All the stand-ins together, filled with the invented company's data."""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

import uvicorn
from fastapi import FastAPI

from officeit.core.access import DESK_PROFILES
from officeit.core.company import Company
from officeit.core.company import Folder as FolderSpec
from officeit.fakes.agents import LAPTOPS
from officeit.fakes.finmap import FakeFinmap
from officeit.fakes.glpi import FakeGlpi
from officeit.fakes.google import FakeGoogle
from officeit.fakes.hooks import Hook, silent
from officeit.fakes.nethunt import FakeNetHunt, Refusal, answer_refusal
from officeit.fakes.telegram import FakeTelegram

EMAIL = "integration@autolan.example"
NETHUNT_KEY = "fake-nethunt-key"
FINMAP_KEY = "fake-finmap-key"
GOOGLE_TOKEN = "fake-google-token"  # noqa: S105 - opens nothing but the stand-in
TELEGRAM_TOKEN = "123456:fake"  # noqa: S105
TELEGRAM_CHAT = "-100200300"
GLPI_LOGIN = "officeit"
GLPI_PASSWORD = "fake-glpi-password"  # noqa: S105
AGENT_PASSWORD = "fake-agent-password"  # noqa: S105

# The fields whose change makes NetHunt's workflows call the integration (see nethunt.yaml).
_WATCHED = {"deals": ("stage", "amount", "due_on", "invoice"), "contacts": ("phone", "manager")}

# Invented clients: company, code, kind, contact, phone, manager.
_CLIENTS = (
    ("Автодім Полісся", "40000011", "Автодилер", "Гнатюк Віктор", "+380670001101", "taras.melnyk"),
    ("Вектор Авто", "40000022", "Автодилер", "Дяченко Алла", "+380670001102", "taras.melnyk"),
    ("Моторленд", "40000033", "Автодилер", "Кушнір Богдан", "+380670001103", "iryna.savchuk"),
    ("Таксі Дельта", "40000044", "Автопарк", "Романюк Світлана", "+380670001104", "dmytro.lysenko"),
    ("Бістро Доставка", "40000055", "Автопарк", "Чорний Олег", "067 000 11 05", "dmytro.lysenko"),
    ("СТО Клаксон", "40000066", "СТО", "Білик Ростислав", "+380670001106", "iryna.savchuk"),
    ("Гараж 12", "40000077", "СТО", "Власенко Юлія", "+380670001107", "dmytro.lysenko"),
    (
        "Тягач Транс",
        "40000088",
        "Перевізник",
        "Остапенко Микола",
        "+380670001108",
        "pavlo.hrytsenko",
    ),
    (
        "Євроавто Імпорт",
        "40000099",
        "Автодилер",
        "Левченко Дарина",
        "+380670001109",
        "taras.melnyk",
    ),
)
# Deals: title, client number above, service, stage, amount, invoice, days until it is due,
# days until the next step.
_DEALS = (
    ("Три седани з Гданська", 0, "Доставка авто", "Рахунок виставлено", 186000, "АЛ-1041", 4, 2),
    ("Автовоз на березень", 1, "Доставка авто", "Рахунок виставлено", 94500, "АЛ-1042", -6, 1),
    ("Підбір п'яти фургонів", 3, "Підбір авто", "Рахунок виставлено", 47000, "АЛ-1043", 2, 0),
    ("Розмитнення електромобіля", 8, "Супровід імпорту", "Договір", 21500, "", 0, 3),
    ("Оновлення автопарку", 4, "Підбір авто", "Прорахунок", 0, "", 0, -12),
    ("Доставка підйомника", 5, "Доставка авто", "Нова", 0, "", 0, 1),
    ("Пробна партія", 2, "Доставка авто", "Оплачено", 61000, "АЛ-1038", -20, -20),
    ("Мікроавтобуси для СТО", 6, "Підбір авто", "Нова", 0, "", 0, None),
)


class World:
    def __init__(self, company: Company, now: Callable[[], datetime], hook: Hook = silent) -> None:
        self.company = company
        self.now = now
        self.nethunt = FakeNetHunt(EMAIL, NETHUNT_KEY, now, hook)
        self.finmap = FakeFinmap(FINMAP_KEY, now, hook)
        self.google = FakeGoogle(GOOGLE_TOKEN, company.access.domain, now)
        self.glpi = FakeGlpi(
            GLPI_LOGIN, GLPI_PASSWORD, AGENT_PASSWORD, now, company.telephony.schedule
        )
        self.telegram = FakeTelegram(TELEGRAM_TOKEN, TELEGRAM_CHAT, company, now)
        self.nethunt.set_up(company.crm, _WATCHED)
        finance = company.finance
        self.finmap.set_up(
            finance.account, (finance.default_category, *finance.categories.values())
        )
        roles = company.access.roles.values()
        groups = {*company.access.everyone, *(group for role in roles for group in role.groups)}
        self.google.set_up(sorted(groups))

    def app(self) -> FastAPI:
        app = FastAPI(title="Stand-ins", openapi_url=None)
        app.add_exception_handler(Refusal, answer_refusal)
        app.include_router(self.nethunt.router(), prefix="/nethunt")
        app.include_router(self.finmap.router(), prefix="/finmap")
        app.include_router(self.google.router(), prefix="/google")
        app.include_router(self.glpi.router(), prefix="/glpi")
        app.include_router(self.telegram.router(), prefix="/telegram")
        app.add_api_route("/health", lambda: {"ok": True}, methods=["GET"])
        return app

    @property
    def messages(self) -> list[str]:
        """What the administrator's chat was told."""
        return self.telegram.admin

    def populate(self) -> None:
        """The state on the morning of the demo, with the usual loose ends."""
        self._hire_everyone_but_the_newcomer()
        self._fill_the_crm()
        self._hand_out_laptops()

    def _hire_everyone_but_the_newcomer(self) -> None:
        company, today = self.company, self.now().date()
        for person in company.people:
            if person.start >= today:
                continue
            role = company.role_of(person)
            groups = (*company.access.everyone, *role.groups)
            self.google.add(
                person.login, person.name, role.org_unit, groups, isAdmin=role.google_admin
            )
            first, _, last = person.name.partition(" ")
            profile = DESK_PROFILES[role.glpi] if role.glpi else "Self-Service"
            self.glpi.add_user(
                person.login, profile, firstname=first, realname=last, mobile=person.mobile
            )
        self.google.add("emergency.admin", "Аварійний Доступ", "/ІТ", (), isAdmin=True,
                        lastLoginTime="1970-01-01T00:00:00.000Z")  # fmt: skip
        # An account nobody remembers, and a colleague who never turned on two-step sign-in.
        self.google.add("scanner", "Сканер Офіс", "/ІТ", ("all",))
        self.google.user("roman.polishchuk")["isEnrolledIn2Sv"] = False

    def _hand_out_laptops(self) -> None:
        for laptop in LAPTOPS:
            self.glpi.take_inventory(laptop.inventory())
        self.glpi.add("Peripheral", name="HS-07", users_id=self.glpi.user("dmytro.lysenko"))

    def _fill_the_crm(self) -> None:
        email = self.company.access.email
        for name, code, kind, person, phone, manager in _CLIENTS:
            self._add("companies", title=name, code=code, kind=kind, manager=email(manager))
            self._add("contacts", title=person, phone=phone, company=name, source="Рекомендація",
                      manager=email(manager))  # fmt: skip
        # The same client entered twice, and a number with a digit missing.
        self._add("contacts", title="Гнатюк В.", phone="0670001101", company="Автодім Полісся",
                  source="Сайт", manager=email("iryna.savchuk"))  # fmt: skip
        self._add("contacts", title="Савенко Петро", phone="+38067000110", source="Виставка",
                  manager=email("taras.melnyk"))  # fmt: skip
        today = self.now().date()
        for title, client, service, stage, amount, invoice, due_in, next_in in _DEALS:
            fields: dict[str, Any] = {
                "title": title,
                "company": _CLIENTS[client][0],
                "service": service,
                "stage": stage,
                "manager": email(_CLIENTS[client][5]),
            }
            if amount:
                fields["amount"] = amount
            if invoice:
                fields |= {
                    "invoice": invoice,
                    "due_on": (today + timedelta(days=due_in)).isoformat(),
                }
            if next_in is not None:
                fields["next_step_on"] = (today + timedelta(days=next_in)).isoformat()
            self._add("deals", **fields)

    def _add(self, key: str, **values: Any) -> str:
        folder: FolderSpec = self.company.crm.folders[key]
        fields = {folder.fields[name].name: value for name, value in values.items()}
        return self.nethunt.add(folder.name, fields)


@contextmanager
def serving(app: FastAPI, host: str = "127.0.0.1") -> Iterator[str]:
    """Run an application on a free port, and give its address."""
    config = uvicorn.Config(app, host=host, port=0, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the server did not start")
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://{host}:{port}"
    finally:
        server.should_exit = True
        thread.join()
