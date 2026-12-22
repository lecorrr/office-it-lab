"""Deals and money: what Finmap should expect, and what has arrived."""

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from officeit.adapters.finmap import Finmap
from officeit.adapters.nethunt import NetHunt
from officeit.adapters.telegram import Notifier
from officeit.core.company import Company
from officeit.core.deals import (
    Deal,
    Payment,
    deal_of_plan,
    match_payment,
    missing_for_invoice,
    planned_income,
    read_deal,
)
from officeit.core.records import FieldValue, text
from officeit.errors import NotFoundError
from officeit.services.crm import CrmService
from officeit.store import AppliedPayment, Plan, Store

log = logging.getLogger(__name__)

DEAL_JOB = "deal"
PAYMENT_JOB = "payment"
# How far back the nightly check looks for payments whose webhook never arrived.
_RECONCILE_DAYS = 45


class MoneyService:
    def __init__(
        self,
        company: Company,
        store: Store,
        nethunt: NetHunt,
        finmap: Finmap,
        crm: CrmService,
        notifier: Notifier,
        *,
        now: Callable[[], datetime],
    ) -> None:
        self._company = company
        self._finance = company.finance
        self._store = store
        self._nethunt = nethunt
        self._finmap = finmap
        self._crm = crm
        self._notifier = notifier
        self._now = now
        self._zone = ZoneInfo(company.crm.time_zone)

    def deal_changed(self, record_id: str) -> None:
        """Read the deal again and bring its planned income in Finmap up to date."""
        record = self._crm.refresh_record("deals", record_id)
        if record is None:
            self._drop_plan(record_id)
            return
        self._plan(self._deal(record_id))

    def payment_changed(self, operation_id: str) -> None:
        """An operation was created, edited or deleted in Finmap. Read what it is now."""
        payment = self._finmap.received(operation_id)
        if payment is None:
            self._forget(operation_id)
        else:
            self._apply(payment)

    def assign(self, payment_id: str, deal_id: str, actor: str) -> Deal:
        """A person says which deal a payment belongs to."""
        known = self._store.money.payment(payment_id)
        if known is None:
            raise NotFoundError(f"payment {payment_id} is not known")
        deal = self._deal(deal_id)
        previous = known.deal_id
        self._store.money.save_payment(known.payment, deal_id, f"призначено вручну ({actor})")
        self._store.access.withdraw_task(_review_key(payment_id), self._now())
        self._store.access.record(
            actor, "призначено оплату", f"{payment_id} → {deal.title}", self._now()
        )
        if previous and previous != deal_id:
            self._settle(previous)
        self._settle(deal_id)
        return self._deal(deal_id)

    def reconcile(self, today: date) -> int:
        """Catch up on webhooks that never came. Returns the payments that had to be corrected."""
        since = today - timedelta(days=_RECONCILE_DAYS)
        corrected = 0
        for payment in self._finmap.received_since(since):
            known = self._store.money.payment(payment.id)
            if known is None or known.deal_id is None or known.payment.amount != payment.amount:
                corrected += self._apply(payment) or known is None
        for record in self._store.crm.all("deals"):
            deal = self._deal(record.id)
            if deal.stage == self._finance.stages.invoiced or self._store.money.plan(deal.id):
                self._plan(deal)
        return corrected

    def unmatched(self) -> list[AppliedPayment]:
        return self._store.money.unmatched()

    def overdue(self, today: date) -> list[Deal]:
        """Invoices that should have been paid by now."""
        deals = (self._deal(record.id) for record in self._store.crm.all("deals"))
        late = [
            deal
            for deal in deals
            if deal.stage == self._finance.stages.invoiced
            and deal.due_on is not None
            and deal.due_on < today
            and deal.outstanding
        ]
        return sorted(late, key=lambda deal: (deal.due_on or today, deal.title))

    def _deal(self, record_id: str) -> Deal:
        record = self._store.crm.get("deals", record_id)
        if record is None:
            raise NotFoundError(f"the CRM has no deal {record_id}")
        return read_deal(self._company, record, paid=self._store.money.paid(record_id))

    def _plan(self, deal: Deal) -> None:
        if deal.stage == self._finance.stages.invoiced:
            self._ask_for_missing(deal, missing_for_invoice(self._company, deal))
        today = self._now().astimezone(self._zone).date()
        income = planned_income(self._finance, deal, self._next_part(deal.id), today)
        if income is None:
            self._drop_plan(deal.id)
            return
        wanted = Plan(income.external_id, income.amount, income.on)
        if self._store.money.plan(deal.id) != wanted:
            self._finmap.plan_income(income, self._finance.account)
            self._store.money.save_plan(deal.id, income)

    def _next_part(self, deal_id: str) -> int:
        confirmed = [
            item
            for item in self._store.money.payments_of(deal_id)
            if deal_of_plan(item.payment.external_id) == deal_id
        ]
        return len(confirmed) + 1

    def _drop_plan(self, deal_id: str) -> None:
        plan = self._store.money.plan(deal_id)
        if plan is not None:
            self._finmap.drop_income(plan.external_id)
            self._store.money.drop_plan(deal_id)

    def _ask_for_missing(self, deal: Deal, names: tuple[str, ...]) -> None:
        """Tell the manager, once, what the deal lacks before it can be expected in Finmap."""
        prefix = f"deal {deal.id} lacks "
        if not names:
            self._store.notices.forget(prefix)
            return
        if self._store.notices.first_time(prefix + ", ".join(names), self._now()):
            fields = ", ".join(f"«{name}»" for name in names)
            self._nethunt.comment(
                deal.id, f"Рахунок виставлено, але для обліку оплати бракує: {fields}. Заповніть, "
                "будь ласка."
            )  # fmt: skip

    def _apply(self, payment: Payment) -> bool:
        """Count the payment towards its deal. False when a person has to say which one."""
        known = self._store.money.payment(payment.id)
        if known is not None and known.deal_id is not None:
            deal_id: str | None = known.deal_id
            reason = known.reason
        else:
            match = match_payment(payment, self._candidates())
            deal_id, reason = (match.deal.id if match.deal else None), match.reason
        self._store.money.save_payment(payment, deal_id, reason)
        if deal_id is None:
            self._ask_about(payment, reason)
            return False
        self._store.access.withdraw_task(_review_key(payment.id), self._now())
        plan = self._store.money.plan(deal_id)
        if plan is not None and plan.external_id == payment.external_id:
            # The plan has become this payment, so it must not be deleted from Finmap.
            self._store.money.drop_plan(deal_id)
        log.info("payment %s goes to deal %s: %s", payment.id, deal_id, reason)
        self._settle(deal_id)
        return True

    def _forget(self, operation_id: str) -> None:
        """The operation is only planned, or no longer there. Undo it if it had been counted."""
        known = self._store.money.payment(operation_id)
        if known is None:
            return
        self._store.money.delete_payment(operation_id)
        if known.deal_id is not None:
            self._settle(known.deal_id)
            deal = self._deal(known.deal_id)
            title = f"Оплату {known.payment.amount} грн за угодою «{deal.title}» видалено у Finmap"
            self._ask_person(f"payment {operation_id} deleted", f"{title}: перевірте стадію угоди")

    def _settle(self, deal_id: str) -> None:
        """Write the total paid to the deal, and plan whatever is still owed."""
        record = self._store.crm.get("deals", deal_id)
        if record is None:
            raise NotFoundError(f"the CRM has no deal {deal_id}")
        payments = self._store.money.payments_of(deal_id)
        deal = self._deal(deal_id)
        values: dict[str, FieldValue] = {"paid": deal.paid}
        if payments:
            values["paid_on"] = max(item.payment.on for item in payments).isoformat()
        if deal.stage == self._finance.stages.invoiced and deal.amount and not deal.outstanding:
            values["stage"] = self._finance.stages.paid
        self._crm.write("deals", record, values)
        deal = self._deal(deal_id)
        if deal.amount is not None and deal.paid > deal.amount:
            title = f"Переплата {deal.paid - deal.amount} грн за угодою «{deal.title}»"
            self._ask_person(f"deal {deal_id} overpaid", title)
        self._plan(deal)

    def _candidates(self) -> list[Deal]:
        """Invoiced deals, and paid ones too, so that a second payment is noticed as such."""
        stages = {self._finance.stages.invoiced, self._finance.stages.paid}
        field = self._company.crm.field("deals", "stage")
        records = self._store.crm.all("deals")
        return [self._deal(item.id) for item in records if text(item.fields.get(field)) in stages]

    def _ask_about(self, payment: Payment, reason: str) -> None:
        comment = f" «{payment.comment}»" if payment.comment else ""
        title = f"Оплата {payment.amount} грн від {payment.on:%d.%m.%Y}{comment}: {reason}"
        self._ask_person(_review_key(payment.id), title)

    def _ask_person(self, key: str, title: str) -> None:
        self._store.access.add_task(key, title, self._now())
        if self._store.notices.first_time(key, self._now()):
            self._notifier.send(title)


def _review_key(payment_id: str) -> str:
    return f"payment {payment_id}"
