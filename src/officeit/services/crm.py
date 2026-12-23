"""The CRM: keeps the local copy, checks the setup and the data, and takes backups."""

import gzip
import json
from datetime import date, datetime
from pathlib import Path

from officeit.adapters.nethunt import NetHunt
from officeit.core.audit import Issue, audit
from officeit.core.company import Company
from officeit.core.crm import Drift, find_drift
from officeit.core.phones import to_e164
from officeit.core.records import FieldValue, Record, texts
from officeit.store import Store


class CrmService:
    def __init__(self, company: Company, store: Store, nethunt: NetHunt) -> None:
        self._company = company
        self._store = store
        self._nethunt = nethunt

    def refresh(self) -> dict[str, int]:
        """Copy every described folder, one request each. Returns the records per folder."""
        counts = {}
        for key, folder in self._company.crm.folders.items():
            records = self._nethunt.all_records(folder.name)
            self._store.crm.replace_all(key, [(item, self._phones(key, item)) for item in records])
            counts[key] = len(records)
        return counts

    def refresh_record(self, folder: str, record_id: str) -> Record | None:
        """Read one record again, after the CRM said that it changed."""
        record = self._nethunt.record(self._company.crm.folders[folder].name, record_id)
        if record is None:
            self._store.crm.delete(folder, record_id)
        else:
            self.remember(folder, record)
        return record

    def remember(self, folder: str, record: Record) -> None:
        self._store.crm.save(folder, record, self._phones(folder, record))

    def write(self, folder: str, record: Record, values: dict[str, FieldValue]) -> Record:
        """Set fields, given by their keys, in the CRM and then in the local copy."""
        crm = self._company.crm
        named = {crm.field(folder, key): value for key, value in values.items()}
        self._nethunt.set_fields(record.id, named)
        updated = Record(record.id, {**record.fields, **named})
        self.remember(folder, updated)
        return updated

    def folder_ids(self) -> dict[str, str]:
        return self._nethunt.folders()

    def check(self) -> tuple[Drift, ...]:
        live = {name: self._nethunt.fields(name) for name in self._nethunt.folders()}
        return find_drift(self._company.crm, live)

    def audit(self, today: date) -> tuple[Issue, ...]:
        records = {key: self._store.crm.all(key) for key in self._company.crm.folders}
        return audit(self._company, records, today)

    def backup(self, folder: Path, now: datetime) -> Path:
        """Save the local copy as one JSON line per record, readable without this program."""
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"nethunt-{now:%Y-%m-%d}.jsonl.gz"
        with gzip.open(path, "wt", encoding="utf-8") as file:
            for key, described in self._company.crm.folders.items():
                for record in self._store.crm.all(key):
                    line = {"folder": described.name, "id": record.id, "fields": record.fields}
                    file.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
        return path

    def _phones(self, folder: str, record: Record) -> set[str]:
        fields = self._company.crm.folders[folder].fields.values()
        raw = (
            value
            for field in fields
            if field.type == "phone"
            for value in texts(record.fields.get(field.name))
        )
        return {phone for value in raw if (phone := to_e164(value))}
