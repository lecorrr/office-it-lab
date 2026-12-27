"""The same checks against the stand-ins, on every run, and against the real services.

`make live` runs the second half with the keys that `make live-keys` puts into .env.live. It creates
what company/nethunt.yaml and finance.yaml describe, and then two companies, a contact, two deals
and some incomes for «Перевірка інтеграції», which it deletes again. What was sent and received is
in out/live.log, without the keys.
"""

import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from officeit.adapters.http import Pace
from officeit.core.company import Company
from officeit.core.crm import describe_step
from officeit.fakes.world import FINMAP_KEY, NETHUNT_KEY, World, serving
from officeit.settings import Settings
from officeit.wiring import Office
from tests.conftest import ROOT
from tests.live.keys import KEYS, read_keys

BOTH = [pytest.param("stand-in"), pytest.param("real", marks=pytest.mark.live)]
LOG = ROOT / "out" / "live.log"
# What the documentation leaves open, and what turned out. Printed after the tests.
_FACTS: list[str] = []


class _Clock:
    """The stand-ins' time: the real one, which a wait moves on at once."""

    def __init__(self) -> None:
        self._ahead = timedelta()

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self._ahead

    def sleep(self, seconds: float) -> None:
        self._ahead += timedelta(seconds=seconds)


@dataclass
class Site:
    office: Office
    manager: str  # a user of the NetHunt workspace
    sleep: Callable[[float], None]
    facts: list[str] = field(default_factory=list)
    waits_s: list[float] = field(default_factory=list)  # for the services' limits

    def eventually[T](
        self, what: str, look: Callable[[], T], enough: Callable[[T], object] = bool
    ) -> T:
        """A service may need a moment before what was written can be found."""
        found, took_s = self.wait_for(look, enough)
        if took_s >= 2:
            self.facts.append(f"{what}: after {took_s:.0f} s")
        return found

    def wait_for[T](
        self, look: Callable[[], T], enough: Callable[[T], object] = bool
    ) -> tuple[T, float]:
        """What was found in the end, and the seconds it took without the waits for limits."""
        began, waited_s = self.office.now(), sum(self.waits_s)

        def took_s() -> float:
            return (self.office.now() - began).total_seconds() - (sum(self.waits_s) - waited_s)

        while not enough(found := look()) and took_s() < 60:
            self.sleep(1)
        return found, took_s()


@pytest.fixture(scope="session", params=BOTH)
def site(
    request: pytest.FixtureRequest, company: Company, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Site]:
    folder: Path = tmp_path_factory.mktemp("contract")
    if request.param == "real":
        yield from _real_site(company, folder)
        return
    clock = _Clock()
    world = World(company, clock)
    with serving(world.app()) as url:
        settings = Settings(
            _env_file=None,
            data_dir=folder,
            hook_token=SecretStr("contract"),
            nethunt_api_key=SecretStr(NETHUNT_KEY),
            nethunt_url=f"{url}/nethunt",
            finmap_api_key=SecretStr(FINMAP_KEY),
            finmap_url=f"{url}/finmap",
        )
        office = Office(settings, company=company, now=clock, pace=Pace(sleep=clock.sleep))
        yield Site(office, company.access.email("taras.melnyk"), clock.sleep)
        office.close()


@pytest.fixture(scope="session")
def office(site: Site) -> Office:
    return site.office


def _real_site(company: Company, folder: Path) -> Iterator[Site]:
    keys = read_keys()
    if not {"LIVE_MANAGER", "OFFICEIT_NETHUNT_API_KEY", "OFFICEIT_FINMAP_API_KEY"} <= keys.keys():
        pytest.exit("NetHunt and Finmap need their keys: run `make live-keys` first", returncode=2)
    settings = Settings(_env_file=KEYS, data_dir=folder, hook_token=SecretStr("contract"))
    waits_s: list[float] = []

    def sleep(seconds: float) -> None:
        waits_s.append(seconds)
        time.sleep(seconds)

    # NetHunt's trial allows 30 requests a minute, and here are a hundred.
    pace = Pace(pauses_s=(2.0, 30.0, 60.0), patience_s=90.0, sleep=sleep)
    office = Office(settings, company=company, pace=pace)
    LOG.parent.mkdir(exist_ok=True)
    LOG.write_text(f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC\n", encoding="utf-8")
    for api in (office._nethunt_api, office._finmap_api):
        api._client.event_hooks = {"response": [_write_down]}
    _set_up(office)
    _write_scenario(office, keys["LIVE_MANAGER"])
    yield Site(office, keys["LIVE_MANAGER"], time.sleep, _FACTS, waits_s)
    if waits_s:
        _FACTS.append(f"Limits on requests: {len(waits_s)} waits, {sum(waits_s):.0f} s in all")
    office.close()


def _set_up(office: Office) -> None:
    for _ in range(2):  # the second time only for what NetHunt has refused
        _FACTS.extend(
            describe_step(office.company.crm, step) + (f": {refusal}" if refusal else "")
            for step, refusal in office.crm.apply()
        )
    accounts = office.finmap.accounts()
    if not accounts:
        pytest.exit("Finmap has no account yet: create one there, with any name", returncode=2)
    if office.company.finance.account not in accounts:
        # The one from finance.yaml cannot be created through the API, and any will do here.
        finance = office.company.finance.model_copy(update={"account": accounts[0]})
        office.company = office.company.model_copy(update={"finance": finance})
    _FACTS.append(f"Finmap: рахунок «{office.company.finance.account}»")
    _FACTS.extend(f"Finmap: створити категорію «{label}»" for label in office.money.set_up())


def _write_scenario(office: Office, manager: str) -> None:
    """The website form for Make, ready to be imported for this workspace."""
    folder = office.crm.folder_ids()[office.company.crm.folders["contacts"].name]
    fields = office._nethunt_api.get(f"/folders/{folder}")["fields"]
    (title,) = [item["name"] for item in fields if item["id"] == "name"]
    _FACTS.append(f"NetHunt: a contact's name is in the field «{title}»")
    out = LOG.with_name("lead-form.json")
    options = ["--folder", folder, "--manager", manager, "--title", title, "--out", str(out)]
    subprocess.run([sys.executable, "makecom/build_scenario.py", *options], cwd=ROOT, check=True)
    _FACTS.append(f"Make: {out.relative_to(ROOT)} is the form's scenario for this workspace")


def _write_down(response: httpx.Response) -> None:
    request = response.request
    sent, got = request.content.decode(), response.read().decode(errors="replace")
    with LOG.open("a", encoding="utf-8") as log:
        log.write(
            f"\n{datetime.now(UTC):%H:%M:%S.%f} {request.method} {request.url}\n{sent}\n"
            f"-> {response.status_code}\n{got[:4000]}\n"
        )


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if not _FACTS:
        return
    terminalreporter.section("what the real services do")
    for fact in _FACTS:
        terminalreporter.write_line(fact)
    terminalreporter.write_line(f"Everything that was sent and received: {LOG.relative_to(ROOT)}")
