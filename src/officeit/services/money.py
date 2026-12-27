"""Deals and money: what Finmap should expect, and what has arrived."""

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from officeit.adapters.finmap import LIST_DELAY, Finmap
from officeit.adapters.nethunt import NetHunt
from officeit.adapters.telegram import Notifier
from officeit.core.company import Company
from officeit.core.deals import (
    ZERO,
    Deal,
    Payment,
    deal_of_plan,
    match_payment,
    missing_for_invoice,
    part_of_plan,
    planned_income,
    read_deal,
)
from officeit.core.records import FieldValue, text
from officeit.errors import NotFoundError, UnavailableError
from officeit.services.crm import CrmService
from officeit.store import AppliedPayment, Plan, Store

log = logging.getLogger(__name__)

PAYMENT_JOB = "payment"
# How far back to look for payments whose webhook never arrived: every few minutes, and once a day.
_RECENT_DAYS = 3
_RECONCILE_DAYS = 45
# How far back to look for a plan that is no longer planned.
_SEARCH_DAYS = 365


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

    def set_up(self) -> list[str]:
        """Create the income categories that Finmap lacks. Returns their names."""
        there = self._finmap.income_categories()
        needed = dict.fromkeys((self._finance.default_category, *self._finance.categories.values()))
        missing = [label for label in needed if label not in there]
        for label in missing:
            self._finmap.create_income_category(label)
        return missing

    def has_account(self) -> bool:
        return self._finance.account in self._finmap.accounts()

    def deal_changed(self, record_id: str) -> None:
        """Read the deal again and bring its planned income in Finmap up to date."""
        record = self._crm.refresh_record("deals", record_id)
        if record is None:
            self._drop_plan(record_id)
            return
        self._plan(self._deal(record_id))

    def operation_changed(self, operation_id: str, now: datetime) -> None:
        """Finmap says that an income was created, edited or deleted. Look once its list knows."""
        self._store.jobs.add_again(PAYMENT_JOB, operation_id, {}, now + LIST_DELAY)

    def payment_changed(self, operation_id: str) -> None:
        """Read what the operation is now, and count it accordingly."""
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
        self._settle(deal_id)
        if previous and previous != deal_id:
            self._settle(previous)
        return self._deal(deal_id)

    def look_for_payments(self, today: date) -> int:
        """Count what was received lately, webhook or not. Returns how many had to be corrected."""
        return self._catch_up(today - timedelta(days=_RECENT_DAYS))

    def reconcile(self, today: date) -> int:
        """The same for every payment that can still matter, and then the plan of every deal."""
        corrected = self._catch_up(today - timedelta(days=_RECONCILE_DAYS))
        for record in self._store.crm.all("deals"):
            deal = self._deal(record.id)
            if deal.stage == self._finance.stages.invoiced or self._store.money.plan(deal.id):
                self._plan(deal)
        return corrected

    def _catch_up(self, since: date) -> int:
        corrected = 0
        gone = {item.payment.id for item in self._store.money.payments_since(since)}
        for payment in self._finmap.received_since(since):
            gone.discard(payment.id)
            known = self._store.money.payment(payment.id)
            if known is None or known.deal_id is None or not _is_same(known.payment, payment):
                corrected += self._apply(payment) or known is None
        for payment_id in sorted(gone):  # deleted, or dated further back
            self.payment_changed(payment_id)
        return corrected + len(gone)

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

    def _today(self) -> date:
        return self._now().astimezone(self._zone).date()

    def _deal(self, record_id: str) -> Deal:
        record = self._store.crm.get("deals", record_id)
        if record is None:
            raise NotFoundError(f"the CRM has no deal {record_id}")
        return read_deal(self._company, record, paid=self._store.money.paid(record_id))

    def _plan(self, deal: Deal) -> None:
        if deal.stage == self._finance.stages.invoiced:
            self._ask_for_missing(deal, missing_for_invoice(self._company, deal))
        income = planned_income(self._finance, deal, self._part(deal.id), self._today())
        if income is None:
            self._drop_plan(deal.id)
            return
        if self._store.money.plan(deal.id) == Plan(income.external_id, income.amount, income.on):
            return
        if self._finmap.plan_income(income, self._finance.account):
            self._store.money.save_plan(deal.id, income)
        elif not self._count_received(income.external_id):
            # Most likely the list is late, so the queue tries again before a person hears of it.
            raise UnavailableError(
                f"Finmap has {income.external_id}, and lists it neither as planned nor as received"
            )

    def _part(self, deal_id: str) -> int:
        """The plan the deal has in Finmap already, or the next one that was never used."""
        plan = self._store.money.plan(deal_id)
        if plan is not None:
            return part_of_plan(plan.external_id)
        used = [key for key in self._store.money.external_ids() if deal_of_plan(key) == deal_id]
        return max(map(part_of_plan, used), default=0) + 1

    def _drop_plan(self, deal_id: str) -> None:
        plan = self._store.money.plan(deal_id)
        if plan is not None:
            if not self._finmap.drop_income(plan.external_id):
                self._count_received(plan.external_id)
            self._store.money.drop_plan(plan.external_id)

    def _count_received(self, external_id: str) -> bool:
        """A plan turned out to be money by now: count it without waiting for the webhook."""
        since = self._today() - timedelta(days=_SEARCH_DAYS)
        for payment in self._finmap.received_since(since):
            if payment.external_id == external_id:
                self._apply(payment)
                return True
        return False

    def _ask_for_missing(self, deal: Deal, names: tuple[str, ...]) -> None:
        """Tell the manager, once, what the deal lacks before it can be expected in Finmap."""
        prefix = f"deal {deal.id} lacks "
        if not names:
            self._store.notices.forget(prefix)
            return
        if self._store.notices.first_time(prefix + ", ".join(names), self._now()):
            fields = ", ".join(f"«{name}»" for name in names)
            self._nethunt.comment(
                self._company.crm.folders["deals"].name,
                deal.id,
                f"Рахунок виставлено, але для обліку оплати бракує: {fields}. Заповніть, "
                "будь ласка.",
            )

    def _apply(self, payment: Payment) -> bool:
        """Count the payment towards its deal. False when a person has to say which one."""
        known = self._store.money.payment(payment.id)
        if known and known.deal_id and self._store.crm.get("deals", known.deal_id):
            deal_id: str | None = known.deal_id
            reason = known.reason
        else:
            match = match_payment(payment, self._candidates())
            deal_id, reason = (match.deal.id if match.deal else None), match.reason
        self._store.money.save_payment(payment, deal_id, reason)
        self._store.money.drop_plan(payment.external_id)  # if there was one, this is it, received
        if deal_id is None:
            self._ask_about(payment, reason)
            return False
        self._store.access.withdraw_task(_review_key(payment.id), self._now())
        log.info("payment %s goes to deal %s: %s", payment.id, deal_id, reason)
        self._settle(deal_id)
        return True

    def _forget(self, operation_id: str) -> None:
        """The operation is only planned, or no longer there. Undo it if it had been counted."""
        known = self._store.money.payment(operation_id)
        if known is None:
            return
        self._store.money.delete_payment(operation_id)
        self._store.access.withdraw_task(_review_key(operation_id), self._now())
        if known.deal_id is not None:
            self._settle(known.deal_id)

    def _settle(self, deal_id: str) -> None:
        """Write the total paid to the deal, and plan whatever is still owed."""
        record = self._store.crm.get("deals", deal_id)
        if record is None:
            return  # deleted in the CRM since
        payments = self._store.money.payments_of(deal_id)
        deal = self._deal(deal_id)
        values: dict[str, FieldValue] = {"paid": deal.paid}
        if payments:
            values["paid_on"] = max(item.payment.on for item in payments).isoformat()
        if deal.stage == self._finance.stages.invoiced and deal.amount and not deal.outstanding:
            values["stage"] = self._finance.stages.paid
        self._crm.write("deals", record, values)
        deal = self._deal(deal_id)
        self._question_totals(deal)
        self._plan(deal)

    def _question_totals(self, deal: Deal) -> None:
        """Ask a person about a total that does not fit the deal, for as long as it does not."""
        too_much = deal.paid - deal.amount if deal.amount is not None else ZERO
        marked_paid = deal.stage == self._finance.stages.paid
        questions = {
            "overpaid": too_much > ZERO and f"Переплата {too_much} грн за угодою «{deal.title}»",
            "underpaid": marked_paid
            and deal.outstanding > ZERO
            and f"Угода «{deal.title}» позначена як оплачена, але бракує {deal.outstanding} грн: "
            "перевірте оплату та стадію",
        }
        for kind, title in questions.items():
            if title:
                self._ask_person(f"deal {deal.id} {kind}", title)
            else:
                self._store.access.withdraw_task(f"deal {deal.id} {kind}", self._now())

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


def _is_same(known: Payment, found: Payment) -> bool:
    return (known.amount, known.on) == (found.amount, found.on)


def _review_key(payment_id: str) -> str:
    return f"payment {payment_id}"
