"""A finished phone call, wherever it came from, and what has to follow it."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from officeit.core.phones import pretty


class Direction(StrEnum):
    IN = "in"
    OUT = "out"


class Outcome(StrEnum):
    ANSWERED = "answered"
    MISSED = "missed"
    AFTER_HOURS = "after_hours"
    NO_ANSWER = "no_answer"  # the client did not pick up our call


@dataclass(frozen=True)
class Call:
    source: str  # "pbx", or the provider whose webhook reported it
    id: str
    direction: Direction
    client: str | None  # E.164; None when the number was withheld
    started: datetime
    ended: datetime
    answered: datetime | None = None
    extension: str | None = None
    queue: str | None = None
    recording: str | None = None
    during_hours: bool = True

    def __post_init__(self) -> None:
        for moment in (self.started, self.ended, self.answered):
            if moment is not None and moment.tzinfo is None:
                raise ValueError(f"call {self.id}: {moment} has no time zone")
        if self.ended < (self.answered or self.started) or (
            self.answered is not None and self.answered < self.started
        ):
            raise ValueError(f"call {self.id}: it ends or is answered before it starts")

    @property
    def outcome(self) -> Outcome:
        if self.answered is not None:
            return Outcome.ANSWERED
        if self.direction is Direction.OUT:
            return Outcome.NO_ANSWER
        return Outcome.MISSED if self.during_hours else Outcome.AFTER_HOURS

    @property
    def talk_s(self) -> int:
        return round((self.ended - self.answered).total_seconds()) if self.answered else 0

    @property
    def marker(self) -> str:
        """Written into the CRM's call log, so a log that is already there can be recognised."""
        return f"[{self.source} {self.id}]"

    @property
    def needs_callback(self) -> bool:
        return self.client is not None and self.outcome in {Outcome.MISSED, Outcome.AFTER_HOURS}

    @property
    def settles_callback(self) -> bool:
        """We phoned the client, or they got through themselves."""
        return self.direction is Direction.OUT or self.outcome is Outcome.ANSWERED


def duration(seconds: int) -> str:
    minutes, rest = divmod(seconds, 60)
    return f"{minutes} хв {rest} с" if minutes else f"{rest} с"


def call_log(
    call: Call, *, who: str | None, queue: str | None, recording_url: str | None = None
) -> str:
    """The text a manager reads on the client's card in NetHunt."""
    person = f"{who} ({call.extension})" if who else call.extension
    waited = duration(round((call.ended - call.started).total_seconds()))
    parts = {
        Outcome.ANSWERED: f"{_WAY[call.direction]} дзвінок, {duration(call.talk_s)}.",
        Outcome.MISSED: f"Пропущений дзвінок, клієнт чекав {waited}.",
        Outcome.AFTER_HOURS: "Дзвінок у неробочий час.",
        Outcome.NO_ANSWER: "Вихідний дзвінок, клієнт не відповів.",
    }
    lines = [parts[call.outcome]]
    if person:
        lines.append(f"На зв'язку: {person}.")
    elif queue:
        lines.append(f"Напрям: {queue}.")
    if recording_url and call.outcome is Outcome.ANSWERED:
        lines.append(f"Запис: {recording_url}")
    return " ".join([*lines, call.marker])


_WAY = {Direction.IN: "Вхідний", Direction.OUT: "Вихідний"}


def unknown_client_title(phone: str) -> str:
    return f"Новий клієнт {pretty(phone)}"
