"""The company as data: who works there, what each role may use, how phones and CRM are set up."""

from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import date, time
from itertools import combinations
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, Field, StringConstraints, field_validator, model_validator

from officeit.core.computers import Workstations
from officeit.core.hours import Schedule
from officeit.core.model import E164, Login, Model, Slug
from officeit.core.support import Article, Support
from officeit.errors import ConfigError

# Fire, police, ambulance, gas, and the common European number. Every phone can call them.
EMERGENCY_NUMBERS = ("101", "102", "103", "104", "112")


def _not_an_emergency_number(extension: str) -> str:
    if extension in EMERGENCY_NUMBERS:
        raise ValueError(f"{extension} is an emergency number and cannot be an extension")
    return extension


Extension = Annotated[
    str, StringConstraints(pattern=r"^[1-9]\d{2}$"), AfterValidator(_not_an_emergency_number)
]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
FieldType = Literal[
    "text", "number", "date", "phone", "email", "select", "user", "link", "checkbox"
]

# The CRM fields the integrations read or write, by folder and key in nethunt.yaml.
CRM_FIELDS_IN_USE: Mapping[str, tuple[str, ...]] = {
    "contacts": ("title", "phone", "manager", "source"),
    "deals": (
        "title", "company", "service", "stage", "amount", "manager", "invoice", "due_on", "paid",
        "paid_on", "next_step_on",
    ),
}  # fmt: skip


class Person(Model):
    login: Login
    name: str
    role: Slug
    start: date
    end: date | None = None
    manager: Login | None = None
    extension: Extension | None = None
    mobile: E164 | None = None  # how the help desk bot recognises them in Telegram

    def works_on(self, day: date) -> bool:
        return self.start <= day and (self.end is None or day <= self.end)

    def overlaps(self, other: "Person") -> bool:
        return self.start <= (other.end or date.max) and other.start <= (self.end or date.max)


class PhoneRights(Model):
    queues: tuple[Slug, ...] = ()
    outside: bool = False


class Role(Model):
    title: str
    department: str
    org_unit: Annotated[str, StringConstraints(pattern=r"^/\S")]
    groups: tuple[str, ...] = ()
    nethunt: str | None = None
    finmap: str | None = None
    phone: PhoneRights | None = None
    google_admin: bool = False
    glpi: Literal["Технік", "Адміністратор"] | None = None  # the others only write to the desk


class Access(Model):
    domain: str
    break_glass: tuple[Login, ...] = ()
    everyone: tuple[str, ...] = ()
    max_closures: int = Field(ge=1)
    roles: dict[Slug, Role]

    def email(self, login: str) -> str:
        return f"{login}@{self.domain}"

    def login(self, email: str) -> str | None:
        name, _, domain = email.lower().partition("@")
        return name if domain == self.domain else None


class Hours(Model):
    days: tuple[Weekday, ...] = Field(min_length=1)
    open: time
    close: time

    @model_validator(mode="after")
    def _opens_before_it_closes(self) -> Self:
        if self.open >= self.close:
            raise ValueError(f"hours: opens at {self.open}, which is not before {self.close}")
        return self


class Texts(Model):
    greeting: str
    menu: str
    busy: str
    closed: str


class Queue(Model):
    name: str
    lead: Login
    wait_s: int = Field(ge=10, le=600)


class Telephony(Model):
    time_zone: str
    main_number: E164
    hours: Hours
    closed_dates: tuple[date, ...] = ()
    texts: Texts
    menu: dict[Annotated[str, StringConstraints(pattern=r"^\d$")], Slug]
    default_queue: Slug
    queues: dict[Slug, Queue]
    allowed_prefixes: tuple[Annotated[str, StringConstraints(pattern=r"^\+[1-9]\d{0,5}$")], ...]
    manager_ring_s: int = Field(ge=5, le=60)
    callback_within_min: int = Field(ge=1)
    recordings_keep_days: int = Field(ge=1)

    @field_validator("allowed_prefixes")
    @classmethod
    def _no_open_door_to_the_caribbean(cls, prefixes: tuple[str, ...]) -> tuple[str, ...]:
        if "+1" in prefixes:
            raise ValueError("+1 also covers expensive islands; list area codes, such as +1212")
        return prefixes

    @property
    def schedule(self) -> Schedule:
        return Schedule(
            days=self.hours.days,
            opens=self.hours.open,
            closes=self.hours.close,
            closed_dates=self.closed_dates,
            zone=ZoneInfo(self.time_zone),
        )


class Stages(Model):
    invoiced: str
    paid: str
    closed: tuple[str, ...]


class Finance(Model):
    currency: Literal["UAH"]
    account: str
    default_category: str
    categories: dict[str, str]
    stages: Stages


class CrmField(Model):
    name: str
    type: FieldType
    required: bool = False
    options: tuple[str, ...] = ()
    to: Slug | None = None  # the folder that a link leads to
    note: str = ""

    @model_validator(mode="after")
    def _has_what_its_type_needs(self) -> Self:
        if (self.type == "select") != bool(self.options):
            raise ValueError(f"field {self.name!r}: options belong to a select, and it needs them")
        if (self.type == "link") != (self.to is not None):
            raise ValueError(f"field {self.name!r}: `to` belongs to a link, and it needs one")
        return self


class Folder(Model):
    name: str
    purpose: str
    fields: dict[Slug, CrmField]


class Automation(Model):
    name: str
    folder: Slug
    when: str
    then: tuple[str, ...]


class Crm(Model):
    time_zone: str
    folders: dict[Slug, Folder]
    roles: dict[str, str]
    automations: tuple[Automation, ...] = ()

    def field(self, folder: str, key: str) -> str:
        return self.folders[folder].fields[key].name


class Company(Model):
    people: tuple[Person, ...] = Field(min_length=1)
    access: Access
    telephony: Telephony
    finance: Finance
    crm: Crm
    support: Support
    articles: dict[Slug, Article]
    workstations: Workstations

    @model_validator(mode="after")
    def _files_agree(self) -> Self:
        problems = [
            *self._people_problems(),
            *self._phone_problems(),
            *self._crm_problems(),
            *self._finance_problems(),
            *self.support.problems(self.articles),
        ]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def person(self, login: str) -> Person:
        found = next((person for person in self.people if person.login == login), None)
        if found is None:
            raise ConfigError(f"people.yaml has nobody with the login {login!r}")
        return found

    def role_of(self, person: Person) -> Role:
        return self.access.roles[person.role]

    def with_mobile(self, mobile: str, day: date) -> Person | None:
        return next((p for p in self.staff_on(day) if p.mobile == mobile), None)

    def staff_on(self, day: date) -> tuple[Person, ...]:
        return tuple(person for person in self.people if person.works_on(day))

    def _people_problems(self) -> Iterator[str]:
        logins = Counter(person.login for person in self.people)
        yield from (f"{login} is listed {n} times" for login, n in logins.items() if n > 1)
        for person in self.people:
            if person.login in self.access.break_glass:
                yield f"{person.login} is an emergency account, not a person"
            if person.role not in self.access.roles:
                yield f"{person.login} has an unknown role {person.role!r}"
            if person.end and person.end < person.start:
                yield f"{person.login} leaves on {person.end}, before starting"
            if person.manager is not None and person.manager not in logins:
                yield f"{person.login} reports to {person.manager}, who is not listed"
            if person.manager == person.login:
                yield f"{person.login} reports to themselves"

    def _phone_problems(self) -> Iterator[str]:
        queues = self.telephony.queues
        targets = {*self.telephony.menu.values(), self.telephony.default_queue}
        lost = sorted(targets - {*queues})
        yield from (f"the voice menu leads to {name!r}, which is no queue" for name in lost)
        logins = {person.login for person in self.people}
        for name, queue in queues.items():
            if queue.lead not in logins:
                yield f"queue {name} is led by {queue.lead}, who is not listed"
        for name, role in self.access.roles.items():
            unknown = set(role.phone.queues if role.phone else ()) - {*queues}
            yield from (f"role {name} answers {q!r}, which is no queue" for q in unknown)
        for person in self.people:
            needs = getattr(self.access.roles.get(person.role), "phone", None) is not None
            if needs != (person.extension is not None):
                yield f"{person.login} {'needs an' if needs else 'must not have an'} extension"
        for one, other in combinations(self.people, 2):
            if not one.overlaps(other):
                continue
            if one.extension and one.extension == other.extension:
                yield f"{one.login} and {other.login} share extension {one.extension}"
            if one.mobile and one.mobile == other.mobile:
                yield f"{one.login} and {other.login} share the mobile {one.mobile}"

    def _crm_problems(self) -> Iterator[str]:
        for folder, keys in CRM_FIELDS_IN_USE.items():
            fields = self.crm.folders[folder].fields if folder in self.crm.folders else {}
            missing = [key for key in keys if key not in fields]
            if missing:
                yield f"the CRM folder {folder!r} lacks {', '.join(missing)}"
        for described in self.crm.folders.values():
            for field in described.fields.values():
                if field.to is not None and field.to not in self.crm.folders:
                    yield f"field {field.name!r} links to {field.to!r}, which is no CRM folder"
        for automation in self.crm.automations:
            if automation.folder not in self.crm.folders:
                yield f"automation {automation.name!r} uses an unknown folder"
        for name, role in self.access.roles.items():
            if role.nethunt is not None and role.nethunt not in self.crm.roles:
                yield f"role {name} uses the CRM role {role.nethunt!r}, which is not described"

    def _finance_problems(self) -> Iterator[str]:
        deals = self.crm.folders.get("deals")
        if deals is None or "stage" not in deals.fields or "service" not in deals.fields:
            return
        stages = self.finance.stages
        known = {*deals.fields["stage"].options}
        unknown_stages = {stages.invoiced, stages.paid, *stages.closed} - known
        yield from (f"the CRM has no stage {stage!r}" for stage in sorted(unknown_stages))
        if stages.paid not in stages.closed:
            yield f"the stage {stages.paid!r} must be one of the closed ones"
        unknown_services = {*self.finance.categories} - {*deals.fields["service"].options}
        yield from (f"the CRM has no service {name!r}" for name in sorted(unknown_services))
