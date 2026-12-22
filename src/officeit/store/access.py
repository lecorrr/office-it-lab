"""Access that only a person can confirm, their open tasks, and a log of who changed what."""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from officeit.core.access import Action, Step, System
from officeit.errors import NotFoundError
from officeit.store.db import Database, moment, stamp


@dataclass(frozen=True)
class Task:
    id: int
    title: str
    created_at: datetime


class AccessStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def grants(self) -> dict[tuple[str, System], str]:
        rows = self._db.rows("SELECT login, system, access FROM grants")
        return {(row["login"], System(row["system"])): row["access"] for row in rows}

    def ask(self, step: Step, title: str, now: datetime) -> None:
        """Open a task for a manual step. Confirming it is what records the new access."""
        if step.system is None:
            raise ValueError(f"{step} is not a manual step")
        effect = {
            "login": step.login,
            "system": step.system.value,
            "access": step.target if step.action is Action.GRANT else None,
        }
        self.add_task(f"{step.login} {step.system.value}", title, now, effect)

    def add_task(
        self, key: str, title: str, now: datetime, effect: dict[str, str | None] | None = None
    ) -> None:
        """Open a task. An open one with the same key is brought up to date instead."""
        self._db.run(
            "INSERT INTO tasks (key, title, effect, created_at)"
            " VALUES (:key, :title, :effect, :now)"
            " ON CONFLICT (key) WHERE done_at IS NULL"
            " DO UPDATE SET title = excluded.title, effect = excluded.effect",
            key=key,
            title=title,
            effect=json.dumps(effect) if effect else None,
            now=stamp(now),
        )

    def tasks(self) -> list[Task]:
        rows = self._db.rows("SELECT * FROM tasks WHERE done_at IS NULL ORDER BY id")
        return [Task(row["id"], row["title"], moment(row["created_at"])) for row in rows]

    def open_keys(self, prefix: str) -> list[str]:
        """Keys of the open tasks that begin like this."""
        rows = self._db.rows(
            "SELECT key FROM tasks WHERE done_at IS NULL AND substr(key, 1, length(:prefix)) ="
            " :prefix ORDER BY id",
            prefix=prefix,
        )
        return [row["key"] for row in rows]

    def close_task(self, task_id: int, actor: str, now: datetime) -> Task:
        with self._db.transaction():
            row = self._db.row("SELECT * FROM tasks WHERE id = :id AND done_at IS NULL", id=task_id)
            if row is None:
                raise NotFoundError(f"there is no open task {task_id}")
            self._db.run(
                "UPDATE tasks SET done_at = :now WHERE id = :id", id=task_id, now=stamp(now)
            )
            if row["effect"]:
                self._apply(json.loads(row["effect"]), now)
            self.record(actor, "виконано вручну", row["title"], now)
        return Task(row["id"], row["title"], moment(row["created_at"]))

    def withdraw_task(self, key: str, now: datetime) -> None:
        """Close a task that solved itself."""
        self._db.run(
            "UPDATE tasks SET done_at = :now WHERE key = :key AND done_at IS NULL",
            key=key,
            now=stamp(now),
        )

    def record(self, actor: str, action: str, target: str, now: datetime) -> None:
        self._db.run(
            "INSERT INTO audit (at, actor, action, target) VALUES (:at, :actor, :action, :target)",
            at=stamp(now),
            actor=actor,
            action=action,
            target=target,
        )

    def history(self, limit: int = 50) -> list[tuple[datetime, str, str, str]]:
        rows = self._db.rows("SELECT * FROM audit ORDER BY id DESC LIMIT :limit", limit=limit)
        return [(moment(row["at"]), row["actor"], row["action"], row["target"]) for row in rows]

    def _apply(self, effect: dict[str, Any], now: datetime) -> None:
        if effect["access"] is None:
            self._db.run(
                "DELETE FROM grants WHERE login = :login AND system = :system",
                login=effect["login"],
                system=effect["system"],
            )
            return
        self._db.run(
            "INSERT INTO grants (login, system, access, confirmed_at)"
            " VALUES (:login, :system, :access, :now) ON CONFLICT (login, system) DO UPDATE SET"
            " access = excluded.access, confirmed_at = excluded.confirmed_at",
            **effect,
            now=stamp(now),
        )
