"""What the adapter does with answers that the stand-in does not give."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from officeit.adapters.http import Api, Pace, Unlimited
from officeit.adapters.nethunt import CallLog, Change, NetHunt, nethunt_api
from officeit.core.company import Company
from officeit.core.records import Record
from officeit.errors import ConflictError, RejectedError, UnavailableError


def _field(field_id: str, name: str, kind: str = "singleLineText", **more: Any) -> dict[str, Any]:
    return {"id": field_id, "name": name, "type": kind, "multiValue": False, "options": {}, **more}


class Server:
    """Two folders whose fields can be asked for at any time, and prepared answers to the rest."""

    def __init__(self) -> None:
        self.fields: dict[str, list[dict[str, Any]]] = {
            "Контакти": [_field("name", "Назва"), _field("1", "Телефон", "phoneNumber")],
            "Угоди": [_field("name", "Назва"), _field("3", "Номер рахунку")],
        }
        self.answers: list[httpx.Response] = []
        self.requests: list[httpx.Request] = []
        self.schemas = 0  # how often the fields of a folder were asked for

    def __call__(self, request: httpx.Request) -> httpx.Response:
        names = {f"f{number}": name for number, name in enumerate(self.fields, start=1)}
        _, _, folder = request.url.path.partition("/folders/")
        if request.url.path == "/folders" and not self.answers:
            return httpx.Response(200, json=[{"id": key, "name": n} for key, n in names.items()])
        if folder in names:
            self.schemas += 1
            return httpx.Response(200, json={"id": folder, "fields": self.fields[names[folder]]})
        self.requests.append(request)
        return self.answers.pop(0)

    def add(self, body: object, status: int = 200) -> None:
        self.answers.append(httpx.Response(status, json=body))


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
def api(server: Server) -> Iterator[Api]:
    api = nethunt_api("nh_live_test", "http://test", Unlimited())
    api._client._transport = httpx.MockTransport(server)
    yield api
    api.close()


@pytest.fixture
def nethunt(api: Api, company: Company) -> NetHunt:
    nethunt = NetHunt(api, company.crm)
    nethunt.folders()
    return nethunt


def _record(**fields: object) -> dict[str, object]:
    return {"id": "r1", "folderId": "f1", "updatedAt": 1, "fields": fields}


def test_the_token_goes_with_every_request(nethunt: NetHunt, server: Server) -> None:
    server.add(_record())
    nethunt.record("Контакти", "r1")
    assert server.requests[0].headers["Authorization"] == "Bearer nh_live_test"


# Fields


def test_the_name_of_a_record_is_the_same_field_in_every_language(
    nethunt: NetHunt, server: Server
) -> None:
    server.add(_record(name="Чорний Олег"))
    record = nethunt.record("Контакти", "r1")  # where the workspace calls the field «Назва»
    assert record is not None
    assert record.fields == {"Name": "Чорний Олег"}


def test_a_field_that_holds_several_values_gets_a_list(nethunt: NetHunt, server: Server) -> None:
    server.fields["Контакти"][1]["multiValue"] = True
    server.add({**_record(**{"1": ["+380670001101", "+380670001102"]})}, status=201)
    record = nethunt.create_record("Контакти", {"Телефон": "+380670001101"})
    assert json.loads(server.requests[0].content) == {"fields": {"1": ["+380670001101"]}}
    assert record.fields["Телефон"] == ["+380670001101", "+380670001102"]


def test_several_values_are_written_only_where_they_fit(nethunt: NetHunt, server: Server) -> None:
    phones = ["+380670001101", "+380670001102"]
    with pytest.raises(RejectedError, match="«Телефон» in the folder «Контакти» holds one value"):
        nethunt.set_fields("Контакти", "r1", {"Телефон": phones})
    server.fields["Контакти"][1]["multiValue"] = True
    nethunt.fields("Контакти")
    server.add(_record())
    nethunt.set_fields("Контакти", "r1", {"Телефон": phones})
    assert json.loads(server.requests[-1].content) == {"fields": {"1": phones}}


def test_a_renamed_field_is_written_to_until_the_next_start(
    nethunt: NetHunt, server: Server
) -> None:
    server.add(_record())
    nethunt.set_fields("Контакти", "r1", {"Телефон": "+380670001101"})
    server.fields["Контакти"][1]["name"] = "Мобільний"
    server.add(_record())
    nethunt.set_fields("Контакти", "r1", {"Телефон": "+380670001102"})
    assert json.loads(server.requests[1].content) == {"fields": {"1": "+380670001102"}}


def test_a_field_added_later_is_noticed(nethunt: NetHunt, server: Server) -> None:
    server.add(_record(name="Чорний Олег"))
    nethunt.record("Контакти", "r1")
    server.fields["Контакти"].append(_field("7", "Посада"))
    server.add(_record(name="Чорний Олег", **{"7": "Директор"}))
    record = nethunt.record("Контакти", "r1")
    assert record is not None
    assert record.fields["Посада"] == "Директор"


def test_a_field_that_no_folder_describes_is_asked_about_once(
    nethunt: NetHunt, server: Server
) -> None:
    for _ in range(3):
        server.add(_record(name="Чорний Олег", hidden="?"))
        record = nethunt.record("Контакти", "r1")
        assert record is not None
        assert record.fields == {"Name": "Чорний Олег"}
    assert server.schemas == 2


def test_a_field_that_is_not_there_is_named(nethunt: NetHunt) -> None:
    with pytest.raises(RejectedError, match="has no field «Сума» in the folder «Контакти»"):
        nethunt.create_record("Контакти", {"Сума": 1})


def test_a_record_without_fields_is_not_taken_for_an_empty_one(
    nethunt: NetHunt, server: Server
) -> None:
    server.add({"id": "r1"})
    with pytest.raises(RejectedError, match="a record came without fields"):
        nethunt.record("Контакти", "r1")


# Links


def _linked(server: Server) -> None:
    """Contacts and deals that lead to each other."""
    server.fields["Контакти"].append(_link("5", "Угода", "f2"))
    server.fields["Угоди"].append(_link("6", "Контакт", "f1"))


def _link(field_id: str, name: str, folder: str) -> dict[str, Any]:
    return _field(field_id, name, "folderLink", options={"linkedFolderId": folder})


def test_folders_that_lead_to_each_other_are_no_trap(nethunt: NetHunt, server: Server) -> None:
    _linked(server)
    server.add(_record(name="Чорний Олег", **{"5": "d1"}))
    server.add({"records": [{"id": "d1", "fields": {"name": "Три седани", "6": "r1"}}]})
    record = nethunt.record("Контакти", "r1")
    assert record is not None
    assert record.fields == {"Name": "Чорний Олег", "Угода": "Три седани"}


def test_names_are_read_together_and_what_is_gone_is_asked_about_once(
    nethunt: NetHunt, server: Server
) -> None:
    _linked(server)
    people = [{"id": f"r{n}", "fields": {"name": "x", "5": f"d{n % 3}"}} for n in range(6)]
    server.add({"records": people})
    server.add({"records": [{"id": "d1", "fields": {"name": "Перша"}}]})  # all the deals there are
    server.add({"error": "RECORD_NOT_FOUND"}, status=404)
    server.add({"error": "RECORD_NOT_FOUND"}, status=404)
    records = nethunt.all_records("Контакти")
    assert [record.fields["Угода"] for record in records] == [None, "Перша", None] * 2
    assert len(server.requests) == 4


def test_a_link_to_a_folder_that_cannot_be_seen_stays_an_id(
    nethunt: NetHunt, server: Server
) -> None:
    server.fields["Контакти"].append(_link("5", "Таємне", "f9"))
    server.add(_record(name="Чорний Олег", **{"5": "s1"}))
    record = nethunt.record("Контакти", "r1")
    assert record is not None
    assert record.fields["Таємне"] == "s1"


def test_of_several_namesakes_the_first_one_is_linked(nethunt: NetHunt, server: Server) -> None:
    _linked(server)
    server.add({"records": [{"id": "b2", "fields": {}}, {"id": "a1", "fields": {}}]})
    server.add(_record())
    nethunt.set_fields("Контакти", "r1", {"Угода": "Три седани"})
    assert json.loads(server.requests[-1].content) == {"fields": {"5": "a1"}}


# Pages


def test_an_empty_page_is_not_yet_the_end(nethunt: NetHunt, server: Server) -> None:
    server.add({"events": [], "nextCursor": "c1"})
    server.add({"events": [{"id": "e1", "text": "Дзвінок"}, {"id": "e2"}]})
    found = nethunt.call_logs("Контакти", "r1", datetime(2026, 12, 21, 12, tzinfo=UTC))
    assert found == [CallLog("e1", "Дзвінок"), CallLog("e2", "")]
    asked = dict(server.requests[-1].url.params)
    assert asked == {
        "types": "call", "from": "2026-12-21T12:00:00.000Z", "limit": "1000", "cursor": "c1",
    }  # fmt: skip


def test_changes_are_read_page_after_page(nethunt: NetHunt, server: Server) -> None:
    first = {**_record(name="Перша"), "updatedAt": 1000}
    server.add({"records": [first], "nextSince": "next"})
    server.add({"records": [{**_record(name="Друга"), "updatedAt": 2000}]})
    found = nethunt.changed_since("Угоди", 1000)
    assert found == [
        Change(Record("r1", {"Name": "Перша"}), 1000),
        Change(Record("r1", {"Name": "Друга"}), 2000),
    ]
    assert [request.url.params["since"] for request in server.requests] == ["1000", "next"]


# Refusals


def test_a_record_somebody_else_is_saving_is_written_once_more(
    nethunt: NetHunt, server: Server
) -> None:
    server.add({"error": "RECORD_CONFLICT", "message": "changed meanwhile"}, status=409)
    server.add(_record(**{"1": "+380670001101"}))
    nethunt.set_fields("Контакти", "r1", {"Телефон": "+380670001101"})
    first, second = (json.loads(request.content) for request in server.requests)
    assert first == second == {"fields": {"1": "+380670001101"}}


def test_a_field_that_is_there_already_is_not_sent_twice(
    nethunt: NetHunt, server: Server, company: Company
) -> None:
    server.add({"error": "FIELD_NAME_EXISTS_IN_FOLDER"}, status=409)
    with pytest.raises(ConflictError, match="FIELD_NAME_EXISTS_IN_FOLDER"):
        nethunt.add_field("Контакти", company.crm.folders["contacts"].fields["email"])
    assert len(server.requests) == 1


def test_how_long_to_wait_is_read_from_the_answer(nethunt: NetHunt, server: Server) -> None:
    server.add({"error": "RATE_LIMIT_EXCEEDED", "details": {"retryAfterSeconds": 3600}}, status=429)
    with pytest.raises(UnavailableError) as caught:  # an hour is too long to wait here
        nethunt.folders()
    assert caught.value.retry_after_s == 3600


def test_how_long_to_wait_may_be_in_the_header_only(nethunt: NetHunt, server: Server) -> None:
    refusal = httpx.Response(
        429, json={"error": "RATE_LIMIT_EXCEEDED"}, headers={"Retry-After": "50"}
    )
    server.answers = [refusal]
    with pytest.raises(UnavailableError) as caught:
        nethunt.folders()
    assert caught.value.retry_after_s == 50


@pytest.mark.parametrize("body", [b"slow down", b'{"error": "RATE_LIMIT_EXCEEDED"}'])
def test_a_limit_without_a_time_is_no_surprise(
    nethunt: NetHunt, server: Server, monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    slept: list[float] = []
    monkeypatch.setattr(nethunt._api, "_pace", Pace(sleep=slept.append))
    server.answers = [httpx.Response(429, content=body)]
    assert len(nethunt.folders()) == 2
    assert slept == [1.0]
