"""NetHunt CRM's integration API: https://nethunt.com/integration-api"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from officeit.adapters.http import TIMEOUT, Api, Meter
from officeit.core.records import FieldValue, Record
from officeit.errors import NotFoundError, RejectedError

BASE_URL = "https://nethunt.com/api/v1/zapier"
_BEGINNING = datetime(2000, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class CallLog:
    id: str
    record_id: str
    text: str


def nethunt_api(email: str, api_key: str, base_url: str, meter: Meter) -> Api:
    client = httpx.Client(base_url=base_url, auth=(email, api_key), timeout=TIMEOUT)
    return Api("NetHunt", client, meter=meter)


class NetHunt:
    def __init__(self, api: Api, time_zone: str) -> None:
        self._api = api
        self._time_zone = time_zone
        self._folder_ids: dict[str, str] = {}

    def whoami(self) -> str:
        answer = self._api.get("/triggers/auth-test")
        user = answer[0] if isinstance(answer, list) else answer
        return str(user["user"]["emailAddress"])

    def folders(self) -> dict[str, str]:
        """Folder name -> id, for every folder this account can read."""
        self._folder_ids = {
            item["name"]: item["id"] for item in self._api.get("/triggers/readable-folder")
        }
        return dict(self._folder_ids)

    def fields(self, folder: str) -> tuple[str, ...]:
        answer = self._api.get(f"/triggers/folder-field/{self._folder(folder)}")
        return tuple(item["name"] for item in answer)

    def record(self, folder: str, record_id: str) -> Record | None:
        found = self._api.get(
            f"/searches/find-record/{self._folder(folder)}", {"recordId": record_id}
        )
        return _record(found[0]) if found else None

    def all_records(self, folder: str) -> list[Record]:
        """Every record of a folder, in one request.

        Listing records created since long ago is the only way the API has to read a whole
        folder: a search returns one record unless told otherwise.
        """
        path = f"/triggers/new-record/{self._folder(folder)}"
        return [_record(item) for item in self._api.get(path, _since(_BEGINNING), urgent=False)]

    def created_since(self, folder: str, since: datetime) -> list[Record]:
        path = f"/triggers/new-record/{self._folder(folder)}"
        return [_record(item) for item in self._api.get(path, _since(since))]

    def call_logs_since(self, folder: str, since: datetime) -> list[CallLog]:
        answer = self._api.get(f"/triggers/new-call-log/{self._folder(folder)}", _since(since))
        return [CallLog(item["callLogId"], item["recordId"], item["text"]) for item in answer]

    def create_record(self, folder: str, fields: Mapping[str, FieldValue]) -> Record:
        body = {"timeZone": self._time_zone, "fields": _plain(fields)}
        answer = self._api.write("POST", f"/actions/create-record/{self._folder(folder)}", body)
        return Record(answer["recordId"], answer["fields"])

    def set_fields(self, record_id: str, fields: Mapping[str, FieldValue]) -> None:
        """Replace the values of the given fields. Sending the same values twice is harmless."""
        actions = {
            name: {"overwrite": True, "add": value} for name, value in _plain(fields).items()
        }
        self._api.write(
            "POST",
            f"/actions/update-record/{record_id}",
            {"fieldActions": actions},
            repeatable=True,
        )

    def comment(self, record_id: str, text: str) -> None:
        self._api.write("POST", f"/actions/create-comment/{record_id}", {"text": text})

    def log_call(self, record_id: str, text: str, started: datetime, seconds: int) -> str:
        """Add a call to a record's timeline. NetHunt counts its length in minutes."""
        body = {"text": text, "time": _utc(started), "duration": -(-seconds // 60)}
        answer = self._api.write("POST", f"/actions/create-call-log/{record_id}", body)
        return str(answer["callLogId"])

    def _folder(self, name: str) -> str:
        if name not in self._folder_ids:
            self.folders()
        if name not in self._folder_ids:
            raise NotFoundError(f"NetHunt has no folder «{name}», or this account cannot see it")
        return self._folder_ids[name]


def _record(item: Mapping[str, Any]) -> Record:
    if not isinstance(item.get("fields"), dict):
        raise RejectedError(f"NetHunt: a record came without fields: {sorted(item)}")
    return Record(str(item["recordId"]), item["fields"])


def _since(moment: datetime) -> dict[str, str]:
    return {"since": _utc(moment)}


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _plain(fields: Mapping[str, FieldValue]) -> dict[str, FieldValue]:
    """Decimals as JSON numbers, everything else as it is."""
    return {
        name: float(value) if isinstance(value, Decimal) else value
        for name, value in fields.items()
    }
