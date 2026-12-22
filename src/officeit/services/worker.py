"""Does the queued work, retries what can be retried, and runs the daily round."""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from officeit.adapters.telegram import Notifier
from officeit.errors import (
    AuthError,
    BudgetError,
    OfficeItError,
    OutcomeUnknownError,
    UnavailableError,
)
from officeit.store import Job, Store

log = logging.getLogger(__name__)

# The other side may be down for hours. After the last pause a person has to look.
RETRY_AFTER = tuple(
    timedelta(minutes=minutes) for minutes in (1, 5, 15, 60, 180, 360, 720, 720, 720)
)
_MAY_PASS = (UnavailableError, OutcomeUnknownError, AuthError, BudgetError)


@dataclass(frozen=True)
class DailyTask:
    name: str
    run: Callable[[], object]


class Worker:
    def __init__(
        self,
        store: Store,
        handlers: Mapping[str, Callable[[Job], None]],
        daily: Sequence[DailyTask],
        notifier: Notifier,
        *,
        now: Callable[[], datetime],
        zone: ZoneInfo,
        daily_at: time = time(6, 30),
    ) -> None:
        self._store = store
        self._handlers = handlers
        self._daily = daily
        self._notifier = notifier
        self._now = now
        self._zone = zone
        self._daily_at = daily_at

    def run_due(self) -> int:
        """Do every job that is due. Returns how many were finished."""
        finished = 0
        while (job := self._store.jobs.next_due(self._now())) is not None:
            finished += self._run(job)
        return finished

    def run_daily(self) -> bool:
        """Once a day, after the set time, also when the machine was off at that time."""
        local = self._now().astimezone(self._zone)
        if local.time() < self._daily_at:
            return False
        if not self._store.notices.first_time(f"daily {local.date()}", self._now()):
            return False
        for task in self._daily:
            try:
                result = task.run()
            except OfficeItError as error:
                log.error("daily %s failed: %s", task.name, error)
                self._notifier.send(f"Щоденна перевірка «{task.name}» не вдалася: {error}")
            else:
                log.info("daily %s: %s", task.name, result)
        return True

    def _run(self, job: Job) -> bool:
        try:
            self._handlers[job.kind](job)
        except _MAY_PASS as error:
            self._retry(job, error)
            return False
        except Exception as error:  # one broken job must not stop the others
            log.exception("%s %s failed", job.kind, job.key)
            self._give_up(job, f"{type(error).__name__}: {error}")
            return False
        self._store.jobs.finish(job)
        return True

    def _retry(self, job: Job, error: OfficeItError) -> None:
        if job.attempts >= len(RETRY_AFTER):
            self._give_up(job, str(error))
            return
        pause = RETRY_AFTER[job.attempts]
        log.warning("%s %s: %s; trying again in %s", job.kind, job.key, error, pause)
        self._store.jobs.retry(job, self._now() + pause, str(error))

    def _give_up(self, job: Job, error: str) -> None:
        self._store.jobs.fail(job, error)
        self._notifier.send(f"Інтеграція не змогла обробити {job.kind} {job.key}: {error}")
