"""CRM records as NetHunt returns them, and safe ways to read their loosely typed values."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

type Scalar = str | int | float | Decimal | bool | None
type FieldValue = Scalar | Sequence[Scalar]

CENT = Decimal("0.01")


@dataclass(frozen=True)
class Record:
    id: str
    fields: Mapping[str, FieldValue]


def texts(value: FieldValue) -> tuple[str, ...]:
    """All values of a field as text; NetHunt fields may hold one value or several."""
    items = [value] if value is None or isinstance(value, str | int | float | Decimal) else value
    return tuple(text for item in items if item is not None and (text := str(item).strip()))


def text(value: FieldValue) -> str:
    return ", ".join(texts(value))


def money(value: FieldValue) -> Decimal | None:
    """An amount to the kopiyka, or None when the field is empty or holds no number."""
    found = texts(value)
    if len(found) != 1:
        return None
    try:
        amount = Decimal(found[0].replace("\u00a0", "").replace(" ", "").replace(",", "."))
    except InvalidOperation:
        return None
    return amount.quantize(CENT) if amount.is_finite() else None


def day(value: FieldValue) -> date | None:
    """A date such as 2026-12-31, or None when the field is empty or holds none."""
    found = texts(value)
    if len(found) != 1:
        return None
    try:
        return date.fromisoformat(found[0])
    except ValueError:
        return None
