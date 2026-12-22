"""Working hours: is the office open, and when is a call back due."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# Longer than any run of closed days, so a schedule that never opens is an error, not a loop.
_SEARCH_DAYS = 60


@dataclass(frozen=True)
class Schedule:
    days: Collection[str]
    opens: time
    closes: time
    closed_dates: Collection[date]
    zone: ZoneInfo

    def works_on(self, day: date) -> bool:
        return WEEKDAYS[day.weekday()] in self.days and day not in self.closed_dates

    def is_open(self, moment: datetime) -> bool:
        local = moment.astimezone(self.zone)
        return self.works_on(local.date()) and self.opens <= local.time() < self.closes

    def add_working_minutes(self, moment: datetime, minutes: int) -> datetime:
        """The moment by which `minutes` of office time have passed since `moment`."""
        left = timedelta(minutes=minutes)
        local = moment.astimezone(self.zone)
        for offset in range(_SEARCH_DAYS):
            day = local.date() + timedelta(days=offset)
            if not self.works_on(day):
                continue
            opens = datetime.combine(day, self.opens, self.zone)
            closes = datetime.combine(day, self.closes, self.zone)
            start = max(local, opens)
            if start >= closes:
                continue
            if start + left <= closes:
                return start + left
            left -= closes - start
        raise ValueError(f"the office is closed for {_SEARCH_DAYS} days after {local.date()}")
