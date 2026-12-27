"""One invoice from beginning to end, through NetHunt and Finmap: the reason for it all."""

import secrets
from collections.abc import Iterator
from decimal import Decimal

import pytest

from officeit.core.deals import plan_id
from officeit.core.records import FieldValue, money, text
from officeit.wiring import Office
from tests.contract.conftest import Site

COMPANIES, DEALS = "Компанії", "Угоди"
AMOUNT = Decimal("1250.50")


@pytest.fixture
def invoiced(site: Site) -> Iterator[str]:
    """A deal in the stage «Рахунок виставлено», of a company that is made for it."""
    nethunt, today = site.office.nethunt, site.office.today
    name = f"Перевірка інтеграції {secrets.token_hex(3)}"
    customer: dict[str, FieldValue] = {
        "Name": name, "ЄДРПОУ": "00000000", "Тип": "СТО", "Менеджер": site.manager,
    }  # fmt: skip
    company_id = nethunt.create_record(COMPANIES, customer).id
    site.eventually(
        "NetHunt finds a new company by its name", lambda: nethunt.find(COMPANIES, "Name", name)
    )
    deal: dict[str, FieldValue] = {
        "Name": "Перевірка інтеграції, рахунок",
        "Компанія": name,
        "Послуга": "Доставка авто",
        "Стадія": "Рахунок виставлено",
        "Сума": AMOUNT,
        "Менеджер": site.manager,
        "Номер рахунку": f"П-{secrets.token_hex(3)}",
        "Оплатити до": today.replace(year=today.year + 1).isoformat(),
    }
    assert site.office.crm.look_for_changes(site.office.now()) >= 0  # from here on
    deal_id = nethunt.create_record(DEALS, deal).id
    yield deal_id
    path = f"/v2.2/operations/income/byExternalId/{plan_id(deal_id, 1)}"
    site.office.finmap._api.write("DELETE", path)
    nethunt.delete_record(DEALS, deal_id)
    nethunt.delete_record(COMPANIES, company_id)


def _incomes(office: Office, deal_id: str, *, received: bool) -> list[Decimal]:
    """What Finmap has for the deal."""
    found = office.finmap._incomes({"approved": received})
    return [
        Decimal(str(item["sum"])) for item in found if item.get("externalId") == plan_id(deal_id, 1)
    ]


def test_an_invoice_is_expected_in_finmap_and_then_paid_in_nethunt(
    site: Site, invoiced: str
) -> None:
    office = site.office
    site.eventually(
        "a new deal reaches the integration by itself",
        lambda: office.crm.look_for_changes(office.now()),
        lambda _: office.store.jobs.waiting() > 0,
    )
    assert office.worker.run_due() >= 1
    assert office.store.jobs.failed() == []
    assert site.eventually(
        "Finmap lists the income that is expected",
        lambda: _incomes(office, invoiced, received=False),
    ) == [AMOUNT]

    # The accountant confirms the income: the money came today.
    path = f"/v2.2/operations/income/byExternalId/{plan_id(invoiced, 1)}"
    today_ms = round(office.now().timestamp() * 1000) - 60_000
    office.finmap._api.write("PATCH", path, {"date": today_ms}, repeatable=True)
    assert site.eventually(
        "Finmap counts a confirmed income as received",
        lambda: _incomes(office, invoiced, received=True),
    ) == [AMOUNT]
    assert _incomes(office, invoiced, received=False) == []

    office.money.reconcile(office.today)
    deal = office.nethunt.record(DEALS, invoiced)
    assert deal is not None
    assert text(deal.fields["Стадія"]) == "Оплачено"
    assert money(deal.fields["Сплачено"]) == AMOUNT
    assert deal.fields["Дата оплати"] == office.today.isoformat()
