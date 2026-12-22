from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner, Result

from officeit import cli
from officeit.core.calls import Call, Direction
from officeit.core.company import Company
from officeit.fakes.hooks import http_hook
from officeit.fakes.pbx import FakePbx
from officeit.fakes.world import (
    EMAIL,
    FINMAP_KEY,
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


@dataclass
class Clock:
    moment: datetime

    def __call__(self) -> datetime:
        return self.moment

    def forward(self, **amount: float) -> None:
        self.moment += timedelta(**amount)


@dataclass
class Lab:
    """The program, its web service and the systems around it."""

    office: Office
    world: World
    pbx: FakePbx
    clock: Clock
    url: str
    slept: list[float]
    _calls: int = field(default=0)

    def work(self) -> None:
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
    monkeypatch.setattr(cli, "Office", lambda settings: Office(settings, now=clock))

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
    slept: list[float] = []
    with serving(world.app()) as fakes_url, serving(pbx.app()) as pbx_url:
        settings = Settings(
            _env_file=None,
            data_dir=tmp_path / "data",
            hook_token=SecretStr(HOOK_TOKEN),
            nethunt_email=EMAIL,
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
        office = Office(settings, company=company, now=clock, sleep=slept.append)
        with serving(create_app(office, background=False)) as url:
            hook = http_hook(url, HOOK_TOKEN)
            world.nethunt.hook = world.finmap.hook = hook
            office.crm.refresh()
            yield Lab(office, world, pbx, clock, url, slept)
        office.close()
