"""Phone calls: who should answer, what the CRM has to know, and who was not phoned back."""

import hashlib
import hmac
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from officeit.adapters.asterisk import Spool
from officeit.adapters.nethunt import NetHunt
from officeit.adapters.telegram import Notifier
from officeit.core.calls import Call, Direction, call_log, unknown_client_title
from officeit.core.company import Company, Person
from officeit.core.phones import pretty, to_e164
from officeit.core.records import Record, text, texts
from officeit.errors import NotFoundError, RejectedError
from officeit.services.crm import CrmService
from officeit.store import Callback, Job, Store

log = logging.getLogger(__name__)

JOB = "call"
_LOOK_BACK = timedelta(minutes=5)
_NEW_CLIENT_SOURCE = "Телефон"


class CallService:
    def __init__(
        self,
        company: Company,
        store: Store,
        nethunt: NetHunt,
        crm: CrmService,
        notifier: Notifier,
        *,
        public_url: str,
        link_secret: str,
    ) -> None:
        self._company = company
        self._store = store
        self._nethunt = nethunt
        self._crm = crm
        self._notifier = notifier
        self._public_url = public_url.rstrip("/")
        self._link_secret = link_secret.encode()
        self._schedule = company.telephony.schedule

    def route(self, number: str, today: date) -> str:
        """Who a known client should talk to, as "202:sales". Empty for everybody else."""
        phone = to_e164(number)
        contact = self._store.crm.by_phone("contacts", phone) if phone else None
        manager = self._manager_of(contact, today) if contact else None
        if manager is None or manager.extension is None:
            return ""
        rights = self._company.role_of(manager).phone
        queues = rights.queues if rights else ()
        return f"{manager.extension}:{(*queues, self._company.telephony.default_queue)[0]}"

    def take(self, call: Call, now: datetime) -> bool:
        """Accept a finished call. False when it was already here."""
        with self._store.db.transaction():
            if not self._store.calls.add(call):
                return False
            if call.client and call.needs_callback:
                minutes = self._company.telephony.callback_within_min
                self._store.calls.owe_callback(
                    call, self._schedule.add_working_minutes(call.ended, minutes)
                )
            elif call.client and call.settles_callback:
                self._store.calls.settle_callback(call.client, call.started)
            payload = {"source": call.source, "id": call.id}
            self._store.jobs.add_once(JOB, f"{call.source} {call.id}", payload, now)
        return True

    def collect(self, spool: Spool, now: datetime) -> int:
        """Take in the calls the PBX has left. A file goes away only once its call is stored."""
        taken = 0
        for path in spool.files():
            try:
                call = spool.read(path)
            except (RejectedError, ValueError) as error:
                log.error("setting %s aside: %s", path.name, error)
                spool.set_aside(path)
                continue
            taken += self.take(call, now)
            path.unlink()
        return taken

    def log_in_crm(self, job: Job) -> None:
        """Write the call on the client's card, once, even when an earlier try went unanswered."""
        call = self._store.calls.get(job.payload["source"], job.payload["id"])
        if call is None:
            raise NotFoundError(f"call {job.key} is not stored")
        if call.client is None or self._store.calls.logged_as(call):
            return
        contact = self._store.crm.by_phone("contacts", call.client)
        if contact is None and job.attempts:
            contact = self._find_created(call)
        if contact is None:
            if call.direction is Direction.OUT:
                return  # a call to a number that is not a client's is not the CRM's business
            contact = self._create_contact(call)
        log_id = self._find_log(call) if job.attempts else None
        if log_id is None:
            log_id = self._nethunt.log_call(
                contact.id, self._describe(call), call.started, call.talk_s
            )
        self._store.calls.set_logged(call, contact.id, log_id)

    def alert_overdue(self, now: datetime) -> int:
        """Tell the department about clients nobody has phoned back in time."""
        overdue = self._store.calls.overdue_callbacks(now)
        for callback in overdue:
            self._notifier.send(self._alert(callback))
            self._store.calls.set_alerted(callback, now)
        return len(overdue)

    def purge_recordings(self, folder: Path, now: datetime) -> int:
        """Delete recordings that have been kept for as long as telephony.yaml says."""
        limit = now - timedelta(days=self._company.telephony.recordings_keep_days)
        old = [item for item in self._store.calls.recordings_before(limit) if item[0] == "pbx"]
        for source, call_id, name in old:
            (folder / Path(name).name).unlink(missing_ok=True)
            self._store.calls.forget_recording(source, call_id)
        return len(old)

    def recording_signature(self, call_id: str) -> str:
        """Makes a recording's link work only for those who were given it."""
        return hmac.new(self._link_secret, call_id.encode(), hashlib.sha256).hexdigest()[:32]

    def _describe(self, call: Call) -> str:
        person = self._holder(call)
        queue = self._company.telephony.queues.get(call.queue or "")
        url = call.recording
        if url and call.source == "pbx":
            signature = self.recording_signature(call.id)
            url = f"{self._public_url}/recordings/{call.id}?s={signature}"
        return call_log(
            call,
            who=person.name if person else None,
            queue=queue.name if queue else None,
            recording_url=url,
        )

    def _create_contact(self, call: Call) -> Record:
        if call.client is None:
            raise ValueError("a withheld number has no contact")
        crm = self._company.crm
        telephony = self._company.telephony
        queue = telephony.queues[call.queue or telephony.default_queue]
        answered_by = self._holder(call)
        manager = answered_by.login if answered_by else queue.lead
        fields = {
            crm.field("contacts", "title"): unknown_client_title(call.client),
            crm.field("contacts", "phone"): call.client,
            crm.field("contacts", "manager"): self._company.access.email(manager),
            crm.field("contacts", "source"): _NEW_CLIENT_SOURCE,
        }
        record = self._nethunt.create_record(crm.folders["contacts"].name, fields)
        self._crm.remember("contacts", record)
        return record

    def _find_created(self, call: Call) -> Record | None:
        """The contact that an earlier try may have created without us hearing back."""
        crm = self._company.crm
        phone = crm.field("contacts", "phone")
        since = call.started - _LOOK_BACK
        for record in self._nethunt.created_since(crm.folders["contacts"].name, since):
            if call.client in {to_e164(value) for value in texts(record.fields.get(phone))}:
                self._crm.remember("contacts", record)
                return record
        return None

    def _find_log(self, call: Call) -> str | None:
        folder = self._company.crm.folders["contacts"].name
        for item in self._nethunt.call_logs_since(folder, call.started - _LOOK_BACK):
            if call.marker in item.text:
                return item.id
        return None

    def _manager_of(self, contact: Record, today: date) -> Person | None:
        """The client's manager, or whoever stands in for them, if they work here."""
        field = self._company.crm.field("contacts", "manager")
        logins = {self._company.access.login(value) for value in texts(contact.fields.get(field))}
        staff = self._company.staff_on(today)
        return next((person for person in staff if person.login in logins), None)

    def _holder(self, call: Call) -> Person | None:
        """Whose extension it was on the day of the call."""
        day = call.started.astimezone(self._schedule.zone).date()
        staff = self._company.staff_on(day)
        same = (person for person in staff if person.extension == call.extension)
        return next(same, None) if call.extension else None

    def _alert(self, callback: Callback) -> str:
        telephony = self._company.telephony
        contact = self._store.crm.by_phone("contacts", callback.client)
        title = self._company.crm.field("contacts", "title")
        name = text(contact.fields.get(title)) if contact else ""
        known = name not in {"", unknown_client_title(callback.client)}
        client = pretty(callback.client) + (f", {name}" if known else "")
        queue = telephony.queues[callback.queue or telephony.default_queue]
        lead = self._company.person(queue.lead).name
        at = callback.missed_at.astimezone(ZoneInfo(telephony.time_zone))
        times = f" Дзвінків без відповіді: {callback.misses}." if callback.misses > 1 else ""
        return (
            f"Клієнту не передзвонили: {client}. "
            f"Телефонував {at:%d.%m о %H:%M}, {queue.name}.{times} Відповідає {lead}."
        )
