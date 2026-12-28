"""The part of NetHunt's public API v2 that this project uses: https://nethunt.com/api/docs"""

import hashlib
import hmac
import re
import secrets
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from itertools import count
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from officeit.core.company import Crm, CrmField
from officeit.fakes.hooks import Hook, JsonBody, silent

type Fields = dict[str, Any]
type Event = dict[str, Any]

_VALUE_TYPES = {
    "singleLineText": "STRING",
    "multiLineText": "STRING",
    "email": "STRING",
    "phoneNumber": "STRING",
    "dropdown": "STRING",
    "number": "NUMBER",
    "currency": "NUMBER",
    "checkbox": "BOOLEAN",
    "date": "DATE",
    "user": "PERSON",
    "folderLink": "RECORD",
}
_TYPES = {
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
_DAY_MS = 86_400_000
_EPOCH = date(1970, 1, 1)
_MINUTE = timedelta(minutes=1)
# How a value has to arrive. NetHunt converts nothing.
_RIGHT: dict[str, tuple[str, Callable[[Any], bool]]] = {
    "STRING": ("a string", lambda value: isinstance(value, str)),
    "NUMBER": ("a number", lambda value: type(value) in {int, float}),
    "BOOLEAN": ("a boolean", lambda value: isinstance(value, bool)),
    "DATE": (
        "midnight UTC in epoch milliseconds",
        lambda value: type(value) is int and value % _DAY_MS == 0,
    ),
    "PERSON": ("an email", lambda value: isinstance(value, str) and "@" in value),
    "RECORD": ("the id of a record", lambda value: isinstance(value, str)),
}


class Refusal(Exception):
    """An answer other than 2xx, in the form NetHunt gives it."""

    def __init__(
        self, status: int, code: str, message: str, *, wait_s: int | None = None, **details: object
    ) -> None:
        super().__init__(message)
        self.status = status
        # The documentation has this in the body, as details.retryAfterSeconds.
        self.headers = {} if wait_s is None else {"Retry-After": str(wait_s)}
        self.body = {"error": code, "message": message, "traceId": secrets.token_hex(8)}
        if details:
            self.body["details"] = details  # type: ignore[assignment]  # the only nested value


def answer_refusal(_request: Request, refusal: Exception) -> Response:
    assert isinstance(refusal, Refusal)  # noqa: S101 - registered for nothing else
    return JSONResponse(refusal.body, status_code=refusal.status, headers=refusal.headers)


@dataclass
class _Field:
    id: str
    name: str
    type: str
    presets: list[str] = field(default_factory=list)
    linked: str | None = None  # the id of the folder that a link leads to
    many: bool = False
    required: bool = False
    description: str = ""


@dataclass
class _Folder:
    id: str
    name: str
    fields: list[_Field]
    # The workflows that call the integration: they fire when one of these fields changes.
    watched: frozenset[str] = frozenset()
    key: str = ""

    def field(self, name: str) -> _Field | None:
        return next((item for item in self.fields if item.name == name), None)

    def by_key(self, key: str, field_keys: str) -> _Field:
        for item in self.fields:
            if key == (item.name if field_keys == "label" else item.id):
                return item
        raise _invalid(f'Unknown field "{key}"')


@dataclass
class _Record:
    """Values are as a person sees them: a date as 2026-12-31, a link as the other record's name."""

    id: str
    folder: _Folder
    fields: Fields
    created: datetime
    updated: datetime

    @property
    def title(self) -> str:
        """What links show, whatever this folder calls the field."""
        (name,) = [item.name for item in self.folder.fields if item.id == "name"]
        return str(self.fields.get(name, ""))


@dataclass
class FakeNetHunt:
    email: str
    token: str
    now: Callable[[], datetime]
    hook: Hook = silent
    folders: list[_Folder] = field(default_factory=list)
    records: dict[str, _Record] = field(default_factory=dict)
    comments: list[Event] = field(default_factory=list)
    call_logs: list[Event] = field(default_factory=list)
    history: list[Event] = field(default_factory=list)
    requests: int = 0
    # The next write is carried out, and its answer is lost.
    lose_next_answer: bool = False
    per_minute: int = 0  # refuse what is over it; the trial has 30, and 0 means no limit
    page: int = 1000  # the most records or events in one answer
    reserved: set[str] = field(default_factory=set)  # names that a field may not have
    _refusals: dict[str, int] = field(default_factory=dict)  # how many, by the folder's id
    _numbers: Iterator[int] = field(default_factory=count)
    _admitted: list[datetime] = field(default_factory=list)  # within the last minute

    # What people do in the CRM's own window

    def set_up(self, crm: Crm, watched: dict[str, tuple[str, ...]]) -> None:
        """A workspace as `officeit crm apply` leaves it, with the workflows of the guide."""
        for key, folder in crm.folders.items():
            fields = [
                _described(item, number) for number, item in enumerate(folder.fields.values())
            ]
            fires = frozenset(folder.fields[name].name for name in watched.get(key, ()))
            self.folders.append(_Folder(folder_id(key), folder.name, fields, fires, key))

    def refuse(self, folder: str, times: int) -> None:
        """Answers the next requests about one folder with 429, whoever else is asking."""
        self._refusals[folder_id(folder)] = times

    def add(self, folder: str, fields: Fields) -> str:
        """A person creates a record."""
        record = self._create(self._folder_named(folder), fields)
        self._fire(record, set(fields))
        return record.id

    def edit(self, record_id: str, fields: Fields) -> None:
        """A person changes a record."""
        record = self.records[record_id]
        self._fire(record, self._change(record, fields))

    def drop_field(self, folder: str, name: str) -> None:
        found = self._folder_named(folder)
        found.fields = [item for item in found.fields if item.name != name]

    def fields_of(self, record_id: str) -> Fields:
        return self.records[record_id].fields

    def logs_of(self, record_id: str) -> list[str]:
        return [item["text"] for item in self.call_logs if item["recordId"] == record_id]

    def router(self) -> APIRouter:
        router = APIRouter()
        one_folder, one_record = "/folders/{folder_id}", "/folders/{folder_id}/records/{record_id}"
        routes: list[tuple[str, str, Callable[..., Any], int]] = [
            ("GET", "/folders", self._list_folders, 200),
            ("POST", "/folders", self._create_folder, 200),
            ("GET", one_folder, self._get_folder, 200),
            ("POST", f"{one_folder}/fields", self._add_field, 200),
            ("PATCH", f"{one_folder}/fields/{{field_id}}", self._update_field, 200),
            ("GET", f"{one_folder}/records", self._updated_records, 200),
            ("POST", f"{one_folder}/records", self._create_record, 201),
            ("POST", f"{one_folder}/records/filter", self._filter, 200),
            ("GET", f"{one_folder}/timeline", self._timeline, 200),
            ("GET", one_record, self._get_record, 200),
            ("PATCH", one_record, self._update_record, 200),
            ("DELETE", one_record, self._delete_record, 204),
            ("GET", f"{one_record}/timeline", self._timeline, 200),
            ("POST", f"{one_record}/timeline/comments", self._create_comment, 201),
            ("POST", f"{one_record}/timeline/calls", self._create_call, 201),
        ]
        for method, path, endpoint, status in routes:
            router.add_api_route(path, endpoint, methods=[method], status_code=status)
        return router

    # Folders and fields

    def _list_folders(self, request: Request) -> list[dict[str, Any]]:
        self._admit(request)
        return [{"id": folder.id, "name": folder.name} for folder in self.folders]

    def _get_folder(self, request: Request, folder_id: str) -> dict[str, Any]:
        self._admit(request)
        return self._show_folder(self._folder(folder_id))

    def _create_folder(self, request: Request, body: JsonBody) -> dict[str, Any]:
        self._admit(request)
        if not body.get("name"):
            raise _invalid("name should not be empty")
        if any(folder.name == body["name"] for folder in self.folders):
            raise _invalid(f'Folder "{body["name"]}" already exists')
        folder = _Folder(
            secrets.token_hex(12), body["name"], [_Field("name", "Name", _TYPES["text"])]
        )
        self.folders.append(folder)
        return self._show_folder(folder)

    def _add_field(self, request: Request, folder_id: str, body: JsonBody) -> dict[str, Any]:
        self._admit(request)
        folder = self._folder(folder_id)
        self._append_field(folder, body)
        return self._show_folder(folder)

    def _update_field(
        self, request: Request, folder_id: str, field_id: str, body: JsonBody
    ) -> dict[str, Any]:
        self._admit(request)
        folder = self._folder(folder_id)
        found = folder.by_key(field_id, "id")
        if found.id == "name":
            raise Refusal(409, "FIELD_PROTECTED", "The built-in name field cannot be changed")
        if body.keys() & {"type", "valueType"}:
            raise Refusal(400, "IMMUTABLE_PROPERTY", "The type of a field cannot be changed")
        found.name = body.get("name", found.name)
        found.presets = _presets(body, found.presets)
        return self._show_folder(folder)

    def _append_field(self, folder: _Folder, body: Mapping[str, Any]) -> None:
        kind = body.get("type")
        if not body.get("name") or kind not in _VALUE_TYPES:
            raise Refusal(400, "INVALID_FIELD_TYPE", f"Unsupported field type {kind!r}")
        if body["name"] in self.reserved:
            raise Refusal(400, "LABEL_RESERVED", f"{body['name']} is reserved")
        if folder.field(body["name"]):
            raise Refusal(409, "FIELD_NAME_EXISTS_IN_FOLDER", f"{body['name']} is there already")
        linked = body.get("options", {}).get("linkedFolderId")
        if (kind == "folderLink") != (linked is not None):
            raise Refusal(400, "INVALID_FIELD_OPTIONS", "linkedFolderId belongs to a folderLink")
        if linked is not None:
            self._folder(linked)
        folder.fields.append(
            _Field(
                id=str(
                    max((int(item.id) for item in folder.fields if item.id != "name"), default=0)
                    + 1
                ),
                name=body["name"],
                type=kind,
                presets=_presets(body, []),
                linked=linked,
                many=kind == "folderLink" or bool(body.get("multiValue")),
                required=bool(body.get("required")),
                description=body.get("description", ""),
            )
        )

    def _show_folder(self, folder: _Folder) -> dict[str, Any]:
        shown = [
            {
                "id": item.id,
                "name": item.name,
                "description": item.description,
                "type": item.type,
                "valueType": _VALUE_TYPES[item.type],
                "multiValue": item.many,
                "groupName": "Details",
                "required": item.required,
                **({"presets": item.presets} if item.presets else {}),
                "options": {"linkedFolderId": item.linked} if item.linked else {},
            }
            for item in folder.fields
        ]
        return {"id": folder.id, "name": folder.name, "fields": shown}

    # Records

    def _get_record(
        self, request: Request, folder_id: str, record_id: str, fieldKeys: str = "id"
    ) -> dict[str, Any]:
        self._admit(request)
        return self._shown(self._record(folder_id, record_id), fieldKeys)

    def _create_record(
        self, request: Request, folder_id: str, body: JsonBody, fieldKeys: str = "id"
    ) -> dict[str, Any]:
        self._admit(request)
        folder = self._folder(folder_id)
        fields = self._accepted(folder, body, fieldKeys)
        lacking = [
            item.name for item in folder.fields if item.required and not fields.get(item.name)
        ]
        if lacking:
            raise _invalid(f"Required fields are empty: {', '.join(lacking)}")
        record = self._create(folder, fields)
        self._maybe_lose()
        return self._shown(record, fieldKeys)

    def _update_record(
        self,
        request: Request,
        folder_id: str,
        record_id: str,
        body: JsonBody,
        fieldKeys: str = "id",
    ) -> dict[str, Any]:
        self._admit(request)
        record = self._record(folder_id, record_id)
        self._change(record, self._accepted(record.folder, body, fieldKeys))
        self._maybe_lose()
        return self._shown(record, fieldKeys)

    def _delete_record(self, request: Request, folder_id: str, record_id: str) -> Response:
        self._admit(request)
        del self.records[self._record(folder_id, record_id).id]
        return Response(status_code=204)

    def _updated_records(
        self,
        request: Request,
        folder_id: str,
        since: str | None = None,
        limit: int = 100,
        fieldKeys: str = "id",
    ) -> dict[str, Any]:
        self._admit(request)
        begin, skip = self._position(since)
        found = [r for r in self._in(self._folder(folder_id)) if _ms(r.updated) >= begin]
        found.sort(key=lambda record: record.updated)
        size = min(limit, self.page)
        answer: dict[str, Any] = {
            "records": [self._shown(record, fieldKeys) for record in found[skip : skip + size]]
        }
        if skip + size < len(found):
            answer["nextSince"] = f"next.{begin}.{skip + size}"
        return answer

    def _position(self, since: str | None) -> tuple[int, int]:
        """The moment to read from, and how many records of that window have been read."""
        if since is None:
            return _ms(self.now() - timedelta(hours=24)), 0
        if token := re.fullmatch(r"next\.(\d+)\.(\d+)", since):
            return int(token[1]), int(token[2])
        return _moment_ms(since), 0

    def _filter(
        self,
        request: Request,
        folder_id: str,
        body: JsonBody,
        limit: int = 100,
        fieldKeys: str = "id",
    ) -> dict[str, Any]:
        self._admit(request)
        folder = self._folder(folder_id)
        wanted = body.get("filter") or {}
        found = [r for r in self._in(folder) if self._meets(r, wanted, fieldKeys)]
        skip, size = int(body.get("cursor", 0)), min(limit, self.page)
        page = [self._shown(record, fieldKeys) for record in found[skip : skip + size]]
        answer: dict[str, Any] = {"records": page, "sort": [{"created": 1}]}
        if "cursor" not in body:
            answer["total"] = len(found)
        if skip + size < len(found):
            answer["nextCursor"] = str(skip + size)
        return answer

    def _meets(self, record: _Record, wanted: Mapping[str, Any], field_keys: str) -> bool:
        for key, condition in wanted.items():
            found = record.folder.by_key(key, field_keys)
            have = self._to_wire(found, record.fields.get(found.name))
            tests = condition if isinstance(condition, dict) else {"_eq": condition}
            if not all(_test(name, found.type, have, value) for name, value in tests.items()):
                return False
        return True

    # The timeline

    def _timeline(
        self,
        request: Request,
        folder_id: str,
        record_id: str | None = None,
        types: str = "comment,call,file,record_created,record_updated",
        begin: Annotated[str, Query(alias="from")] = "0",
        cursor: int = 0,
        limit: int = 100,
        fieldKeys: str = "id",
    ) -> dict[str, Any]:
        self._admit(request)
        folder = self._folder(folder_id)
        if record_id is not None:
            self._record(folder_id, record_id)
        found = [
            event
            for event in (*self.comments, *self.call_logs, *self.history)
            if event["type"] in types.split(",")
            and event["time"] >= _moment_ms(begin)
            and (record_id is None or event["recordId"] == record_id)
            and event["recordId"] in self.records
            and self.records[event["recordId"]].folder is folder
        ]
        found.sort(key=lambda event: event["time"], reverse=True)
        size = min(limit, self.page)
        page = [
            self._show_event(folder, event, fieldKeys) for event in found[cursor : cursor + size]
        ]
        answer: dict[str, Any] = {"events": page}
        if cursor + size < len(found):
            answer["nextCursor"] = str(cursor + size)
        return answer

    def _create_comment(
        self, request: Request, folder_id: str, record_id: str, body: JsonBody
    ) -> Event:
        self._admit(request)
        event = self._note(folder_id, record_id, "comment", body, _ms(self.now()))
        self.comments.append(event)
        self._maybe_lose()
        return event

    def _create_call(
        self, request: Request, folder_id: str, record_id: str, body: JsonBody
    ) -> Event:
        self._admit(request)
        duration = body.get("duration", 0)
        if not isinstance(duration, int) or duration < 0:
            raise _invalid("duration must be a non-negative integer")
        time = _moment_ms(str(body["time"])) if "time" in body else _ms(self.now())
        event = self._note(folder_id, record_id, "call", body, time) | {"duration": duration}
        self.call_logs.append(event)
        self._maybe_lose()
        return event

    def _note(self, folder_id: str, record_id: str, kind: str, body: Fields, time: int) -> Event:
        record = self._record(folder_id, record_id)
        if not str(body.get("text", "")).strip():
            raise _invalid("text should not be empty")
        record.updated = self.now()  # a note counts as a change, as in the real one
        return self._event(record, kind, time) | {"text": body["text"]}

    def _event(self, record: _Record, kind: str, time: int) -> Event:
        return {
            "id": secrets.token_hex(12),
            "recordId": record.id,
            "time": time,
            "timeISO": _stamp(datetime.fromtimestamp(time / 1000, UTC)),
            "pinned": False,
            "creator": {"name": "Інтеграція", "email": self.email},
            "type": kind,
        }

    def _show_event(self, folder: _Folder, event: Event, field_keys: str) -> Event:
        def key(name: str) -> str:
            found = folder.field(name)
            return name if field_keys == "label" or found is None else found.id

        shown = dict(event)
        for part in ("fields", "changes"):
            if part in event:
                shown[part] = {key(name): value for name, value in event[part].items()}
        return shown

    # Behind the scenes

    def _admit(self, request: Request) -> None:
        self.requests += 1
        given = request.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {self.token}".encode()):
            raise Refusal(401, "UNAUTHORIZED", "Missing or invalid bearer token")
        for folder, times in self._refusals.items():
            if times and folder in request.url.path:
                self._refusals[folder] = times - 1
                raise _too_many(wait_s=1)
        if self.per_minute:
            self._take_a_turn()

    def _take_a_turn(self) -> None:
        now = self.now()
        self._admitted = [moment for moment in self._admitted if now - moment < _MINUTE]
        if len(self._admitted) >= self.per_minute:
            left = _MINUTE - (now - self._admitted[0])
            # Whole seconds, rounded down: whoever waits exactly that long is a little early.
            raise _too_many(wait_s=int(left.total_seconds()))
        self._admitted.append(now)

    def _maybe_lose(self) -> None:
        if self.lose_next_answer:
            self.lose_next_answer = False
            raise Refusal(502, "UPSTREAM_ERROR", "Downstream service returned an unmapped failure")

    def _create(self, folder: _Folder, fields: Fields) -> _Record:
        self._check_names(folder, fields)
        now = self.now()
        # Ids grow with time, as MongoDB's do: the oldest of two duplicates sorts first.
        record_id = f"{int(now.timestamp()):08x}{next(self._numbers):016x}"
        record = _Record(record_id, folder, dict(fields), now, now)
        self.records[record.id] = record
        self.history.append(
            self._event(record, "record_created", _ms(now)) | {"fields": self._wire(record)}
        )
        return record

    def _change(self, record: _Record, fields: Fields) -> set[str]:
        self._check_names(record.folder, fields)
        before = self._wire(record)
        changed = {name for name, value in fields.items() if record.fields.get(name) != value}
        record.fields.update(fields)
        record.fields = {name: value for name, value in record.fields.items() if value is not None}
        record.updated = self.now()
        after = self._wire(record)
        changes = {
            name: {
                side: values[name]
                for side, values in (("old", before), ("new", after))
                if name in values
            }
            for name in changed
        }
        event = self._event(record, "record_updated", _ms(record.updated))
        self.history.append(event | {"changes": changes})
        return changed

    def _check_names(self, folder: _Folder, fields: Fields) -> None:
        for name in fields:
            folder.by_key(name, "label")

    def _fire(self, record: _Record, changed: set[str]) -> None:
        if changed & record.folder.watched:
            self.hook("nethunt", {"folder": record.folder.key, "recordId": record.id})

    def _folder(self, folder_id: str) -> _Folder:
        for folder in self.folders:
            if folder.id == folder_id:
                return folder
        raise Refusal(404, "FOLDER_NOT_FOUND", f"Folder {folder_id} not found")

    def _folder_named(self, name: str) -> _Folder:
        return next(folder for folder in self.folders if name in {folder.name, folder.key})

    def _record(self, folder_id: str, record_id: str) -> _Record:
        folder = self._folder(folder_id)
        record = self.records.get(record_id)
        if record is None or record.folder is not folder:
            message = f'Record "{record_id}" not found in folder "{folder_id}"'
            raise Refusal(404, "RECORD_NOT_FOUND", message, kind="RECORD")
        return record

    def _in(self, folder: _Folder) -> list[_Record]:
        return [record for record in self.records.values() if record.folder is folder]

    # Values: what a person sees on one side, and what the API speaks on the other

    def _shown(self, record: _Record, field_keys: str) -> dict[str, Any]:
        values = self._wire(record)
        return {
            "id": record.id,
            "folderId": record.folder.id,
            "createdAt": _ms(record.created),
            "createdISO": _stamp(record.created),
            "updatedAt": _ms(record.updated),
            "updatedISO": _stamp(record.updated),
            "fields": {
                item.name if field_keys == "label" else item.id: values[item.name]
                for item in record.folder.fields
                if item.name in values
            },
        }

    def _wire(self, record: _Record) -> Fields:
        shown = {
            item.name: self._to_wire(item, record.fields.get(item.name))
            for item in record.folder.fields
        }
        return {name: value for name, value in shown.items() if value not in (None, "")}

    def _to_wire(self, item: _Field, value: Any) -> Any:
        if isinstance(value, list):
            return [self._to_wire(item, one) for one in value]
        if value is None:
            return None
        if item.type == "date":
            return (date.fromisoformat(value) - _EPOCH).days * _DAY_MS
        if item.type == "folderLink":
            linked = self._in(self._folder(str(item.linked)))
            return next((other.id for other in linked if other.title == value), None)
        return value

    def _accepted(self, folder: _Folder, body: Fields, field_keys: str) -> Fields:
        fields = body.get("fields")
        if not isinstance(fields, dict):
            raise _invalid("fields must be an object")
        accepted = {}
        for key, value in fields.items():
            item = folder.by_key(key, field_keys)
            if value is None or not item.many:
                accepted[item.name] = None if value is None else self._from_wire(item, value)
            elif isinstance(value, list):
                accepted[item.name] = [self._from_wire(item, one) for one in value]
            else:
                raise _invalid(f'Field "{item.name}" expects an array')
        return accepted

    def _from_wire(self, item: _Field, value: Any) -> Any:
        expected, is_right = _RIGHT[_VALUE_TYPES[item.type]]
        if not is_right(value):
            raise _invalid(f'Field "{item.name}" expects {expected}')
        if item.type == "date":
            return (_EPOCH + timedelta(milliseconds=value)).isoformat()
        if item.type == "folderLink":
            linked = self.records.get(value)
            if linked is None or linked.folder.id != item.linked:
                raise _invalid(f'Field "{item.name}" expects {expected}')
            return linked.title
        return value


def _described(item: CrmField, number: int) -> _Field:
    linked = folder_id(item.to) if item.to else None
    field_id = str(number) if number else "name"
    return _Field(
        id=field_id,
        name=item.name,
        type=_TYPES[item.type],
        presets=list(item.options),
        linked=linked,
        many=linked is not None,
        required=item.required,
        description=item.note,
    )


def _presets(body: Mapping[str, Any], otherwise: list[str]) -> list[str]:
    presets = list(body.get("presets", otherwise))
    if len(set(presets)) != len(presets):
        raise Refusal(400, "DUPLICATE_PRESET", "Duplicate preset value")
    return presets


def _test(operator: str, kind: str, have: Any, value: Any) -> bool:
    if operator != "_eq":
        raise _invalid(f"This stand-in does not know the operator {operator}")
    if isinstance(have, list):
        return any(_test(operator, kind, one, value) for one in have)
    if kind == "phoneNumber":  # the number counts, and neither its form nor the country's code
        return _subscriber(have) == _subscriber(value)
    if isinstance(have, str):
        return have.lower() == str(value).lower()
    return bool(have == value)


def _subscriber(number: Any) -> str:
    return re.sub(r"\D", "", str(number))[-9:]


def _invalid(message: str) -> Refusal:
    return Refusal(400, "INVALID_REQUEST", message)


def _too_many(wait_s: int) -> Refusal:
    return Refusal(429, "RATE_LIMIT_EXCEEDED", "RATE_LIMIT_EXCEEDED", wait_s=wait_s)


def folder_id(key: str) -> str:
    """The same id on every start, so the n8n workflows in the repository work as they are."""
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def _ms(moment: datetime) -> int:
    return round(moment.timestamp() * 1000)


def _moment_ms(value: str) -> int:
    if value.isdigit():
        return int(value)
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as error:
        raise _invalid(f'must be an ISO 8601 date-time, got "{value}"') from error
    return _ms(moment if moment.tzinfo else moment.replace(tzinfo=UTC))


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
