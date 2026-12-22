"""Finds CRM records that will cause trouble: duplicates, gaps, forgotten deals, lost owners."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from zoneinfo import ZoneInfo

from officeit.core.company import Company, Folder
from officeit.core.phones import pretty, to_e164
from officeit.core.records import Record, day, text, texts


class Problem(StrEnum):
    DUPLICATE = "дублікат"
    EMPTY = "порожнє обов'язкове поле"
    WRONG_VALUE = "неправильне значення"
    NO_OWNER = "немає відповідального"
    FORGOTTEN = "угода без наступного кроку"


@dataclass(frozen=True)
class Issue:
    problem: Problem
    folder: str
    record_id: str
    title: str
    text: str


def audit(
    company: Company, records: Mapping[str, Iterable[Record]], today: date
) -> tuple[Issue, ...]:
    """Check mirrored records, given by folder key."""
    issues: list[Issue] = []
    staff = {company.access.email(person.login) for person in company.staff_on(today)}
    for key, folder in company.crm.folders.items():
        rows = tuple(records.get(key, ()))
        for record in rows:
            issues.extend(_check_fields(key, folder, record))
            issues.extend(_check_owner(key, folder, record, staff))
        if key == "contacts":
            issues.extend(_find_duplicates(key, folder, rows))
        if key == "deals":
            issues.extend(_find_forgotten(company, folder, rows, today))
    order = list(Problem)
    return tuple(sorted(issues, key=lambda item: (order.index(item.problem), item.title)))


def _title(folder: Folder, record: Record) -> str:
    return text(record.fields.get(folder.fields["title"].name)) or f"запис {record.id}"


def _check_fields(key: str, folder: Folder, record: Record) -> list[Issue]:
    issues = []
    title = _title(folder, record)
    for field in folder.fields.values():
        values = texts(record.fields.get(field.name))
        if field.required and not values and field.type != "user":
            issues.append(Issue(Problem.EMPTY, key, record.id, title, f"«{field.name}»"))
        if field.type == "phone":
            wrong = [value for value in values if to_e164(value) is None]
        elif field.type == "select":
            wrong = [value for value in values if value not in field.options]
        else:
            wrong = []
        for value in wrong:
            detail = f"«{field.name}»: {value}"
            issues.append(Issue(Problem.WRONG_VALUE, key, record.id, title, detail))
    return issues


def _check_owner(key: str, folder: Folder, record: Record, staff: set[str]) -> list[Issue]:
    if "manager" not in folder.fields:
        return []
    owners = texts(record.fields.get(folder.fields["manager"].name))
    if any(owner.lower() in staff for owner in owners):
        return []
    detail = f"{', '.join(owners)} не працює в компанії" if owners else "поле порожнє"
    return [Issue(Problem.NO_OWNER, key, record.id, _title(folder, record), detail)]


def _find_duplicates(key: str, folder: Folder, records: Iterable[Record]) -> list[Issue]:
    by_phone: dict[str, dict[str, Record]] = defaultdict(dict)
    for record in records:
        for value in texts(record.fields.get(folder.fields["phone"].name)):
            phone = to_e164(value)
            if phone:
                by_phone[phone][record.id] = record
    issues = []
    for phone, same in by_phone.items():
        if len(same) > 1:
            first, *others = same.values()
            names = ", ".join(f"«{_title(folder, other)}»" for other in others)
            detail = f"{pretty(phone)}, такий самий номер має {names}"
            issues.append(
                Issue(Problem.DUPLICATE, key, first.id, _title(folder, first), detail),
            )
    return issues


def _find_forgotten(
    company: Company, folder: Folder, records: Iterable[Record], today: date
) -> list[Issue]:
    zone = ZoneInfo(company.crm.time_zone)
    issues = []
    for record in records:
        stage = text(record.fields.get(folder.fields["stage"].name))
        if stage in company.finance.stages.closed:
            continue
        next_step = day(record.fields.get(folder.fields["next_step_on"].name), zone)
        if next_step is None or next_step < today:
            detail = f"крок прострочено з {next_step:%d.%m.%Y}" if next_step else "дату не вказано"
            title = _title(folder, record)
            issues.append(Issue(Problem.FORGOTTEN, "deals", record.id, title, detail))
    return issues
