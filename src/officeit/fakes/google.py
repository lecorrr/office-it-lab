"""The part of Google's Directory API that manages accounts and groups."""

import hmac
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from officeit.fakes.hooks import JsonBody

_NEVER = "1970-01-01T00:00:00.000Z"


@dataclass
class FakeGoogle:
    token: str
    domain: str
    now: Callable[[], datetime]
    users: dict[str, dict[str, Any]] = field(default_factory=dict)
    members: dict[str, set[str]] = field(default_factory=dict)
    signed_out: list[str] = field(default_factory=list)
    # How many times a group says that it has never heard of an account created just now.
    unseen_for: int = 0
    page_size: int = 200

    def set_up(self, groups: list[str]) -> None:
        self.members |= {f"{group}@{self.domain}": set() for group in groups}

    def add(
        self, login: str, name: str, org_unit: str, groups: tuple[str, ...], **more: Any
    ) -> None:
        given, _, family = name.partition(" ")
        email = f"{login}@{self.domain}"
        self.users[email] = {
            "id": secrets.token_hex(10),
            "primaryEmail": email,
            "name": {"givenName": given, "familyName": family},
            "suspended": False,
            "orgUnitPath": org_unit,
            "isAdmin": False,
            "isDelegatedAdmin": False,
            "isEnrolledIn2Sv": True,
            "lastLoginTime": self.now().isoformat(),
            **more,
        }
        for group in groups:
            self.members[f"{group}@{self.domain}"].add(email)

    def groups_of(self, login: str) -> set[str]:
        email = f"{login}@{self.domain}"
        return {name.partition("@")[0] for name, emails in self.members.items() if email in emails}

    def user(self, login: str) -> dict[str, Any]:
        return self.users[f"{login}@{self.domain}"]

    def router(self) -> APIRouter:
        router = APIRouter()
        router.add_api_route("/users", self._user_list, methods=["GET"])
        router.add_api_route("/users", self._insert, methods=["POST"])
        router.add_api_route("/users/{key}", self._patch, methods=["PATCH"])
        router.add_api_route("/users/{key}/signOut", self._sign_out, methods=["POST"])
        router.add_api_route("/groups/{group}/members", self._member_list, methods=["GET"])
        router.add_api_route("/groups/{group}/members", self._join, methods=["POST"])
        path = "/groups/{group}/members/{key}"
        router.add_api_route(path, self._leave, methods=["DELETE"], status_code=204)
        return router

    def _user_list(self, request: Request, domain: str, pageToken: str = "") -> dict[str, Any]:
        self._admit(request)
        users = [user for user in self.users.values() if domain == self.domain]
        return self._page("users", users, pageToken)

    def _insert(self, request: Request, body: JsonBody) -> dict[str, Any]:
        self._admit(request)
        email = body["primaryEmail"]
        if email in self.users:
            raise HTTPException(409, "Entity already exists.")
        if len(body.get("password", "")) < 8:
            raise HTTPException(400, "Invalid Password")
        extra = {"isEnrolledIn2Sv": False, "lastLoginTime": _NEVER}
        name = f"{body['name']['givenName']} {body['name']['familyName']}"
        self.add(email.partition("@")[0], name, body["orgUnitPath"], (), **extra)
        self.users[email]["changePasswordAtNextLogin"] = body.get("changePasswordAtNextLogin")
        return self.users[email]

    def _patch(self, request: Request, key: str, body: JsonBody) -> dict[str, Any]:
        self._admit(request)
        user = self._user(key)
        user.update(body)
        return user

    def _sign_out(self, request: Request, key: str) -> None:
        self._admit(request)
        self._user(key)
        self.signed_out.append(key.partition("@")[0])

    def _member_list(self, request: Request, group: str, pageToken: str = "") -> dict[str, Any]:
        self._admit(request)
        emails = sorted(self._group(group))
        return self._page(
            "members", [{"email": email, "role": "MEMBER"} for email in emails], pageToken
        )

    def _join(self, request: Request, group: str, body: JsonBody) -> dict[str, Any]:
        self._admit(request)
        members = self._group(group)
        if self.unseen_for and self._user(body["email"])["lastLoginTime"] == _NEVER:
            self.unseen_for -= 1
            raise HTTPException(404, "Resource Not Found: memberKey")
        if body["email"] in members:
            raise HTTPException(409, "Member already exists.")
        members.add(body["email"])
        return body

    def _leave(self, request: Request, group: str, key: str) -> None:
        self._admit(request)
        if key not in self._group(group):
            raise HTTPException(404, "Resource Not Found: memberKey")
        self._group(group).discard(key)

    def _admit(self, request: Request) -> None:
        given = request.headers.get("Authorization", "")
        if not hmac.compare_digest(given, f"Bearer {self.token}"):
            raise HTTPException(401, "Invalid Credentials")

    def _user(self, email: str) -> dict[str, Any]:
        if email not in self.users:
            raise HTTPException(404, "Resource Not Found: userKey")
        return self.users[email]

    def _group(self, email: str) -> set[str]:
        if email not in self.members:
            raise HTTPException(404, "Resource Not Found: groupKey")
        return self.members[email]

    def _page(self, key: str, items: list[dict[str, Any]], token: str) -> dict[str, Any]:
        start = int(token or 0)
        end = start + self.page_size
        more = {"nextPageToken": str(end)} if end < len(items) else {}
        return {key: items[start:end], **more} if items else {}
