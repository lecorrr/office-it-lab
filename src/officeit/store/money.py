from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from officeit.core.deals import ZERO, Payment, PlannedIncome
from officeit.store.db import Database


@dataclass(frozen=True)
class Plan:
    """The planned income a deal has in Finmap at the moment."""

    external_id: str
    amount: Decimal
    due_on: date


@dataclass(frozen=True)
class AppliedPayment:
    payment: Payment
    deal_id: str | None  # None while a person has to decide
    reason: str


class MoneyStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def plan(self, deal_id: str) -> Plan | None:
        row = self._db.row("SELECT * FROM plans WHERE deal_id = :deal_id", deal_id=deal_id)
        if row is None:
            return None
        return Plan(row["external_id"], Decimal(row["amount"]), date.fromisoformat(row["due_on"]))

    def save_plan(self, deal_id: str, income: PlannedIncome) -> None:
        self._db.run(
            "INSERT INTO plans (deal_id, external_id, amount, due_on)"
            " VALUES (:deal_id, :external_id, :amount, :due_on) ON CONFLICT (deal_id) DO UPDATE SET"
            " external_id = excluded.external_id, amount = excluded.amount,"
            " due_on = excluded.due_on",
            deal_id=deal_id,
            external_id=income.external_id,
            amount=str(income.amount),
            due_on=income.on.isoformat(),
        )

    def drop_plan(self, external_id: str) -> None:
        self._db.run("DELETE FROM plans WHERE external_id = :external_id", external_id=external_id)

    def external_ids(self) -> list[str]:
        """Of every payment, whichever deal it went to."""
        return [row["external_id"] for row in self._db.rows("SELECT external_id FROM payments")]

    def save_payment(self, payment: Payment, deal_id: str | None, reason: str) -> None:
        self._db.run(
            "INSERT INTO payments (id, deal_id, amount, paid_on, external_id, reason)"
            " VALUES (:id, :deal_id, :amount, :paid_on, :external_id, :reason)"
            " ON CONFLICT (id) DO UPDATE SET deal_id = excluded.deal_id, amount = excluded.amount,"
            " paid_on = excluded.paid_on, reason = excluded.reason",
            id=payment.id,
            deal_id=deal_id,
            amount=str(payment.amount),
            paid_on=payment.on.isoformat(),
            external_id=payment.external_id,
            reason=reason,
        )

    def payment(self, payment_id: str) -> AppliedPayment | None:
        row = self._db.row("SELECT * FROM payments WHERE id = :id", id=payment_id)
        return _payment(row) if row else None

    def delete_payment(self, payment_id: str) -> None:
        self._db.run("DELETE FROM payments WHERE id = :id", id=payment_id)

    def payments_of(self, deal_id: str) -> list[AppliedPayment]:
        rows = self._db.rows(
            "SELECT * FROM payments WHERE deal_id = :deal_id ORDER BY paid_on, id", deal_id=deal_id
        )
        return [_payment(row) for row in rows]

    def payments_since(self, first_day: date) -> list[AppliedPayment]:
        rows = self._db.rows(
            "SELECT * FROM payments WHERE paid_on >= :first_day", first_day=first_day.isoformat()
        )
        return [_payment(row) for row in rows]

    def paid(self, deal_id: str) -> Decimal:
        return sum((item.payment.amount for item in self.payments_of(deal_id)), ZERO)

    def unmatched(self) -> list[AppliedPayment]:
        rows = self._db.rows("SELECT * FROM payments WHERE deal_id IS NULL ORDER BY paid_on, id")
        return [_payment(row) for row in rows]


def _payment(row: Any) -> AppliedPayment:
    payment = Payment(
        id=row["id"],
        amount=Decimal(row["amount"]),
        on=date.fromisoformat(row["paid_on"]),
        external_id=row["external_id"],
    )
    return AppliedPayment(payment, row["deal_id"], row["reason"])
