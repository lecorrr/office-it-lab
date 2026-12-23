"""The integration's side of the help desk: who writes from which chat, and the tickets as they
were when it last looked."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from officeit.core.tickets import Status, Ticket
from officeit.store.db import Database, moment, stamp


@dataclass(frozen=True)
class KnownTicket:
    id: int
    login: str | None
    task_id: int | None
    title: str
    topic: str
    status: Status
    opened_at: datetime
    answer_by: datetime | None
    solve_by: datetime | None
    answered_at: datetime | None
    solved_at: datetime | None
    seen_note: int
    first_topic: str  # before anybody corrected it

    def is_late(self, now: datetime) -> bool:
        """Whether a deadline has passed, or had passed by the time it was met."""
        answered, solved = self.answered_at or now, self.solved_at or now
        return bool(
            (self.answer_by and answered > self.answer_by)
            or (self.solve_by and solved > self.solve_by)
        )


class DeskStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def link(self, chat_id: int, login: str, now: datetime) -> None:
        """One chat per person: a new phone takes the place of the old one."""
        with self._db.transaction():
            self.unlink(login)
            self._db.run(
                "INSERT INTO chats VALUES (:id, :login, :now)"
                " ON CONFLICT (id) DO UPDATE SET login = excluded.login",
                id=chat_id,
                login=login,
                now=stamp(now),
            )

    def unlink(self, login: str) -> None:
        self._db.run("DELETE FROM chats WHERE login = :login", login=login)

    def login_in(self, chat_id: int) -> str | None:
        row = self._db.row("SELECT login FROM chats WHERE id = :id", id=chat_id)
        return row["login"] if row else None

    def chat_of(self, login: str) -> int | None:
        row = self._db.row("SELECT id FROM chats WHERE login = :login", login=login)
        return int(row["id"]) if row else None

    def save(
        self, ticket: Ticket, login: str | None, *, task_id: int | None = None, seen_note: int = 0
    ) -> KnownTicket:
        times = (ticket.answer_by, ticket.solve_by, ticket.answered_at, ticket.solved_at)
        names = ("answer_by", "solve_by", "answered_at", "solved_at")
        row = self._db.row(
            "INSERT INTO tickets VALUES (:id, :login, :task_id, :title, :topic, :status,"
            " :opened_at, :answer_by, :solve_by, :answered_at, :solved_at, :seen_note, :topic)"
            " ON CONFLICT (id) DO UPDATE SET title = excluded.title, topic = excluded.topic,"
            " status = excluded.status, answer_by = excluded.answer_by,"
            " solve_by = excluded.solve_by, answered_at = excluded.answered_at,"
            " solved_at = excluded.solved_at, seen_note = max(seen_note, excluded.seen_note)"
            " RETURNING *",
            id=ticket.id,
            login=login,
            task_id=task_id,
            title=ticket.title,
            topic=ticket.topic or "",
            status=ticket.status.value,
            opened_at=stamp(ticket.opened_at),
            seen_note=seen_note,
            **{name: stamp(at) if at else None for name, at in zip(names, times, strict=True)},
        )
        return _known(row)

    def get(self, ticket_id: int) -> KnownTicket | None:
        row = self._db.row("SELECT * FROM tickets WHERE id = :id", id=ticket_id)
        return _known(row) if row else None

    def for_task(self, task_id: int) -> KnownTicket | None:
        row = self._db.row("SELECT * FROM tickets WHERE task_id = :task_id", task_id=task_id)
        return _known(row) if row else None

    def unfinished(self, login: str | None = None) -> list[KnownTicket]:
        """Everything not yet closed, or one person's. The solved ones that wait for a
        confirmation are here too."""
        rows = self._db.rows(
            "SELECT * FROM tickets WHERE status < :closed AND (:login IS NULL OR login = :login)"
            " ORDER BY id",
            closed=Status.CLOSED.value,
            login=login,
        )
        return _all(rows)

    def forget(self, ticket_id: int) -> None:
        self._db.run("DELETE FROM tickets WHERE id = :id", id=ticket_id)

    def opened_between(self, start: datetime, end: datetime) -> list[KnownTicket]:
        rows = self._db.rows(
            "SELECT * FROM tickets WHERE opened_at >= :start AND opened_at < :end ORDER BY id",
            start=stamp(start),
            end=stamp(end),
        )
        return _all(rows)

    def earlier(self, login: str, limit: int = 3) -> list[KnownTicket]:
        rows = self._db.rows(
            "SELECT * FROM tickets WHERE login = :login ORDER BY id DESC LIMIT :limit",
            login=login,
            limit=limit,
        )
        return _all(rows)

    def mark(self, name: str) -> str | None:
        """Where a stream of changes was read to."""
        row = self._db.row("SELECT value FROM marks WHERE name = :name", name=name)
        return row["value"] if row else None

    def set_mark(self, name: str, value: str) -> None:
        self._db.run(
            "INSERT INTO marks VALUES (:name, :value)"
            " ON CONFLICT (name) DO UPDATE SET value = excluded.value",
            name=name,
            value=value,
        )

    def take_mark(self, name: str) -> str | None:
        with self._db.transaction():
            value = self.mark(name)
            self._db.run("DELETE FROM marks WHERE name = :name", name=name)
        return value


def _all(rows: Iterable[Any]) -> list[KnownTicket]:
    return [_known(row) for row in rows]


def _known(row: Any) -> KnownTicket:
    times = ("opened_at", "answer_by", "solve_by", "answered_at", "solved_at")
    values: dict[str, Any] = dict(row)
    values.update({name: moment(row[name]) if row[name] else None for name in times})
    values["status"] = Status(row["status"])
    return KnownTicket(**values)
