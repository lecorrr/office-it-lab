"""What the integration relies on in NetHunt."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from officeit.adapters.nethunt import NetHunt
from officeit.core.records import FieldValue, Record, day, money, texts
from officeit.errors import AuthError, NotFoundError, RejectedError
from officeit.wiring import Office

CONTACTS, DEALS = "Контакти", "Угоди"
JUST_NOW = timedelta(minutes=10)


@pytest.fixture(scope="module")
def nethunt(office: Office) -> NetHunt:
    return office.nethunt


@pytest.fixture(scope="module")
def owner(nethunt: NetHunt) -> str:
    return nethunt.whoami()


@pytest.fixture(scope="module")
def deal(nethunt: NetHunt, owner: str, office: Office) -> Iterator[Record]:
    fields: dict[str, FieldValue] = {
        "Name": "Перевірка інтеграції, можна видалити",
        "Компанія": "Перевірка",
        "Послуга": "Доставка авто",
        "Стадія": "Нова",
        "Сума": Decimal("1234.50"),
        "Менеджер": owner,
        "Оплатити до": "2026-12-31",
    }
    record = nethunt.create_record(DEALS, fields)
    yield record
    _delete(office, record.id)


@pytest.fixture(scope="module")
def contact(nethunt: NetHunt, owner: str, office: Office) -> Iterator[Record]:
    fields = {"Name": "Перевірка інтеграції", "Телефон": "+380440000199", "Менеджер": owner}
    record = nethunt.create_record(CONTACTS, fields)
    yield record
    _delete(office, record.id)


def _delete(office: Office, record_id: str) -> None:
    office.nethunt._api.write("POST", f"/actions/delete-record/{record_id}")


def test_the_workspace_matches_the_description(office: Office) -> None:
    assert [item for item in office.crm.check() if item.breaks] == []


def test_a_field_keeps_its_type(nethunt: NetHunt, deal: Record, owner: str) -> None:
    found = nethunt.record(DEALS, deal.id)
    assert found is not None
    assert money(found.fields["Сума"]) == Decimal("1234.50")
    assert day(found.fields["Оплатити до"], ZoneInfo("Europe/Kyiv")) == date(2026, 12, 31)
    assert texts(found.fields["Стадія"]) == ("Нова",)
    assert texts(found.fields["Менеджер"]) == (owner,)


def test_new_values_replace_the_old_ones(nethunt: NetHunt, deal: Record) -> None:
    nethunt.set_fields(deal.id, {"Стадія": "Оплачено", "Сплачено": Decimal("1234.50")})
    found = nethunt.record(DEALS, deal.id)
    assert found is not None
    assert texts(found.fields["Стадія"]) == ("Оплачено",)
    assert money(found.fields["Сплачено"]) == Decimal("1234.50")


def test_a_whole_folder_comes_in_one_request(nethunt: NetHunt, deal: Record) -> None:
    assert deal.id in {record.id for record in nethunt.all_records(DEALS)}


def test_a_contact_created_a_moment_ago_can_be_found(nethunt: NetHunt, contact: Record) -> None:
    recent = nethunt.created_since(CONTACTS, datetime.now(UTC) - JUST_NOW)
    found = [record for record in recent if record.id == contact.id]
    assert [texts(record.fields["Телефон"]) for record in found] == [("+380440000199",)]


def test_a_call_log_can_be_recognised_later(nethunt: NetHunt, contact: Record) -> None:
    started = datetime.now(UTC) - timedelta(minutes=2)
    log_id = nethunt.log_call(contact.id, "Перевірка [pbx contract.1]", started, seconds=61)
    logs = nethunt.call_logs_since(CONTACTS, datetime.now(UTC) - JUST_NOW)
    assert [(log.id, log.text) for log in logs if log.record_id == contact.id] == [
        (log_id, "Перевірка [pbx contract.1]")
    ]


def test_a_comment_is_accepted(nethunt: NetHunt, deal: Record) -> None:
    nethunt.comment(deal.id, "Перевірка інтеграції")


def test_a_record_that_does_not_exist(nethunt: NetHunt) -> None:
    assert nethunt.record(DEALS, "0" * 24) is None
    with pytest.raises((NotFoundError, RejectedError)):
        nethunt.comment("0" * 24, "x")


def test_a_field_that_does_not_exist_is_refused(nethunt: NetHunt) -> None:
    with pytest.raises(RejectedError):
        nethunt.create_record(DEALS, {"Name": "x", "Такого поля немає": "x"})


def test_a_wrong_key_is_refused(office: Office) -> None:
    from officeit.adapters.http import Unlimited
    from officeit.adapters.nethunt import nethunt_api

    api = nethunt_api("nobody@example.com", "wrong", office.settings.nethunt_url, Unlimited())
    with pytest.raises(AuthError):
        NetHunt(api, "Europe/Kyiv").whoami()
    api.close()
