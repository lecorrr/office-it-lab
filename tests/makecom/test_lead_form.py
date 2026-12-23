"""The website form in Make keeps the promises that tests/n8n checks on the same form in n8n."""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from officeit.adapters.nethunt import BASE_URL
from officeit.core.company import Company
from officeit.fakes.world import NETHUNT_KEY, World, serving
from tests.conftest import ROOT
from tests.makecom.scenario import Answer, Scenario

BLUEPRINT = json.loads((ROOT / "makecom" / "lead-form.blueprint.json").read_text(encoding="utf-8"))
CREATED = Answer(201, {"status": "created"})
KNOWN = Answer(200, {"status": "known"})


@dataclass
class Form:
    scenario: Scenario
    world: World

    def send(self, **lead: Any) -> Answer | None:
        return self.scenario.receive(lead)

    def contacts(self, phone: str) -> list[str]:
        records = self.world.nethunt.records.values()
        return [record.id for record in records if record.fields.get("Телефон") == phone]

    def comments_on(self, record_id: str) -> list[str]:
        comments = self.world.nethunt.comments
        return [item["text"] for item in comments if item["recordId"] == record_id]


@pytest.fixture
def form(company: Company) -> Iterator[Form]:
    world = World(company, lambda: datetime.now(UTC))
    world.populate()
    with (
        serving(world.app()) as url,
        httpx.Client(
            base_url=f"{url}/nethunt", headers={"Authorization": f"Bearer {NETHUNT_KEY}"}
        ) as client,
    ):
        yield Form(Scenario(BLUEPRINT, client, BASE_URL), world)


def modules(flow: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for module in flow:
        yield module
        yield from modules(module.get("onerror", []))
        for route in module.get("routes", []):
            yield from modules(route["flow"])


def test_a_new_client_becomes_a_contact_with_the_message_on_it(form: Form) -> None:
    assert form.send(name="Онисько Марта", phone="050 111 22 44", message="Автовоз") == CREATED
    (record_id,) = form.contacts("+380501112244")
    assert form.world.nethunt.fields_of(record_id) == {
        "Name": "Онисько Марта",
        "Телефон": "+380501112244",
        "Менеджер": "olena.kovalchuk@autolan.example",
        "Джерело": "Сайт",
    }
    assert form.comments_on(record_id) == ["Заявка з сайту: Автовоз"]
    assert form.scenario.runs == 6, "what one lead costs in Make"


def test_a_known_client_is_not_entered_twice(form: Form) -> None:
    assert form.send(name="Віктор", phone="+380670001102", message="Ще партія") == KNOWN
    (record_id,) = form.contacts("+380670001102")
    assert form.comments_on(record_id) == ["Заявка з сайту: Ще партія"]


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("0501112244", "+380501112244"),
        ("(050) 111-22-44", "+380501112244"),
        ("380501112244", "+380501112244"),
        ("+38 050 111.22.44", "+380501112244"),
        ("+48 123 456 789", "+48123456789"),
    ],
)
def test_a_phone_is_kept_in_one_form(form: Form, typed: str, kept: str) -> None:
    assert form.send(name="Марта", phone=typed) == CREATED
    assert len(form.contacts(kept)) == 1


@pytest.mark.parametrize(
    "lead",
    [
        {},
        {"name": "Марта"},
        {"name": "Марта", "phone": ""},
        {"name": "Марта", "phone": "12345"},
        {"name": "Марта", "phone": "80501112244"},
        {"name": "Марта", "phone": "050 111 22 44 дзвоніть"},
        {"name": " ", "phone": "0501112244"},
        {"name": '"\n"', "phone": "0501112244"},
        {"phone": "0501112244"},
    ],
)
def test_an_incomplete_lead_is_sent_back(form: Form, lead: dict[str, str]) -> None:
    before = len(form.world.nethunt.records)
    answer = form.send(**lead)
    assert answer is not None
    assert answer.status == 422
    assert "Вкажіть ім'я та телефон" in answer.body["errors"][0]
    assert len(form.world.nethunt.records) == before


def test_quotes_and_line_breaks_do_not_break_the_request(form: Form) -> None:
    message = 'ТОВ "Ромашка"\nшлях C:\\авто {{2.phone}} ' + "а" * 3000
    assert form.send(name='Марта "Мар"', phone="0501112244", message=message) == CREATED
    (record_id,) = form.contacts("+380501112244")
    assert form.world.nethunt.fields_of(record_id)["Name"] == "Марта  Мар"
    (comment,) = form.comments_on(record_id)
    assert comment.startswith("Заявка з сайту: ТОВ  Ромашка шлях C: авто {{2.phone}} ааа")
    assert len(comment) == len("Заявка з сайту: ") + 2000


def test_a_lead_without_a_message_says_so(form: Form) -> None:
    form.send(name="Марта", phone="0501112244")
    (record_id,) = form.contacts("+380501112244")
    assert form.comments_on(record_id) == ["Заявка з сайту: без повідомлення"]


def test_a_lead_sent_while_the_crm_is_down_is_entered_later(form: Form) -> None:
    client = form.scenario.client
    with httpx.Client(base_url="http://127.0.0.1:9/nethunt") as nobody:
        form.scenario.client = nobody
        form.send(name="Марта", phone="0501112244", message="Автовоз")
    form.scenario.client = client
    assert form.contacts("+380501112244") == []
    form.scenario.repeat()
    (record_id,) = form.contacts("+380501112244")
    assert form.comments_on(record_id) == ["Заявка з сайту: Автовоз"]
    assert form.scenario.incomplete == []


def test_a_repeat_after_a_lost_answer_makes_a_second_contact(form: Form) -> None:
    """The price of never losing a lead. `officeit crm audit` names both contacts."""
    form.world.nethunt.lose_next_answer = True
    form.send(name="Марта", phone="0501112244", message="Автовоз")
    form.scenario.repeat()
    first, second = form.contacts("+380501112244")
    assert form.comments_on(first) == []
    assert form.comments_on(second) == ["Заявка з сайту: Автовоз"]


def test_the_file_carries_no_key_and_numbers_its_modules_once() -> None:
    found = list(modules(BLUEPRINT["flow"]))
    numbers = [module["id"] for module in found]
    assert len(numbers) == len(set(numbers))
    requests = [module for module in found if module["module"].startswith("http:")]
    assert len(requests) == 4
    for request in requests:
        assert request["parameters"]["auth"] is None
        assert request["mapper"]["headers"] == []
