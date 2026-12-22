"""Joiners, movers and leavers: brings everyone's access in line with their role."""

import logging
import secrets
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime

from officeit.adapters.asterisk import Pbx
from officeit.adapters.glpi import Glpi
from officeit.adapters.google import Directory
from officeit.core.access import (
    Action,
    Actual,
    DeskUser,
    Finding,
    Step,
    check_guards,
    make_plan,
    review,
)
from officeit.core.company import Company, Folder
from officeit.core.records import Record, text, texts
from officeit.errors import NotFoundError
from officeit.services.computers import HANDOVER_TASKS
from officeit.services.crm import CrmService
from officeit.store import Store

log = logging.getLogger(__name__)

_PHONE_STEPS = {Action.REMOVE_EXTENSION, Action.ADD_EXTENSION}
# A new Google account takes a few seconds to exist everywhere.
_NEW_ACCOUNT_PAUSES_S = (2, 4, 8, 16)


@dataclass
class Applied:
    steps: list[Step] = field(default_factory=list)
    passwords: dict[str, str] = field(default_factory=dict)  # login -> first Google password


class PeopleService:
    def __init__(
        self,
        company: Company,
        store: Store,
        directory: Directory,
        pbx: Pbx,
        crm: CrmService,
        glpi: Glpi | None,
        *,
        now: Callable[[], datetime],
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._company = company
        self._store = store
        self._directory = directory
        self._pbx = pbx
        self._crm = crm
        self._glpi = glpi
        self._now = now
        self._sleep = sleep

    def plan(self, today: date) -> tuple[Step, ...]:
        return make_plan(self._company, self.actual(), today)

    def review(self, today: date) -> tuple[Finding, ...]:
        return review(self._company, self.actual(), today)

    def apply(self, today: date, actor: str, max_closures: int | None = None) -> Applied:
        """Carry out the plan. After a failure, running it again does what is left."""
        plan = self.plan(today)
        allowed = self._company.access.max_closures if max_closures is None else max_closures
        check_guards(self._company, plan, today, allowed)
        applied = Applied()
        phones_done = False
        for step in plan:
            if step.action in _PHONE_STEPS:
                # The PBX takes the whole phone list at once.
                if not phones_done:
                    self._pbx.deploy(self._company, self._company.staff_on(today))
                    phones_done = True
            else:
                self._carry_out(step, applied)
            applied.steps.append(step)
            self._store.access.record(actor, str(step), step.login, self._now())
        return applied

    def _carry_out(self, step: Step, applied: Applied) -> None:
        directory = self._directory
        match step.action:
            case Action.CREATE_ACCOUNT:
                password = secrets.token_urlsafe(12)
                name = self._company.person(step.login).name
                directory.create(step.login, name, step.target, password)
                applied.passwords[step.login] = password
            case Action.SUSPEND_ACCOUNT:
                directory.suspend(step.login)
            case Action.REACTIVATE_ACCOUNT:
                directory.reactivate(step.login)
            case Action.MOVE_ACCOUNT:
                directory.move(step.login, step.target)
            case Action.ADD_TO_GROUP:
                self._join(step, is_new=step.login in applied.passwords)
            case Action.REMOVE_FROM_GROUP:
                directory.leave(step.login, step.target)
            case Action.HAND_OVER:
                self._hand_over(step.login, step.target)
            case Action.GRANT | Action.REVOKE:
                self._store.access.ask(step, self._title(step), self._now())
            case _:
                self._carry_out_in_glpi(step)

    def _carry_out_in_glpi(self, step: Step) -> None:
        if self._glpi is None:
            raise AssertionError(f"{step.action} needs GLPI")
        match step.action:
            case Action.ADD_TO_DESK:
                person = self._company.person(step.login)
                self._glpi.put_user(person.login, person.name, person.mobile or "")
            case Action.REMOVE_FROM_DESK:
                self._glpi.switch_off(step.login)
                self._store.desk.unlink(step.login)
            case Action.COLLECT | Action.PREPARE:
                key = f"{HANDOVER_TASKS[step.action]}{step.login}"
                self._store.access.add_task(key, self._title(step), self._now())
            case _:
                raise AssertionError(f"{step.action} is not handled")

    def _title(self, step: Step) -> str:
        return f"{self._company.person(step.login).name}: {step}"

    def _join(self, step: Step, *, is_new: bool) -> None:
        for pause in (*_NEW_ACCOUNT_PAUSES_S, None):
            try:
                self._directory.join(step.login, step.target)
            except NotFoundError:
                if not is_new or pause is None:
                    raise
                log.info("Google does not see %s yet; waiting %s s", step.login, pause)
                self._sleep(pause)
            else:
                return

    def _hand_over(self, leaver: str, successor: str) -> None:
        email = self._company.access.email(successor)
        for folder, record in self._owned_by({leaver}):
            self._crm.write(folder, record, {"manager": email})

    def actual(self) -> Actual:
        """What everybody has at the moment, from every system."""
        company = self._company
        groups = {*company.access.everyone}
        groups.update(group for role in company.access.roles.values() for group in role.groups)
        clients: dict[str, int] = {}
        logins = {person.login for person in company.people}
        for folder, record in self._owned_by(logins):
            owner = self._owner(company.crm.folders[folder], record)
            if owner is not None:
                clients[owner] = clients.get(owner, 0) + 1
        return Actual(
            accounts=self._directory.accounts(sorted(groups)),
            extensions=self._pbx.extensions(),
            grants=self._store.access.grants(),
            clients=clients,
            desk=self._desk_users(),
            equipment=self._glpi.equipment() if self._glpi else {},
        )

    def _desk_users(self) -> dict[str, DeskUser] | None:
        if self._glpi is None:
            return None
        users = self._glpi.users()
        users.pop(self._glpi.service_login, None)
        return users

    def _owned_by(self, logins: Iterable[str]) -> list[tuple[str, Record]]:
        """Records that belong to these people. Closed deals stay with whoever closed them."""
        wanted = set(logins)
        found = []
        closed = self._company.finance.stages.closed
        for key, folder in self._company.crm.folders.items():
            if "manager" not in folder.fields:
                continue
            for record in self._store.crm.all(key):
                stage = folder.fields.get("stage")
                if stage and text(record.fields.get(stage.name)) in closed:
                    continue
                if self._owner(folder, record) in wanted:
                    found.append((key, record))
        return found

    def _owner(self, folder: Folder, record: Record) -> str | None:
        for value in texts(record.fields.get(folder.fields["manager"].name)):
            login = self._company.access.login(value)
            if login is not None:
                return login
        return None
