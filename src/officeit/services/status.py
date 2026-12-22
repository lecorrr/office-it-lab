"""The state of the office IT in a few lines: for the command line and the morning message."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from officeit.core.calls import Outcome
from officeit.core.deals import Deal
from officeit.core.phones import pretty
from officeit.store import AppliedPayment, Callback, KnownTicket, Store, Task


@dataclass(frozen=True)
class Status:
    now: datetime
    day: datetime
    calls: dict[Outcome, int]
    callbacks: list[Callback]
    tasks: list[Task]
    tickets: list[KnownTicket]  # what people are waiting for
    unmatched: list[AppliedPayment]
    overdue: list[Deal]
    failed: list[str]
    waiting: int
    requests: int
    request_limit: int


def read_status(
    store: Store, overdue: list[Deal], request_limit: int, now: datetime, zone: ZoneInfo
) -> Status:
    day = now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    return Status(
        now=now,
        day=day,
        calls=store.calls.outcomes_between(day, day + timedelta(days=1)),
        callbacks=store.calls.open_callbacks(),
        tasks=store.access.tasks(),
        tickets=[
            known for known in store.desk.unfinished() if known.status.is_open and not known.task_id
        ],
        unmatched=store.money.unmatched(),
        overdue=overdue,
        failed=[f"{job.kind} {job.key}: {job.error}" for job in store.jobs.failed()],
        waiting=store.jobs.waiting(),
        requests=store.usage.this_month("NetHunt", now),
        request_limit=request_limit,
    )


def describe(status: Status) -> str:
    total = sum(status.calls.values())
    missed = status.calls.get(Outcome.MISSED, 0) + status.calls.get(Outcome.AFTER_HOURS, 0)
    limit = f" з {status.request_limit}" if status.request_limit else ""
    lines = [
        f"Стан на {status.day:%d.%m.%Y}",
        f"Дзвінки сьогодні: {total}, без відповіді: {missed}",
        *_listed("Треба передзвонити", [_callback(item, status) for item in status.callbacks]),
        *_listed("Відкриті звернення", [_ticket(ticket, status) for ticket in status.tickets]),
        *_listed("Завдання адміністратора", [f"№{t.id} {t.title}" for t in status.tasks]),
        *_listed("Прострочені рахунки", [_deal(deal) for deal in status.overdue]),
        *_listed("Не вдалося обробити", status.failed),
        f"Черга інтеграції: {status.waiting}",
        f"Запити до NetHunt цього місяця: {status.requests}{limit}",
    ]
    return "\n".join(lines)


def _listed(title: str, items: list[str]) -> list[str]:
    return [f"{title}: {len(items)}", *(f"  - {item}" for item in items)]


def _callback(item: Callback, status: Status) -> str:
    due = item.due_at.astimezone(status.day.tzinfo)
    return f"{pretty(item.client)}, до {due:%d.%m %H:%M}"


def _ticket(ticket: KnownTicket, status: Status) -> str:
    late = ", строк пропущено" if ticket.is_late(status.now) else ""
    return f"№{ticket.id} {ticket.title}{late}"


def _deal(deal: Deal) -> str:
    due = f"{deal.due_on:%d.%m.%Y}" if deal.due_on else "?"
    return f"{deal.title} ({deal.company}): {deal.outstanding} грн, термін {due}"
