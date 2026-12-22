"""Counts API calls per month, because NetHunt's plans limit them, and remembers what was said."""

from datetime import datetime

from officeit.store.db import Database, stamp


class UsageStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, system: str, now: datetime) -> None:
        self._db.run(
            "INSERT INTO api_calls VALUES (:system, :month, 1)"
            " ON CONFLICT (system, month) DO UPDATE SET calls = calls + 1",
            system=system,
            month=f"{now:%Y-%m}",
        )

    def this_month(self, system: str, now: datetime) -> int:
        row = self._db.row(
            "SELECT calls FROM api_calls WHERE system = :system AND month = :month",
            system=system,
            month=f"{now:%Y-%m}",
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
