"""The part of Finmap's API v2.2 that the integration uses: https://api.finmap.online"""

import hmac
import math
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from officeit.fakes.hooks import Hook, JsonBody, silent

_LIMITS = ((timedelta(seconds=5), 10), (timedelta(minutes=1), 120))


@dataclass
class _Operation:
    id: str
    amount: float
    date: int  # milliseconds, as Finmap has them
    comment: str
    external_id: str
    approved: bool
    category: str = ""


@dataclass
class FakeFinmap:
    api_key: str
    now: Callable[[], datetime]
    hook: Hook = silent
    accounts: dict[str, str] = field(default_factory=dict)  # label -> id
    categories: dict[str, str] = field(default_factory=dict)
    operations: dict[str, _Operation] = field(default_factory=dict)
    # The next income is created, and its answer is lost.
    lose_next_answer: bool = False
    # The list shows what was there this long ago. The real one was up to three seconds late.
    list_delay: timedelta = timedelta(seconds=3)
    _past: list[tuple[datetime, dict[str, _Operation]]] = field(default_factory=list)
    _admitted: list[datetime] = field(default_factory=list)  # within the last minute

    def set_up(self, account: str, categories: tuple[str, ...]) -> None:
        self.accounts[account] = secrets.token_hex(12)
        self.categories |= {label: secrets.token_hex(12) for label in categories}

    def receive(self, amount: float, comment: str) -> str:
        """The bank reports money on the account."""
        operation = _Operation(
            secrets.token_hex(12), amount, self._now_ms(), comment, secrets.token_hex(8), True
        )
        self.operations[operation.id] = operation
        self._tell("operation_create", operation)
        return operation.id

    def confirm(self, external_id: str, amount: float | None = None) -> str:
        """The accountant marks a planned income as received, perhaps with another amount."""
        operation = self._by_external_id(external_id)
        operation.approved = True
        operation.date = self._now_ms()
        operation.amount = operation.amount if amount is None else amount
        self._tell("operation_update", operation)
        return operation.id

    def change(self, operation_id: str, amount: float) -> None:
        self.operations[operation_id].amount = amount
        self._tell("operation_update", self.operations[operation_id])

    def remove(self, operation_id: str) -> None:
        self._tell("operation_delete", self.operations.pop(operation_id))

    def planned(self) -> dict[str, _Operation]:
        """What is still expected, by external id."""
        return {item.external_id: item for item in self.operations.values() if not item.approved}

    def router(self) -> APIRouter:
        router = APIRouter()
        income = "/v2.2/operations/income"
        router.add_api_route("/v2.2/accounts", self._account_list, methods=["GET"])
        router.add_api_route("/v2.2/categories/income", self._category_list, methods=["GET"])
        router.add_api_route(
            "/v2.2/categories/income", self._create_category, methods=["POST"], status_code=201
        )
        router.add_api_route(income, self._create, methods=["POST"], status_code=201)
        router.add_api_route(f"{income}/byExternalId/{{key}}", self._update, methods=["PATCH"])
        router.add_api_route(f"{income}/byExternalId/{{key}}", self._delete, methods=["DELETE"])
        router.add_api_route("/v2.2/operations/list", self._list, methods=["POST"])
        return router

    def _account_list(self, request: Request) -> list[dict[str, str]]:
        self._admit(request)
        return [
            {"id": key, "label": label, "parentId": "", "currencyId": "UAH"}
            for label, key in self.accounts.items()
        ]

    def _category_list(self, request: Request) -> list[dict[str, Any]]:
        self._admit(request)
        return [
            {"id": key, "label": label, "parentId": "", "isSystem": False, "vendorEditLockUrl": ""}
            for label, key in self.categories.items()
        ]

    def _create_category(self, request: Request, body: JsonBody) -> dict[str, str]:
        self._admit(request)
        if not body.get("label"):
            raise HTTPException(400, "label should not be empty")
        self.categories[body["label"]] = secrets.token_hex(12)
        return {"id": self.categories[body["label"]], "label": body["label"]}

    def _create(self, request: Request, body: JsonBody) -> dict[str, str]:
        self._admit(request)
        self._check_ids(body)
        external_id = body.get("externalId") or secrets.token_hex(16)
        if any(item.external_id == external_id for item in self.operations.values()):
            raise HTTPException(409, "an operation with this externalId exists")
        operation = _Operation(secrets.token_hex(12), 0, 0, "", external_id, False)
        self._fill(operation, body)
        self.operations[operation.id] = operation
        self._tell("operation_create", operation)
        if self.lose_next_answer:
            self.lose_next_answer = False
            raise HTTPException(502, "Bad Gateway")
        return {"status": "Stored", "statusCode": "2"}

    def _update(self, request: Request, key: str, body: JsonBody) -> dict[str, str]:
        self._admit(request)
        self._check_ids(body)
        operation = self._by_external_id(key)
        self._fill(operation, body)
        self._tell("operation_update", operation)
        return {"status": "Stored", "statusCode": "2"}

    def _delete(self, request: Request, key: str) -> dict[str, str]:
        self._admit(request)
        self.remove(self._by_external_id(key).id)
        return {"status": "Stored", "statusCode": "2"}

    def _list(self, request: Request, body: JsonBody) -> dict[str, Any]:
        self._admit(request)
        found = [item for item in self._listed().values() if self._passes(item, body)]
        found.sort(key=lambda item: item.date, reverse=True)
        offset, limit = int(body.get("offset", 0)), int(body.get("limit", 100))
        page = found[offset : offset + limit]
        return {"list": [self._shown(item) for item in page], "total": len(found)}

    def _listed(self) -> dict[str, _Operation]:
        if not self.list_delay:
            return self.operations
        shown = self.now() - self.list_delay
        return next((state for moment, state in reversed(self._past) if moment <= shown), {})

    def _passes(self, item: _Operation, filters: dict[str, Any]) -> bool:
        if "income" not in filters.get("types", ["income"]):
            return False
        wanted = filters.get("operationIds")
        return (
            (not wanted or item.id in wanted)
            and filters.get("approved", item.approved) == item.approved
            and item.date >= filters.get("startDate", 0)
        )

    def _shown(self, item: _Operation) -> dict[str, Any]:
        return {
            "id": secrets.token_hex(12),
            "operationId": item.id,
            "date": item.date,
            "sum": item.amount,
            "type": "income",
            "comment": item.comment,
            "categoryName": item.category,
            "externalId": item.external_id,
        }

    def _fill(self, operation: _Operation, body: dict[str, Any]) -> None:
        operation.amount = body.get("amount", operation.amount)
        operation.date = body.get("date", operation.date or self._now_ms())
        operation.comment = body.get("comment", operation.comment)
        labels = {key: label for label, key in self.categories.items()}
        operation.category = labels.get(body.get("categoryId", ""), operation.category)
        operation.approved = operation.date <= self._now_ms()

    def _check_ids(self, body: dict[str, Any]) -> None:
        if body.get("accountToId") not in {None, *self.accounts.values()}:
            raise HTTPException(400, "unknown accountToId")
        if body.get("categoryId") not in {None, *self.categories.values()}:
            raise HTTPException(400, "unknown categoryId")

    def _by_external_id(self, external_id: str) -> _Operation:
        for item in self.operations.values():
            if item.external_id == external_id:
                return item
        raise HTTPException(404, "no such operation")

    def _admit(self, request: Request) -> None:
        if not hmac.compare_digest(request.headers.get("apiKey", ""), self.api_key):
            raise HTTPException(401, "Unauthorized.")
        now = self.now()
        for window, limit in _LIMITS:
            recent = [moment for moment in self._admitted if now - moment < window]
            if len(recent) >= limit:
                wait_s = math.ceil((window - (now - recent[0])).total_seconds())
                raise HTTPException(429, "Too Many Requests", headers={"Retry-After": f"{wait_s}"})
        self._admitted = [*recent, now]

    def _tell(self, event: str, item: _Operation) -> None:
        """The webhook goes out at once, and the list follows."""
        state = {key: replace(operation) for key, operation in self.operations.items()}
        self._past.append((self.now(), state))
        content = {
            "id": secrets.token_hex(12),
            "operationId": item.id,
            "comment": item.comment,
            "amount": item.amount,
            "date": item.date,
            "type": "income",
        }
        body = {"id": secrets.token_hex(12), "eventType": event, "content": content}
        self.hook("finmap", {**body, "date": self._now_ms(), "companyId": "fake", "userId": "fake"})

    def _now_ms(self) -> int:
        return round(self.now().astimezone(UTC).timestamp() * 1000)
