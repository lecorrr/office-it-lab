"""The office PBX: writes its configuration, reloads it, and collects its finished calls."""

import json
import os
import secrets
from collections.abc import Sequence
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, BeforeValidator, ConfigDict, ValidationError

from officeit.adapters.http import TIMEOUT, Api
from officeit.core.calls import Call, Direction
from officeit.core.company import Company, Person
from officeit.core.phones import to_e164
from officeit.errors import RejectedError
from officeit.pbx import PbxOptions, phones, render

ARI_USER = "officeit"
# Reloaded in this order, so a queue never refers to a phone that does not exist yet.
_MODULES = ("res_pjsip.so", "app_queue.so", "pbx_config.so")


class OfficeMode(StrEnum):
    AUTO = "auto"
    OPEN = "open"
    CLOSED = "closed"


def asterisk_api(base_url: str, password: str) -> Api:
    client = httpx.Client(base_url=base_url, auth=(ARI_USER, password), timeout=TIMEOUT)
    return Api("Asterisk", client)


class Pbx:
    def __init__(self, api: Api, office_dir: Path, state_file: Path, options: PbxOptions) -> None:
        self._api = api
        self._office_dir = office_dir
        self._state_file = state_file
        self._options = options

    def extensions(self) -> dict[str, str]:
        """Extension -> login, as last deployed."""
        return {extension: item["login"] for extension, item in self._state().items()}

    def password(self, extension: str) -> str:
        return self._state()[extension]["password"]

    def deploy(self, company: Company, staff: Sequence[Person]) -> None:
        """Make the PBX serve exactly these people. A new holder of a number gets a new password."""
        old = self._state()
        new: dict[str, dict[str, str]] = {}
        for person in staff:
            if person.extension is None:
                continue
            known = old.get(person.extension, {})
            same_holder = known.get("login") == person.login
            password = known["password"] if same_holder else secrets.token_hex(16)
            new[person.extension] = {"login": person.login, "password": password}
        passwords = {extension: item["password"] for extension, item in new.items()}
        files = render(company, phones(company, staff, passwords), self._options)
        for name, text in files.items():
            _write(self._office_dir / name, text, mode=0o640)
        self.reload()
        # Saved last: if the reload fails, the next plan still shows the change as missing.
        _write(self._state_file, json.dumps(new, indent=2), mode=0o600)

    def reload(self) -> None:
        for module in _MODULES:
            self._api.write("PUT", f"/ari/asterisk/modules/{module}", repeatable=True)

    def set_mode(self, mode: OfficeMode) -> None:
        params = {"variable": "OFFICE_MODE", "value": mode.value}
        self._api.write("POST", "/ari/asterisk/variable", params=params, repeatable=True)

    def online(self) -> dict[str, bool]:
        """Extension -> whether a phone is registered for it right now."""
        answer = self._api.get("/ari/endpoints/PJSIP")
        states = {item["resource"]: item["state"] == "online" for item in answer}
        return {extension: states.get(extension, False) for extension in self.extensions()}

    def _state(self) -> dict[str, dict[str, str]]:
        if not self._state_file.exists():
            return {}
        state: dict[str, dict[str, str]] = json.loads(self._state_file.read_text(encoding="utf-8"))
        return state


def _write(path: Path, text: str, mode: int) -> None:
    """Replace a file in one step, so nobody reads half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.new")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(text)
    temporary.replace(path)


def _none_if_empty(value: object) -> object:
    return None if value == "" else value


class _SpooledCall(BaseModel):
    """What the dialplan writes when a call ends (see [finished] in extensions.conf.j2)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    direction: Direction
    client: str
    started: int
    answered: int | None
    ended: int
    extension: Annotated[str | None, BeforeValidator(_none_if_empty)]
    queue: Annotated[str | None, BeforeValidator(_none_if_empty)]
    recording: Annotated[str | None, BeforeValidator(_none_if_empty)]
    hours: Literal["open", "closed"]


class Spool:
    """The folder where the PBX leaves one file per finished call."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def files(self) -> list[Path]:
        return sorted(self._folder.glob("*.json"))

    def read(self, path: Path) -> Call:
        try:
            item = _SpooledCall.model_validate_json(path.read_bytes())
        except ValidationError as error:
            raise RejectedError(f"{path.name} is not a call: {error.errors()[0]['msg']}") from error
        answered = None if item.answered is None else _moment(item.answered)
        return Call(
            source="pbx",
            id=item.id,
            direction=item.direction,
            client=to_e164(item.client),
            started=_moment(item.started),
            answered=answered,
            ended=_moment(item.ended),
            extension=item.extension,
            queue=item.queue,
            recording=item.recording if answered else None,
            during_hours=item.hours == "open",
        )

    def set_aside(self, path: Path) -> None:
        """Keep an unreadable file for a person to look at, out of the way of the others."""
        bad = self._folder / "unreadable"
        bad.mkdir(exist_ok=True)
        path.replace(bad / path.name)


def _moment(epoch: int) -> datetime:
    return datetime.fromtimestamp(epoch, UTC)
