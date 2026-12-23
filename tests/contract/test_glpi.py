"""What the project takes for granted about GLPI, checked on the stand-in and on a real one.

The real one runs in the pipeline; to run it here: `make desk`, then `make test-desk`.
"""

import base64
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from officeit.adapters.glpi import Glpi, glpi_api
from officeit.core.company import Company
from officeit.core.computers import Os, review_computer
from officeit.core.tickets import NewTicket, Status, to_html
from officeit.errors import AuthError, NotFoundError, OutcomeUnknownError, RejectedError
from officeit.fakes.agents import Laptop, report
from officeit.fakes.world import AGENT_PASSWORD, GLPI_LOGIN, GLPI_PASSWORD, World, serving
from officeit.services.desk_setup import DeskSetup, answer_sla, solve_sla

TARAS = "taras.melnyk"
# One grey dot. The real GLPI breaks on anything that only pretends to be a picture.
PICTURE = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABsSFBcUERsXFhceHBsgKEIrKCUlKFE6PTBCYFVlZF9VXVtqeJmBanGQc1td"
    "hbWGkJ6jq62rZ4C8ybqmx5moq6T/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAABf/EABQQAQAAAAAAAAAA"
    "AAAAAAAAAAD/2gAIAQEAAD8AVf/Z"
)


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Server:
    url: str
    password: str
    agent_password: str


@pytest.fixture(scope="module", params=["stand-in", "real"])
def server(request: pytest.FixtureRequest, company: Company) -> Iterator[Server]:
    if request.param == "real":
        address = os.environ.get("GLPI_TEST_URL")
        if not address:
            pytest.skip("set GLPI_TEST_URL to run against a real GLPI")
        passwords = (os.environ[f"GLPI_TEST_{name}"] for name in ("PASSWORD", "AGENT_PASSWORD"))
        yield Server(address, *passwords)
        return
    with serving(World(company, _now).app()) as address:
        yield Server(f"{address}/glpi", GLPI_PASSWORD, AGENT_PASSWORD)


@pytest.fixture(scope="module")
def glpi(server: Server, company: Company) -> Iterator[Glpi]:
    api = glpi_api(server.url, GLPI_LOGIN, server.password)
    glpi = Glpi(api, company.telephony.schedule.zone, GLPI_LOGIN)
    DeskSetup(company, glpi).apply()
    taras = company.person(TARAS)
    glpi.put_user(taras.login, taras.name, taras.mobile or "")
    yield glpi
    api.close()


@pytest.fixture
def ticket(glpi: Glpi) -> int:
    return glpi.open_ticket(_request())


def _request(external_id: str | None = None) -> NewTicket:
    return NewTicket(
        title="Клієнт мене не чує",
        text="Клієнт мене не чує.\nГарнітура <нова> & дорога",
        topic="Телефонія",
        urgency=5,
        external_id=external_id or f"test-{uuid.uuid4()}",
        login=TARAS,
    )


def test_a_second_setup_changes_nothing(glpi: Glpi, company: Company) -> None:
    assert DeskSetup(company, glpi).plan() == []


@pytest.mark.parametrize("page", [1, 3])
def test_a_list_longer_than_a_page(
    glpi: Glpi, company: Company, monkeypatch: pytest.MonkeyPatch, page: int
) -> None:
    """A last page that is full has another one after it, which does not exist."""
    monkeypatch.setattr("officeit.adapters.glpi._PAGE", page)
    names = [item["name"] for item in glpi.all("ITILCategory")]
    assert len(names) == len(set(names))
    assert {topic.name for topic in company.support.topics.values()} <= set(names)


def test_its_clock_is_the_companys(glpi: Glpi) -> None:
    glpi.check_clock(_now())


def test_a_new_ticket(glpi: Glpi) -> None:
    request = _request()
    ticket = glpi.ticket(glpi.open_ticket(request))
    assert (ticket.title, ticket.topic) == (request.title, request.topic)
    assert (ticket.status, ticket.external_id) == (Status.NEW, request.external_id)
    assert abs(ticket.opened_at - _now()) < timedelta(minutes=1)
    assert glpi.requester(ticket.id) == TARAS
    (shown,) = glpi.all("Ticket", id=ticket.id)
    assert shown["users_id_recipient"] == TARAS, "the words are not signed as the integration's"


def test_a_repeated_request_finds_the_first_ticket(glpi: Glpi) -> None:
    request = _request()
    assert glpi.open_ticket(request) == glpi.open_ticket(request)
    longer = _request(f"{request.external_id}0")
    assert glpi.open_ticket(longer) != glpi.open_ticket(request)


def test_deadlines_are_in_working_time(glpi: Glpi, company: Company, ticket: int) -> None:
    level = company.support.levels["urgent"]
    slas = (glpi.id_of("SLA", name) for name in (answer_sla(level), solve_sla(level)))
    glpi.set_deadlines(ticket, *slas)
    found = glpi.ticket(ticket)
    schedule = company.telephony.schedule
    assert found.answer_by == schedule.add_working_minutes(found.opened_at, level.answer_min)
    assert found.solve_by == schedule.add_working_minutes(found.opened_at, level.solve_min)


def test_our_own_notes_do_not_count_as_an_answer(glpi: Glpi, ticket: int) -> None:
    glpi.add_note(ticket, "<p>картка</p>", private=True)
    glpi.add_note(ticket, to_html("ще <одне>\nдруге"), login=TARAS)
    glpi.attach(ticket, "екран.jpg", PICTURE)
    card, message = glpi.notes(ticket)
    assert (card.author, card.private, card.text) == (GLPI_LOGIN, True, "картка")
    assert (message.author, message.private, message.text) == (TARAS, False, "ще <одне>\nдруге")
    assert glpi.ticket(ticket).answered_at is None
    assert len(glpi.children("Ticket", ticket, "Document_Item")) == 1


def test_the_trash_is_as_good_as_closed(glpi: Glpi, ticket: int) -> None:
    glpi.remove("Ticket", ticket, for_good=False)
    assert glpi.ticket(ticket).status is Status.CLOSED
    recent = {
        found.id: found.status for found in glpi.changed_tickets(_now() - timedelta(minutes=1))
    }
    assert recent[ticket] is Status.CLOSED
    glpi.remove("Ticket", ticket)
    with pytest.raises(NotFoundError):
        glpi.ticket(ticket)


def test_a_picture_with_a_wrong_extension_is_refused(glpi: Glpi, ticket: int) -> None:
    with pytest.raises((RejectedError, OutcomeUnknownError)):  # GLPI 12 answers with a 500
        glpi.attach(ticket, "екран.png", PICTURE)
    glpi.attach(ticket, "Акт звірки.pdf", b"%PDF-1.4")
    assert len(glpi.children("Ticket", ticket, "Document_Item")) == 1


def test_solved_opened_again_and_closed(glpi: Glpi, ticket: int) -> None:
    glpi.solve(ticket, "Замінили гарнітуру")
    assert glpi.ticket(ticket).status is Status.SOLVED
    glpi.add_note(ticket, "не допомогло", login=TARAS, reopen=True)
    reopened = glpi.ticket(ticket)
    assert reopened.status.is_open
    assert reopened.solved_at is None
    glpi.solve(ticket, "Оновили драйвер")
    glpi.close_ticket(ticket)
    assert glpi.ticket(ticket).status is Status.CLOSED
    solution = glpi.solution(ticket)
    assert solution is not None
    assert (solution.author, solution.text) == (GLPI_LOGIN, "Оновили драйвер")


def test_only_what_changed_is_listed(glpi: Glpi) -> None:
    first, second = (glpi.open_ticket(_request()) for _ in range(2))
    changed_at = glpi.ticket(second).changed_at
    listed = [ticket.id for ticket in glpi.changed_tickets(changed_at)]
    assert second in listed
    assert glpi.changed_tickets(changed_at + timedelta(hours=1)) == []
    glpi.add_note(first, "нове", login=TARAS)
    assert first in [ticket.id for ticket in glpi.changed_tickets(changed_at)]


def test_ordinary_users(glpi: Glpi) -> None:
    login = "test.person"
    glpi.put_user(login, "Тест Тестенко", "+380670009998")
    glpi.put_user(login, "Тест Тестенко", "+380670009999")
    user = glpi.users()[login]
    assert (user.name, user.mobile, user.active) == ("Тест Тестенко", "+380670009999", True)
    assert user.is_ordinary
    glpi.switch_off(login)
    assert not glpi.users()[login].active
    glpi.put_user(login, "Тест Тестенко", "+380670009999")
    assert glpi.users()[login].active, "somebody who comes back is switched on again"
    assert not glpi.users()[GLPI_LOGIN].is_ordinary


def test_a_computer_reports_about_itself(glpi: Glpi, server: Server, company: Company) -> None:
    name = f"LT-{uuid.uuid4().hex[:6]}"
    laptop = Laptop(name, TARAS, build=22631, version="23H2", free_gb=4, encrypted=False,
                    antivirus_fresh=False, remote_id="348112014",
                    programs=("Google Chrome", "AnyDesk"))  # fmt: skip
    report(server.url, laptop, server.agent_password)
    report(server.url, laptop, server.agent_password)
    (computer,) = [computer for computer in glpi.computers() if computer.name == name]
    assert (computer.login, computer.os, computer.build) == (TARAS, Os.WINDOWS, 22631)
    assert computer.os_name == "Microsoft Windows 11 Pro 23H2"
    assert computer.remote_id == "348112014"
    assert review_computer(company.workstations, computer, _now(), phone=True) == (
        "диск не зашифровано",
        "антивірус давно не оновлювався",
        "застаріла Windows: збірка 22631, треба 26100",
        "мало місця на диску C: 4 ГБ з 475",
        "бракує програм: 7-Zip, Linphone, GLPI Agent, RustDesk",
        "заборонені програми: AnyDesk",
    )
    assert f"комп'ютер {name}" in glpi.equipment()[TARAS]


def test_a_report_without_the_agents_password_is_refused(server: Server) -> None:
    with pytest.raises(RuntimeError, match="did not take the inventory: 401"):
        report(server.url, Laptop("LT-000", TARAS), "wrong")


def test_what_is_missing_is_named(glpi: Glpi) -> None:
    with pytest.raises(NotFoundError, match="no ITILCategory named 'Такої немає'"):
        glpi.id_of("ITILCategory", "Такої немає")
    with pytest.raises(NotFoundError):
        glpi.ticket(99_999_999)


def test_a_forgotten_session_is_opened_again(glpi: Glpi) -> None:
    session = glpi._api._client.auth
    assert session is not None
    session._token = "forgotten"  # type: ignore[attr-defined]
    assert glpi.users()


def test_a_wrong_password_is_explained(server: Server, company: Company) -> None:
    api = glpi_api(server.url, GLPI_LOGIN, "wrong")
    glpi = Glpi(api, company.telephony.schedule.zone, GLPI_LOGIN)
    with pytest.raises(AuthError, match=f"cannot sign in as {GLPI_LOGIN}"):
        glpi.users()
    api.close()
