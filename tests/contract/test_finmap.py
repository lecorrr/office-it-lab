"""What the integration relies on in Finmap."""

import secrets
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from officeit.adapters.finmap import LIST_DELAY, Finmap
from officeit.core.deals import PlannedIncome
from officeit.errors import ConfigError, ConflictError
from officeit.wiring import Office
from tests.contract.conftest import Site


@pytest.fixture(scope="module")
def finmap(office: Office) -> Finmap:
    return office.finmap


@pytest.fixture(scope="module")
def income(office: Office) -> PlannedIncome:
    return PlannedIncome(
        external_id=f"nethunt-contract{secrets.token_hex(4)}-1",
        amount=Decimal("12.34"),
        on=office.today + timedelta(days=3),
        category=office.company.finance.default_category,
        comment="Перевірка інтеграції, можна видалити",
    )


@pytest.fixture(scope="module")
def planned(office: Office, finmap: Finmap, income: PlannedIncome) -> Iterator[PlannedIncome]:
    finmap.plan_income(income, office.company.finance.account)
    yield income
    finmap.drop_income(income.external_id)


def _find(finmap: Finmap, external_id: str, *, approved: bool) -> list[dict[str, Any]]:
    body = {"types": ["income"], "approved": approved, "limit": 100, "desc": True}
    answer = finmap._api.write("POST", "/v2.2/operations/list", body, repeatable=True)
    return [item for item in answer["list"] if item.get("externalId") == external_id]


def test_money_dated_in_the_future_is_not_counted_as_received(
    finmap: Finmap, planned: PlannedIncome, site: Site
) -> None:
    (found,), _ = site.wait_for(lambda: _find(finmap, planned.external_id, approved=False))
    assert Decimal(str(found["sum"])) == Decimal("12.34")
    assert _find(finmap, planned.external_id, approved=True) == []
    assert finmap.received(str(found["operationId"])) is None


def test_the_list_is_late_by_less_than_the_program_allows(
    office: Office, finmap: Finmap, income: PlannedIncome, site: Site
) -> None:
    """All rounds use one external id, so this shows as well that it is free again afterwards."""
    account = office.company.finance.account
    own = replace(income, external_id=f"{income.external_id}1")

    def listed() -> list[dict[str, Any]]:
        return _find(finmap, own.external_id, approved=False)

    late_s = []
    for _ in range(3):
        assert finmap.plan_income(own, account)
        began = office.now()
        site.wait_for(listed)
        late_s.append((office.now() - began).total_seconds())
        assert finmap.drop_income(own.external_id)
        began = office.now()
        site.wait_for(listed, lambda items: not items)
        late_s.append((office.now() - began).total_seconds())
    site.facts.append(f"Finmap's list was up to {max(late_s):.1f} s late in {len(late_s)} changes")
    assert max(late_s) < LIST_DELAY.total_seconds()


def test_an_external_id_is_used_once(
    office: Office, finmap: Finmap, planned: PlannedIncome, site: Site
) -> None:
    with pytest.raises(ConflictError):
        finmap._api.write(
            "POST", "/v2.2/operations/income", {"amount": 1, "externalId": planned.external_id}
        )
    # Which is why planning the same income again changes it and does not double it.
    finmap.plan_income(replace(planned, amount=Decimal(20)), office.company.finance.account)
    (found,), _ = site.wait_for(
        lambda: _find(finmap, planned.external_id, approved=False),
        lambda items: [Decimal(str(item["sum"])) for item in items] == [Decimal(20)],
    )
    assert Decimal(str(found["sum"])) == Decimal(20)


def test_money_received_is_neither_changed_nor_deleted(
    office: Office, finmap: Finmap, income: PlannedIncome, site: Site
) -> None:
    account = office.company.finance.account
    yesterday = office.today - timedelta(days=1)
    received = replace(income, external_id=f"{income.external_id}0", on=yesterday)
    assert finmap.plan_income(received, account)  # dated in the past, so Finmap has it as received
    try:
        site.sleep(LIST_DELAY.total_seconds())
        later = replace(received, amount=Decimal(99), on=office.today + timedelta(days=9))
        assert not finmap.plan_income(later, account)
        assert not finmap.drop_income(received.external_id)
        (found,) = _find(finmap, received.external_id, approved=True)
        assert Decimal(str(found["sum"])) == Decimal("12.34")
    finally:
        path = f"/v2.2/operations/income/byExternalId/{received.external_id}"
        finmap._api.write("DELETE", path)


def test_dropping_what_is_not_there_is_fine(finmap: Finmap) -> None:
    assert not finmap.drop_income("nethunt-never-1")


def test_an_account_that_does_not_exist_is_named(finmap: Finmap, income: PlannedIncome) -> None:
    with pytest.raises(ConfigError, match="Finmap has no accounts entry «Скринька»"):
        finmap.plan_income(income, "Скринька")


def test_past_payments_can_be_listed(office: Office, finmap: Finmap) -> None:
    for payment in finmap.received_since(office.today - timedelta(days=30)):
        assert payment.id
        assert payment.amount >= 0
