"""Runs the workflows in a real n8n, with the NetHunt node installed as a community package.

Needs N8N_BIN, the path of n8n's executable, and the node built (npm run build).
"""

import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from officeit.core.company import Company
from officeit.fakes.world import (
    EMAIL,
    FINMAP_KEY,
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

pytestmark = pytest.mark.n8n

LEAD_TOKEN = "test-lead-token"
HOOK_TOKEN = "test-hook-token"
NODE = ROOT / "n8n" / "nodes-nethunt"


@dataclass
class N8n:
    url: str
    world: World
    execute: Callable[[str], str]

    def send_lead(self, token: str = LEAD_TOKEN, **body: str) -> httpx.Response:
        return httpx.post(
            f"{self.url}/webhook/lead", json=body, headers={"X-Lead-Token": token}, timeout=30
        )

    def contacts(self, phone: str) -> list[str]:
        records = self.world.nethunt.records.values()
        return [record.id for record in records if record.fields.get("Телефон") == phone]

    def comments_on(self, record_id: str) -> list[str]:
        comments = self.world.nethunt.comments
        return [item["text"] for item in comments if item["recordId"] == record_id]


@pytest.fixture(scope="module")
def n8n(company: Company, tmp_path_factory: pytest.TempPathFactory) -> Iterator[N8n]:
    binary = os.environ.get("N8N_BIN", "")
    if not binary:
        if os.environ.get("CI"):
            pytest.fail("N8N_BIN is not set in the pipeline")
        pytest.skip("set N8N_BIN to run the workflows in n8n")
    folder = tmp_path_factory.mktemp("n8n")
    _install_node(folder)
    world = World(company, lambda: datetime.now(UTC))
    world.populate()
    with serving(world.app()) as fakes_url, _integration(company, folder, fakes_url) as app_url:
        port = _free_port()
        environment = {
            **os.environ,
            "N8N_USER_FOLDER": str(folder),
            "N8N_LISTEN_ADDRESS": "127.0.0.1",
            "N8N_PORT": str(port),
            "N8N_ENCRYPTION_KEY": "test",
            "N8N_DIAGNOSTICS_ENABLED": "false",
            "N8N_VERSION_NOTIFICATIONS_ENABLED": "false",
            "N8N_TEMPLATES_ENABLED": "false",
            "N8N_BLOCK_ENV_ACCESS_IN_NODE": "false",
            "N8N_RUNNERS_BROKER_PORT": str(_free_port()),
            "OFFICEIT_URL": app_url,
            "OFFICEIT_HOOK_TOKEN": HOOK_TOKEN,
            "OFFICEIT_TELEGRAM_URL": f"{fakes_url}/telegram",
            "OFFICEIT_TELEGRAM_BOT_TOKEN": TELEGRAM_TOKEN,
            "OFFICEIT_TELEGRAM_CHAT_ID": TELEGRAM_CHAT,
        }

        def command(*arguments: str) -> str:
            # A port of its own, since the server may be running beside it.
            own = {**environment, "N8N_RUNNERS_BROKER_PORT": str(_free_port())}
            done = subprocess.run(
                [binary, *arguments],
                env=own,
                capture_output=True,
                text=True,
                timeout=240,
                check=False,
            )
            assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
            return done.stdout

        credentials = folder / "credentials.json"
        credentials.write_text(json.dumps(_credentials(f"{fakes_url}/nethunt")))
        command("import:credentials", f"--input={credentials}")
        command("import:workflow", "--separate", f"--input={_workflows(folder)}")
        for key in ("LeadFormToCrm001", "NewDealsNotice01"):
            command("publish:workflow", f"--id={key}")
        log = (folder / "n8n.log").open("w")
        process = subprocess.Popen([binary, "start"], env=environment, stdout=log, stderr=log)
        try:
            url = f"http://127.0.0.1:{port}"
            _until_ready(url, process)
            yield N8n(url, world, lambda key: command("execute", f"--id={key}"))
        finally:
            process.terminate()
            process.wait(timeout=30)
            log.close()


@contextmanager
def _integration(company: Company, folder: Path, fakes_url: str) -> Iterator[str]:
    """The program itself, for the workflow that asks it for a summary."""
    settings = Settings(
        _env_file=None,
        data_dir=folder / "data",
        hook_token=SecretStr(HOOK_TOKEN),
        nethunt_email=EMAIL,
        nethunt_api_key=SecretStr(NETHUNT_KEY),
        nethunt_url=f"{fakes_url}/nethunt",
        finmap_api_key=SecretStr(FINMAP_KEY),
        finmap_url=f"{fakes_url}/finmap",
    )
    office = Office(settings, company=company)
    office.crm.refresh()
    try:
        with serving(create_app(office, background=False)) as url:
            yield url
    finally:
        office.close()


def _workflows(folder: Path) -> Path:
    """The repository's workflows, except that new deals are looked for every minute."""
    copies = folder / "workflows"
    shutil.copytree(ROOT / "n8n" / "workflows", copies)
    path = copies / "new-deals.json"
    workflow = json.loads(path.read_text())
    trigger = next(node for node in workflow["nodes"] if node["name"] == "New deal")
    trigger["parameters"]["pollTimes"] = {"item": [{"mode": "everyMinute"}]}
    path.write_text(json.dumps(workflow))
    return copies


def _install_node(folder: Path) -> None:
    """Where n8n keeps community packages, laid out as npm would."""
    assert (NODE / "dist").exists(), "build the node first: npm run build"
    target = folder / ".n8n" / "nodes" / "node_modules" / "n8n-nodes-nethunt"
    target.mkdir(parents=True)
    shutil.copytree(NODE / "dist", target / "dist")
    shutil.copy(NODE / "package.json", target)
    listed = {
        "name": "installed-nodes",
        "private": True,
        "dependencies": {"n8n-nodes-nethunt": "*"},
    }
    (folder / ".n8n" / "nodes" / "package.json").write_text(json.dumps(listed))


def _credentials(nethunt_url: str) -> list[dict[str, object]]:
    nethunt = {"email": EMAIL, "apiKey": NETHUNT_KEY, "baseUrl": nethunt_url}
    header = {"name": "X-Lead-Token", "value": LEAD_TOKEN}
    return [
        {"id": "NetHuntCredent01", "name": "NetHunt", "type": "netHuntApi", "data": nethunt},
        {"id": "LeadFormToken001", "name": "Lead", "type": "httpHeaderAuth", "data": header},
    ]


def _until_ready(url: str, process: "subprocess.Popen[bytes]") -> None:
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        assert process.poll() is None, "n8n stopped while starting"
        try:
            # The webhook answers 403 without its token as soon as the workflow is active.
            if httpx.post(f"{url}/webhook/lead", timeout=5).status_code == 403:
                return
        except httpx.TransportError:
            pass
        time.sleep(1)
    raise AssertionError("n8n did not start")


def _free_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_a_new_client_from_the_website_becomes_a_contact(n8n: N8n) -> None:
    lead = {"name": "Онисько Марта", "phone": "050 111 22 44", "message": "Потрібен автовоз"}
    response = n8n.send_lead(**lead)
    assert (response.status_code, response.json()) == (201, {"status": "created"})
    (record_id,) = n8n.contacts("+380501112244")
    assert n8n.world.nethunt.fields_of(record_id) == {
        "Name": "Онисько Марта",
        "Телефон": "+380501112244",
        "Менеджер": "olena.kovalchuk@autolan.example",
        "Джерело": "Сайт",
    }
    assert n8n.comments_on(record_id) == ["Заявка з сайту: Потрібен автовоз"]


def test_a_known_client_is_not_entered_twice(n8n: N8n) -> None:
    lead = {"name": "Віктор", "phone": "+380670001102", "message": "Ще одна партія"}
    response = n8n.send_lead(**lead)
    assert (response.status_code, response.json()) == (200, {"status": "known"})
    (record_id,) = n8n.contacts("+380670001102")
    assert n8n.comments_on(record_id) == ["Заявка з сайту: Ще одна партія"]


def test_an_incomplete_lead_is_sent_back_with_reasons(n8n: N8n) -> None:
    before = len(n8n.world.nethunt.records)
    response = n8n.send_lead(name=" ", phone="12345")
    assert response.status_code == 422
    assert len(response.json()["errors"]) == 2
    assert len(n8n.world.nethunt.records) == before


def test_a_lead_without_the_token_is_refused(n8n: N8n) -> None:
    assert n8n.send_lead(token="wrong", name="x", phone="0501112244").status_code == 403


def test_the_administrator_gets_the_morning_summary(n8n: N8n) -> None:
    n8n.world.messages.clear()
    n8n.execute("MorningSummary01")
    (message,) = n8n.world.messages
    assert message.startswith("Стан на ")
    assert "Автовоз на березень (Вектор Авто): 94500.00 грн" in message


def test_the_sales_chat_hears_about_a_new_deal_once(n8n: N8n) -> None:
    n8n.world.messages.clear()
    fields = {"Name": "Два кросовери", "Компанія": "Моторленд", "Послуга": "Доставка авто"}
    n8n.world.nethunt.add("deals", fields)
    deadline = time.monotonic() + 130  # two rounds of polling, to see that it is not repeated
    while time.monotonic() < deadline and len(n8n.world.messages) < 2:
        time.sleep(1)
    assert n8n.world.messages == ["Нова угода: Два кросовери (Моторленд)"]
