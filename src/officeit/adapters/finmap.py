"""Finmap's API v2.2: https://api.finmap.online

Its limits are 10 requests in 5 seconds and 120 a minute for the whole company, and a request
over them is refused with 429 and Retry-After.
"""

import itertools
from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from officeit.adapters.http import BRISK, TIMEOUT, Api, Pace
from officeit.core.deals import Payment, PlannedIncome
from officeit.core.records import CENT
from officeit.errors import ConfigError, ConflictError, NotFoundError, UnavailableError

BASE_URL = "https://api.finmap.online"
# The list shows what was created, changed or deleted a few seconds late: up to 4.3 when measured.
LIST_DELAY = timedelta(seconds=15)

_PAGE = 100
_INCOME = "/v2.2/operations/income"


def finmap_api(api_key: str, base_url: str, pace: Pace = BRISK) -> Api:
    client = httpx.Client(base_url=base_url, headers={"apiKey": api_key}, timeout=TIMEOUT)
    return Api("Finmap", client, pace=pace)


class Finmap:
    def __init__(self, api: Api, zone: ZoneInfo, now: Callable[[], datetime]) -> None:
        self._api = api
        self._zone = zone
        self._now = now
        self._ids: dict[tuple[str, str], str] = {}
        self._written: dict[str, datetime] = {}  # by external id, while the list may not show it

    # What a company has to have there first. Accounts can be listed, but only a person makes them.

    def accounts(self) -> list[str]:
        return [item["label"] for item in self._api.get("/v2.2/accounts")]

    def income_categories(self) -> list[str]:
        return [item["label"] for item in self._api.get("/v2.2/categories/income")]

    def create_income_category(self, label: str) -> None:
        self._api.write("POST", "/v2.2/categories/income", {"label": label})

    # Money that was received is never changed or deleted here. The accountant may have confirmed
    # a plan a minute ago, with the webhook still on its way, so both methods look first and
    # return False when the income is no longer a plan.

    def plan_income(self, income: PlannedIncome, account: str) -> bool:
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
            self._api.write("POST", _INCOME, body, repeatable=True)
        except ConflictError:
            if not self._is_planned(income.external_id):
                return False
            path = f"{_INCOME}/byExternalId/{income.external_id}"
            self._api.write("PATCH", path, body, repeatable=True)
        recent = {key: at for key, at in self._written.items() if self._is_recent(at)}
        self._written = {**recent, income.external_id: self._now()}
        return True

    def drop_income(self, external_id: str) -> bool:
        """Delete a planned income."""
        if not self._is_planned(external_id):
            return False
        with suppress(NotFoundError):  # deleted by somebody else in the meantime
            self._api.write("DELETE", f"{_INCOME}/byExternalId/{external_id}", repeatable=True)
        return True

    def received(self, operation_id: str) -> Payment | None:
        """The operation, if it is income that Finmap counts as received."""
        found = self._incomes({"approved": True, "operationIds": [operation_id]})
        return next((self._payment(item) for item in found), None)

    def received_since(self, first_day: date) -> list[Payment]:
        since = {"startDate": self._midnight_ms(first_day), "field": "date"}
        return [self._payment(item) for item in self._incomes({"approved": True, **since})]

    def _is_planned(self, external_id: str) -> bool:
        planned = self._incomes({"approved": False})
        if any(item.get("externalId") == external_id for item in planned):
            return True
        if external_id in self._written and self._is_recent(self._written[external_id]):
            raise UnavailableError(f"Finmap has {external_id} and does not list it yet")
        return False

    def _is_recent(self, moment: datetime) -> bool:
        return self._now() - moment < LIST_DELAY

    def _incomes(self, filters: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Income operations, page after page."""
        for offset in itertools.count(step=_PAGE):
            body = {"types": ["income"], "limit": _PAGE, "offset": offset, **filters}
            # The list is read with POST, and reading it again changes nothing.
            page = self._api.write("POST", "/v2.2/operations/list", body, repeatable=True)["list"]
            yield from page
            if len(page) < _PAGE:
                return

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
