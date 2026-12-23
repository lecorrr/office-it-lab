"""How the help desk is doing, in a few lines."""

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import datetime

from officeit.store import KnownTicket


def describe_tickets(tickets: Sequence[KnownTicket], now: datetime) -> str:
    """The tickets of a period, without the integration's own tasks."""
    asked = [ticket for ticket in tickets if ticket.task_id is None]
    topics = Counter(ticket.topic for ticket in asked)
    late = [ticket for ticket in asked if ticket.is_late(now)]
    corrected = [ticket for ticket in asked if ticket.topic != ticket.first_topic]
    return "\n".join(
        [
            f"Звернень: {len(asked)}, ще відкрито: {sum(t.status.is_open for t in asked)}",
            *(f"  - {topic}: {count}" for topic, count in topics.most_common()),
            f"Тему виправлено: {len(corrected)}",
            *(f"  - №{t.id} {t.title}: {t.topic}, а було {t.first_topic}" for t in corrected),
            f"Відповіли вчасно: {_share(asked, lambda t: (t.answered_at, t.answer_by), now)}",
            f"Вирішили вчасно: {_share(asked, lambda t: (t.solved_at, t.solve_by), now)}",
            *(f"  - №{ticket.id} {ticket.title}: строк пропущено" for ticket in late),
        ]
    )


def _share(
    tickets: Sequence[KnownTicket],
    times: Callable[[KnownTicket], tuple[datetime | None, datetime | None]],
    now: datetime,
) -> str:
    """Of those whose outcome is known: done, or past the deadline."""
    known = [
        (done or now) <= deadline
        for done, deadline in map(times, tickets)
        if deadline is not None and (done is not None or now > deadline)
    ]
    return f"{sum(known)} з {len(known)}" if known else "ще нічого рахувати"
