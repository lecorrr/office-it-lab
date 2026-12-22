"""Google Workspace accounts and groups through the Admin SDK's Directory API."""

from collections.abc import Generator, Iterable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from google.auth.exceptions import GoogleAuthError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.service_account import Credentials

from officeit.adapters.http import TIMEOUT, Api
from officeit.core.access import Account
from officeit.errors import AuthError, ConfigError, ConflictError, NotFoundError, UnavailableError

BASE_URL = "https://admin.googleapis.com/admin/directory/v1"
SCOPES = (
    "https://www.googleapis.com/auth/admin.directory.user",
    "https://www.googleapis.com/auth/admin.directory.user.security",
    "https://www.googleapis.com/auth/admin.directory.group.member",
)
_NEVER = "1970-01-01T00:00:00.000Z"  # what Google reports before the first sign-in
_THROTTLE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded"}


class ServiceAccount(httpx.Auth):
    """Signs requests as a service account acting for an administrator."""

    def __init__(self, key_file: Path, admin_email: str) -> None:
        self._admin = admin_email
        try:
            self._credentials = Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
                str(key_file), scopes=SCOPES, subject=admin_email
            )
        except (OSError, ValueError) as error:
            raise ConfigError(f"cannot use the Google key file {key_file}: {error}") from error

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        if not self._credentials.valid:
            self._sign_in()
        request.headers["Authorization"] = f"Bearer {self._credentials.token}"
        yield request

    def _sign_in(self) -> None:
        try:
            self._credentials.refresh(Request())
        except TransportError as error:
            raise UnavailableError(f"Google: cannot reach the sign-in service: {error}") from error
        except GoogleAuthError as error:
            raise AuthError(f"Google: cannot sign in as {self._admin}: {error}") from error


def google_api(auth: httpx.Auth, base_url: str) -> Api:
    client = httpx.Client(base_url=base_url, auth=auth, timeout=TIMEOUT)
    return Api("Google", client, throttled=throttled)


class Directory:
    def __init__(self, api: Api, domain: str) -> None:
        self._api = api
        self._domain = domain

    def accounts(self, groups: Iterable[str]) -> dict[str, Account]:
        """Every account of the domain, with its membership of the given groups."""
        memberships: dict[str, set[str]] = {}
        for group in groups:
            for member in self._pages(f"/groups/{self._email(group)}/members", "members"):
                memberships.setdefault(str(member.get("email", "")).lower(), set()).add(group)
        accounts = {}
        for user in self._pages("/users", "users", domain=self._domain):
            email = user["primaryEmail"].lower()
            login = email.removesuffix(f"@{self._domain}")
            last = user.get("lastLoginTime", _NEVER)
            accounts[login] = Account(
                login=login,
                active=not user["suspended"],
                org_unit=user["orgUnitPath"],
                groups=frozenset(memberships.get(email, ())),
                two_step=user.get("isEnrolledIn2Sv", False),
                admin=user.get("isAdmin", False) or user.get("isDelegatedAdmin", False),
                last_login=None if last == _NEVER else datetime.fromisoformat(last),
            )
        return accounts

    def create(self, login: str, name: str, org_unit: str, password: str) -> None:
        given, _, family = name.partition(" ")
        body = {
            "primaryEmail": self._email(login),
            "name": {"givenName": given, "familyName": family or given},
            "orgUnitPath": org_unit,
            "password": password,
            "changePasswordAtNextLogin": True,
        }
        self._api.write("POST", "/users", body)

    def suspend(self, login: str) -> None:
        """Block the account and end every session it has open."""
        self._api.write("PATCH", self._user(login), {"suspended": True}, repeatable=True)
        self._api.write("POST", f"{self._user(login)}/signOut", repeatable=True)

    def reactivate(self, login: str) -> None:
        self._api.write("PATCH", self._user(login), {"suspended": False}, repeatable=True)

    def move(self, login: str, org_unit: str) -> None:
        self._api.write("PATCH", self._user(login), {"orgUnitPath": org_unit}, repeatable=True)

    def join(self, login: str, group: str) -> None:
        body = {"email": self._email(login), "role": "MEMBER"}
        try:
            path = f"/groups/{self._email(group)}/members"
            self._api.write("POST", path, body, repeatable=True)
        except ConflictError:
            return

    def leave(self, login: str, group: str) -> None:
        path = f"/groups/{self._email(group)}/members/{self._email(login)}"
        try:
            self._api.write("DELETE", path, repeatable=True)
        except NotFoundError:
            return

    def _user(self, login: str) -> str:
        return f"/users/{self._email(login)}"

    def _email(self, name: str) -> str:
        return f"{name}@{self._domain}"

    def _pages(self, path: str, key: str, **params: str) -> Iterator[dict[str, Any]]:
        token = ""
        while True:
            answer = self._api.get(path, {**params, "maxResults": 200, "pageToken": token})
            yield from answer.get(key, ())
            token = answer.get("nextPageToken", "")
            if not token:
                return


def throttled(response: httpx.Response) -> bool:
    """Google also answers 403 for going too fast, with the reason in the body."""
    if response.status_code == 429:
        return True
    if response.status_code != 403:
        return False
    try:
        errors = response.json()["error"]["errors"]
    except (ValueError, KeyError, TypeError):
        return False
    return any(item.get("reason") in _THROTTLE_REASONS for item in errors)
