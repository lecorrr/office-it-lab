"""Finmap's API v2.2: https://api.finmap.online

Its limit is 10 requests in 5 seconds and 120 a minute for the whole company, and a request
over it is refused with 429 and Retry-After.
"""

from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from officeit.adapters.http import TIMEOUT, Api
from officeit.core.deals import Payment, PlannedIncome
from officeit.core.records import CENT
from officeit.errors import ConfigError, ConflictError, NotFoundError

BASE_URL = "https://api.finmap.online"
_PAGE = 100


def finmap_api(api_key: str, base_url: str) -> Api:
    client = httpx.Client(base_url=base_url, headers={"apiKey": api_key}, timeout=TIMEOUT)
    return Api("Finmap", client)


class Finmap:
    def __init__(self, api: Api, zone: ZoneInfo) -> None:
        self._api = api
        self._zone = zone
        self._ids: dict[tuple[str, str], str] = {}

    def plan_income(self, income: PlannedIncome, account: str) -> None:
        """Create the planned income, or bring the existing one up to date."""
        body = {
            "date": self._noon_ms(income.on),
            "amount": float(income.amount),
            "comment": income.comment,
            "accountToId": self._id("accounts", account),
            "categoryId": self._id("categories/income", income.category),
            "externalId": income.external_id,
        }
        try:
            # The external id is unique, so a repeated create ends in 409 and not in a double.
            self._api.write("POST", "/v2.2/operations/income", body, repeatable=True)
        except ConflictError:
            path = f"/v2.2/operations/income/byExternalId/{income.external_id}"
            self._api.write("PATCH", path, body, repeatable=True)

    def drop_income(self, external_id: str) -> None:
        """Delete a planned income. One that is already gone is fine."""
        path = f"/v2.2/operations/income/byExternalId/{external_id}"
        try:
            self._api.write("DELETE", path, repeatable=True)
        except NotFoundError:
            return

    def received(self, operation_id: str) -> Payment | None:
        """The operation, if it is income that Finmap counts as received."""
        found = self._received({"operationIds": [operation_id], "limit": 1})
        return found[0] if found else None

    def received_since(self, first_day: date) -> list[Payment]:
        payments: list[Payment] = []
        while True:
            page = self._received(
                {
                    "startDate": self._midnight_ms(first_day),
                    "limit": _PAGE,
                    "offset": len(payments),
                    "field": "date",
                }
            )
            payments.extend(page)
            if len(page) < _PAGE:
                return payments

    def _received(self, filters: dict[str, Any]) -> list[Payment]:
        body = {"types": ["income"], "approved": True, **filters}
        # The list is read with POST, and reading it again changes nothing.
        answer = self._api.write("POST", "/v2.2/operations/list", body, repeatable=True)
        return [self._payment(item) for item in answer["list"]]

    def _payment(self, item: dict[str, Any]) -> Payment:
        on = datetime.fromtimestamp(item["date"] / 1000, UTC).astimezone(self._zone).date()
        return Payment(
            id=str(item["operationId"]),
            amount=Decimal(str(item["sum"])).quantize(CENT),
            on=on,
            comment=item.get("comment") or "",
            external_id=item.get("externalId") or "",
        )

    def _id(self, kind: str, label: str) -> str:
        if (kind, label) not in self._ids:
            for item in self._api.get(f"/v2.2/{kind}"):
                self._ids[kind, item["label"]] = item["id"]
        if (kind, label) not in self._ids:
            raise ConfigError(f"Finmap has no {kind} entry «{label}»; see finance.yaml")
        return self._ids[kind, label]

    def _noon_ms(self, day: date) -> int:
        """Midday, so the date stays the same in any nearby time zone."""
        return round(datetime.combine(day, time(12), self._zone).timestamp() * 1000)

    def _midnight_ms(self, day: date) -> int:
        return round(datetime.combine(day, time(), self._zone).timestamp() * 1000)
