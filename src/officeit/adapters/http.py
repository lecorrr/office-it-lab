"""HTTP calls to other systems, with one policy for retries and errors."""

import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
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
# The request did not leave this machine, so even a write can be sent again.
_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)

type Params = Mapping[str, str | int | list[str]]


@dataclass(frozen=True)
class Pace:
    """How long to wait before the next tries: as `pauses_s` say, or longer when the server asks
    for it. More than `patience_s` is not waited for, and the caller is told at once."""

    pauses_s: tuple[float, ...] = (1.0, 4.0)
    patience_s: float = 5.0  # as long as Finmap's shorter limit
    sleep: Callable[[float], None] = time.sleep


# For work that a queue tries again later.
BRISK = Pace()
# For a command that a person watches. Limits are mostly counted by the minute.
PATIENT = Pace(patience_s=90.0)
# For a system that is either there or not.
NO_SECOND_TRY = Pace(pauses_s=())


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
        retry_after: Callable[[httpx.Response], float | None] | None = None,
        pace: Pace = BRISK,
    ) -> None:
        self.name = name
        self._client = client
        self._meter = meter or Unlimited()
        self._throttled = throttled
        self._retry_after = retry_after or retry_after_header
        self._pace = pace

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
        urgent: bool = True,
    ) -> Any:
        return self._send(method, path, params, body, repeatable=repeatable, urgent=urgent)

    def upload(self, path: str, about: object, name: str, content: bytes) -> Any:
        """Send a file with a description of it, the way GLPI expects them."""
        what = f"{self.name}: POST {path}"
        files: dict[str, tuple[str | None, str | bytes, str | None]] = {
            "uploadManifest": (None, json.dumps(about), "application/json"),
            "filename[0]": (name, content, None),
        }
        send = partial(self._client.post, path, files=files)
        return _json(what, self._exchange(what, send, repeatable=False))

    def download(self, url: str) -> bytes:
        # The address is not mentioned in errors, because it may carry a token.
        send = partial(self._client.get, url)
        return self._exchange(f"{self.name}: a file", send, repeatable=True).content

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
        for pause in (*self._pace.pauses_s, None):
            self._meter.spend(urgent=urgent)
            try:
                return self._once(method, path, params, body, repeatable=repeatable)
            except UnavailableError as error:
                if pause is None:
                    raise
                # What the server says may be rounded down, even to nothing.
                wait = max(pause, error.retry_after_s or 0)
                if wait > self._pace.patience_s:
                    raise
                log.warning("%s; trying again in %g s", error, wait)
                self._pace.sleep(wait)
        raise AssertionError("unreachable")

    def _once(
        self, method: str, path: str, params: Params | None, body: object, *, repeatable: bool
    ) -> Any:
        what = f"{self.name}: {method} {path}"
        send = partial(self._client.request, method, path, params=params, json=body)
        return _json(what, self._exchange(what, send, repeatable=repeatable))

    def _exchange(
        self, what: str, send: Callable[[], httpx.Response], *, repeatable: bool
    ) -> httpx.Response:
        try:
            response = send()
        except _NEVER_SENT as error:
            raise UnavailableError(f"{what}: cannot connect ({type(error).__name__})") from error
        except httpx.TransportError as error:
            message = f"{what}: no answer ({type(error).__name__})"
            if repeatable:
                raise UnavailableError(message) from error
            raise OutcomeUnknownError(message) from error
        if response.is_success:
            return response
        raise self._error(what, response, repeatable=repeatable)

    def _error(self, what: str, response: httpx.Response, *, repeatable: bool) -> RemoteError:
        status = response.status_code
        message = f"{what}: {status} {_reason(response)}"
        if self._throttled(response):
            return UnavailableError(message, self._retry_after(response))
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


def retry_after_header(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After", "")
    return float(value) if value.isdigit() else None
