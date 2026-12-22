"""Work waiting to be done. A job stays until it succeeds or a person has to look at it."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from officeit.store.db import Database, stamp


@dataclass(frozen=True)
class Job:
    id: int
    kind: str
    key: str
    payload: Mapping[str, Any]
    attempts: int
    revision: int
    error: str | None


class JobStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add_once(self, kind: str, key: str, payload: Mapping[str, Any], now: datetime) -> bool:
        """Queue something that happens once, such as a finished call. A repeat is ignored."""
        added = self._db.run(
            "INSERT INTO jobs (kind, key, payload, run_at) VALUES (:kind, :key, :payload, :now)"
            " ON CONFLICT DO NOTHING",
            kind=kind,
            key=key,
            payload=json.dumps(payload),
            now=stamp(now),
        )
        return added == 1

    def add_again(self, kind: str, key: str, payload: Mapping[str, Any], now: datetime) -> None:
        """Queue a fresh look at something that changes, such as a deal. Repeats collapse."""
        self._db.run(
            "INSERT INTO jobs (kind, key, payload, run_at) VALUES (:kind, :key, :payload, :now)"
            " ON CONFLICT (kind, key) DO UPDATE SET payload = excluded.payload, state = 'waiting',"
            " attempts = 0, error = NULL, run_at = excluded.run_at, revision = revision + 1",
            kind=kind,
            key=key,
            payload=json.dumps(payload),
            now=stamp(now),
        )

    def next_due(self, now: datetime) -> Job | None:
        row = self._db.row(
            "SELECT * FROM jobs WHERE state = 'waiting' AND run_at <= :now ORDER BY run_at, id"
            " LIMIT 1",
            now=stamp(now),
        )
        return _job(row) if row else None

    def finish(self, job: Job) -> None:
        """Mark done, unless the job was queued again while it ran."""
        self._db.run(
            "UPDATE jobs SET state = 'done', error = NULL WHERE id = :id AND revision = :revision",
            id=job.id,
            revision=job.revision,
        )

    def retry(self, job: Job, at: datetime, error: str) -> None:
        self._db.run(
            "UPDATE jobs SET attempts = attempts + 1, run_at = :at, error = :error"
            " WHERE id = :id AND revision = :revision",
            id=job.id,
            revision=job.revision,
            at=stamp(at),
            error=error,
        )

    def fail(self, job: Job, error: str) -> None:
        self._db.run(
            "UPDATE jobs SET state = 'failed', attempts = attempts + 1, error = :error"
            " WHERE id = :id AND revision = :revision",
            id=job.id,
            revision=job.revision,
            error=error,
        )

    def failed(self) -> list[Job]:
        return [_job(row) for row in self._db.rows("SELECT * FROM jobs WHERE state = 'failed'")]

    def retry_failed(self, now: datetime) -> int:
        return self._db.run(
            "UPDATE jobs SET state = 'waiting', attempts = 0, run_at = :now,"
            " revision = revision + 1 WHERE state = 'failed'",
            now=stamp(now),
        )

    def waiting(self) -> int:
        row = self._db.row("SELECT count(*) AS n FROM jobs WHERE state = 'waiting'")
        return int(row["n"]) if row else 0


def _job(row: Any) -> Job:
    return Job(
        id=row["id"],
        kind=row["kind"],
        key=row["key"],
        payload=json.loads(row["payload"]),
        attempts=row["attempts"],
        revision=row["revision"],
        error=row["error"],
    )
