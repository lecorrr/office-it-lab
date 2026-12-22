"""Puts the help desk's description into GLPI: hours, deadlines, topics and articles."""

from collections.abc import Mapping

from markdown_it import MarkdownIt

from officeit.adapters.glpi import Glpi
from officeit.core.company import Company
from officeit.core.hours import WEEKDAYS
from officeit.core.support import Audience, Level

_CALENDAR = "Робочі години"
_AGREEMENT = "Підтримка"
_SOLVE, _ANSWER = 0, 1  # GLPI's types of deadlines
IN_USE = "У роботі"
_STATES = (IN_USE, "На складі", "У ремонті", "Списано")


def answer_sla(level: Level) -> str:
    return f"{level.name}: відповідь"


def solve_sla(level: Level) -> str:
    return f"{level.name}: вирішення"


class DeskSetup:
    def __init__(self, company: Company, glpi: Glpi) -> None:
        self._company = company
        self._glpi = glpi

    def plan(self) -> list[str]:
        """What is missing in GLPI or differs from the files. Changes nothing."""
        return _Run(self._company, self._glpi, write=False).everything()

    def apply(self) -> list[str]:
        return _Run(self._company, self._glpi, write=True).everything()


class _Run:
    """One pass over everything. With `write=False` it only notes what it would do, so the plan
    and the work cannot differ."""

    def __init__(self, company: Company, glpi: Glpi, *, write: bool) -> None:
        self._company = company
        self._glpi = glpi
        self._write = write
        self._changes: list[str] = []

    def everything(self) -> list[str]:
        calendar = self._calendar()
        self._deadlines(calendar)
        self._topics()
        for state in _STATES:
            self._ensure("State", "стан обладнання", state)
        return self._changes

    def _calendar(self) -> int:
        hours = self._company.telephony.hours
        calendar = self._ensure("Calendar", "календар", _CALENDAR, is_recursive=1)
        # GLPI counts the days of the week from Sunday, which is 0.
        days = ((WEEKDAYS.index(day) + 1) % 7 for day in hours.days)
        wanted = {(day, f"{hours.open:%H:%M:%S}", f"{hours.close:%H:%M:%S}") for day in days}
        known = self._glpi.children("Calendar", calendar, "CalendarSegment") if calendar else []
        if {(part["day"], part["begin"], part["end"]) for part in known} != wanted:
            self._changes.append(f"робочі години: {hours.open:%H:%M}-{hours.close:%H:%M}")
            if self._write:
                for part in known:
                    self._glpi.remove("CalendarSegment", part["id"])
                for day, begin, end in sorted(wanted):
                    values = {"calendars_id": calendar, "day": day, "begin": begin, "end": end}
                    self._glpi.add("CalendarSegment", **values)
        self._closed_dates(calendar)
        return calendar

    def _closed_dates(self, calendar: int) -> None:
        links = self._glpi.children("Calendar", calendar, "Calendar_Holiday") if calendar else []
        linked = {link["holidays_id"] for link in links}
        for day in self._company.telephony.closed_dates:
            name = f"Вихідний {day:%d.%m.%Y}"
            dates = {"begin_date": f"{day}", "end_date": f"{day}", "is_recursive": 1}
            holiday = self._ensure("Holiday", "вихідний", name, **dates)
            if self._write and name not in linked:
                self._glpi.add("Calendar_Holiday", calendars_id=calendar, holidays_id=holiday)

    def _deadlines(self, calendar: int) -> None:
        agreement = self._ensure(
            "SLM", "угода про строки", _AGREEMENT, calendars_id=calendar, is_recursive=1
        )
        for level in self._company.support.levels.values():
            for name, kind, minutes in (
                (answer_sla(level), _ANSWER, level.answer_min),
                (solve_sla(level), _SOLVE, level.solve_min),
            ):
                self._ensure(
                    "SLA",
                    "строк",
                    name,
                    slms_id=agreement,
                    type=kind,
                    number_time=minutes,
                    definition_time="minute",
                )

    def _topics(self) -> None:
        sections = {}
        for key, topic in self._company.support.topics.items():
            sections[key] = self._ensure("KnowbaseItemCategory", "розділ бази знань", topic.name)
            self._ensure(
                "ITILCategory",
                "тема",
                topic.name,
                knowbaseitemcategories_id=sections[key],
                is_incident=1,
                is_request=1,
                is_recursive=1,
            )
        render = MarkdownIt().render
        for article in self._company.articles.values():
            self._ensure(
                "KnowbaseItem",
                "статтю",
                article.title,
                answer=render(article.body),
                # The questions and answers are for everybody; the rest only technicians see.
                is_faq=int(article.audience is Audience.STAFF),
                _categories=[sections[article.topic]],
                _visibility={"_type": "Entity", "entities_id": 0, "is_recursive": 1},
            )

    def _ensure(self, kind: str, label: str, name: str, **values: object) -> int:
        """Create the item or correct what differs. Returns its number, or 0 in a plan."""
        found = next(self._glpi.numbered(kind, name=name), None)
        if found is None:
            self._changes.append(f"додати {label} «{name}»")
            return self._glpi.add(kind, name=name, **values) if self._write else 0
        wrong = [field for field, value in values.items() if _differs(found, field, value)]
        if wrong:
            self._changes.append(f"змінити {label} «{name}»: {', '.join(wrong)}")
            if self._write:
                self._glpi.change(kind, found["id"], **{field: values[field] for field in wrong})
        return int(found["id"])


def _differs(found: Mapping[str, object], field: str, value: object) -> bool:
    # GLPI does not show the fields that begin with an underscore.
    return not field.startswith("_") and str(found.get(field)) != str(value)
