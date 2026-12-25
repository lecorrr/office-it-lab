"""NetHunt CRM's public API, version 2: https://nethunt.com/api/docs

Its tokens begin with nh_live_ and are made in Settings, API & MCP. Zapier and Make still use the
older API at /api/v1/zapier, which takes other keys and can neither create folders nor search by
a phone number.
"""

import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any

import httpx

from officeit.adapters.http import BRISK, TIMEOUT, Api, Meter, Pace, retry_after_header
from officeit.core.company import Crm, CrmField
from officeit.core.crm import LiveField
from officeit.core.records import FieldValue, Record, Scalar, texts
from officeit.errors import ConflictError, NotFoundError, RejectedError

BASE_URL = "https://nethunt.com/api/v2"
_PAGE = 1000
_TITLE = "name"  # the id of the field that every record is called by, whatever its label is
_EPOCH = date(1970, 1, 1)
_ONE_DAY = timedelta(days=1)
_DAY_MS = 86_400_000

_WIRE_TYPES = {
    "text": "singleLineText",
    "number": "number",
    "date": "date",
    "phone": "phoneNumber",
    "email": "email",
    "select": "dropdown",
    "user": "user",
    "link": "folderLink",
    "checkbox": "checkbox",
}
# The other types that hold the same kind of value: a person may have chosen one of them.
_TYPES = {wire: name for name, wire in _WIRE_TYPES.items()} | {
    "multiLineText": "text",
    "currency": "number",
}


@dataclass(frozen=True)
class CallLog:
    id: str
    text: str


@dataclass(frozen=True)
class Change:
    record: Record
    at_ms: int


def nethunt_api(token: str, base_url: str, meter: Meter, pace: Pace = BRISK) -> Api:
    headers = {"Authorization": f"Bearer {token}"}
    client = httpx.Client(base_url=base_url, headers=headers, timeout=TIMEOUT)
    return Api("NetHunt", client, meter=meter, retry_after=_retry_after, pace=pace)


class NetHunt:
    """Folders and fields go by their names here. Dates are ISO dates, and links are the names of
    the records they lead to.

    NetHunt itself is spoken to in ids, which stay the same when a person renames something. How a
    value is written depends on the field as the workspace has it, so each folder's fields are read
    before its first use, and again with every full copy.
    """

    def __init__(self, api: Api, crm: Crm) -> None:
        self._api = api
        self._crm = crm
        self._folder_ids: dict[str, str] = {}
        self._fields: dict[str, dict[str, LiveField]] = {}  # folder name -> field id -> field
        self._undescribed: set[str] = set()  # ids that came with a record and with no folder
        # What links lead to: record id -> name, which is empty when the record is gone.
        self._names: dict[str, str] = {}
        self._named: set[str] = set()  # folders whose names have all been read once

    # The workspace

    def folders(self) -> dict[str, str]:
        """Folder name -> id, for every folder this token can read."""
        self._folder_ids = {item["name"]: item["id"] for item in self._api.get("/folders")}
        return dict(self._folder_ids)

    def fields(self, folder: str) -> dict[str, LiveField]:
        return {field.name: field for field in self._read_fields(folder).values()}

    def create_folder(self, name: str, purpose: str) -> None:
        made = self._api.write("POST", "/folders", {"name": name, "description": purpose})
        self._folder_ids[name] = made["id"]

    def add_field(self, folder: str, field: CrmField) -> None:
        body: dict[str, Any] = {
            "name": field.name,
            "type": _WIRE_TYPES[field.type],
            "required": field.required,
        }
        if field.note:
            body["description"] = field.note
        if field.options:
            body["presets"] = list(field.options)
        if field.to is not None:
            linked = self._folder(self._crm.folders[field.to].name)
            body["options"] = {"linkedFolderId": linked}
        path = f"/folders/{self._folder(folder)}/fields"
        _twice_if_busy(partial(self._api.write, "POST", path, body))
        self._fields.pop(folder, None)

    def set_options(self, folder: str, field: str, options: tuple[str, ...]) -> None:
        field_id, _ = self._field(folder, field)
        path = f"/folders/{self._folder(folder)}/fields/{field_id}"
        body = {"presets": list(options)}
        _twice_if_busy(partial(self._api.write, "PATCH", path, body, repeatable=True))
        self._fields.pop(folder, None)

    # Records

    def record(self, folder: str, record_id: str) -> Record | None:
        try:
            found = self._api.get(f"/folders/{self._folder(folder)}/records/{record_id}")
        except NotFoundError:
            return None
        return self._record(folder, found)

    def all_records(self, folder: str) -> list[Record]:
        self._fields.pop(folder, None)
        return [self._record(folder, item) for item in self._filter(folder, None, urgent=False)]

    def find(self, folder: str, field: str, value: str) -> list[Record]:
        """Records with this value. A phone matches however it was typed."""
        field_id, _ = self._field(folder, field)
        condition = {field_id: {"_eq": value}}
        return [self._record(folder, item) for item in self._filter(folder, condition)]

    def changed_since(self, folder: str, since_ms: int) -> list[Change]:
        """Records created or updated at this moment or later, the latest last."""
        path = f"/folders/{self._folder(folder)}/records"
        found: list[Change] = []
        position: str | None = str(since_ms)
        while position is not None:
            page = self._api.get(path, {"since": position, "limit": _PAGE}, urgent=False)
            found += [
                Change(self._record(folder, item), item["updatedAt"]) for item in page["records"]
            ]
            position = page.get("nextSince")
        return found

    def create_record(self, folder: str, fields: Mapping[str, FieldValue]) -> Record:
        path = f"/folders/{self._folder(folder)}/records"
        body = {"fields": self._to_wire(folder, fields)}
        return self._record(folder, self._api.write("POST", path, body))

    def set_fields(self, folder: str, record_id: str, fields: Mapping[str, FieldValue]) -> None:
        """Replace the values of the given fields. Sending the same values twice is harmless."""
        path = f"/folders/{self._folder(folder)}/records/{record_id}"
        body = {"fields": self._to_wire(folder, fields)}
        _twice_if_busy(partial(self._api.write, "PATCH", path, body, repeatable=True))

    def delete_record(self, folder: str, record_id: str) -> None:
        """Move it to the trash, from where a person can bring it back."""
        self._api.write("DELETE", f"/folders/{self._folder(folder)}/records/{record_id}")

    # A record's timeline

    def comment(self, folder: str, record_id: str, text: str) -> None:
        self._api.write("POST", f"{self._timeline(folder, record_id)}/comments", {"text": text})

    def log_call(
        self, folder: str, record_id: str, text: str, started: datetime, seconds: int
    ) -> str:
        body = {"text": text, "time": _utc(started), "duration": seconds * 1000}
        answer = self._api.write("POST", f"{self._timeline(folder, record_id)}/calls", body)
        return str(answer["id"])

    def call_logs(self, folder: str, record_id: str, since: datetime) -> list[CallLog]:
        """Calls that began at this moment or later, the newest first."""
        path = self._timeline(folder, record_id)
        params: dict[str, str | int] = {"types": "call", "from": _utc(since), "limit": _PAGE}
        found: list[CallLog] = []
        while True:
            page = self._api.get(path, params)
            found += [CallLog(item["id"], item.get("text") or "") for item in page["events"]]
            if "nextCursor" not in page:  # an empty page is not yet the end
                return found
            params["cursor"] = page["nextCursor"]

    # Fields, as the workspace has them

    def _read_fields(self, folder: str) -> dict[str, LiveField]:
        answer = self._api.get(f"/folders/{self._folder(folder)}")
        names = {folder_id: name for name, folder_id in self._folder_ids.items()}
        titles = {item.name: item.fields["title"].name for item in self._crm.folders.values()}
        self._fields[folder] = {
            item["id"]: _live_field(item, names, titles.get(folder)) for item in answer["fields"]
        }
        return self._fields[folder]

    def _fields_of(self, folder: str) -> dict[str, LiveField]:
        return self._fields.get(folder) or self._read_fields(folder)

    def _field(self, folder: str, name: str) -> tuple[str, LiveField]:
        for field_id, field in self._fields_of(folder).items():
            if field.name == name:
                return field_id, field
        raise RejectedError(f"NetHunt has no field «{name}» in the folder «{folder}»")

    # Values

    def _record(self, folder: str, item: Mapping[str, Any]) -> Record:
        values = item.get("fields")
        if not isinstance(values, dict):
            raise RejectedError(f"NetHunt: a record came without fields: {sorted(item)}")
        known = self._fields_of(folder)
        if new := values.keys() - known.keys() - self._undescribed:
            known = self._read_fields(folder)  # somebody has added a field in the meantime
            self._undescribed |= new - known.keys()
        named = {
            known[key].name: self._from_wire(known[key], value)
            for key, value in values.items()
            if key in known
        }
        self._remember_name(item)
        return Record(str(item["id"]), named)

    def _from_wire(self, field: LiveField, value: Any) -> FieldValue:
        if field.type == "date" and isinstance(value, int | float):
            return (_EPOCH + timedelta(milliseconds=value)).isoformat()
        if field.to in self._folder_ids:  # else it leads to where this token cannot look
            names = [self._linked_name(field.to, record_id) for record_id in texts(value)]
            found = [name for name in names if name]
            return found[0] if len(found) == 1 else (found or None)
        plain: FieldValue = value
        return plain

    def _to_wire(self, folder: str, fields: Mapping[str, FieldValue]) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for name, value in fields.items():
            field_id, field = self._field(folder, name)
            if value is None:
                found[field_id] = None  # clears the field
                continue
            values = [value] if isinstance(value, str | int | float | Decimal) else value
            wires = [self._wire(field, one) for one in values]
            if not field.many and len(wires) != 1:
                raise RejectedError(f"the field «{name}» in the folder «{folder}» holds one value")
            found[field_id] = wires if field.many else wires[0]
        return found

    def _wire(self, field: LiveField, value: Scalar) -> Any:
        if isinstance(value, Decimal):
            return float(value)
        if field.type == "date":
            return (date.fromisoformat(str(value)) - _EPOCH) // _ONE_DAY * _DAY_MS
        if field.to is not None:
            return self._linked_id(field.to, str(value))
        return value

    # Only names are read here and never whole records: folders may lead to each other in circles.

    def _linked_name(self, folder: str, record_id: str) -> str | None:
        if record_id not in self._names and folder not in self._named:
            # A thousand names cost one request, as much as a single one.
            for item in self._filter(folder, None):
                self._remember_name(item)
            self._named.add(folder)
        if record_id not in self._names:  # created since then, or deleted
            self._names[record_id] = ""
            with suppress(NotFoundError):
                path = f"/folders/{self._folder(folder)}/records/{record_id}"
                self._remember_name(self._api.get(path))
        return self._names[record_id] or None

    def _remember_name(self, item: Mapping[str, Any]) -> None:
        self._names[str(item["id"])] = str(item["fields"].get(_TITLE) or "")

    def _linked_id(self, folder: str, name: str) -> str:
        found = [str(item["id"]) for item in self._filter(folder, {_TITLE: {"_eq": name}})]
        if not found:
            raise RejectedError(f"NetHunt: there is no «{name}» in the folder «{folder}»")
        return min(found)  # ids grow with time, so this is the first of several namesakes

    # Requests

    def _filter(
        self, folder: str, condition: Mapping[str, Any] | None, *, urgent: bool = True
    ) -> Iterator[dict[str, Any]]:
        """Every record that meets the condition, page after page."""
        path = f"/folders/{self._folder(folder)}/records/filter"
        body: dict[str, Any] = {"filter": condition} if condition else {}
        while True:
            # Records are searched with POST, and searching again changes nothing.
            page = self._api.write(
                "POST", path, body, params={"limit": _PAGE}, repeatable=True, urgent=urgent
            )
            yield from page["records"]
            if "nextCursor" not in page:
                return
            body = {**body, "cursor": page["nextCursor"]}

    def _timeline(self, folder: str, record_id: str) -> str:
        return f"/folders/{self._folder(folder)}/records/{record_id}/timeline"

    def _folder(self, name: str) -> str:
        if name not in self._folder_ids:
            self.folders()
        if name not in self._folder_ids:
            raise NotFoundError(f"NetHunt has no folder «{name}», or this token cannot see it")
        return self._folder_ids[name]


def _live_field(
    item: Mapping[str, Any], folders: Mapping[str, str], title: str | None
) -> LiveField:
    linked = (item.get("options") or {}).get("linkedFolderId")
    return LiveField(
        name=title if title and item["id"] == _TITLE else item["name"],
        type=_TYPES.get(item["type"], item["type"]),
        options=tuple(str(preset) for preset in item.get("presets") or ()),
        to=folders.get(linked, linked) if linked else None,
        many=bool(item.get("multiValue")),
        # A record without a name cannot be saved, whatever the field says about itself.
        required=bool(item.get("required")) or item["id"] == _TITLE,
    )


def _twice_if_busy(write: Callable[[], Any]) -> None:
    """NetHunt refuses to save what somebody else is saving at that moment, and changes nothing."""
    try:
        write()
    except ConflictError as error:
        if not any(code in str(error) for code in ("FOLDER_CONFLICT", "RECORD_CONFLICT")):
            raise
        write()


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _retry_after(response: httpx.Response) -> float | None:
    """NetHunt says how long to wait in the body of the answer. A proxy before it may not."""
    try:
        seconds = response.json()["details"]["retryAfterSeconds"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return retry_after_header(response)
    return float(seconds)
