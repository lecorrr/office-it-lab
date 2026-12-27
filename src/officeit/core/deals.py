"""Deals in the CRM against money in Finmap: what to expect, and which deal a payment belongs to."""

import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from officeit.core.company import Company, Finance
from officeit.core.records import Record, day, money, text

ZERO = Decimal(0)
# The least that a planned income is dated ahead. Finmap counts income dated today as received, and
# does not say what becomes of a plan when its day comes. So the day never comes: every morning the
# plans are moved on, and one morning may be missed.
PLAN_AHEAD = timedelta(days=3)
# "Оплата зг. рахунку-фактури № АЛ-1042 від 12.12.2026": the number after a word for invoice.
_INVOICE_IN_COMMENT = re.compile(
    r"(?:рах(?:унок|унку|унком|\.)?|інвойс\w*|invoice|inv\.?|с/ф)[^\d]{0,24}?"
    r"([^\W\d_]{0,4}[-/ ]?\d{1,10})",
    re.IGNORECASE,
)
_PLAN_ID = re.compile(r"nethunt-(?P<deal>.+)-(?P<part>\d+)")


@dataclass(frozen=True)
class Deal:
    id: str
    title: str
    company: str
    service: str
    stage: str
    manager: str
    invoice: str
    due_on: date | None
    amount: Decimal | None
    paid: Decimal = ZERO  # what the integration has applied to it, not what the CRM field says

    @property
    def outstanding(self) -> Decimal:
        return max((self.amount or ZERO) - self.paid, ZERO)


def read_deal(company: Company, record: Record, paid: Decimal = ZERO) -> Deal:
    fields = {key: item.name for key, item in company.crm.folders["deals"].fields.items()}

    def value(key: str) -> str:
        return text(record.fields.get(fields[key]))

    return Deal(
        id=record.id,
        title=value("title"),
        company=value("company"),
        service=value("service"),
        stage=value("stage"),
        manager=value("manager"),
        invoice=value("invoice"),
        due_on=day(record.fields.get(fields["due_on"])),
        amount=money(record.fields.get(fields["amount"])),
        paid=paid,
    )


@dataclass(frozen=True)
class PlannedIncome:
    external_id: str
    amount: Decimal
    on: date
    category: str
    comment: str


def plan_id(deal_id: str, part: int) -> str:
    """Finmap's external id for a deal's planned income.

    Each plan that becomes a payment uses up its `part`, so what is still owed gets a plan of
    its own.
    """
    return f"nethunt-{deal_id}-{part}"


def deal_of_plan(external_id: str) -> str | None:
    found = _PLAN_ID.fullmatch(external_id)
    return found["deal"] if found else None


def part_of_plan(external_id: str) -> int:
    found = _PLAN_ID.fullmatch(external_id)
    return int(found["part"]) if found else 0


def missing_for_invoice(company: Company, deal: Deal) -> tuple[str, ...]:
    """Names of the fields a manager has to fill before the deal can be expected in Finmap."""
    empty = {
        "amount": deal.amount is None or deal.amount <= ZERO,
        "invoice": not deal.invoice,
        "due_on": deal.due_on is None,
    }
    return tuple(company.crm.field("deals", key) for key, lacking in empty.items() if lacking)


def planned_income(finance: Finance, deal: Deal, part: int, today: date) -> PlannedIncome | None:
    """The income to plan for an invoiced deal, or None when nothing is owed on it."""
    if deal.stage != finance.stages.invoiced or deal.due_on is None or not deal.outstanding:
        return None
    return PlannedIncome(
        external_id=plan_id(deal.id, part),
        amount=deal.outstanding,
        on=max(deal.due_on, today + PLAN_AHEAD),
        category=finance.categories.get(deal.service, finance.default_category),
        comment=f"Рахунок {deal.invoice} до {deal.due_on:%d.%m.%Y}, {deal.company}: {deal.title}",
    )


@dataclass(frozen=True)
class Payment:
    """Income that Finmap shows as received."""

    id: str
    amount: Decimal
    on: date
    comment: str = ""
    external_id: str = ""


@dataclass(frozen=True)
class Match:
    deal: Deal | None
    reason: str


def match_payment(payment: Payment, deals: Collection[Deal]) -> Match:
    """Find the one deal a payment belongs to. Anything short of certain is left to a person."""
    planned_for = deal_of_plan(payment.external_id)
    planned = [deal for deal in deals if deal.id == planned_for]
    if planned:
        return Match(planned[0], "підтверджено заплановану оплату")
    return _match_invoice(payment, deals) or _match_amount(payment, deals)


def _match_invoice(payment: Payment, deals: Collection[Deal]) -> Match | None:
    numbers = {_digits(number) for number in _INVOICE_IN_COMMENT.findall(payment.comment)} - {""}
    found = [deal for deal in deals if deal.invoice and _digits(deal.invoice) in numbers]
    if not found:
        return None
    if len(found) > 1:
        return Match(None, f"цей номер рахунку мають кілька угод: {_titles(found)}")
    if not found[0].outstanding:
        return Match(None, f"угоду «{found[0].title}» вже оплачено, можлива подвійна оплата")
    return Match(found[0], f"за номером рахунку {found[0].invoice}")


def _match_amount(payment: Payment, deals: Collection[Deal]) -> Match:
    same = [deal for deal in deals if deal.outstanding == payment.amount]
    named = [deal for deal in same if _mentions(payment.comment, deal.company)]
    if len(named) == 1:
        return Match(named[0], f"за назвою «{named[0].company}» і точною сумою")
    if same:
        return Match(None, f"збігається лише сума: {_titles(same)}")
    return Match(None, "жодна відкрита угода не підходить")


def _digits(number: str) -> str:
    return re.sub(r"\D", "", number).lstrip("0")


def _mentions(comment: str, company: str) -> bool:
    name = re.escape(company.casefold())
    return bool(company) and re.search(rf"(?<!\w){name}(?!\w)", comment.casefold()) is not None


def _titles(deals: Collection[Deal]) -> str:
    return ", ".join(f"«{deal.title}»" for deal in deals)
