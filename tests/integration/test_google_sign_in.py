"""The sign-in that a real Google Workspace needs: a key file and domain-wide delegation."""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import pytest
from cryptography.hazmat.primitives import serialization as pem
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from google.auth import jwt

from officeit.adapters.google import SCOPES
from officeit.errors import AuthError, ConfigError, UnavailableError
from officeit.fakes.world import GOOGLE_TOKEN, serving
from officeit.wiring import Office
from tests.integration.conftest import Lab

ADMIN = "andrii.kravets@autolan.example"


@dataclass
class SignIn:
    """Google's token service: checks the signature and says yes or no."""

    public_key: bytes
    delegated: bool = True
    claims: list[dict[str, Any]] = field(default_factory=list)

    def app(self) -> FastAPI:
        app = FastAPI()
        app.add_api_route("/token", self._token, methods=["POST"])
        return app

    async def _token(self, request: Request) -> JSONResponse:
        (assertion,) = parse_qs((await request.body()).decode())["assertion"]
        self.claims.append(dict(jwt.decode(assertion, certs=self.public_key)))  # type: ignore[no-untyped-call]
        if not self.delegated:
            text = "Client is unauthorized to retrieve access tokens using this method."
            answer = {"error": "unauthorized_client", "error_description": text}
            return JSONResponse(answer, status_code=401)
        return JSONResponse(
            {"access_token": GOOGLE_TOKEN, "expires_in": 3599, "token_type": "Bearer"}
        )


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def sign_in(key: rsa.RSAPrivateKey) -> SignIn:
    public = key.public_key()
    return SignIn(public.public_bytes(pem.Encoding.PEM, pem.PublicFormat.SubjectPublicKeyInfo))


@pytest.fixture
def key_file(key: rsa.RSAPrivateKey, sign_in: SignIn, tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "google-key.json"
    private = key.private_bytes(
        pem.Encoding.PEM, pem.PrivateFormat.PKCS8, pem.NoEncryption()
    ).decode()
    with serving(sign_in.app()) as url:
        content = {
            "type": "service_account",
            "client_email": "officeit@autolan.iam.example",
            "private_key": private,
            "private_key_id": "test",
            "token_uri": f"{url}/token",
        }
        path.write_text(json.dumps(content))
        yield path


@pytest.fixture
def office(lab: Lab, key_file: Path) -> Iterator[Office]:
    """The program with a key file, as it would be for a real Google Workspace."""
    changed = {"google_key_file": key_file, "google_admin": ADMIN}
    settings = lab.office.settings.model_copy(update=changed)
    office = Office(settings, company=lab.office.company, now=lab.clock)
    yield office
    office.close()


def test_the_service_account_signs_in_once_for_an_administrator(
    office: Office, sign_in: SignIn
) -> None:
    assert "taras.melnyk" in office.directory.accounts(["all"])
    office.directory.accounts(["sales"])
    (claims,) = sign_in.claims
    assert claims["sub"] == ADMIN
    assert claims["scope"].split() == list(SCOPES)


def test_missing_delegation_is_explained(office: Office, sign_in: SignIn) -> None:
    sign_in.delegated = False
    with pytest.raises(AuthError, match=f"cannot sign in as {ADMIN}: .*unauthorized"):
        office.directory.accounts(["all"])


def test_a_sign_in_service_that_cannot_be_reached_is_tried_later(
    office: Office, key_file: Path
) -> None:
    content = json.loads(key_file.read_text()) | {"token_uri": "http://127.0.0.1:9/token"}
    key_file.write_text(json.dumps(content))
    with pytest.raises(UnavailableError, match="cannot reach the sign-in service"):
        office.directory.suspend("dmytro.lysenko")


@pytest.mark.parametrize("content", [None, "{}", "not json"])
def test_a_wrong_key_file_is_named(office: Office, key_file: Path, content: str | None) -> None:
    key_file.unlink()
    if content is not None:
        key_file.write_text(content)
    with pytest.raises(ConfigError, match=r"cannot use the Google key file .*google-key\.json"):
        office.directory.accounts(["all"])
