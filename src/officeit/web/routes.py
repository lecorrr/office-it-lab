"""What other systems call: webhooks, the PBX's routing question, and links to recordings."""

import hmac
import logging
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from officeit.adapters.providers import PROVIDERS, read_call
from officeit.errors import RejectedError
from officeit.services.money import DEAL_JOB, PAYMENT_JOB
from officeit.services.status import describe
from officeit.wiring import Office

log = logging.getLogger(__name__)

_MAX_BODY = 64 * 1024
_JSON: TypeAdapter[Any] = TypeAdapter(Any)
_JOBS = {"contacts": "contact", "deals": DEAL_JOB}

type RemoteId = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\w-]+$")]


class RecordChanged(BaseModel):
    """Sent by the "Make an API call" step of NetHunt's workflows."""

    folder: Literal["contacts", "deals"]
    recordId: RemoteId


class _Operation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    operationId: RemoteId
    type: str


class FinmapEvent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    eventType: str
    content: _Operation


def _office(request: Request) -> Office:
    office = request.app.state.office
    if not isinstance(office, Office):
        raise TypeError("the application was started without an office")
    return office


type CurrentOffice = Annotated[Office, Depends(_office)]


def _check_token(token: str, office: CurrentOffice) -> None:
    # 404, so that a guesser cannot tell a wrong token from a wrong address.
    if not hmac.compare_digest(token.encode(), office.settings.secret("hook_token").encode()):
        raise HTTPException(404)


async def _small_json(request: Request) -> Any:
    """The body as JSON, refused as soon as it is larger than any real webhook."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > _MAX_BODY:
            raise HTTPException(413, "the body is too large")
    try:
        return _JSON.validate_json(bytes(body))
    except ValueError as error:
        raise HTTPException(400, "the body is not JSON") from error


type SmallJson = Annotated[Any, Depends(_small_json)]

open_routes = APIRouter()
# Everything here needs the token, in the address or, for the PBX, in the query.
token_routes = APIRouter(dependencies=[Depends(_check_token)])


@token_routes.post("/hooks/nethunt/{token}", status_code=202)
def nethunt_hook(body: SmallJson, office: CurrentOffice) -> None:
    """The body is a hint: the record is read again from NetHunt before anything is done."""
    event = _parse(RecordChanged, body)
    office.store.jobs.add_again(_JOBS[event.folder], event.recordId, {}, office.now())


@token_routes.post("/hooks/finmap/{token}", status_code=202)
def finmap_hook(body: SmallJson, office: CurrentOffice) -> None:
    """Finmap does not sign its webhooks, so the operation is read again from its API."""
    event = _parse(FinmapEvent, body)
    if event.content.type == "income":
        office.store.jobs.add_again(PAYMENT_JOB, event.content.operationId, {}, office.now())


@token_routes.post("/hooks/telephony/{provider}/{token}", status_code=202)
def telephony_hook(provider: str, body: SmallJson, office: CurrentOffice) -> None:
    if provider not in PROVIDERS:
        raise HTTPException(404)
    if not isinstance(body, dict):
        raise HTTPException(422, "not a call")
    try:
        call = read_call(provider, body, office.company.telephony.schedule)
    except RejectedError as error:
        log.warning("refused a webhook: %s", error)
        raise HTTPException(422, str(error)) from error
    if call is not None:
        office.calls.take(call, office.now())


@token_routes.get("/pbx/route")
def route(client: str, office: CurrentOffice) -> PlainTextResponse:
    return PlainTextResponse(office.calls.route(client, office.today))


@token_routes.get("/summary/{token}")
def summary(office: CurrentOffice) -> dict[str, object]:
    """For the morning message that n8n sends."""
    status = office.status()
    attention = [*status.callbacks, *status.tasks, *status.overdue, *status.failed]
    return {"text": describe(status), "needsAttention": bool(attention)}


@open_routes.get("/recordings/{call_id}")
def recording(call_id: str, s: str, office: CurrentOffice) -> FileResponse:
    """Opened from the client's card in the CRM; the signature in the link is what allows it."""
    if not hmac.compare_digest(s.encode(), office.calls.recording_signature(call_id).encode()):
        raise HTTPException(404)
    call = office.store.calls.get("pbx", call_id)
    name = Path(call.recording).name if call and call.recording else ""
    path = office.settings.pbx_recordings_dir / name
    if not name or not path.is_file():
        raise HTTPException(404, "the recording is no longer kept")
    return FileResponse(path, media_type="audio/wav")


def _parse[Event: BaseModel](kind: type[Event], body: object) -> Event:
    try:
        return kind.model_validate(body)
    except ValueError as error:
        raise HTTPException(422, "not an event this address expects") from error
