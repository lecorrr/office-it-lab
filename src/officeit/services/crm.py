"""The CRM: sets it up, keeps the local copy, checks the data, and takes backups."""

import gzip
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from officeit.adapters.nethunt import NetHunt
from officeit.core.audit import Issue, audit
from officeit.core.company import Company
from officeit.core.crm import Drift, LiveCrm, SetupStep, find_drift, setup_steps
from officeit.core.phones import to_e164
from officeit.core.records import FieldValue, Record, texts
from officeit.errors import ConflictError, NotFoundError, RejectedError, RemoteError
from officeit.store import Store

CONTACT_JOB, DEAL_JOB = "contact", "deal"
# The folders whose changes matter to the integration, and the job that takes a change in.
WATCHED = {"contacts": CONTACT_JOB, "deals": DEAL_JOB}
# NetHunt's clock may be behind this one, so the first look begins a little earlier.
_CLOCKS_DIFFER = timedelta(minutes=2)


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
        self._nethunt.set_fields(crm.folders[folder].name, record.id, named)
        updated = Record(record.id, {**record.fields, **named})
        self.remember(folder, updated)
        return updated

    def record_changed(self, folder: str, record_id: str, now: datetime) -> None:
        """Somebody says so. The record is read again before anything is done."""
        self._store.jobs.add_again(WATCHED[folder], record_id, {}, now)

    def look_for_changes(self, now: datetime) -> int:
        """Take in every contact and deal that was created or changed since the last look.

        The first look only remembers when it was: what is older is in the daily copy.
        """
        return sum(self._look_into(folder, now) for folder in WATCHED)

    def _look_into(self, folder: str, now: datetime) -> int:
        mark = f"nethunt {folder}"
        seen = self._store.marks.get(mark)
        if seen is None:
            at = round((now - _CLOCKS_DIFFER).timestamp() * 1000)
            self._store.marks.set(mark, json.dumps({"at": at, "ids": []}))
            return 0
        last: dict[str, Any] = json.loads(seen)
        found = self._nethunt.changed_since(self._company.crm.folders[folder].name, last["at"])
        # What was changed at the very moment of the last look comes back with every look.
        new = [
            change
            for change in found
            if change.at_ms != last["at"] or change.record.id not in last["ids"]
        ]
        if not new:
            return 0
        at = found[-1].at_ms
        with self._store.db.transaction():
            for change in new:
                # The records came with the list, so an import of a thousand costs one request.
                self.remember(folder, change.record)
                if WATCHED[folder] != CONTACT_JOB:  # a contact only has to be in the copy
                    self.record_changed(folder, change.record.id, now)
            ids = [change.record.id for change in found if change.at_ms == at]
            self._store.marks.set(mark, json.dumps({"at": at, "ids": ids}))
        return len(new)

    def folder_ids(self) -> dict[str, str]:
        return self._nethunt.folders()

    def check(self) -> tuple[Drift, ...]:
        return find_drift(self._company.crm, self._live())

    def plan(self) -> tuple[SetupStep, ...]:
        """What the workspace lacks."""
        return setup_steps(self._company.crm, self._live())

    def apply(self) -> list[tuple[SetupStep, RemoteError | None]]:
        """Create what the workspace lacks. Nothing is renamed, retyped or deleted.

        Returns every step with what NetHunt had against it, if it refused.
        """
        done: list[tuple[SetupStep, RemoteError | None]] = []
        for step in self.plan():
            try:
                self._carry_out(step)
            except (RejectedError, ConflictError, NotFoundError) as error:
                done.append((step, error))
            else:
                done.append((step, None))
        return done

    def _carry_out(self, step: SetupStep) -> None:
        folder = self._company.crm.folders[step.folder]
        if step.field is None:
            self._nethunt.create_folder(folder.name, folder.purpose)
        elif step.options:
            self._nethunt.set_options(folder.name, folder.fields[step.field].name, step.options)
        else:
            self._nethunt.add_field(folder.name, folder.fields[step.field])

    def _live(self) -> LiveCrm:
        return {name: self._nethunt.fields(name) for name in self._nethunt.folders()}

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
