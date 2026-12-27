"""What the integration relies on in NetHunt."""

import secrets
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from officeit.adapters.http import Unlimited
from officeit.adapters.nethunt import Change, NetHunt, nethunt_api
from officeit.core.phones import to_e164
from officeit.core.records import FieldValue, Record, day, money, text
from officeit.errors import AuthError, NotFoundError, RejectedError, RemoteError
from officeit.wiring import Office
from tests.contract.conftest import Site

COMPANIES, CONTACTS, DEALS = "Компанії", "Контакти", "Угоди"
PHONE = "+380440000199"  # a landline number that nobody has

type Create = Callable[[str, dict[str, FieldValue]], Record]


@pytest.fixture(scope="module")
def nethunt(office: Office) -> NetHunt:
    return office.nethunt


@pytest.fixture(scope="module")
def create(nethunt: NetHunt) -> Iterator[Create]:
    """Creates records, and deletes them again after the last test."""
    made: list[tuple[str, str]] = []

    def create(folder: str, fields: dict[str, FieldValue]) -> Record:
        record = nethunt.create_record(folder, fields)
        made.append((folder, record.id))
        return record

    yield create
    for folder, record_id in reversed(made):
        nethunt.delete_record(folder, record_id)


@pytest.fixture(scope="module")
def customer(create: Create, site: Site) -> Record:
    """A company with a name of its own, so that a run that broke off does not disturb the next."""
    return create(
        COMPANIES,
        {
            "Name": f"Перевірка інтеграції {secrets.token_hex(3)}",
            "ЄДРПОУ": "00000000",
            "Тип": "Автопарк",
            "Менеджер": site.manager,
        },
    )


@pytest.fixture(scope="module")
def contact(create: Create, customer: Record, site: Site) -> Record:
    name = text(customer.fields["Name"])
    site.eventually(
        "NetHunt finds a new company by its name",
        lambda: site.office.nethunt.find(COMPANIES, "Name", name),
    )
    return create(
        CONTACTS,
        {
            "Name": "Перевірка інтеграції",
            "Телефон": PHONE,
            "Email": "nobody@example.com",
            "Компанія": name,
            "Менеджер": site.manager,
            "Джерело": "Сайт",
        },
    )


@pytest.fixture(scope="module")
def deal(create: Create, customer: Record, contact: Record, site: Site) -> Record:
    assert contact.id
    return create(
        DEALS,
        {
            "Name": "Перевірка інтеграції",
            "Компанія": text(customer.fields["Name"]),
            "Послуга": "Доставка авто",
            "Стадія": "Нова",
            "Сума": Decimal("1234.50"),
            "Менеджер": site.manager,
            "Оплатити до": "2026-12-31",
        },
    )


def test_the_workspace_matches_the_description(office: Office) -> None:
    assert [item for item in office.crm.check() if item.breaks] == []
    assert office.crm.plan() == ()


def test_values_come_back_as_they_were_sent(
    nethunt: NetHunt, customer: Record, contact: Record, deal: Record, site: Site
) -> None:
    person = nethunt.record(CONTACTS, contact.id)
    found = nethunt.record(DEALS, deal.id)
    assert person is not None
    assert found is not None
    values = {name: text(value) for name, value in person.fields.items()}
    assert to_e164(values["Телефон"]) == PHONE
    assert values["Менеджер"].lower() == site.manager.lower()
    assert (values["Name"], values["Email"], values["Компанія"], values["Джерело"]) == (
        "Перевірка інтеграції",
        "nobody@example.com",
        customer.fields["Name"],
        "Сайт",
    )
    assert text(found.fields["Компанія"]) == customer.fields["Name"]
    assert text(found.fields["Стадія"]) == "Нова"
    assert day(found.fields["Оплатити до"]) == date(2026, 12, 31)
    assert money(found.fields["Сума"]) == Decimal("1234.50")


def test_new_values_replace_the_old_ones_and_leave_the_others(
    nethunt: NetHunt, deal: Record
) -> None:
    paid: dict[str, FieldValue] = {"Стадія": "Оплачено", "Сплачено": Decimal("1234.50")}
    nethunt.set_fields(DEALS, deal.id, {**paid, "Оплатити до": None})
    found = nethunt.record(DEALS, deal.id)
    assert found is not None
    assert text(found.fields["Стадія"]) == "Оплачено"
    assert money(found.fields["Сплачено"]) == Decimal("1234.50")
    assert "Оплатити до" not in found.fields
    assert text(found.fields["Послуга"]) == "Доставка авто"


def test_a_whole_folder_can_be_copied(nethunt: NetHunt, deal: Record, site: Site) -> None:
    found = site.eventually(
        "NetHunt lists a new deal",
        lambda: {record.id for record in nethunt.all_records(DEALS)},
        lambda ids: deal.id in ids,
    )
    assert deal.id in found


def test_a_contact_is_found_by_its_number(nethunt: NetHunt, contact: Record, site: Site) -> None:
    found = site.eventually(
        "NetHunt finds a new contact by its number",
        lambda: [record.id for record in nethunt.find(CONTACTS, "Телефон", PHONE)],
    )
    assert contact.id in found
    for written in ("+380 44 000 01 99", "044 000 01 99", "440000199"):
        ids = {record.id for record in nethunt.find(CONTACTS, "Телефон", written)}
        site.facts.append(f"NetHunt {'finds' if contact.id in ids else 'misses'} it by {written!r}")


def test_what_was_changed_can_be_asked_for(
    nethunt: NetHunt, contact: Record, deal: Record, site: Site
) -> None:
    now = datetime.now(UTC)
    since_ms = round((now - timedelta(minutes=10)).timestamp() * 1000)

    def changed(folder: str) -> list[Change]:
        return nethunt.changed_since(folder, since_ms)

    found = site.eventually(
        "NetHunt reports a new contact as changed",
        lambda: changed(CONTACTS),
        lambda changes: contact.id in {change.record.id for change in changes},
    )
    assert contact.id in {change.record.id for change in found}
    before = max(change.at_ms for change in changed(DEALS) if change.record.id == deal.id)
    nethunt.set_fields(DEALS, deal.id, {"Номер рахунку": "0001"})
    after = site.eventually(
        "NetHunt reports a changed deal",
        lambda: max(change.at_ms for change in changed(DEALS) if change.record.id == deal.id),
        lambda at_ms: at_ms > before,
    )
    assert after >= before
    assert changed(DEALS) == sorted(changed(DEALS), key=lambda change: change.at_ms)


@pytest.mark.parametrize("what", ["a comment", "a call"])
def test_whether_a_note_is_a_change(nethunt: NetHunt, deal: Record, site: Site, what: str) -> None:
    """Either is fine: a record that comes up again is read again. This is for the record."""
    now = datetime.now(UTC)
    since_ms = round((now - timedelta(minutes=10)).timestamp() * 1000)

    def changed_at() -> int:
        changes = nethunt.changed_since(DEALS, since_ms)
        return max(change.at_ms for change in changes if change.record.id == deal.id)

    before = changed_at()
    if what == "a comment":
        nethunt.comment(DEALS, deal.id, "Перевірка інтеграції: коментар")
    else:
        nethunt.log_call(DEALS, deal.id, "Перевірка інтеграції: дзвінок", now, seconds=1)
    counts = "counts" if changed_at() > before else "does not count"
    site.facts.append(f"NetHunt {counts} {what} as a change")


def test_a_call_can_be_recognised_later(nethunt: NetHunt, contact: Record, site: Site) -> None:
    started = datetime.now(UTC) - timedelta(minutes=2)
    written = "Перевірка інтеграції: дзвінок [pbx contract.1]"
    log_id = nethunt.log_call(CONTACTS, contact.id, written, started, seconds=61)

    def logs(since: datetime) -> list[tuple[str, str]]:
        return [(log.id, log.text) for log in nethunt.call_logs(CONTACTS, contact.id, since)]

    found = site.eventually(
        "NetHunt shows a new call", lambda: logs(started - timedelta(minutes=5))
    )
    assert found == [(log_id, written)]
    assert logs(started + timedelta(minutes=1)) == []


def test_what_does_not_exist_is_not_found(nethunt: NetHunt) -> None:
    assert nethunt.record(DEALS, "0" * 24) is None
    with pytest.raises(NotFoundError):
        nethunt.comment(DEALS, "0" * 24, "x")


@pytest.mark.parametrize(
    "fields",
    [
        {"Такого поля немає": "x"},
        {"Сума": "багато"},
        {"Послуга": None},  # which a deal has to have
    ],
)
def test_a_wrong_deal_is_refused(
    create: Create, customer: Record, site: Site, fields: dict[str, FieldValue]
) -> None:
    right: dict[str, FieldValue] = {
        "Name": "Перевірка інтеграції, хибна угода",
        "Компанія": text(customer.fields["Name"]),
        "Послуга": "Доставка авто",
        "Стадія": "Нова",
        "Менеджер": site.manager,
    }
    with pytest.raises(RejectedError):
        create(DEALS, right | fields)


@pytest.mark.parametrize(
    ("what", "field", "value"),
    [
        ("an option that is not in the list", "Джерело", "Газета"),
        ("a manager who is not a user of the workspace", "Менеджер", "nobody@example.com"),
    ],
)
def test_what_is_not_documented(
    nethunt: NetHunt, contact: Record, site: Site, what: str, field: str, value: str
) -> None:
    """Either answer is fine for the integration. This is for the record."""
    before = contact.fields[field]
    try:
        nethunt.set_fields(CONTACTS, contact.id, {field: value})
    except RemoteError as error:
        site.facts.append(f"NetHunt refuses {what}: {error}")
    else:
        found = nethunt.record(CONTACTS, contact.id)
        assert found is not None
        site.facts.append(f"NetHunt accepts {what} and keeps {found.fields.get(field)!r}")
        nethunt.set_fields(CONTACTS, contact.id, {field: before})


def test_a_wrong_token_is_refused(office: Office) -> None:
    api = nethunt_api("nh_live_wrong", office.settings.nethunt_url, Unlimited())
    with pytest.raises(AuthError):
        NetHunt(api, office.company.crm).folders()
    api.close()
