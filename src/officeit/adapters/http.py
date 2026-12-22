"""HTTP calls to other systems, with one policy for retries and errors."""

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol

import httpx

from officeit.errors import (
    AuthError,
    ConflictError,
    NotFoundError,
    OutcomeUnknownError,
    RejectedError,
    RemoteError,
    UnavailableError,
)

log = logging.getLogger(__name__)

TIMEOUT = httpx.Timeout(20.0, connect=5.0)
_PAUSES_S = (1.0, 4.0)
# The request did not leave this machine, so even a write can be sent again.
_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)

type Params = Mapping[str, str | int | list[str]]


class Meter(Protocol):
    def spend(self, *, urgent: bool) -> None:
        """Count one request, or raise BudgetError when it is not urgent and few are left."""


class Unlimited:
    def spend(self, *, urgent: bool) -> None:
        pass


class Api:
    """A client for one remote system.

    Reads, and writes that are safe to repeat, are tried again after a failure. Any other
    write that gets no clear answer raises OutcomeUnknownError: the caller has to look at
    what happened before sending it again.
    """

    def __init__(
        self,
        name: str,
        client: httpx.Client,
        *,
        meter: Meter | None = None,
        throttled: Callable[[httpx.Response], bool] = lambda response: response.status_code == 429,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.name = name
        self._client = client
        self._meter = meter or Unlimited()
        self._throttled = throttled
        self._sleep = sleep

    def close(self) -> None:
        self._client.close()

    def get(self, path: str, params: Params | None = None, *, urgent: bool = True) -> Any:
        return self._send("GET", path, params, None, repeatable=True, urgent=urgent)

    def write(
        self,
        method: str,
        path: str,
        body: object = None,
        *,
        params: Params | None = None,
        repeatable: bool = False,
    ) -> Any:
        return self._send(method, path, params, body, repeatable=repeatable, urgent=True)

    def _send(
        self,
        method: str,
        path: str,
        params: Params | None,
        body: object,
        *,
        repeatable: bool,
        urgent: bool,
    ) -> Any:
        for pause in (*_PAUSES_S, None):
            self._meter.spend(urgent=urgent)
            try:
                return self._once(method, path, params, body, repeatable=repeatable)
            except UnavailableError as error:
                wait = pause if error.retry_after_s is None else error.retry_after_s
                # A long wait belongs in the job queue, not in a sleeping thread.
                if pause is None or wait is None or wait > max(_PAUSES_S):
                    raise
                log.warning("%s; trying again in %s s", error, wait)
                self._sleep(wait)
        raise AssertionError("unreachable")

    def _once(
        self, method: str, path: str, params: Params | None, body: object, *, repeatable: bool
    ) -> Any:
        what = f"{self.name}: {method} {path}"
        try:
            response = self._client.request(method, path, params=params, json=body)
        except _NEVER_SENT as error:
            raise UnavailableError(f"{what}: cannot connect ({type(error).__name__})") from error
        except httpx.TransportError as error:
            message = f"{what}: no answer ({type(error).__name__})"
            if repeatable:
                raise UnavailableError(message) from error
            raise OutcomeUnknownError(message) from error
        if response.is_success:
            return _json(what, response)
        raise self._error(what, response, repeatable=repeatable)

    def _error(self, what: str, response: httpx.Response, *, repeatable: bool) -> RemoteError:
        status = response.status_code
        message = f"{what}: {status} {_reason(response)}"
        if self._throttled(response):
            return UnavailableError(message, _retry_after(response))
        if status >= 500:
            return UnavailableError(message) if repeatable else OutcomeUnknownError(message)
        by_status = {401: AuthError, 403: AuthError, 404: NotFoundError, 409: ConflictError}
        return by_status.get(status, RejectedError)(message)


def _json(what: str, response: httpx.Response) -> Any:
    if not response.content.strip():
        return None
    try:
        return response.json()
    except ValueError as error:
        raise RejectedError(f"{what}: the answer is not JSON") from error


def _reason(response: httpx.Response) -> str:
    text = " ".join(response.text.split())
    return text[:200] or response.reason_phrase


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After", "")
    return float(value) if value.isdigit() else None
