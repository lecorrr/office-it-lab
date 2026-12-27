from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner, Result

from officeit import cli
from officeit.adapters.http import Pace
from officeit.core.calls import Call, Direction
from officeit.core.company import Company
from officeit.core.tickets import Status
from officeit.fakes.glpi import FakeGlpi
from officeit.fakes.hooks import http_hook
from officeit.fakes.pbx import FakePbx
from officeit.fakes.telegram import FakeTelegram
from officeit.fakes.world import (
    AGENT_PASSWORD,
    FINMAP_KEY,
    GLPI_PASSWORD,
    GOOGLE_TOKEN,
    NETHUNT_KEY,
    TELEGRAM_CHAT,
    TELEGRAM_TOKEN,
    World,
    serving,
)
from officeit.settings import Settings
from officeit.web.app import create_app
from officeit.wiring import Office
from tests.conftest import ROOT

KYIV = ZoneInfo("Europe/Kyiv")
HOOK_TOKEN = "test-hook-token"
TARAS = "taras.melnyk"
IRYNA = "iryna.savchuk"
ANDRII = "andrii.kravets"
LEAVER = "dmytro.lysenko"
NEWCOMER = "maksym.rudenko"


@dataclass
class Clock:
    moment: datetime
    slept: list[float] = field(default_factory=list)  # what the program has waited for

    def __call__(self) -> datetime:
        return self.moment

    def forward(self, **amount: float) -> None:
        self.moment += timedelta(**amount)

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.forward(seconds=seconds)


@dataclass
class Lab:
    """The program, its web service and the systems around it."""

    office: Office
    world: World
    pbx: FakePbx
    clock: Clock
    url: str
    _calls: int = field(default=0)

    def work(self) -> None:
        """What the worker does within half a minute. Finmap's payments wait for its list."""
        self.office.worker.run_due()
        self.clock.forward(seconds=30)
        self.office.worker.run_due()

    def finish_call(
        self,
        client: str | None,
        *,
        direction: Direction = Direction.IN,
        talked_s: int = 0,
        extension: str | None = None,
        queue: str | None = "sales",
        open_: bool = True,
        recording: str | None = None,
    ) -> Call:
        """A call that has just ended, handed over by the PBX."""
        self._calls += 1
        ended = self.clock()
        call = Call(
            source="pbx",
            id=f"1797900000.{self._calls}",
            direction=direction,
            client=client,
            started=ended - timedelta(seconds=talked_s + 20),
            answered=ended - timedelta(seconds=talked_s) if talked_s else None,
            ended=ended,
            extension=extension,
            queue=queue,
            recording=recording,
            during_hours=open_,
        )
        self.office.calls.take(call, ended)
        return call

    def record_id(self, folder: str, title: str) -> str:
        crm = self.office.company.crm
        name = crm.field(folder, "title")
        found = [
            record.id
            for record in self.world.nethunt.records.values()
            if record.folder.key == folder and record.fields[name] == title
        ]
        assert len(found) == 1, f"{len(found)} records called {title!r}"
        return found[0]

    def deal(self, title: str) -> dict[str, object]:
        """A deal's fields by the keys of nethunt.yaml."""
        fields = self.world.nethunt.fields_of(self.record_id("deals", title))
        described = self.office.company.crm.folders["deals"].fields
        return {key: fields.get(item.name) for key, item in described.items()}

    def edit_deal(self, title: str, **values: object) -> None:
        crm = self.office.company.crm
        named = {crm.field("deals", key): value for key, value in values.items()}
        self.world.nethunt.edit(self.record_id("deals", title), named)


type Run = Callable[..., Result]


def commands(settings: Settings, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Run:
    """Runs `officeit` with these settings and this clock."""
    monkeypatch.setattr(settings, "company_dir", ROOT / "company")
    monkeypatch.setattr(cli, "load_settings", lambda: settings)

    def office(settings: Settings, pace: Pace) -> Office:
        return Office(settings, now=clock, pace=replace(pace, sleep=clock.sleep))

    monkeypatch.setattr(cli, "Office", office)

    def invoke(*arguments: str) -> Result:
        return CliRunner().invoke(cli.app, arguments)

    return invoke


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 21, 8, 30, tzinfo=KYIV))


@pytest.fixture
def lab(company: Company, clock: Clock, tmp_path: Path) -> Iterator[Lab]:
    """Monday morning at Autolan, with the CRM already copied."""
    world = World(company, clock)
    world.populate()
    pbx = FakePbx(tmp_path / "pbx" / "office")
    with serving(world.app()) as fakes_url, serving(pbx.app()) as pbx_url:
        settings = Settings(
            _env_file=None,
            data_dir=tmp_path / "data",
            hook_token=SecretStr(HOOK_TOKEN),
            nethunt_api_key=SecretStr(NETHUNT_KEY),
            nethunt_url=f"{fakes_url}/nethunt",
            finmap_api_key=SecretStr(FINMAP_KEY),
            finmap_url=f"{fakes_url}/finmap",
            google_token=SecretStr(GOOGLE_TOKEN),
            google_url=f"{fakes_url}/google",
            telegram_bot_token=SecretStr(TELEGRAM_TOKEN),
            telegram_chat_id=TELEGRAM_CHAT,
            telegram_url=f"{fakes_url}/telegram",
            pbx_url=pbx_url,
            pbx_password=SecretStr("test"),
            pbx_office_dir=pbx.office_dir,
            pbx_spool_dir=tmp_path / "pbx" / "calls",
            pbx_recordings_dir=tmp_path / "pbx" / "recordings",
        )
        office = Office(settings, company=company, now=clock, pace=Pace(sleep=clock.sleep))
        with serving(create_app(office, background=False)) as url:
            hook = http_hook(url, HOOK_TOKEN)
            world.nethunt.hook = world.finmap.hook = hook
            office.crm.refresh()
            yield Lab(office, world, pbx, clock, url)
        office.close()


@dataclass
class Desk:
    office: Office
    glpi: FakeGlpi
    telegram: FakeTelegram
    clock: Clock
    glpi_url: str

    def round(self) -> None:
        """What the two background threads do, with half a minute gone by."""
        self.clock.forward(seconds=30)
        self.office.desk.listen(0)
        self.office.work_once()
        self.office.worker.run_due()

    def write(self, login: str, text: str, **more: Any) -> None:
        self.telegram.write(login, text, **more)
        self.round()

    def said(self, login: str = TARAS) -> str:
        return self.telegram.chat(login).said[-1]

    def tickets(self) -> list[dict[str, object]]:
        return self.glpi.items("Ticket")

    def notes(self, ticket_id: int) -> list[tuple[str, str]]:
        names = {user["id"]: user["name"] for user in self.glpi.items("User")}
        return [
            (names[note["users_id"]], note["content"])
            for note in self.glpi.items("ITILFollowup")
            if note["items_id"] == ticket_id and not note["is_private"]
        ]

    def card(self, ticket_id: int) -> str:
        (note,) = [
            note["content"]
            for note in self.glpi.items("ITILFollowup")
            if note["items_id"] == ticket_id and note["is_private"]
        ]
        return str(note)

    def status(self, ticket_id: int) -> Status:
        return Status(next(t["status"] for t in self.glpi.items("Ticket") if t["id"] == ticket_id))


@pytest.fixture
def desk(lab: Lab) -> Iterator[Desk]:
    lab.clock.moment = datetime(2026, 12, 21, 10, 0, tzinfo=KYIV)
    fakes_url = lab.office.settings.telegram_url.removesuffix("/telegram")
    glpi_url = f"{fakes_url}/glpi"
    with_glpi = {
        "glpi_url": glpi_url,
        "glpi_password": SecretStr(GLPI_PASSWORD),
        "glpi_agent_password": SecretStr(AGENT_PASSWORD),
    }
    settings = lab.office.settings.model_copy(update=with_glpi)
    pace = Pace(sleep=lab.clock.sleep)
    office = Office(settings, company=lab.office.company, now=lab.clock, pace=pace)
    glpi = lab.world.glpi
    office.desk_setup.apply()
    for person in office.company.people:
        if person.mobile and person.login not in {NEWCOMER, IRYNA}:
            chat_id = lab.world.telegram.chat(person.login).id
            office.store.desk.link(chat_id, person.login, lab.clock())
    # The morning round is over, so its tasks do not take the first ticket numbers.
    office.store.notices.first_time(f"daily {office.today}", lab.clock())
    desk = Desk(office, glpi, lab.world.telegram, lab.clock, glpi_url)
    desk.round()
    yield desk
    office.close()
