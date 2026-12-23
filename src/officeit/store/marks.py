"""Where each stream of changes was read to, and other single values that outlive a restart."""

from officeit.store.db import Database


class MarkStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, name: str) -> str | None:
        row = self._db.row("SELECT value FROM marks WHERE name = :name", name=name)
        return row["value"] if row else None

    def set(self, name: str, value: str) -> None:
        self._db.run(
            "INSERT INTO marks VALUES (:name, :value)"
            " ON CONFLICT (name) DO UPDATE SET value = excluded.value",
            name=name,
            value=value,
        )

    def take(self, name: str) -> str | None:
        with self._db.transaction():
            value = self.get(name)
            self._db.run("DELETE FROM marks WHERE name = :name", name=name)
        return value
