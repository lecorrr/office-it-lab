"""Works out what has to change so that everyone has the access their role gives, and no more."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum

from officeit.core.company import Company, Person, Role
from officeit.errors import GuardError

TWO_STEP_GRACE = timedelta(days=7)
IDLE_AFTER = timedelta(days=30)
# Later than this after the first working day, a missing computer is not a newcomer's any more.
NEWCOMER_FOR = timedelta(days=14)
COMPUTER = "комп'ютер"
# Who works in GLPI, by the names of access.yaml, and the GLPI profile that lets them.
DESK_PROFILES = {"Технік": "Technician", "Адміністратор": "Super-Admin"}


class System(StrEnum):
    """Where the tool may not give access itself: a person does it and confirms it here."""

    NETHUNT = "nethunt"
    FINMAP = "finmap"
    GLPI = "glpi"  # only working in it; anybody may write to the help desk

    @property
    def label(self) -> str:
        return {"nethunt": "NetHunt", "finmap": "Finmap", "glpi": "GLPI"}[self.value]


class Action(StrEnum):
    # In the order they are carried out: access is closed before any is opened.
    SUSPEND_ACCOUNT = "заблокувати обліковий запис Google і завершити всі сеанси"
    REMOVE_FROM_GROUP = "вилучити з групи"
    REMOVE_EXTENSION = "забрати внутрішній номер"
    HAND_OVER = "передати клієнтів та угоди"
    REVOKE = "закрити доступ вручну"
    REMOVE_FROM_DESK = "вимкнути в GLPI"
    COLLECT = "забрати обладнання"
    CREATE_ACCOUNT = "створити обліковий запис Google"
    REACTIVATE_ACCOUNT = "відновити обліковий запис Google"
    MOVE_ACCOUNT = "перемістити обліковий запис у підрозділ"
    ADD_TO_GROUP = "додати до групи"
    ADD_EXTENSION = "дати внутрішній номер"
    GRANT = "надати доступ вручну"
    ADD_TO_DESK = "записати в GLPI"
    PREPARE = "підготувати комп'ютер"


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
class DeskUser:
    """A user of GLPI as it is now."""

    login: str
    name: str = ""
    mobile: str = ""
    active: bool = True
    profiles: frozenset[str] = frozenset()

    @property
    def is_ordinary(self) -> bool:
        """Can only write to the help desk, not work in it."""
        return self.profiles <= {"Self-Service"}


@dataclass(frozen=True)
class Actual:
    accounts: Mapping[str, Account] = field(default_factory=dict)
    extensions: Mapping[str, str] = field(default_factory=dict)  # extension -> login
    # NetHunt and Finmap cannot be asked who has access, so a person confirms it.
    grants: Mapping[tuple[str, System], str] = field(default_factory=dict)
    clients: Mapping[str, int] = field(default_factory=dict)  # login -> CRM records they own
    desk: Mapping[str, DeskUser] | None = None  # None: there is no GLPI
    equipment: Mapping[str, tuple[str, ...]] = field(
        default_factory=dict
    )  # login -> what they have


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


def _open(company: Company, person: Person, actual: Actual, today: date) -> Iterator[Step]:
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

    yield from _open_by_hand(role, login, actual)
    if actual.desk is not None:  # there is a help desk
        yield from _open_desk(person, actual.desk.get(login), actual, today)


def _open_by_hand(role: Role, login: str, actual: Actual) -> Iterator[Step]:
    wanted_roles = {System.NETHUNT: role.nethunt, System.FINMAP: role.finmap}
    if actual.desk is not None:
        wanted_roles[System.GLPI] = role.glpi
    granted = _granted(actual, login)
    for system, wanted_role in wanted_roles.items():
        current = granted.get(system)
        if wanted_role and wanted_role != current:
            yield Step(Action.GRANT, login, wanted_role, system)
        elif current and not wanted_role:
            yield Step(Action.REVOKE, login, current, system)


def _granted(actual: Actual, login: str) -> dict[System, str]:
    """What only a person can give or take away. GLPI shows by itself who works in it."""
    granted: dict[System, str] = {
        system: access
        for (holder, system), access in actual.grants.items()
        if holder == login and system is not System.GLPI
    }
    user = (actual.desk or {}).get(login)
    if user is not None and user.active and not user.is_ordinary:
        names = [name for name, profile in DESK_PROFILES.items() if profile in user.profiles]
        granted[System.GLPI] = ", ".join(names or sorted(user.profiles))
    return granted


def _open_desk(
    person: Person, user: DeskUser | None, actual: Actual, today: date
) -> Iterator[Step]:
    if _is_out_of_date(person, user):
        yield Step(Action.ADD_TO_DESK, person.login)
    equipment = actual.equipment.get(person.login, ())
    has_computer = any(item.startswith(COMPUTER) for item in equipment)
    if not has_computer and today - person.start <= NEWCOMER_FOR:
        yield Step(Action.PREPARE, person.login)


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
    for system, access in _granted(actual, login).items():
        yield Step(Action.REVOKE, login, access, system)
    user = actual.desk.get(login) if actual.desk else None
    if user is not None and user.active and user.is_ordinary:
        yield Step(Action.REMOVE_FROM_DESK, login)
    if actual.equipment.get(login):
        yield Step(Action.COLLECT, login, ", ".join(actual.equipment[login]))


def _is_out_of_date(person: Person, user: DeskUser | None) -> bool:
    if user is None:
        return True
    # GLPI does not let the integration touch those who work in it.
    same = user.active and (user.name, user.mobile) == (person.name, person.mobile or "")
    return user.is_ordinary and not same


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
    for user in (actual.desk or {}).values():
        findings.extend(_review_technician(company, user, today))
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
    for system in _granted(actual, person.login):
        text = f"{left}, а доступ до {system.label} не закрито"
        yield Finding(Severity.HIGH, person.login, text)
    if actual.equipment.get(person.login):
        text = f"{left}, а обладнання не повернуто: {', '.join(actual.equipment[person.login])}"
        yield Finding(Severity.MEDIUM, person.login, text)


def _review_technician(company: Company, user: DeskUser, today: date) -> Iterator[Finding]:
    """Somebody who can work in GLPI, and may have no business there. Leavers are looked at with
    everything else they still have."""
    if user.is_ordinary or not user.active:
        return
    person = next((person for person in company.people if person.login == user.login), None)
    profiles = ", ".join(sorted(user.profiles))
    if person is None:
        text = f"активний обліковий запис GLPI ({profiles}), а в people.yaml такої людини немає"
    elif person.works_on(today) and company.role_of(person).glpi is None:
        text = f"працює в GLPI як {profiles}, хоча роль цього не передбачає"
    else:
        return
    yield Finding(Severity.HIGH, user.login, text)
