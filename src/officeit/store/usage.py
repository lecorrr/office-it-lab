"""Counts API calls per week, because NetHunt's plans limit them, and remembers what was said."""

from datetime import datetime

from officeit.store.db import Database, stamp


class UsageStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, system: str, now: datetime) -> None:
        self._db.run(
            "INSERT INTO api_calls VALUES (:system, :week, 1)"
            " ON CONFLICT (system, week) DO UPDATE SET calls = calls + 1",
            system=system,
            week=_week(now),
        )

    def this_week(self, system: str, now: datetime) -> int:
        row = self._db.row(
            "SELECT calls FROM api_calls WHERE system = :system AND week = :week",
            system=system,
            week=_week(now),
        )
        return int(row["calls"]) if row else 0


class NoticeStore:
    """Keeps a message or a daily job from happening twice."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def first_time(self, key: str, now: datetime) -> bool:
        added = self._db.run(
            "INSERT INTO notices (key, at) VALUES (:key, :at) ON CONFLICT DO NOTHING",
            key=key,
            at=stamp(now),
        )
        return added == 1

    def forget(self, prefix: str) -> None:
        self._db.run("DELETE FROM notices WHERE key LIKE :prefix || '%'", prefix=prefix)


def _week(now: datetime) -> str:
    return f"{now:%G-W%V}"
