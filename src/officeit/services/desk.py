"""The help desk between people, who write to a Telegram bot, and technicians, who work in GLPI.

Everything a person writes becomes a job first, so nothing is lost while GLPI is down. What
happens in GLPI is picked up by asking it for the tickets that changed.
"""

import json
import logging
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, replace
from datetime import datetime, timedelta

from officeit.adapters.glpi import Glpi
from officeit.adapters.telegram import Bot, Message, Notifier
from officeit.core import replies
from officeit.core.company import Company, Person
from officeit.core.computers import review_computer
from officeit.core.phones import to_e164
from officeit.core.tickets import NewTicket, Note, Status, Ticket, title_of, to_html
from officeit.errors import (
    AuthError,
    NotFoundError,
    OutcomeUnknownError,
    RejectedError,
    RemoteError,
    UnavailableError,
)
from officeit.services.desk_setup import answer_sla, solve_sla
from officeit.services.sorting import Sorter
from officeit.store import Job, KnownTicket, Store

log = logging.getLogger(__name__)

MESSAGE_JOB = "message"
TELL_JOB = "tell"

_TELEGRAM_MARK = "telegram"
_GLPI_MARK = "glpi"
_NO_TEXT = "Без тексту, дивіться вкладення"
_STILL_BROKEN = "Не працює (відповідь у Telegram)"
_NEW, _WORKS, _DOES_NOT = "new", "works", "fails"
# Clocks differ by seconds, so the end of what was read before is always read again.
_OVERLAP = timedelta(minutes=2)

type _News = tuple[str, str, Sequence[tuple[str, str]]]  # a key, the text, the buttons


class DeskService:
    def __init__(
        self,
        company: Company,
        store: Store,
        glpi: Glpi,
        sorter: Sorter,
        bot: Bot | None,
        notifier: Notifier,
        *,
        now: Callable[[], datetime],
    ) -> None:
        self._company = company
        self._store = store
        self._glpi = glpi
        self._sorter = sorter
        self._bot = bot
        self._notifier = notifier
        self._now = now

    # From people to GLPI

    def listen(self, wait_s: int) -> int:
        """Queue what people have written. Returns how much of it there was."""
        if self._bot is None:
            return 0
        after = int(self._store.desk.mark(_TELEGRAM_MARK) or 0)
        messages, seen = self._bot.listen(after, wait_s)
        with self._store.db.transaction():
            for message in messages:
                key = str(message.update_id)
                self._store.jobs.add_once(MESSAGE_JOB, key, asdict(message), self._now())
            self._store.desk.set_mark(_TELEGRAM_MARK, str(seen))
        return len(messages)

    def take(self, job: Job) -> None:
        """Deal with one message. A repeated attempt finds what the first one has done."""
        if self._bot is None:
            return
        message = Message(**job.payload)
        person = self._person_in(message.chat_id)
        if message.phone is not None:
            self._introduce(self._bot, message, message.phone)
        elif person is None:
            if message.file_id or not message.text.startswith("/"):
                # Read once we know who wrote it.
                self._store.desk.set_mark(_unread(message.chat_id), json.dumps(job.payload))
            self._bot.say(message.chat_id, replies.WHO_ARE_YOU, ask_number=True)
        elif message.button is not None:
            self._bot.pressed(message)
            self._press(self._bot, person, message, message.button)
        elif message.text.startswith("/"):
            self._bot.say(message.chat_id, replies.HELP)
        elif not message.text and message.file_id is None:
            self._bot.say(message.chat_id, replies.NOTHING_TO_READ)
        else:
            try:
                self._write(self._bot, person, message, repeated=job.attempts > 0)
            except (UnavailableError, AuthError):
                if job.attempts == 0:
                    self._bot.say(message.chat_id, replies.LATER, reply_to=message.message_id)
                raise

    def _introduce(self, bot: Bot, message: Message, phone: str) -> None:
        number = to_e164(phone)
        today = self._local_now().date()
        person = self._company.with_mobile(number, today) if number else None
        if person is None:
            bot.say(message.chat_id, replies.UNKNOWN_NUMBER)
            return
        self._store.desk.link(message.chat_id, person.login, self._now())
        bot.welcome(message.chat_id, replies.greeting(person))
        unread = self._store.desk.take_mark(_unread(message.chat_id))
        if unread is not None:
            key = f"{message.update_id} unread"
            self._store.jobs.add_once(MESSAGE_JOB, key, json.loads(unread), self._now())

    def _person_in(self, chat_id: int) -> Person | None:
        login = self._store.desk.login_in(chat_id)
        staff = self._company.staff_on(self._local_now().date())
        return next((person for person in staff if person.login == login), None)

    def _write(self, bot: Bot, person: Person, message: Message, *, repeated: bool) -> None:
        # When only the reply failed, the open ticket is the one this very message has opened.
        if repeated and self._glpi.has_ticket(_external_id(message)):
            self._open(bot, person, message)
            return
        ticket = self._ticket_for(person, message.about)
        if ticket is None:
            self._open(bot, person, message)
            return
        other = (replies.OTHER_MATTER, _NEW)
        if ticket.status.is_open:
            self._add(bot, person, message, ticket.id, repeated=repeated)
            said, buttons = replies.added(ticket.id), [other]
        else:
            # "Thank you" and "still nothing" both come here, and neither is a new request.
            said = replies.not_confirmed(ticket.id, ticket.title)
            buttons = [*_works_or_not(ticket.id), other]
        bot.say(message.chat_id, said, buttons=buttons, reply_to=message.message_id)

    def _ticket_for(self, person: Person, about: int | None) -> Ticket | None:
        """The ticket that a message belongs to, as it is in GLPI at this moment: the one they
        answer about, or else the latest open one, or else one that waits for their word."""
        known = reversed(self._store.desk.unfinished(person.login))
        tickets = [ticket for one in known if (ticket := self._look(one)) is not None]
        current = [ticket for ticket in tickets if ticket.status is not Status.CLOSED]
        current.sort(key=lambda ticket: (ticket.id != about, not ticket.status.is_open))
        return current[0] if current else None

    def _look(self, known: KnownTicket) -> Ticket | None:
        try:
            return self._glpi.ticket(known.id)
        except NotFoundError:
            log.info("ticket %s was deleted from GLPI", known.id)
            self._store.desk.forget(known.id)
            return None

    def _add(
        self, bot: Bot, person: Person, message: Message, ticket_id: int, *, repeated: bool
    ) -> None:
        text = message.text or _NO_TEXT
        # The note goes last: finding it means that the attachment is there as well.
        written = [note.text for note in self._glpi.notes(ticket_id)] if repeated else []
        if text.strip() not in written:
            self._attach(bot, ticket_id, message)
            self._glpi.add_note(ticket_id, to_html(text), login=person.login)

    def _open(self, bot: Bot, person: Person, message: Message) -> None:
        text = message.text or _NO_TEXT
        support = self._company.support
        key = self._sorter.topic_for(text)
        earlier = self._store.desk.earlier(person.login)
        ticket_id = self._glpi.open_ticket(
            NewTicket(
                title=title_of(text),
                text=text,
                topic=support.topics[key].name,
                urgency=support.level_of(key).urgency,
                external_id=_external_id(message),
                login=person.login,
            )
        )
        # An attempt that broke off may have opened it already, and under another topic.
        key = support.topic_named(self._glpi.ticket(ticket_id).topic or "") or key
        if self._store.desk.get(ticket_id) is None:
            self._set_deadlines(ticket_id, key)
            self._attach(bot, ticket_id, message)
            if not self._glpi.notes(ticket_id):
                self._add_card(ticket_id, person, earlier)
            self._store.desk.save(self._glpi.ticket(ticket_id), person.login)
        slug = support.topics[key].article
        article = self._company.articles[slug] if slug else None
        said = replies.accepted(self._glpi.ticket(ticket_id), self._local_now(), article)
        bot.say(message.chat_id, said, reply_to=message.message_id)

    def _attach(self, bot: Bot, ticket_id: int, message: Message) -> None:
        if message.file_id is None:
            return
        content = bot.download(message.file_id)
        if content is None:
            bot.say(message.chat_id, replies.TOO_LARGE)
            return
        try:
            self._glpi.attach(ticket_id, message.file_name, content)
        except (RejectedError, OutcomeUnknownError) as error:
            # GLPI refuses a picture with a wrong extension and breaks on a damaged one. What
            # the person wrote matters more than what they attached.
            log.warning("ticket %s goes without its attachment: %s", ticket_id, error)
            bot.say(message.chat_id, replies.NOT_TAKEN)

    def _press(self, bot: Bot, person: Person, message: Message, button: str) -> None:
        if button == _NEW:
            if message.text or message.file_id:
                self._open(bot, person, message)
            else:  # they have deleted what they wrote
                bot.say(message.chat_id, replies.HELP)
            return
        answer, _, number = button.partition(":")
        known = self._store.desk.get(int(number)) if number.isdigit() else None
        if known is None or known.login != person.login:
            log.warning("%s pressed %r, which is not theirs", person.login, button)
            return
        ticket = self._look(known)
        if ticket is None or ticket.status is Status.CLOSED:
            said = replies.closed_earlier(known.id)
        elif ticket.status.is_open:
            said = replies.in_work(ticket.id)
        elif answer == _WORKS:
            self._glpi.close_ticket(ticket.id)
            said = replies.closed(ticket.id)
        else:
            self._attach(bot, ticket.id, message)
            text = to_html(message.text or _STILL_BROKEN)
            self._glpi.add_note(ticket.id, text, login=person.login, reopen=True)
            said = replies.reopened(ticket.id)
        if ticket is not None:
            self._store.desk.save(self._glpi.ticket(ticket.id), known.login)
        bot.say(message.chat_id, said)

    # From GLPI to people

    def tell(self, job: Job) -> None:
        """Pass something on to a person, if they have ever written to the bot."""
        chat_id = self._store.desk.chat_of(job.payload["login"])
        if self._bot is not None and chat_id is not None:
            buttons = [(label, data) for label, data in job.payload["buttons"]]
            self._bot.say(chat_id, job.payload["text"], buttons=buttons)

    def sync(self) -> None:
        """Bring both sides up to date with each other. Something that GLPI refuses is reported
        after everything else is done."""
        refused: RemoteError | None = None
        for step in (
            self._open_task_tickets,
            self._read_changes,
            self._close_task_tickets,
            self._close_silent,
            self._warn_about_deadlines,
        ):
            try:
                step()
            except (UnavailableError, AuthError):
                raise
            except RemoteError as error:
                log.warning("%s", error)
                refused = refused or error
        if refused is not None:
            raise refused

    def _read_changes(self) -> None:
        mark = self._store.desk.mark(_GLPI_MARK)
        # What happened before the integration was switched on stays between those people.
        since = datetime.fromisoformat(mark) if mark else self._now()
        changed = self._glpi.changed_tickets(since - _OVERLAP)
        for ticket in reversed(changed):
            self._follow(ticket, since)
        latest = max((ticket.changed_at for ticket in changed), default=since)
        self._store.desk.set_mark(_GLPI_MARK, max(latest, since).isoformat())

    def _follow(self, ticket: Ticket, since: datetime) -> None:
        known = self._store.desk.get(ticket.id)
        if known is None:
            ticket = self._with_deadlines(ticket)
            known = self._adopt(ticket, since)
        elif known.task_id is not None:
            # A technician may rename it; what we compare with is the title of the task.
            ticket = replace(ticket, title=known.title)
        notes = [note for note in self._glpi.notes(ticket.id) if note.id > known.seen_note]
        news = [*self._news(known, ticket, notes)] if known.login is not None else []
        seen = max((note.id for note in notes), default=known.seen_note)
        with self._store.db.transaction():
            for key, text, buttons in news:
                payload = {"login": known.login, "text": text, "buttons": list(buttons)}
                self._store.jobs.add_once(TELL_JOB, key, payload, self._now())
            self._store.desk.save(ticket, known.login, seen_note=seen)

    def _with_deadlines(self, ticket: Ticket) -> Ticket:
        if ticket.answer_by is not None or not ticket.status.is_open:
            return ticket
        support = self._company.support
        topic = support.topic_named(ticket.topic or "") or support.default_topic
        self._set_deadlines(ticket.id, topic)
        return self._glpi.ticket(ticket.id)

    def _adopt(self, ticket: Ticket, since: datetime) -> KnownTicket:
        """A ticket that a technician opened in GLPI, for instance after a call."""
        login = self._glpi.requester(ticket.id)
        before = [n.id for n in self._glpi.notes(ticket.id) if n.written_at < since - _OVERLAP]
        return self._store.desk.save(ticket, login, seen_note=max(before, default=0))

    def _news(self, known: KnownTicket, ticket: Ticket, notes: Sequence[Note]) -> Iterator[_News]:
        """What the person who asked should hear about."""
        own = {known.login, self._glpi.service_login}
        for note in notes:
            if not note.private and note.author not in own and note.text:
                text = replies.answered(ticket.id, self._name(note.author), note.text)
                yield f"note-{note.id}", text, ()
        if ticket.status.is_open or not known.status.is_open:
            return
        solution = self._glpi.solution(ticket.id)
        if solution is None or solution.author == self._glpi.service_login:
            return
        text = replies.solved(ticket.id, ticket.title, solution.text)
        if ticket.status is Status.CLOSED:
            yield f"solution-{solution.id}", text, ()
            return
        question = f"{text}\n\n{replies.DOES_IT_WORK}"
        yield f"solution-{solution.id}", question, _works_or_not(ticket.id)

    # The administrator's own tasks, as tickets

    def _open_task_tickets(self) -> None:
        support = self._company.support
        for task in self._store.access.tasks():
            known = self._store.desk.for_task(task.id)
            title = title_of(task.title)
            if known is None:
                request = NewTicket(
                    title=title,
                    text=task.title,
                    topic=support.topics[support.own_topic].name,
                    urgency=support.level_of(support.own_topic).urgency,
                    # The number alone would come again with a new database.
                    external_id=f"task-{task.id}-{task.created_at:%Y%m%d%H%M%S}",
                    is_request=True,
                )
                ticket_id = self._glpi.open_ticket(request)
                self._set_deadlines(ticket_id, support.own_topic)
                self._store.desk.save(self._glpi.ticket(ticket_id), None, task_id=task.id)
            elif known.title != title and known.status.is_open:
                self._glpi.change("Ticket", known.id, name=title, content=to_html(task.title))
                self._store.desk.save(replace(self._glpi.ticket(known.id), title=title), None)

    def _close_task_tickets(self) -> None:
        """A task done in GLPI is done here, and the other way round."""
        open_tasks = {task.id for task in self._store.access.tasks()}
        for known in self._store.desk.unfinished():
            if known.task_id is None:
                continue
            is_open = known.task_id in open_tasks
            if (is_open and known.status.is_open) or self._look(known) is None:
                continue
            if is_open:
                solution = self._glpi.solution(known.id)
                actor = solution.author if solution else None
                self._store.access.close_task(known.task_id, actor or "GLPI", self._now())
            elif known.status.is_open:
                self._glpi.solve(known.id, "Більше нічого робити не треба")
            # Nobody has to confirm the integration's own tasks.
            self._glpi.close_ticket(known.id)
            self._store.desk.save(self._glpi.ticket(known.id), None)

    # Deadlines

    def _close_silent(self) -> None:
        """Nobody objected to the solution for some days, so it worked."""
        waited = timedelta(days=self._company.support.close_after_days)
        for known in self._store.desk.unfinished():
            solved_at = known.solved_at if known.status is Status.SOLVED else None
            if solved_at is None or self._now() - solved_at < waited:
                continue
            if self._look(known) is not None:
                self._glpi.close_ticket(known.id)
                self._store.desk.save(self._glpi.ticket(known.id), known.login)

    def _warn_about_deadlines(self) -> None:
        now = self._local_now()
        for known in self._store.desk.unfinished():
            if not known.status.is_open:
                continue
            who = f" ({self._name(known.login)})" if known.login else ""
            missed = [("не вирішено", known.solve_by, known.solved_at)]
            if known.task_id is None:  # nobody waits for an answer to a task of our own
                missed.insert(0, ("без відповіді", known.answer_by, known.answered_at))
            for problem, deadline, done in missed:
                if deadline is None or done is not None or now <= deadline:
                    continue
                if self._store.notices.first_time(f"ticket {known.id} {problem}", now):
                    late = replies.when(deadline, now)
                    text = f"Звернення №{known.id} {problem}, строк був {late}: {known.title}{who}"
                    self._notifier.send(text)

    # Shared

    def _set_deadlines(self, ticket_id: int, topic: str) -> None:
        level = self._company.support.level_of(topic)
        names = answer_sla(level), solve_sla(level)
        self._glpi.set_deadlines(ticket_id, *(self._glpi.id_of("SLA", name) for name in names))

    def _add_card(self, ticket_id: int, person: Person, earlier: Sequence[KnownTicket]) -> None:
        standard, phone = self._company.workstations, person.extension is not None
        computers = [
            (computer, review_computer(standard, computer, self._now(), phone=phone))
            for computer in self._glpi.computers(of=person.login)
        ]
        zone = self._local_now().tzinfo
        before = [(old.id, old.title, old.opened_at.astimezone(zone)) for old in earlier]
        content = replies.card(person, self._company.role_of(person), computers, before)
        self._glpi.add_note(ticket_id, content, private=True)

    def _name(self, login: str | None) -> str:
        names = (person.name for person in self._company.people if person.login == login)
        return next(names, login or "GLPI")

    def _local_now(self) -> datetime:
        return self._now().astimezone(self._company.telephony.schedule.zone)


def _works_or_not(ticket_id: int) -> tuple[tuple[str, str], ...]:
    return (
        (replies.WORKS, f"{_WORKS}:{ticket_id}"),
        (replies.DOES_NOT, f"{_DOES_NOT}:{ticket_id}"),
    )


def _unread(chat_id: int) -> str:
    return f"unread {chat_id}"


def _external_id(message: Message) -> str:
    return f"telegram-{message.chat_id}-{message.message_id}"
