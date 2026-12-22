"""A local copy of the CRM, so calls are matched without spending API requests on each one."""

import json
from collections.abc import Collection, Iterable
from decimal import Decimal

from officeit.core.records import FieldValue, Record
from officeit.store.db import Database


class CrmStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def replace_all(self, folder: str, records: Iterable[tuple[Record, Collection[str]]]) -> None:
        """Take a full copy of a folder: records with their phone numbers. Others are dropped."""
        with self._db.transaction():
            self._db.run("DELETE FROM records WHERE folder = :folder", folder=folder)
            for record, phones in records:
                self.save(folder, record, phones)

    def save(self, folder: str, record: Record, phones: Collection[str] = ()) -> None:
        with self._db.transaction():
            self.delete(folder, record.id)
            self._db.run(
                "INSERT INTO records (folder, id, fields) VALUES (:folder, :id, :fields)",
                folder=folder,
                id=record.id,
                fields=json.dumps(dict(record.fields), ensure_ascii=False, default=_encode),
            )
            for phone in phones:
                self._db.run(
                    "INSERT OR IGNORE INTO record_phones VALUES (:phone, :folder, :id)",
                    phone=phone,
                    folder=folder,
                    id=record.id,
                )

    def delete(self, folder: str, record_id: str) -> None:
        self._db.run(
            "DELETE FROM records WHERE folder = :folder AND id = :id", folder=folder, id=record_id
        )

    def get(self, folder: str, record_id: str) -> Record | None:
        row = self._db.row(
            "SELECT id, fields FROM records WHERE folder = :folder AND id = :id",
            folder=folder,
            id=record_id,
        )
        return Record(row["id"], _decode(row["fields"])) if row else None

    def all(self, folder: str) -> list[Record]:
        rows = self._db.rows(
            "SELECT id, fields FROM records WHERE folder = :folder ORDER BY id", folder=folder
        )
        return [Record(row["id"], _decode(row["fields"])) for row in rows]

    def by_phone(self, folder: str, phone: str) -> Record | None:
        """The record with this number; with duplicates, always the same one of them."""
        row = self._db.row(
            "SELECT id, fields FROM records JOIN record_phones USING (folder, id)"
            " WHERE folder = :folder AND phone = :phone ORDER BY id LIMIT 1",
            folder=folder,
            phone=phone,
        )
        return Record(row["id"], _decode(row["fields"])) if row else None


def _encode(value: object) -> object:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"cannot store {value!r}")


def _decode(fields: str) -> dict[str, FieldValue]:
    decoded: dict[str, FieldValue] = json.loads(fields, parse_float=Decimal)
    return decoded
