"""Finished calls reported by hosted telephony providers, read into the same Call as our PBX's."""

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, NonNegativeInt, ValidationError

from officeit.core.calls import Call, Direction
from officeit.core.hours import Schedule
from officeit.core.phones import to_e164
from officeit.errors import RejectedError


class _Payload(BaseModel):
    # Providers add fields without notice, so unknown ones are fine here.
    model_config = ConfigDict(coerce_numbers_to_str=True)


class _UniTalkCall(_Payload):
    id: str
    from_: str
    to: str
    direction: Literal["in", "out"]
    state: str
    secondsFullTime: NonNegativeInt
    secondsTalk: NonNegativeInt = 0
    date: AwareDatetime
    link: str = ""


def read_unitalk(body: Mapping[str, Any], schedule: Schedule) -> Call | None:
    """UniTalk's "call ended" webhook. Its other events are not calls to record."""
    if body.get("event") != "CALL_END":
        return None
    raw = body.get("call")
    fields = {**raw, "from_": raw.get("from")} if isinstance(raw, Mapping) else {}
    call = _UniTalkCall.model_validate(fields)
    incoming = call.direction == "in"
    ended = call.date + timedelta(seconds=call.secondsFullTime)
    talked = call.state == "ANSWER"
    return Call(
        source="unitalk",
        id=call.id,
        direction=Direction(call.direction),
        client=to_e164(call.from_ if incoming else call.to),
        started=call.date,
        answered=ended - timedelta(seconds=call.secondsTalk) if talked else None,
        ended=ended,
        extension=_internal(call.to if incoming else call.from_),
        recording=call.link or None,
        during_hours=schedule.is_open(call.date),
    )


class _RingostatCall(_Payload):
    call_id: str
    type: Literal["in", "out"]
    caller: str
    callee: str
    status: str
    date: datetime
    call_duration: NonNegativeInt
    dialog: NonNegativeInt = 0
    record_link: str = ""


def read_ringostat(body: Mapping[str, Any], schedule: Schedule) -> Call | None:
    """Ringostat's "after call" webhook, with the parameters named as in its documentation.

    Its dates carry no zone: they are in the project's, which has to be the company's too.
    """
    call = _RingostatCall.model_validate(body)
    incoming = call.type == "in"
    started = call.date.replace(tzinfo=schedule.zone)
    ended = started + timedelta(seconds=call.call_duration)
    talked = call.status.upper() == "ANSWERED"
    return Call(
        source="ringostat",
        id=call.call_id,
        direction=Direction(call.type),
        client=to_e164(call.caller if incoming else call.callee),
        started=started,
        answered=ended - timedelta(seconds=call.dialog) if talked else None,
        ended=ended,
        extension=_internal(call.callee if incoming else call.caller),
        recording=call.record_link or None,
        during_hours=schedule.is_open(started),
    )


_READERS: Mapping[str, Callable[[Mapping[str, Any], Schedule], Call | None]] = {
    "ringostat": read_ringostat,
    "unitalk": read_unitalk,
}
PROVIDERS = tuple(_READERS)


def read_call(provider: str, body: Mapping[str, Any], schedule: Schedule) -> Call | None:
    """Read a provider's webhook, or return None when it reports something other than a call."""
    try:
        return _READERS[provider](body, schedule)
    except ValidationError as error:
        problems = ", ".join(
            f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in error.errors()
        )
        raise RejectedError(f"{provider}: {problems}") from error
    except ValueError as error:
        raise RejectedError(f"{provider}: {error}") from error


def _internal(line: str) -> str | None:
    return line if line.isdigit() and len(line) <= 5 else None
