from collections.abc import Callable, Iterator
from dataclasses import replace

import httpx
import pytest

from officeit.adapters.google import throttled
from officeit.adapters.http import PATIENT, Api, Pace
from officeit.errors import (
    AuthError,
    ConflictError,
    NotFoundError,
    OutcomeUnknownError,
    RejectedError,
    UnavailableError,
)

type Answer = httpx.Response | Exception
type Make = Callable[..., Api]


class Server:
    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self.requests = 0
        self.slept: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
def api(server: Server) -> Iterator[Api]:
    client = httpx.Client(transport=httpx.MockTransport(server), base_url="http://test")
    api = Api("Test", client, pace=Pace(sleep=server.slept.append))
    yield api
    api.close()


OK = httpx.Response(200, json={"ok": True})
LOST = httpx.ReadTimeout("no answer")
NOT_SENT = httpx.ConnectError("refused")


@pytest.mark.parametrize("trouble", [LOST, NOT_SENT, httpx.Response(503)])
def test_a_read_is_tried_again(api: Api, server: Server, trouble: Answer) -> None:
    server.answers = [trouble, trouble, OK]
    assert api.get("/x") == {"ok": True}
    assert server.slept == [1.0, 4.0]


def test_a_read_gives_up_after_three_tries(api: Api, server: Server) -> None:
    server.answers = [LOST, LOST, LOST]
    with pytest.raises(UnavailableError, match=r"Test: GET /x: no answer \(ReadTimeout\)"):
        api.get("/x")


@pytest.mark.parametrize("trouble", [LOST, httpx.RemoteProtocolError("cut"), httpx.Response(500)])
def test_a_write_that_may_have_happened_is_not_repeated(
    api: Api, server: Server, trouble: Answer
) -> None:
    server.answers = [trouble]
    with pytest.raises(OutcomeUnknownError):
        api.write("POST", "/x", {})
    assert server.requests == 1


@pytest.mark.parametrize("trouble", [NOT_SENT, httpx.Response(429)])
def test_a_write_that_cannot_have_happened_is_repeated(
    api: Api, server: Server, trouble: Answer
) -> None:
    server.answers = [trouble, OK]
    assert api.write("POST", "/x", {}) == {"ok": True}


def test_a_write_marked_safe_is_repeated(api: Api, server: Server) -> None:
    server.answers = [LOST, httpx.Response(500), OK]
    assert api.write("PATCH", "/x", {}, repeatable=True) == {"ok": True}


def test_a_long_wait_is_left_to_the_queue(api: Api, server: Server) -> None:
    server.answers = [httpx.Response(429, headers={"Retry-After": "60"})]
    with pytest.raises(UnavailableError) as raised:
        api.get("/x")
    assert raised.value.retry_after_s == 60
    assert server.slept == []


def test_a_patient_client_waits_that_long(server: Server) -> None:
    client = httpx.Client(transport=httpx.MockTransport(server), base_url="http://test")
    api = Api("Test", client, pace=replace(PATIENT, sleep=server.slept.append))
    server.answers = [httpx.Response(429, headers={"Retry-After": "59"}), OK]
    assert api.get("/x") == {"ok": True}
    assert server.slept == [59.0]


def test_a_server_that_says_to_wait_no_time_at_all_is_not_asked_at_once(
    api: Api, server: Server
) -> None:
    now = httpx.Response(429, headers={"Retry-After": "0"})
    server.answers = [now, now, OK]
    assert api.get("/x") == {"ok": True}
    assert server.slept == [1.0, 4.0]


@pytest.mark.parametrize(
    ("status", "error"),
    [(400, RejectedError), (401, AuthError), (403, AuthError), (404, NotFoundError),
     (409, ConflictError), (422, RejectedError)],
)  # fmt: skip
def test_a_refusal_says_why(api: Api, server: Server, status: int, error: type[Exception]) -> None:
    server.answers = [httpx.Response(status, text="the field\n  is wrong")]
    with pytest.raises(error, match=f"Test: GET /x: {status} the field is wrong"):
        api.get("/x")


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (403, {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}, True),
        (403, {"error": {"errors": [{"reason": "forbidden"}]}}, False),
        (403, {"error": "forbidden"}, False),
        (403, [], False),
        (429, {}, True),
        (500, {}, False),
    ],
)
def test_google_also_says_slow_down_with_403(status: int, body: object, expected: bool) -> None:
    assert throttled(httpx.Response(status, json=body)) is expected


def test_a_page_instead_of_data_is_an_error(api: Api, server: Server) -> None:
    server.answers = [httpx.Response(200, text="<html>Sign in</html>")]
    with pytest.raises(RejectedError, match="the answer is not JSON"):
        api.get("/x")
