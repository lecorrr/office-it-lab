"""A stand-in for GLPI's REST API and for the address its agents report to.

It repeats what the real one does with the items this project uses. `tests/contract` runs the
same tests against both.
"""

import base64
import json
from collections.abc import Callable, Coroutine
from datetime import datetime
from email.parser import BytesParser
from typing import Any, override

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute

from officeit.core.hours import Schedule
from officeit.fakes.hooks import JsonBody

type Item = dict[str, Any]

_TOKEN = "fake-glpi-session"  # noqa: S105 - opens nothing but the stand-in
_NEW, _SOLVED, _CLOSED = 1, 5, 6
_PROFILES = {1: "Self-Service", 3: "Admin", 4: "Super-Admin", 6: "Technician"}
_ORDINARY = 1

# Which kind of item a field leads to, for `expand_dropdowns`.
_LINKS = {
    "users_id": "User",
    "profiles_id": "Profile",
    "itilcategories_id": "ITILCategory",
    "states_id": "State",
    "holidays_id": "Holiday",
    "users_id_recipient": "User",
}
# The field that ties a part to its parent, when it is not `items_id`.
_PARENTS = {
    "Ticket_User": "tickets_id",
    "CalendarSegment": "calendars_id",
    "Calendar_Holiday": "calendars_id",
}
_PICTURES = ((b"\xff\xd8\xff", (".jpg", ".jpeg")), (b"\x89PNG", (".png",)), (b"GIF8", (".gif",)))
_EQUIPMENT: Item = {"users_id": 0, "contact": None, "serial": None, "states_id": 0,
                    "is_deleted": 0, "is_template": 0}  # fmt: skip
_DEFAULTS: dict[str, Item] = {
    "Ticket": {
        "status": _NEW, "externalid": None, "itilcategories_id": 0, "time_to_own": None,
        "time_to_resolve": None, "takeintoaccountdate": None, "solvedate": None,
        "closedate": None, "slas_id_tto": 0, "slas_id_ttr": 0, "urgency": 3, "type": 1,
        "is_deleted": 0, "users_id_recipient": 0,
    },
    "User": {"firstname": None, "realname": None, "mobile": None, "is_active": 1},
    "Computer": {**_EQUIPMENT, "last_inventory_update": None},
    "Monitor": _EQUIPMENT,
    "Phone": _EQUIPMENT,
    "Peripheral": _EQUIPMENT,
    "ITILFollowup": {"is_private": 0},
}  # fmt: skip


class _GlpiError(Exception):
    def __init__(self, status: int, code: str, text: str = "see the documentation") -> None:
        super().__init__(code, text)
        self.status = status
        self.answer = [code, text]


class _Route(APIRoute):
    """Answers with errors in GLPI's own form: a code and an explanation in a list."""

    @override
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def answer(request: Request) -> Response:
            try:
                return await handle(request)
            except _GlpiError as error:
                return JSONResponse(error.answer, error.status)

        return answer


class FakeGlpi:
    def __init__(
        self,
        login: str,
        password: str,
        agent_password: str,
        now: Callable[[], datetime],
        schedule: Schedule,
    ) -> None:
        self._agent = base64.b64encode(f"agent:{agent_password}".encode()).decode()
        self._login = login
        self._now = now
        self._schedule = schedule
        self._items: dict[str, dict[int, Item]] = {}
        self._last_ids: dict[str, int] = {}
        self.signed_in = 0  # how many sessions there were; only the last one is valid
        self.set_password(password)
        self.down = False
        self._items["Profile"] = {i: {"id": i, "name": name} for i, name in _PROFILES.items()}
        self.add_user(login, "Admin")

    # What people do in GLPI's own pages

    def items(self, kind: str) -> list[Item]:
        return list(self._items.get(kind, {}).values())

    def add(self, kind: str, **values: Any) -> int:
        return self._add(kind, values)

    def add_user(self, login: str, profile: str = "Self-Service", **values: Any) -> int:
        """Through GLPI's own console, which may hand out any profile."""
        number = next(i for i, name in _PROFILES.items() if name == profile)
        user = self._add("User", {"name": login, **values})
        for link in self.items("Profile_User"):
            if link["users_id"] == user:
                link["profiles_id"] = number
        return user

    def set_password(self, password: str) -> None:
        """Give the integration's account a password, which ends the session it had."""
        self._basic = base64.b64encode(f"{self._login}:{password}".encode()).decode()
        self.signed_in += 1

    def user(self, login: str) -> int:
        return int(next(item["id"] for item in self.items("User") if item["name"] == login))

    def write(self, ticket_id: int, login: str, text: str, *, private: bool = False) -> None:
        """A technician writes in a ticket."""
        note = {"itemtype": "Ticket", "items_id": ticket_id, "content": text,
                "is_private": int(private), "users_id": self.user(login)}  # fmt: skip
        self._add("ITILFollowup", note)

    def solve(self, ticket_id: int, login: str, text: str) -> None:
        solution = {"itemtype": "Ticket", "items_id": ticket_id, "content": text}
        self._add("ITILSolution", {**solution, "users_id": self.user(login)})

    def give(self, kind: str, name: str, login: str | None) -> None:
        """Hand a piece of equipment to somebody, or take it back."""
        item = next(item for item in self.items(kind) if item["name"] == name)
        item["users_id"] = self.user(login) if login else 0

    def purge(self, kind: str, item_id: int) -> None:
        del self._items[kind][item_id]

    # The interface

    def router(self) -> APIRouter:
        api = APIRouter(route_class=_Route)
        routes: tuple[tuple[str, str, Callable[..., Any]], ...] = (
            ("GET", "/apirest.php/initSession", self._init_session),
            ("POST", "/apirest.php/changeActiveProfile", self._change_profile),
            ("GET", "/apirest.php/getFullSession", self._full_session),
            ("POST", "/apirest.php/Document", self._upload),
            ("GET", "/apirest.php/{kind}", self._list),
            ("POST", "/apirest.php/{kind}", self._create),
            ("GET", "/apirest.php/{kind}/{item_id}", self._read),
            ("PUT", "/apirest.php/{kind}/{item_id}", self._update),
            ("DELETE", "/apirest.php/{kind}/{item_id}", self._delete),
            ("GET", "/apirest.php/{kind}/{item_id}/{child}", self._children),
            ("POST", "/front/inventory.php", self._inventory),
        )
        for method, path, endpoint in routes:
            api.add_api_route(path, endpoint, methods=[method])
        return api

    def _init_session(self, request: Request) -> Item:
        self._up()
        if request.headers.get("Authorization") != f"Basic {self._basic}":
            raise _GlpiError(401, "ERROR_GLPI_LOGIN")
        self.signed_in += 1
        return {"session_token": f"{_TOKEN}-{self.signed_in}"}

    def _check(self, request: Request) -> None:
        self._up()
        if request.headers.get("Session-Token") != f"{_TOKEN}-{self.signed_in}":
            raise _GlpiError(401, "ERROR_SESSION_TOKEN_INVALID")

    def _up(self) -> None:
        if self.down:
            raise _GlpiError(503, "ERROR_MAINTENANCE")

    def _change_profile(self, request: Request) -> bool:
        self._check(request)
        return True

    def _full_session(self, request: Request) -> Item:
        self._check(request)
        return {"session": {"glpi_currenttime": self._time()}}

    def _list(self, request: Request, kind: str) -> JSONResponse:
        self._check(request)
        query = request.query_params
        in_trash = query.get("is_deleted") == "1"
        found = [item for item in self.items(kind) if bool(item.get("is_deleted")) == in_trash]
        for name, value in query.items():
            if name.startswith("searchText["):
                field = name.removeprefix("searchText[").removesuffix("]")
                found = [i for i in found if value.lower() in str(i.get(field) or 0).lower()]
        if "sort" in query:
            found.sort(key=lambda i: (i[query["sort"]], i["id"]), reverse=query["order"] == "DESC")
        first, last = map(int, query.get("range", "0-49").split("-"))
        if found and first >= len(found):
            raise _GlpiError(400, "ERROR_RANGE_EXCEED_TOTAL")
        page = found[first : last + 1]
        status = 200 if len(page) == len(found) else 206
        return JSONResponse([self._shown(item, request) for item in page], status_code=status)

    def _create(self, request: Request, kind: str, body: JsonBody) -> JSONResponse:
        self._check(request)
        item_id = self._add(kind, {"users_id": self.user(self._login), **body["input"]})
        return JSONResponse({"id": item_id, "message": ""}, status_code=201)

    def _read(self, request: Request, kind: str, item_id: int) -> Item:
        self._check(request)
        item = self._shown(self._item(kind, item_id), request)
        if "with_softwares" in request.query_params:
            item["_softwares"] = [{"softwares_id": name} for name in item.pop("programs", ())]
        if "with_disks" in request.query_params:
            item["_disks"] = [{"name": disk} for disk in item.pop("disks", ())]
        return item

    def _update(self, request: Request, kind: str, item_id: int, body: JsonBody) -> list[Item]:
        self._check(request)
        item = self._item(kind, item_id)
        item.update(body["input"], date_mod=self._time())
        if kind == "Ticket":
            self._set_deadlines(item)
            if item["status"] == _CLOSED and not item["closedate"]:
                item["closedate"] = self._time()
        return [{str(item_id): True, "message": ""}]

    def _delete(self, request: Request, kind: str, item_id: int) -> list[Item]:
        self._check(request)
        item = self._item(kind, item_id)
        if "is_deleted" in item and "force_purge" not in request.query_params:
            item.update(is_deleted=1, date_mod=self._time())
        else:
            del self._items[kind][item_id]
        return [{str(item_id): True, "message": ""}]

    def _children(self, request: Request, kind: str, item_id: int, child: str) -> list[Item]:
        self._check(request)
        self._item(kind, item_id)
        own = _PARENTS.get(child, "items_id")
        parts = [
            item
            for item in self.items(child)
            if item.get(own) == item_id and item.get("itemtype", kind) == kind
        ]
        return [self._shown(item, request) for item in parts]

    async def _upload(self, request: Request) -> JSONResponse:
        self._check(request)
        head = f"Content-Type: {request.headers['Content-Type']}\r\n\r\n".encode()
        form = BytesParser().parsebytes(head + await request.body())
        about, file = (part.get_payload(decode=True) for part in form.walk() if part is not form)
        values = json.loads(bytes(about))["input"]
        # GLPI corrects the extension of a picture and then looks for it under the old name.
        starts = [start for start, _ in _PICTURES if bytes(file).startswith(start)]
        if starts and not any(
            start in starts and values["name"].lower().endswith(ends) for start, ends in _PICTURES
        ):
            raise _GlpiError(400, "ERROR_GLPI_ADD", f"Файл {values['name']} відсутній.")
        document = self._add("Document", {"name": values["name"], "content": file})
        link = {"itemtype": values["itemtype"], "items_id": values["items_id"]}
        self._add("Document_Item", {"documents_id": document, **link})
        return JSONResponse({"id": document, "message": ""}, status_code=201)

    def _inventory(self, request: Request, body: JsonBody) -> JSONResponse:
        if request.headers.get("Authorization") != f"Basic {self._agent}":
            return JSONResponse({"status": "error", "message": "Access denied."}, status_code=401)
        return JSONResponse(self.take_inventory(body))

    def take_inventory(self, body: JsonBody) -> Item:
        """What a GLPI Agent sends. A computer is recognised by its serial number."""
        content = body["content"]
        serial = content["bios"]["ssn"]
        known = next((i for i in self.items("Computer") if i["serial"] == serial), None)
        person = content["hardware"].get("lastloggeduser")
        logins = {item["name"]: item["id"] for item in self.items("User")}
        computer = known or self._item("Computer", self._add("Computer", {"serial": serial}))
        computer.update(
            name=content["hardware"]["name"],
            contact=person,
            users_id=computer["users_id"] or logins.get(person, 0),
            last_inventory_update=self._time(),
            programs=[item["name"] for item in content.get("softwares", ())],
            disks=[_disk(drive) for drive in content.get("drives", ())],
        )
        self._replace_parts(computer["id"], content)
        return {"status": "ok", "expiration": 24}

    def _replace_parts(self, computer_id: int, content: Item) -> None:
        system = content["operatingsystem"]
        parts: dict[str, list[Item]] = {
            "Item_OperatingSystem": [
                {
                    "operatingsystems_id": system["full_name"],
                    "operatingsystemversions_id": system.get("version", 0),
                    "operatingsystemkernelversions_id": system.get("kernel_version", 0),
                }
            ],
            "ItemAntivirus": [
                {
                    "name": a["name"],
                    "is_active": int(a["enabled"]),
                    "is_uptodate": int(a["uptodate"]),
                }
                for a in content.get("antivirus", ())
            ],
            "Item_RemoteManagement": [
                {"remoteid": r["id"], "type": r["type"]} for r in content.get("remote_mgmt", ())
            ],
        }
        for kind, items in parts.items():
            for old in [i["id"] for i in self.items(kind) if i["items_id"] == computer_id]:
                del self._items[kind][old]
            for item in items:
                self._add(kind, {"itemtype": "Computer", "items_id": computer_id, **item})

    # How the items behave

    def _add(self, kind: str, values: Item) -> int:
        items = self._items.setdefault(kind, {})
        # A number is never given twice, also when its item has been deleted for good.
        item_id = max(self._last_ids.get(kind, 0), *items, 0) + 1
        self._last_ids[kind] = item_id
        now = self._time()
        plain = {
            name: value for name, value in values.items() if not name.startswith(("_", "add_"))
        }
        item = {"id": item_id, "name": None, **_DEFAULTS.get(kind, {}), **plain}
        items[item_id] = item | {"date": now, "date_mod": now, "date_creation": now}
        effects = {
            "Ticket": self._ticket_added,
            "User": self._user_added,
            "ITILFollowup": self._note_added,
            "ITILSolution": self._solution_added,
        }
        if kind in effects:
            effects[kind](items[item_id], values)
        return item_id

    def _ticket_added(self, ticket: Item, values: Item) -> None:
        if "_users_id_requester" in values:
            person = {"tickets_id": ticket["id"], "users_id": values["_users_id_requester"]}
            self._add("Ticket_User", {**person, "type": 1})
        if "_skip_auto_assign" not in values:
            ticket["users_id_recipient"] = self.user(self._login)
        self._set_deadlines(ticket)

    def _user_added(self, user: Item, _values: Item) -> None:
        self._add("Profile_User", {"users_id": user["id"], "profiles_id": _ORDINARY})

    def _note_added(self, note: Item, values: Item) -> None:
        ticket = self._item("Ticket", note["items_id"])
        ticket["date_mod"] = self._time()
        if "_do_not_compute_takeintoaccount" not in values:
            self._answered(ticket, note["users_id"])
        if values.get("add_reopen"):
            ticket.update(status=_NEW, solvedate=None, closedate=None)

    def _solution_added(self, solution: Item, _values: Item) -> None:
        ticket = self._item("Ticket", solution["items_id"])
        self._answered(ticket, solution["users_id"])
        ticket.update(status=_SOLVED, solvedate=self._time(), date_mod=self._time())

    def _answered(self, ticket: Item, user_id: int) -> None:
        people = [
            i["users_id"] for i in self.items("Ticket_User") if i["tickets_id"] == ticket["id"]
        ]
        if user_id not in people and not ticket["takeintoaccountdate"]:
            ticket["takeintoaccountdate"] = self._time()

    def _set_deadlines(self, ticket: Item) -> None:
        """In working time from the moment the ticket was opened."""
        opened = datetime.fromisoformat(ticket["date"]).replace(tzinfo=self._schedule.zone)
        for field, deadline in (("slas_id_tto", "time_to_own"), ("slas_id_ttr", "time_to_resolve")):
            if ticket[field]:
                minutes = self._item("SLA", ticket[field])["number_time"]
                due = self._schedule.add_working_minutes(opened, minutes)
                ticket[deadline] = f"{due:%Y-%m-%d %H:%M:%S}"

    def _item(self, kind: str, item_id: int) -> Item:
        item = self._items.get(kind, {}).get(item_id)
        if item is None:
            raise _GlpiError(404, "ERROR_ITEM_NOT_FOUND")
        return item

    def _shown(self, item: Item, request: Request) -> Item:
        if "expand_dropdowns" not in request.query_params:
            return dict(item)
        return {field: self._by_name(field, value) for field, value in item.items()}

    def _by_name(self, field: str, value: Any) -> Any:
        kind = _LINKS.get(field)
        if kind is None or not isinstance(value, int) or not value:
            return value
        return self._item(kind, value)["name"]

    def _time(self) -> str:
        return f"{self._now().astimezone(self._schedule.zone):%Y-%m-%d %H:%M:%S}"


def _disk(drive: Item) -> Item:
    return {
        "name": drive.get("letter") or drive.get("type"),
        "mountpoint": drive.get("letter") or drive.get("type"),
        "totalsize": drive["total"],
        "freesize": drive["free"],
        "encryption_status": int(drive.get("encrypt_status") == "Yes"),
    }
