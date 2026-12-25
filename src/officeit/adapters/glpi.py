"""GLPI, the help desk: tickets, equipment, and the computers its agents report.

It is ours and runs next to the integration, so there is no request limit to save on. It gives
times without a zone, in the zone of its PHP; `check_clock` makes sure that is the company's.
"""

import itertools
from collections.abc import Generator, Iterator, Mapping
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from officeit.adapters.http import NO_SECOND_TRY, TIMEOUT, Api
from officeit.core.access import DeskUser
from officeit.core.computers import Computer, Disk, Os
from officeit.core.tickets import NewTicket, Note, Status, Ticket, from_html, to_html
from officeit.errors import AuthError, ConfigError, NotFoundError, RejectedError, UnavailableError

type Item = Mapping[str, Any]

# "Admin" in every GLPI: enough for all of this, and not enough to make anyone an administrator.
_SERVICE_PROFILE = 3
_PAGE = 100
_END_OF_LIST = "ERROR_RANGE_EXCEED_TOTAL"
_NO_SESSION = ("ERROR_SESSION_TOKEN_INVALID", "ERROR_SESSION_TOKEN_MISSING")
_INCIDENT, _REQUEST = 1, 2
_REQUESTER = 1
# Otherwise GLPI takes our own notes for the technician's answer and stops the answer deadline.
_NOT_AN_ANSWER = {"_do_not_compute_takeintoaccount": 1}
_EQUIPMENT = {
    "Computer": "комп'ютер",
    "Monitor": "монітор",
    "Phone": "телефон",
    "Peripheral": "пристрій",
}
_CLOCK_TOLERANCE = timedelta(minutes=5)


class _Session(httpx.Auth):
    """Signs in with the service account when there is no session, or GLPI has forgotten it."""

    requires_response_body = True

    def __init__(self, base_url: str, login: str, password: str) -> None:
        self._base_url = base_url
        self._login = login
        self._basic = httpx.BasicAuth(login, password)
        self._token = ""

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        if not self._token:
            yield from self._sign_in()
        request.headers["Session-Token"] = self._token
        response = yield request
        if response.is_error and any(code in response.text for code in _NO_SESSION):
            yield from self._sign_in()
            request.headers["Session-Token"] = self._token
            yield request

    def _sign_in(self) -> Generator[httpx.Request, httpx.Response]:
        first = httpx.Request("GET", f"{self._base_url}/initSession")
        response = yield next(self._basic.auth_flow(first))
        if response.status_code >= 500:
            raise UnavailableError(f"GLPI: cannot sign in: {response.status_code}")
        if response.is_error:
            reason = " ".join(response.text.split())[:200]
            raise AuthError(f"GLPI: cannot sign in as {self._login}: {reason}")
        self._token = response.json()["session_token"]
        yield httpx.Request(
            "POST",
            f"{self._base_url}/changeActiveProfile",
            json={"profiles_id": _SERVICE_PROFILE},
            headers={"Session-Token": self._token},
        )


def glpi_api(base_url: str, login: str, password: str) -> Api:
    base_url = f"{base_url}/apirest.php"
    auth = _Session(base_url, login, password)
    # It runs on our own machine: when it is down, waiting a few seconds more would only hold up
    # everything else the integration does. The queue and the next round try again.
    client = httpx.Client(base_url=base_url, auth=auth, timeout=TIMEOUT)
    return Api("GLPI", client, pace=NO_SECOND_TRY)


class Glpi:
    def __init__(self, api: Api, zone: ZoneInfo, service_login: str) -> None:
        self._api = api
        self._zone = zone
        self.service_login = service_login

    # Any kind of item, as GLPI calls them: ITILCategory, SLA, Computer and so on.

    def all(self, kind: str, **match: str | int) -> Iterator[Item]:
        """Items whose fields equal the given ones. Linked items are given by their names."""
        return self._matching(kind, {"expand_dropdowns": "true"}, match)

    def numbered(self, kind: str, **match: str | int) -> Iterator[Item]:
        """The same, with linked items given by their numbers."""
        return self._matching(kind, {}, match)

    def _matching(
        self, kind: str, params: Mapping[str, str], match: Mapping[str, str | int]
    ) -> Iterator[Item]:
        search = {f"searchText[{field}]": str(value) for field, value in match.items()}
        for page in self._pages(kind, {**params, **search}):
            # GLPI searches for a part of the text, so "202" also finds "1202".
            yield from (item for item in page if _equal(item, match))

    def _pages(self, kind: str, params: Mapping[str, str]) -> Iterator[list[Item]]:
        for start in itertools.count(step=_PAGE):
            window = {"range": f"{start}-{start + _PAGE - 1}"}
            try:
                page = self._api.get(f"/{kind}", {**params, **window})
            except RejectedError as error:
                # When the last page was full, there is one more to ask for.
                if _END_OF_LIST in str(error):
                    return
                raise
            yield page
            if len(page) < _PAGE:
                return

    def children(self, kind: str, item_id: int, child: str) -> list[Item]:
        path = f"/{kind}/{item_id}/{child}"
        return list(self._api.get(path, {"expand_dropdowns": "true", "range": "0-999"}))

    def add(self, kind: str, **values: object) -> int:
        return int(self._api.write("POST", f"/{kind}", {"input": values})["id"])

    def change(self, kind: str, item_id: int, **values: object) -> None:
        self._api.write("PUT", f"/{kind}/{item_id}", {"input": values}, repeatable=True)

    def remove(self, kind: str, item_id: int, *, for_good: bool = True) -> None:
        params = {"force_purge": "true"} if for_good else None
        self._api.write("DELETE", f"/{kind}/{item_id}", params=params)

    def check_clock(self, now: datetime) -> None:
        session = self._api.get("/getFullSession")["session"]
        theirs = self._time(session["glpi_currenttime"])
        if theirs is None or abs(theirs - now) > _CLOCK_TOLERANCE:
            raise ConfigError(
                f"GLPI's clock shows {session['glpi_currenttime']}, not the time in {self._zone}; "
                "set date.timezone for its PHP, or every deadline will be wrong"
            )

    # Tickets

    def open_ticket(self, ticket: NewTicket) -> int:
        """Open a ticket, or find the one an earlier attempt has opened."""
        found = self._find_ticket(ticket.external_id)
        if found is not None:
            return found
        values: dict[str, object] = {
            "name": ticket.title,
            "content": to_html(ticket.text),
            "externalid": ticket.external_id,
            "itilcategories_id": self.id_of("ITILCategory", ticket.topic),
            "type": _REQUEST if ticket.is_request else _INCIDENT,
            "urgency": ticket.urgency,
        }
        if ticket.login is not None:
            person = self.id_of("User", ticket.login)
            values["_users_id_requester"] = person
            # The words are theirs too. GLPI would sign them with the integration's name.
            values |= {"users_id_recipient": person, "_skip_auto_assign": 1}
        return self.add("Ticket", **values)

    def has_ticket(self, external_id: str) -> bool:
        return self._find_ticket(external_id) is not None

    def _find_ticket(self, external_id: str) -> int | None:
        found = next(self.all("Ticket", externalid=external_id), None)
        return int(found["id"]) if found else None

    def ticket(self, ticket_id: int) -> Ticket:
        return self._ticket(self._api.get(f"/Ticket/{ticket_id}", {"expand_dropdowns": "true"}))

    def changed_tickets(self, since: datetime) -> list[Ticket]:
        """Tickets changed at that moment or later, the latest first."""
        found: list[Ticket] = []
        newest_first = {"sort": "date_mod", "order": "DESC", "expand_dropdowns": "true"}
        for in_trash in ("0", "1"):
            for page in self._pages("Ticket", {**newest_first, "is_deleted": in_trash}):
                fresh = [ticket for ticket in map(self._ticket, page) if ticket.changed_at >= since]
                found.extend(fresh)
                if len(fresh) < len(page):
                    break
        return sorted(found, key=lambda ticket: ticket.changed_at, reverse=True)

    def requester(self, ticket_id: int) -> str | None:
        for link in self.children("Ticket", ticket_id, "Ticket_User"):
            if link["type"] == _REQUESTER:
                return _name(link["users_id"])
        return None

    def set_deadlines(self, ticket_id: int, answer_sla: int, solve_sla: int) -> None:
        self.change("Ticket", ticket_id, slas_id_tto=answer_sla, slas_id_ttr=solve_sla)

    def notes(self, ticket_id: int) -> list[Note]:
        found = self.children("Ticket", ticket_id, "ITILFollowup")
        return sorted((self._note(item) for item in found), key=lambda note: note.id)

    def solution(self, ticket_id: int) -> Note | None:
        """The latest one; a ticket that was opened again has several."""
        found = self.children("Ticket", ticket_id, "ITILSolution")
        return max((self._note(item) for item in found), key=lambda note: note.id, default=None)

    def add_note(
        self,
        ticket_id: int,
        content: str,
        *,
        login: str | None = None,
        private: bool = False,
        reopen: bool = False,
    ) -> int:
        """Write HTML into a ticket, in somebody's name or in the integration's own."""
        values: dict[str, object] = {
            "itemtype": "Ticket",
            "items_id": ticket_id,
            "content": content,
            "is_private": int(private),
            **_NOT_AN_ANSWER,
        }
        if login is not None:
            values["users_id"] = self.id_of("User", login)
        if reopen:
            values["add_reopen"] = 1
        return self.add("ITILFollowup", **values)

    def solve(self, ticket_id: int, text: str) -> None:
        self.add("ITILSolution", itemtype="Ticket", items_id=ticket_id, content=to_html(text))

    def close_ticket(self, ticket_id: int) -> None:
        self.change("Ticket", ticket_id, status=Status.CLOSED.value)

    def attach(self, ticket_id: int, name: str, content: bytes) -> None:
        about = {"name": name, "_filename": [name], "itemtype": "Ticket", "items_id": ticket_id}
        self._api.upload("/Document", {"input": about}, name, content)

    # People and what they have

    def users(self) -> dict[str, DeskUser]:
        """Everybody GLPI knows, by login."""
        profiles: dict[str, set[str]] = {}
        for link in self.all("Profile_User"):
            profiles.setdefault(link["users_id"], set()).add(link["profiles_id"])
        return {
            item["name"]: DeskUser(
                login=item["name"],
                name=" ".join(filter(None, (item["firstname"], item["realname"]))),
                mobile=item["mobile"] or "",
                active=bool(item["is_active"]),
                profiles=frozenset(profiles.get(item["name"], ())),
            )
            for item in self.all("User")
        }

    def put_user(self, login: str, name: str, mobile: str) -> None:
        """Create an ordinary user, or bring them up to date. Nobody gets a password here."""
        first, _, last = name.partition(" ")
        values = {"firstname": first, "realname": last, "mobile": mobile, "is_active": 1}
        found = next(self.all("User", name=login), None)
        if found is None:
            self.add("User", name=login, **values)
        else:
            self.change("User", int(found["id"]), **values)

    def switch_off(self, login: str) -> None:
        self.change("User", self.id_of("User", login), is_active=0)

    def equipment(self) -> dict[str, tuple[str, ...]]:
        """What each person has, by login."""
        found: dict[str, list[str]] = {}
        for kind, label in _EQUIPMENT.items():
            for item in self.all(kind, is_deleted=0, is_template=0):
                login = _name(item["users_id"])
                if login is not None:
                    found.setdefault(login, []).append(f"{label} {item['name']}")
        return {login: tuple(sorted(items)) for login, items in found.items()}

    def computers(self, *, of: str | None = None) -> list[Computer]:
        """All of them, or one person's."""
        return [
            self._computer(int(item["id"]))
            for item in self.all("Computer", is_deleted=0, is_template=0)
            if of is None or of == (_name(item["users_id"]) or _name(item["contact"]))
        ]

    def _computer(self, computer_id: int) -> Computer:
        parts = {"expand_dropdowns": "true", "with_disks": "true", "with_softwares": "true"}
        item = self._api.get(f"/Computer/{computer_id}", parts)
        systems = self.children("Computer", computer_id, "Item_OperatingSystem")
        system = systems[0] if systems else {}
        guards = self.children("Computer", computer_id, "ItemAntivirus")
        active = [guard for guard in guards if guard["is_active"]]
        remote = self.children("Computer", computer_id, "Item_RemoteManagement")
        os_name = _name(system.get("operatingsystems_id")) or ""
        version = _name(system.get("operatingsystemversions_id")) or ""
        kernel = _name(system.get("operatingsystemkernelversions_id")) or ""
        return Computer(
            id=computer_id,
            name=item["name"] or f"без назви №{computer_id}",
            state=_name(item["states_id"]),
            # The person it was given to, or whoever signed in last.
            login=_name(item["users_id"]) or _name(item["contact"]),
            os=_system(os_name),
            os_name=f"{os_name} {version}" if version and "Windows" in os_name else os_name,
            build=_windows_build(kernel),
            seen_at=self._time(item["last_inventory_update"]),
            disks=tuple(_disk(entry["name"]) for entry in item.get("_disks") or ()),
            programs=frozenset(entry["softwares_id"] for entry in item.get("_softwares") or ()),
            antivirus_on=bool(active),
            antivirus_fresh=any(guard["is_uptodate"] for guard in active),
            remote_id=next((r["remoteid"] for r in remote if r["type"] == "rustdesk"), None),
        )

    def id_of(self, kind: str, name: str) -> int:
        found = next(self.all(kind, name=name), None)
        if found is None:
            command = "people apply" if kind == "User" else "desk apply"
            raise NotFoundError(f"GLPI has no {kind} named {name!r}; run `officeit {command}`")
        return int(found["id"])

    def _ticket(self, item: Item) -> Ticket:
        opened, changed = self._time(item["date"]), self._time(item["date_mod"])
        if opened is None or changed is None:
            raise RejectedError(f"GLPI: ticket {item['id']} has no dates")
        return Ticket(
            id=int(item["id"]),
            title=item["name"],
            # Nobody looks at what lies in the trash, so it is as good as closed.
            status=Status.CLOSED if item["is_deleted"] else Status(item["status"]),
            topic=_name(item["itilcategories_id"]),
            external_id=item["externalid"] or "",
            opened_at=opened,
            changed_at=changed,
            answer_by=self._time(item["time_to_own"]),
            solve_by=self._time(item["time_to_resolve"]),
            answered_at=self._time(item["takeintoaccountdate"]),
            solved_at=self._time(item["solvedate"]),
        )

    def _note(self, item: Item) -> Note:
        written = self._time(item["date_creation"])
        if written is None:
            raise RejectedError(f"GLPI: note {item['id']} has no date")
        return Note(
            id=int(item["id"]),
            author=_name(item["users_id"]),
            text=from_html(item["content"] or ""),
            written_at=written,
            private=bool(item.get("is_private")),
        )

    def _time(self, value: str | None) -> datetime | None:
        if not value:
            return None
        return datetime.fromisoformat(value).replace(tzinfo=self._zone)


def _equal(item: Item, match: Mapping[str, str | int]) -> bool:
    return all(str(item.get(field)) == str(value) for field, value in match.items())


def _name(value: object) -> str | None:
    """The name of a linked item; GLPI gives 0 when there is none."""
    return value if isinstance(value, str) and value else None


def _system(name: str) -> Os:
    if "Windows" in name:
        return Os.WINDOWS
    return Os.UBUNTU if name.startswith("Ubuntu") else Os.OTHER


def _windows_build(kernel: str) -> int | None:
    """10.0.26100 is build 26100."""
    parts = kernel.split(".")
    return int(parts[2]) if len(parts) == 3 and parts[0] == "10" and parts[2].isdigit() else None


def _disk(item: Item) -> Disk:
    mounted = item["mountpoint"] or item["name"] or "?"
    return Disk(
        name=mounted,
        total_gb=item["totalsize"] // 1024,
        free_gb=item["freesize"] // 1024,
        encrypted=item["encryption_status"] == 1,
        system=mounted in {"/", "C:"},
    )
