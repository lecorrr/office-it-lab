from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from officeit.errors import ConfigError
from officeit.store.db import _MIGRATIONS, Database, moment, stamp
from officeit.store.usage import UsageStore


def _tasks(db: Database) -> int:
    return len(db.rows("SELECT id FROM tasks"))


def _add(db: Database, key: str) -> None:
    db.run("INSERT INTO tasks (key, title, created_at) VALUES (:key, 'x', '2026')", key=key)


def _break_off(db: Database) -> None:
    with db.transaction():
        _add(db, "one")
        with db.transaction():
            _add(db, "two")
        raise RuntimeError("halfway")


@pytest.fixture
def db() -> Iterator[Database]:
    db = Database(None)
    yield db
    db.close()


def test_a_change_that_fails_halfway_leaves_nothing_behind(db: Database) -> None:
    with pytest.raises(RuntimeError, match="halfway"):
        _break_off(db)
    assert _tasks(db) == 0
    with db.transaction():
        _add(db, "three")
    assert _tasks(db) == 1


def test_a_database_from_a_newer_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "office.db"
    db = Database(path)
    db.run("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(ConfigError, match="at schema 99, newer than this program's"):
        Database(path)


def test_an_older_database_is_brought_up_to_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "office.db"
    with monkeypatch.context() as earlier:
        earlier.setattr("officeit.store.db._MIGRATIONS", _MIGRATIONS[:2])
        db = Database(path)
        db.run(
            "INSERT INTO tickets (id, title, topic, status, opened_at)"
            " VALUES (1, 'x', 'Інтернет', 1, '2026')"
        )
        db.run("INSERT INTO api_calls VALUES ('NetHunt', '2026-12', 700)")
        db.close()
    db = Database(path)
    row = db.row("SELECT * FROM tickets")
    assert row is not None
    assert row["first_topic"] == "Інтернет", "nobody is said to have corrected it"
    today = datetime(2026, 12, 23, tzinfo=UTC)
    UsageStore(db).add("NetHunt", today)
    assert UsageStore(db).this_week("NetHunt", today) == 1, "a month's count is no week's"
    db.close()


def test_moments_survive_and_sort_as_text() -> None:
    summer = datetime(2026, 7, 1, 9, tzinfo=UTC)
    winter = datetime(2026, 12, 1, 9, tzinfo=UTC)
    assert moment(stamp(summer)) == summer
    assert stamp(summer) < stamp(winter)
