"""Runs the workflows in a real n8n, with the NetHunt node installed as a community package.

Needs N8N_BIN, the path of n8n's executable, and the node built (npm run build).
"""

import copy
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import httpx
import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

from officeit import cli
from officeit.core.company import Company
from officeit.fakes.world import (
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
SHIPPED_FORM = {"id": "LeadFormToCrm002", "path": "shipped-lead"}


@dataclass
class N8n:
    url: str
    world: World
    execute: Callable[[str], str]
    crash_during_a_wait: Callable[[], int]

    def send_lead(self, token: str = LEAD_TOKEN, form: str = "lead", **body: str) -> httpx.Response:
        return httpx.post(
            f"{self.url}/webhook/{form}", json=body, headers={"X-Lead-Token": token}, timeout=30
        )

    def contacts(self, phone: str) -> list[str]:
        records = self.world.nethunt.records.values()
        return [record.id for record in records if record.fields.get("Телефон") == phone]

    def comments_on(self, record_id: str) -> list[str]:
        comments = self.world.nethunt.comments
        return [item["text"] for item in comments if item["recordId"] == record_id]

    def asked_by(self, phone: str) -> list[str]:
        """The client's messages, over all the contacts with this phone."""
        return [text for record_id in self.contacts(phone) for text in self.comments_on(record_id)]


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
        credentials.write_text(_credentials(f"{fakes_url}/nethunt"))
        command("import:credentials", f"--input={credentials}")
        command("import:workflow", "--separate", f"--input={_workflows(folder)}")
        for key in ("LeadFormToCrm001", SHIPPED_FORM["id"], "NewDealsNotice01"):
            command("publish:workflow", f"--id={key}")
        url = f"http://127.0.0.1:{port}"
        with (folder / "n8n.log").open("w") as log:
            database = folder / ".n8n" / "database.sqlite"
            server = _Server([binary, "start"], environment, log, url, database)
            server.start()
            try:
                yield N8n(
                    url,
                    world,
                    execute=lambda key: command("execute", f"--id={key}"),
                    crash_during_a_wait=server.crash_during_a_wait,
                )
            finally:
                server.process.terminate()
                server.process.wait(timeout=30)


@dataclass
class _Server:
    command: list[str]
    environment: dict[str, str]
    log: TextIO
    url: str
    database: Path
    process: "subprocess.Popen[bytes]" = field(init=False)

    def start(self) -> None:
        self.process = subprocess.Popen(
            self.command,
            env=self.environment,
            stdout=self.log,
            stderr=self.log,
            start_new_session=True,  # so that a crash takes its helpers along
        )
        _until_ready(self.url, self.process)

    def crash_during_a_wait(self) -> int:
        """Kills n8n as a power cut would, and starts it again when the wait is over.

        Gives the minutes that the wait was meant to last.
        """
        _wait_until(self._stored_wait_min)
        minutes = self._stored_wait_min()
        os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait(timeout=30)
        now = "UPDATE execution_entity SET waitTill = datetime('now') WHERE status = 'waiting'"
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(now)
        self.start()
        return minutes

    def _stored_wait_min(self) -> int:
        query = """
            SELECT round((julianday(waitTill) - julianday('now')) * 24 * 60)
            FROM execution_entity WHERE status = 'waiting' AND waitTill > datetime('now')
        """
        with closing(sqlite3.connect(self.database, timeout=10)) as database:
            found = database.execute(query).fetchone()
        return int(found[0]) if found else 0


@contextmanager
def _integration(company: Company, folder: Path, fakes_url: str) -> Iterator[str]:
    """The program itself, for the workflow that asks it for a summary."""
    settings = Settings(
        _env_file=None,
        data_dir=folder / "data",
        hook_token=SecretStr(HOOK_TOKEN),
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
    """The repository's workflows, with new deals looked for every minute and the lead form twice:
    with waits of two seconds, and at an address of its own as it is shipped."""
    copies = folder / "workflows"
    shutil.copytree(ROOT / "n8n" / "workflows", copies)
    deals = json.loads((copies / "new-deals.json").read_text())
    _node(deals, "New deal")["parameters"]["pollTimes"] = {"item": [{"mode": "everyMinute"}]}
    (copies / "new-deals.json").write_text(json.dumps(deals))
    form = json.loads((copies / "lead-form.json").read_text())
    shipped = copy.deepcopy(form) | {"id": SHIPPED_FORM["id"]}
    _node(shipped, "Website form")["webhookId"] = SHIPPED_FORM["path"]
    _node(shipped, "Website form")["parameters"]["path"] = SHIPPED_FORM["path"]
    (copies / "shipped-form.json").write_text(json.dumps(shipped))
    _node(form, "Try again later")["parameters"].update(amount=2, unit="seconds")
    (copies / "lead-form.json").write_text(json.dumps(form))
    return copies


def _node(workflow: dict[str, Any], name: str) -> dict[str, Any]:
    found: dict[str, Any] = next(node for node in workflow["nodes"] if node["name"] == name)
    return found


def _install_node(folder: Path) -> None:
    """Copies the node to where n8n keeps community packages, as `make n8n` does."""
    assert (NODE / "dist").exists(), "build the node first: npm run build"
    target = folder / ".n8n" / "nodes" / "node_modules" / "n8n-nodes-nethunt"
    target.mkdir(parents=True)
    shutil.copytree(NODE / "dist", target / "dist")
    shutil.copy(NODE / "package.json", target)


def _credentials(nethunt_url: str) -> str:
    """What `officeit n8n-credentials` prints, as `make n8n` imports it."""
    environment = {
        "OFFICEIT_NETHUNT_API_KEY": NETHUNT_KEY,
        "OFFICEIT_NETHUNT_URL": nethunt_url,
        "OFFICEIT_LEAD_TOKEN": LEAD_TOKEN,
    }
    return CliRunner(env=environment).invoke(cli.app, ["n8n-credentials"]).output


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


def _wait_until(happened: Callable[[], object], within_s: float = 90) -> None:
    deadline = time.monotonic() + within_s
    while not happened():
        assert time.monotonic() < deadline, f"nothing within {within_s} seconds"
        time.sleep(0.2)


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


@pytest.mark.parametrize("phone", ["+380501112255", "+380670001103"], ids=["new", "known"])
def test_a_lead_that_nethunt_refuses_is_kept_and_entered_later(n8n: N8n, phone: str) -> None:
    n8n.world.nethunt.refuse("contacts", times=1)
    response = n8n.send_lead(name="Марта", phone=phone, message="Автовоз")
    assert (response.status_code, response.json()) == (202, {"status": "accepted"})
    _wait_until(lambda: n8n.asked_by(phone))
    assert n8n.asked_by(phone) == ["Заявка з сайту: Автовоз"]
    assert len(n8n.contacts(phone)) == 1


def test_a_contact_that_was_saved_without_an_answer_is_not_entered_twice(n8n: N8n) -> None:
    n8n.world.nethunt.lose_next_answer = True
    assert n8n.send_lead(name="Марта", phone="0501112266", message="Автовоз").status_code == 202
    _wait_until(lambda: n8n.asked_by("+380501112266"))
    assert n8n.asked_by("+380501112266") == ["Заявка з сайту: Автовоз"]
    assert len(n8n.contacts("+380501112266")) == 1


def test_a_lead_that_never_gets_in_is_handed_to_a_person_once(n8n: N8n) -> None:
    n8n.world.messages.clear()
    n8n.world.nethunt.refuse("contacts", times=1000)
    try:
        n8n.send_lead(name="Марта", phone="0501112277", message="Автовоз")
        _wait_until(lambda: n8n.world.messages)
        time.sleep(5)  # longer than the pause between two attempts
    finally:
        n8n.world.nethunt.refuse("contacts", times=0)
    (message,) = n8n.world.messages
    assert "не потрапила в NetHunt: Марта, +380501112277, Автовоз" in message
    assert n8n.contacts("+380501112277") == []


def test_a_lead_outlives_n8n_and_waits_longer_each_time(n8n: N8n) -> None:
    n8n.world.nethunt.refuse("contacts", times=3)
    lead = {"name": "Марта", "phone": "0501112288", "message": "Автовоз"}
    assert n8n.send_lead(form=SHIPPED_FORM["path"], **lead).status_code == 202
    assert [n8n.crash_during_a_wait() for _ in range(3)] == [2, 15, 60]
    _wait_until(lambda: n8n.asked_by("+380501112288"))
    assert n8n.asked_by("+380501112288") == ["Заявка з сайту: Автовоз"]
    assert len(n8n.contacts("+380501112288")) == 1


def test_the_administrator_gets_the_morning_summary(n8n: N8n) -> None:
    n8n.world.messages.clear()
    n8n.execute("MorningSummary01")
    (message,) = n8n.world.messages
    assert message.startswith("Стан на ")
    assert "Автовоз на березень (Вектор Авто): 94500.00 грн" in message


def test_the_sales_chat_hears_about_a_new_deal_once(n8n: N8n) -> None:
    n8n.world.messages.clear()
    n8n.world.nethunt.refuse("companies", times=1)  # the deal is read, and its company is not
    fields = {"Name": "Два кросовери", "Компанія": "Моторленд", "Послуга": "Доставка авто"}
    n8n.world.nethunt.add("deals", fields)
    deadline = time.monotonic() + 130  # two rounds of polling, to see that it is not repeated
    while time.monotonic() < deadline and len(n8n.world.messages) < 2:
        time.sleep(1)
    assert n8n.world.messages == ["Нова угода: Два кросовери (Моторленд)"]
