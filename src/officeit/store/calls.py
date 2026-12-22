from dataclasses import dataclass
from datetime import datetime
from typing import Any

from officeit.core.calls import Call, Direction, Outcome
from officeit.store.db import Database, moment, stamp


@dataclass(frozen=True)
class Callback:
    """A client who called, was not answered and has not been phoned back yet."""

    id: int
    client: str
    queue: str | None
    missed_at: datetime
    misses: int
    due_at: datetime


class CallStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, call: Call) -> bool:
        """Remember a call; False when it is already known."""
        added = self._db.run(
            "INSERT INTO calls (source, id, direction, client, started, answered, ended, extension,"
            " queue, recording, during_hours, outcome) VALUES (:source, :id, :direction, :client,"
            " :started, :answered, :ended, :extension, :queue, :recording, :during_hours, :outcome)"
            " ON CONFLICT DO NOTHING",
            source=call.source,
            id=call.id,
            direction=call.direction.value,
            client=call.client,
            started=stamp(call.started),
            answered=stamp(call.answered) if call.answered else None,
            ended=stamp(call.ended),
            extension=call.extension,
            queue=call.queue,
            recording=call.recording,
            during_hours=call.during_hours,
            outcome=call.outcome.value,
        )
        return added == 1

    def get(self, source: str, call_id: str) -> Call | None:
        row = self._db.row(
            "SELECT * FROM calls WHERE source = :source AND id = :id", source=source, id=call_id
        )
        return _call(row) if row else None

    def logged_as(self, call: Call) -> str | None:
        """The id of this call's log in the CRM, once it is written."""
        row = self._db.row(
            "SELECT log_id FROM calls WHERE source = :source AND id = :id",
            source=call.source,
            id=call.id,
        )
        return row["log_id"] if row else None

    def set_logged(self, call: Call, contact_id: str, log_id: str) -> None:
        self._db.run(
            "UPDATE calls SET contact_id = :contact_id, log_id = :log_id"
            " WHERE source = :source AND id = :id",
            source=call.source,
            id=call.id,
            contact_id=contact_id,
            log_id=log_id,
        )

    def outcomes_between(self, start: datetime, end: datetime) -> dict[Outcome, int]:
        rows = self._db.rows(
            "SELECT outcome, count(*) AS n FROM calls WHERE started >= :start AND started < :end"
            " GROUP BY outcome",
            start=stamp(start),
            end=stamp(end),
        )
        return {Outcome(row["outcome"]): row["n"] for row in rows}

    def recordings_before(self, limit: datetime) -> list[tuple[str, str, str]]:
        """(source, call id, file name) of recordings of calls older than `limit`."""
        rows = self._db.rows(
            "SELECT source, id, recording FROM calls WHERE recording IS NOT NULL"
            " AND ended < :limit",
            limit=stamp(limit),
        )
        return [(row["source"], row["id"], row["recording"]) for row in rows]

    def forget_recording(self, source: str, call_id: str) -> None:
        self._db.run(
            "UPDATE calls SET recording = NULL WHERE source = :source AND id = :id",
            source=source,
            id=call_id,
        )

    def owe_callback(self, call: Call, due_at: datetime) -> None:
        """Note that the client must be phoned back. Another miss keeps the first deadline."""
        self._db.run(
            "INSERT INTO callbacks (client, queue, missed_at, due_at)"
            " VALUES (:client, :queue, :missed_at, :due_at)"
            " ON CONFLICT (client) WHERE settled_at IS NULL"
            " DO UPDATE SET misses = misses + 1, queue = coalesce(excluded.queue, queue)",
            client=call.client,
            queue=call.queue,
            missed_at=stamp(call.started),
            due_at=stamp(due_at),
        )

    def settle_callback(self, client: str, at: datetime) -> bool:
        """The client was phoned back or got through. Calls from before the miss do not count."""
        settled = self._db.run(
            "UPDATE callbacks SET settled_at = :at WHERE client = :client AND settled_at IS NULL"
            " AND missed_at <= :at",
            client=client,
            at=stamp(at),
        )
        return settled > 0

    def open_callbacks(self) -> list[Callback]:
        rows = self._db.rows("SELECT * FROM callbacks WHERE settled_at IS NULL ORDER BY due_at")
        return [_callback(row) for row in rows]

    def overdue_callbacks(self, now: datetime) -> list[Callback]:
        """Open callbacks past their deadline that nobody has been alerted to yet."""
        rows = self._db.rows(
            "SELECT * FROM callbacks WHERE settled_at IS NULL AND alerted_at IS NULL"
            " AND due_at <= :now ORDER BY due_at",
            now=stamp(now),
        )
        return [_callback(row) for row in rows]

    def set_alerted(self, callback: Callback, at: datetime) -> None:
        self._db.run(
            "UPDATE callbacks SET alerted_at = :at WHERE id = :id", id=callback.id, at=stamp(at)
        )


def _call(row: Any) -> Call:
    return Call(
        source=row["source"],
        id=row["id"],
        direction=Direction(row["direction"]),
        client=row["client"],
        started=moment(row["started"]),
        answered=moment(row["answered"]) if row["answered"] else None,
        ended=moment(row["ended"]),
        extension=row["extension"],
        queue=row["queue"],
        recording=row["recording"],
        during_hours=bool(row["during_hours"]),
    )


def _callback(row: Any) -> Callback:
    return Callback(
        id=row["id"],
        client=row["client"],
        queue=row["queue"],
        missed_at=moment(row["missed_at"]),
        misses=row["misses"],
        due_at=moment(row["due_at"]),
    )
