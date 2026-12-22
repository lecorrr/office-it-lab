"""NetHunt's integration API, as documented at https://nethunt.com/integration-api"""

import base64
import hashlib
import hmac
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from officeit.core.company import Crm
from officeit.fakes.hooks import Hook, JsonBody, silent

type Fields = dict[str, Any]


@dataclass
class _Folder:
    id: str
    name: str
    fields: list[str]
    # The workflows that call the integration: they fire when one of these fields changes.
    watched: frozenset[str] = frozenset()
    key: str = ""


@dataclass
class _Record:
    id: str
    folder: _Folder
    fields: Fields
    created: datetime
    updated: datetime


@dataclass
class FakeNetHunt:
    email: str
    api_key: str
    now: Callable[[], datetime]
    hook: Hook = silent
    folders: list[_Folder] = field(default_factory=list)
    records: dict[str, _Record] = field(default_factory=dict)
    comments: list[dict[str, Any]] = field(default_factory=list)
    call_logs: list[dict[str, Any]] = field(default_factory=list)
    requests: int = 0
    # Set to a status to break the next write after it has been carried out.
    lose_next_answer: bool = False
    _numbers: Iterator[int] = field(default_factory=count)

    def set_up(self, crm: Crm, watched: dict[str, tuple[str, ...]]) -> None:
        """Create the folders and fields a person would create by following the setup guide."""
        for key, folder in crm.folders.items():
            names = [item.name for item in folder.fields.values()]
            fires = frozenset(folder.fields[name].name for name in watched.get(key, ()))
            self.folders.append(_Folder(folder_id(key), folder.name, names, fires, key))

    def add(self, folder: str, fields: Fields) -> str:
        """A person creates a record in the CRM's own window."""
        record = self._create(self._folder_named(folder), fields)
        self._fire(record, set(fields))
        return record.id

    def edit(self, record_id: str, fields: Fields) -> None:
        """A person changes a record in the CRM's own window."""
        record = self.records[record_id]
        changed = {name for name, value in fields.items() if record.fields.get(name) != value}
        record.fields.update(fields)
        record.updated = self.now()
        self._fire(record, changed)

    def fields_of(self, record_id: str) -> Fields:
        return self.records[record_id].fields

    def logs_of(self, record_id: str) -> list[str]:
        return [item["text"] for item in self.call_logs if item["recordId"] == record_id]

    def router(self) -> APIRouter:
        router = APIRouter()
        read: list[tuple[str, Callable[..., Any]]] = [
            ("/triggers/auth-test", self._auth_test),
            ("/triggers/readable-folder", self._folder_list),
            ("/triggers/writable-folder", self._folder_list),
            ("/triggers/folder-field/{folder_id}", self._field_list),
            ("/searches/find-record/{folder_id}", self._find),
            ("/triggers/new-record/{folder_id}", self._new_records),
            ("/triggers/updated-record/{folder_id}", self._updated_records),
            ("/triggers/new-call-log/{folder_id}", self._new_call_logs),
            ("/triggers/new-comment/{folder_id}", self._new_comments),
        ]
        write: list[tuple[str, Callable[..., Any]]] = [
            ("/actions/create-record/{folder_id}", self._create_record),
            ("/actions/update-record/{record_id}", self._update_record),
            ("/actions/create-comment/{record_id}", self._create_comment),
            ("/actions/create-call-log/{record_id}", self._create_call_log),
            ("/actions/delete-record/{record_id}", self._delete_record),
        ]
        for path, endpoint in read:
            router.add_api_route(path, endpoint, methods=["GET"])
        for path, endpoint in write:
            router.add_api_route(path, endpoint, methods=["POST"])
        return router

    # Reads

    def _auth_test(self, request: Request) -> list[dict[str, Any]]:
        self._admit(request)
        return [{"user": {"personalName": "Інтеграція", "emailAddress": self.email}}]

    def _folder_list(self, request: Request) -> list[dict[str, str]]:
        self._admit(request)
        return [{"id": folder.id, "name": folder.name} for folder in self.folders]

    def _field_list(self, request: Request, folder_id: str) -> list[dict[str, str]]:
        self._admit(request)
        return [{"name": name} for name in self._folder(folder_id).fields]

    def _find(
        self,
        request: Request,
        folder_id: str,
        recordId: str | None = None,
        query: str | None = None,
        limit: int = 1,
    ) -> list[dict[str, Any]]:
        self._admit(request)
        folder = self._folder(folder_id)
        if recordId is None and query is None:
            raise HTTPException(400, "recordId or query is required")
        found = [record for record in self.records.values() if record.folder is folder]
        if recordId is not None:
            found = [record for record in found if record.id == recordId]
        elif query:
            name, _, value = query.partition(":")
            found = [r for r in found if value.lower() in str(r.fields.get(name, "")).lower()]
        return [self._shown(record) for record in found[:limit]]

    def _new_records(
        self,
        request: Request,
        folder_id: str,
        since: datetime | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        self._admit(request)
        found = self._records_since(folder_id, since, lambda record: record.created)
        return [self._shown(record) for record in found[:limit]]

    def _updated_records(
        self,
        request: Request,
        folder_id: str,
        since: datetime | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        self._admit(request)
        found = self._records_since(folder_id, since, lambda record: record.updated)
        return [self._shown(record) for record in found[:limit]]

    def _new_call_logs(
        self, request: Request, folder_id: str, since: datetime | None = None
    ) -> list[dict[str, Any]]:
        self._admit(request)
        return self._items_since(self.call_logs, folder_id, since)

    def _new_comments(
        self, request: Request, folder_id: str, since: datetime | None = None
    ) -> list[dict[str, Any]]:
        self._admit(request)
        return self._items_since(self.comments, folder_id, since)

    # Writes

    def _create_record(self, request: Request, folder_id: str, body: JsonBody) -> dict[str, Any]:
        self._admit(request)
        if not body.get("timeZone") or not isinstance(body.get("fields"), dict):
            raise HTTPException(400, "timeZone and fields are required")
        record = self._create(self._folder(folder_id), body["fields"])
        self._maybe_lose()
        return {
            "recordId": record.id,
            "createdAt": _stamp(record.created),
            "fields": record.fields,
        }

    def _update_record(
        self, request: Request, record_id: str, body: JsonBody, overwrite: bool = False
    ) -> dict[str, Any]:
        self._admit(request)
        record = self._record(record_id)
        actions = body.get("fieldActions")
        if not isinstance(actions, dict):
            raise HTTPException(400, "fieldActions are required")
        self._check_names(record.folder, actions)
        for name, action in actions.items():
            replace = action.get("overwrite", overwrite)
            if replace and "remove" in action:
                raise HTTPException(400, "overwrite and remove cannot be combined")
            current = [] if replace else _as_list(record.fields.get(name))
            kept = [value for value in current if value not in _as_list(action.get("remove"))]
            values = [*kept, *_as_list(action.get("add"))]
            record.fields[name] = values[0] if len(values) == 1 else values or None
        record.updated = self.now()
        self._maybe_lose()
        return {
            "recordId": record.id,
            "updatedAt": _stamp(record.updated),
            "fields": record.fields,
        }

    def _create_comment(self, request: Request, record_id: str, body: JsonBody) -> dict[str, Any]:
        self._admit(request)
        item = self._note(record_id, body, id_name="commentId")
        self.comments.append(item)
        self._maybe_lose()
        return {"commentId": item["commentId"], "createdAt": item["createdAt"]}

    def _create_call_log(self, request: Request, record_id: str, body: JsonBody) -> dict[str, Any]:
        self._admit(request)
        item = self._note(record_id, body, id_name="callLogId")
        started = datetime.fromisoformat(body["time"]) if "time" in body else self.now()
        minutes = body.get("duration", 0)
        if not isinstance(minutes, int | float) or minutes < 0:
            raise HTTPException(400, "duration must be a number of minutes")
        ended = started + timedelta(minutes=minutes)
        item |= {"time": _stamp(started), "duration": minutes, "endTime": _stamp(ended)}
        self.call_logs.append(item)
        self._maybe_lose()
        return {"callLogId": item["callLogId"], "createdAt": item["createdAt"]}

    def _delete_record(self, request: Request, record_id: str) -> dict[str, Any]:
        self._admit(request)
        del self.records[self._record(record_id).id]
        return {}

    # Behind the scenes

    def _admit(self, request: Request) -> None:
        self.requests += 1
        expected = base64.b64encode(f"{self.email}:{self.api_key}".encode()).decode()
        given = request.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode(), f"Basic {expected}".encode()):
            raise HTTPException(401, "Unauthorized")

    def _maybe_lose(self) -> None:
        if self.lose_next_answer:
            self.lose_next_answer = False
            raise HTTPException(504, "Gateway Timeout")

    def _create(self, folder: _Folder, fields: Fields) -> _Record:
        self._check_names(folder, fields)
        now = self.now()
        # Ids grow with time, as MongoDB's do: the oldest of two duplicates sorts first.
        record_id = f"{int(now.timestamp()):08x}{next(self._numbers):016x}"
        record = _Record(record_id, folder, dict(fields), now, now)
        self.records[record.id] = record
        return record

    def _check_names(self, folder: _Folder, fields: Fields) -> None:
        unknown = [name for name in fields if name not in folder.fields]
        if unknown:
            raise HTTPException(400, f"unknown fields: {', '.join(unknown)}")

    def _note(self, record_id: str, body: Fields, id_name: str) -> dict[str, Any]:
        record = self._record(record_id)
        if not body.get("text"):
            raise HTTPException(400, "text is required")
        note_id = secrets.token_hex(12)
        return {
            "id": note_id,
            id_name: note_id,
            "recordId": record.id,
            "folderId": record.folder.id,
            "createdAt": _stamp(self.now()),
            "text": body["text"],
        }

    def _fire(self, record: _Record, changed: set[str]) -> None:
        if changed & record.folder.watched:
            self.hook("nethunt", {"folder": record.folder.key, "recordId": record.id})

    def _folder(self, folder_id: str) -> _Folder:
        for folder in self.folders:
            if folder.id == folder_id:
                return folder
        raise HTTPException(404, "no such folder")

    def _folder_named(self, name: str) -> _Folder:
        return next(folder for folder in self.folders if name in {folder.name, folder.key})

    def _record(self, record_id: str) -> _Record:
        if record_id not in self.records:
            raise HTTPException(404, "no such record")
        return self.records[record_id]

    def _records_since(
        self, folder_id: str, since: datetime | None, moment: Callable[[_Record], datetime]
    ) -> list[_Record]:
        folder = self._folder(folder_id)
        limit = since or self.now() - timedelta(hours=24)
        found = [r for r in self.records.values() if r.folder is folder and moment(r) > limit]
        return sorted(found, key=moment)

    def _items_since(
        self, items: list[dict[str, Any]], folder_id: str, since: datetime | None
    ) -> list[dict[str, Any]]:
        folder = self._folder(folder_id)
        limit = since or self.now() - timedelta(hours=24)
        return [
            item
            for item in items
            if item["folderId"] == folder.id and datetime.fromisoformat(item["createdAt"]) > limit
        ]

    def _shown(self, record: _Record) -> dict[str, Any]:
        return {
            "id": secrets.token_hex(8),  # of the event, not of the record
            "recordId": record.id,
            "createdAt": _stamp(record.created),
            "updatedAt": _stamp(record.updated),
            "fields": record.fields,
        }


def folder_id(key: str) -> str:
    """The same id on every start, so the n8n workflows in the repository work as they are."""
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
