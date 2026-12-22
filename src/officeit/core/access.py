"""Works out what has to change so that everyone has the access their role gives, and no more."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum

from officeit.core.company import Company, Person
from officeit.errors import GuardError

TWO_STEP_GRACE = timedelta(days=7)
IDLE_AFTER = timedelta(days=30)


class System(StrEnum):
    """Systems without an API for users: a person grants access there and confirms it here."""

    NETHUNT = "nethunt"
    FINMAP = "finmap"

    @property
    def label(self) -> str:
        return {"nethunt": "NetHunt", "finmap": "Finmap"}[self.value]


class Action(StrEnum):
    # In the order they are carried out: access is closed before any is opened.
    SUSPEND_ACCOUNT = "заблокувати обліковий запис Google і завершити всі сеанси"
    REMOVE_FROM_GROUP = "вилучити з групи"
    REMOVE_EXTENSION = "забрати внутрішній номер"
    HAND_OVER = "передати клієнтів та угоди"
    REVOKE = "закрити доступ вручну"
    CREATE_ACCOUNT = "створити обліковий запис Google"
    REACTIVATE_ACCOUNT = "відновити обліковий запис Google"
    MOVE_ACCOUNT = "перемістити обліковий запис у підрозділ"
    ADD_TO_GROUP = "додати до групи"
    ADD_EXTENSION = "дати внутрішній номер"
    GRANT = "надати доступ вручну"


_ORDER = {action: position for position, action in enumerate(Action)}


@dataclass(frozen=True)
class Step:
    action: Action
    login: str
    target: str = ""
    system: System | None = None

    def __str__(self) -> str:
        what = f"{self.system.label}: {self.target}" if self.system else self.target
        return f"{self.action}{f' ({what})' if what else ''}"


@dataclass(frozen=True)
class Account:
    """A Google Workspace account as it is now."""

    login: str
    active: bool
    org_unit: str
    groups: frozenset[str] = frozenset()
    two_step: bool = False
    admin: bool = False
    last_login: datetime | None = None


@dataclass(frozen=True)
class Actual:
    accounts: Mapping[str, Account] = field(default_factory=dict)
    extensions: Mapping[str, str] = field(default_factory=dict)  # extension -> login
    grants: Mapping[tuple[str, System], str] = field(default_factory=dict)  # confirmed by a person
    clients: Mapping[str, int] = field(default_factory=dict)  # login -> CRM records they own


def make_plan(company: Company, actual: Actual, today: date) -> tuple[Step, ...]:
    steps: list[Step] = []
    for person in company.people:
        if today < person.start:
            continue
        make = _open if person.works_on(today) else _close
        steps.extend(make(company, person, actual, today))
    return tuple(sorted(steps, key=lambda step: _ORDER[step.action]))


def check_guards(company: Company, plan: tuple[Step, ...], today: date, allowed: int) -> None:
    """Refuse a plan that closes more people than one run may close."""
    leaving = {step.login for step in plan if not company.person(step.login).works_on(today)}
    if len(leaving) > allowed:
        raise GuardError(
            f"the plan closes access for {len(leaving)} people ({', '.join(sorted(leaving))}) and "
            f"one run may close {allowed}; check people.yaml, then allow it with --max-closures"
        )


def heir(company: Company, person: Person, today: date) -> Person | None:
    """Who takes over a leaver's clients: the nearest manager above them who still works here."""
    seen = {person.login}
    login = person.manager
    while login is not None and login not in seen:
        seen.add(login)
        manager = company.person(login)
        if manager.works_on(today):
            return manager
        login = manager.manager
    return None


def _open(company: Company, person: Person, actual: Actual, _today: date) -> Iterator[Step]:
    role = company.role_of(person)
    login = person.login
    account = actual.accounts.get(login)
    if account is None:
        yield Step(Action.CREATE_ACCOUNT, login, role.org_unit)
    else:
        if not account.active:
            yield Step(Action.REACTIVATE_ACCOUNT, login)
        if account.org_unit != role.org_unit:
            yield Step(Action.MOVE_ACCOUNT, login, role.org_unit)
    wanted = {*company.access.everyone, *role.groups}
    current = account.groups if account else frozenset()
    yield from (Step(Action.ADD_TO_GROUP, login, group) for group in sorted(wanted - current))
    extra = (current & _managed_groups(company)) - wanted
    yield from (Step(Action.REMOVE_FROM_GROUP, login, group) for group in sorted(extra))

    yield from _surplus_extensions(actual, login, keep=person.extension)
    if person.extension and actual.extensions.get(person.extension) != login:
        yield Step(Action.ADD_EXTENSION, login, person.extension)

    for system, wanted_role in ((System.NETHUNT, role.nethunt), (System.FINMAP, role.finmap)):
        confirmed = actual.grants.get((login, system))
        if wanted_role and wanted_role != confirmed:
            yield Step(Action.GRANT, login, wanted_role, system)
        elif confirmed and not wanted_role:
            yield Step(Action.REVOKE, login, confirmed, system)


def _close(company: Company, person: Person, actual: Actual, today: date) -> Iterator[Step]:
    login = person.login
    account = actual.accounts.get(login)
    if account is not None:
        if account.active:
            yield Step(Action.SUSPEND_ACCOUNT, login)
        managed = account.groups & _managed_groups(company)
        yield from (Step(Action.REMOVE_FROM_GROUP, login, group) for group in sorted(managed))
    yield from _surplus_extensions(actual, login, keep=None)
    if actual.clients.get(login):
        successor = heir(company, person, today)
        if successor is not None:
            yield Step(Action.HAND_OVER, login, successor.login)
    for system in System:
        confirmed = actual.grants.get((login, system))
        if confirmed:
            yield Step(Action.REVOKE, login, confirmed, system)


def _surplus_extensions(actual: Actual, login: str, keep: str | None) -> Iterator[Step]:
    for extension, holder in sorted(actual.extensions.items()):
        if holder == login and extension != keep:
            yield Step(Action.REMOVE_EXTENSION, login, extension)


def _managed_groups(company: Company) -> frozenset[str]:
    """Groups named in access.yaml. Membership of any other group is left alone."""
    in_roles = (group for role in company.access.roles.values() for group in role.groups)
    return frozenset({*company.access.everyone, *in_roles})


class Severity(StrEnum):
    HIGH = "висока"
    MEDIUM = "середня"
    LOW = "низька"


@dataclass(frozen=True)
class Finding:
    severity: Severity
    login: str
    text: str


def review(company: Company, actual: Actual, today: date) -> tuple[Finding, ...]:
    """Everything a manager should know about who can get in, most serious first."""
    people = {person.login: person for person in company.people}
    findings: list[Finding] = []
    for login, account in sorted(actual.accounts.items()):
        if login in company.access.break_glass:
            findings.extend(_review_emergency(account, today))
        elif login not in people:
            if account.active:
                text = "активний обліковий запис, а в people.yaml такої людини немає"
                findings.append(Finding(Severity.HIGH, login, text))
        else:
            findings.extend(_review_person(company, people[login], account, today))
    for person in company.people:
        if not person.works_on(today) and person.start <= today:
            findings.extend(_review_leaver(person, actual))
    rank = list(Severity)
    return tuple(sorted(findings, key=lambda item: (rank.index(item.severity), item.login)))


def _review_emergency(account: Account, today: date) -> Iterator[Finding]:
    if not account.two_step:
        text = "аварійний обліковий запис без двоетапної перевірки"
        yield Finding(Severity.HIGH, account.login, text)
    if account.last_login and today - account.last_login.date() <= IDLE_AFTER:
        text = f"аварійним обліковим записом користувалися {account.last_login:%d.%m.%Y}"
        yield Finding(Severity.MEDIUM, account.login, text)


def _review_person(
    company: Company, person: Person, account: Account, today: date
) -> Iterator[Finding]:
    if not person.works_on(today) or not account.active:
        return
    if account.admin and not company.role_of(person).google_admin:
        text = "має права адміністратора Google, яких роль не передбачає"
        yield Finding(Severity.HIGH, person.login, text)
    if not account.two_step and today - person.start > TWO_STEP_GRACE:
        yield Finding(Severity.MEDIUM, person.login, "двоетапну перевірку не ввімкнено")
    last = account.last_login.date() if account.last_login else person.start
    if today - last > IDLE_AFTER:
        text = f"немає входів понад {IDLE_AFTER.days} днів"
        yield Finding(Severity.LOW, person.login, text)


def _review_leaver(person: Person, actual: Actual) -> Iterator[Finding]:
    left = f"останній робочий день {person.end:%d.%m.%Y}"
    account = actual.accounts.get(person.login)
    if account is not None and account.active:
        text = f"{left}, а обліковий запис Google досі активний"
        yield Finding(Severity.HIGH, person.login, text)
    for extension, holder in sorted(actual.extensions.items()):
        if holder == person.login:
            text = f"{left}, а внутрішній номер {extension} досі працює"
            yield Finding(Severity.HIGH, person.login, text)
    for system in System:
        if (person.login, system) in actual.grants:
            text = f"{left}, а доступ до {system.label} не закрито"
            yield Finding(Severity.HIGH, person.login, text)
