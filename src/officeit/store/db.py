"""One SQLite connection shared by the process, with transactions and schema versions."""

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from officeit.errors import ConfigError

# Applied in order, each once. Never edit one that has shipped: add another.
_MIGRATIONS = (
    """
    CREATE TABLE jobs (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        payload TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'done', 'failed')),
        revision INTEGER NOT NULL DEFAULT 1,
        attempts INTEGER NOT NULL DEFAULT 0,
        run_at TEXT NOT NULL,
        error TEXT,
        UNIQUE (kind, key)
    );
    CREATE INDEX jobs_due ON jobs (run_at) WHERE state = 'waiting';

    CREATE TABLE records (
        folder TEXT NOT NULL,
        id TEXT NOT NULL,
        fields TEXT NOT NULL,
        PRIMARY KEY (folder, id)
    ) WITHOUT ROWID;
    CREATE TABLE record_phones (
        phone TEXT NOT NULL,
        folder TEXT NOT NULL,
        id TEXT NOT NULL,
        PRIMARY KEY (phone, folder, id),
        FOREIGN KEY (folder, id) REFERENCES records ON DELETE CASCADE
    ) WITHOUT ROWID;

    CREATE TABLE calls (
        source TEXT NOT NULL,
        id TEXT NOT NULL,
        direction TEXT NOT NULL,
        client TEXT,
        started TEXT NOT NULL,
        answered TEXT,
        ended TEXT NOT NULL,
        extension TEXT,
        queue TEXT,
        recording TEXT,
        during_hours INTEGER NOT NULL,
        outcome TEXT NOT NULL,
        contact_id TEXT,
        log_id TEXT,
        PRIMARY KEY (source, id)
    ) WITHOUT ROWID;
    CREATE INDEX calls_started ON calls (started);
    CREATE TABLE callbacks (
        id INTEGER PRIMARY KEY,
        client TEXT NOT NULL,
        queue TEXT,
        missed_at TEXT NOT NULL,
        misses INTEGER NOT NULL DEFAULT 1,
        due_at TEXT NOT NULL,
        alerted_at TEXT,
        settled_at TEXT
    );
    CREATE UNIQUE INDEX one_open_callback ON callbacks (client) WHERE settled_at IS NULL;

    CREATE TABLE plans (
        deal_id TEXT PRIMARY KEY,
        external_id TEXT NOT NULL,
        amount TEXT NOT NULL,
        due_on TEXT NOT NULL
    ) WITHOUT ROWID;
    CREATE TABLE payments (
        id TEXT PRIMARY KEY,
        deal_id TEXT,
        amount TEXT NOT NULL,
        paid_on TEXT NOT NULL,
        external_id TEXT NOT NULL,
        reason TEXT NOT NULL
    ) WITHOUT ROWID;
    CREATE INDEX payments_deal ON payments (deal_id);

    CREATE TABLE grants (
        login TEXT NOT NULL,
        system TEXT NOT NULL,
        access TEXT NOT NULL,
        confirmed_at TEXT NOT NULL,
        PRIMARY KEY (login, system)
    ) WITHOUT ROWID;
    CREATE TABLE tasks (
        id INTEGER PRIMARY KEY,
        key TEXT NOT NULL,
        title TEXT NOT NULL,
        effect TEXT,
        created_at TEXT NOT NULL,
        done_at TEXT
    );
    CREATE UNIQUE INDEX one_open_task ON tasks (key) WHERE done_at IS NULL;
    CREATE TABLE audit (
        id INTEGER PRIMARY KEY,
        at TEXT NOT NULL,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        target TEXT NOT NULL
    );

    CREATE TABLE notices (
        key TEXT PRIMARY KEY,
        at TEXT NOT NULL
    ) WITHOUT ROWID;

    CREATE TABLE api_calls (
        system TEXT NOT NULL,
        month TEXT NOT NULL,
        calls INTEGER NOT NULL,
        PRIMARY KEY (system, month)
    ) WITHOUT ROWID;
    """,
    """
    CREATE TABLE chats (
        id INTEGER PRIMARY KEY,
        login TEXT NOT NULL UNIQUE,
        linked_at TEXT NOT NULL
    );
    CREATE TABLE tickets (
        id INTEGER PRIMARY KEY,
        login TEXT,
        task_id INTEGER UNIQUE,
        title TEXT NOT NULL,
        topic TEXT NOT NULL,
        status INTEGER NOT NULL,
        opened_at TEXT NOT NULL,
        answer_by TEXT,
        solve_by TEXT,
        answered_at TEXT,
        solved_at TEXT,
        seen_note INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX tickets_person ON tickets (login, status);
    CREATE TABLE marks (
        name TEXT PRIMARY KEY,
        value TEXT NOT NULL
    ) WITHOUT ROWID;
    """,
    """
    ALTER TABLE tickets ADD COLUMN first_topic TEXT NOT NULL DEFAULT '';
    UPDATE tickets SET first_topic = topic;
    """,
    """
    DELETE FROM api_calls;  -- counted by the month until now
    ALTER TABLE api_calls RENAME COLUMN month TO week;
    """,
)


def stamp(moment: datetime) -> str:
    """A moment as text that sorts by time."""
    return moment.astimezone(UTC).isoformat(timespec="milliseconds")


def moment(value: str) -> datetime:
    return datetime.fromisoformat(value)


class Database:
    def __init__(self, path: Path | None) -> None:
        """Open the file at `path`, or a database in memory when it is None."""
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            path or ":memory:", isolation_level=None, check_same_thread=False
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._connection.execute("PRAGMA busy_timeout = 5000")
        try:
            self._migrate()
        except BaseException:
            self._connection.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run the block as one change. Blocks may nest; the outermost one commits."""
        with self._lock:
            if self._connection.in_transaction:
                yield
                return
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
            self._connection.execute("COMMIT")

    def run(self, sql: str, **values: Any) -> int:
        """Execute one statement and return how many rows it changed."""
        with self._lock:
            return self._connection.execute(sql, values).rowcount

    def rows(self, sql: str, **values: Any) -> list[sqlite3.Row]:
        with self._lock:
            return self._connection.execute(sql, values).fetchall()

    def row(self, sql: str, **values: Any) -> sqlite3.Row | None:
        with self._lock:
            found = self._connection.execute(sql, values).fetchone()
        return found if isinstance(found, sqlite3.Row) else None

    def backup(self, target: Path) -> None:
        """Copy the live database to a file, safely while it is in use."""
        with self._lock:
            copy = sqlite3.connect(target)
            try:
                self._connection.backup(copy)
            finally:
                copy.close()

    def _migrate(self) -> None:
        version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
        if version > len(_MIGRATIONS):
            raise ConfigError(
                f"the database is at schema {version}, newer than this program's {len(_MIGRATIONS)}"
            )
        for number, script in enumerate(_MIGRATIONS[version:], start=version + 1):
            # One script, one transaction: an interrupted migration leaves nothing behind.
            self._connection.executescript(
                f"BEGIN IMMEDIATE; {script} PRAGMA user_version = {number}; COMMIT;"
            )
