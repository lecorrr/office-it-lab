"""Computers and other equipment: what is wrong with them, and who still has to get or return
something."""

from collections.abc import Callable
from datetime import datetime

from officeit.adapters.glpi import Glpi
from officeit.core.access import COMPUTER, Action
from officeit.core.company import Company
from officeit.core.computers import Computer, review_computer
from officeit.services.desk_setup import IN_USE
from officeit.store import Store

# How the keys of the tasks begin that close by themselves when GLPI shows that they are done.
HANDOVER_TASKS = {Action.COLLECT: "equipment ", Action.PREPARE: "workplace "}
_PROBLEM_TASK = "computer "


class ComputerService:
    def __init__(
        self, company: Company, store: Store, glpi: Glpi, *, now: Callable[[], datetime]
    ) -> None:
        self._company = company
        self._store = store
        self._glpi = glpi
        self._now = now

    def review(self) -> list[tuple[Computer, tuple[str, ...]]]:
        """Every computer that somebody works on, with what is wrong with it."""
        standard = self._company.workstations
        phones = {person.login for person in self._company.people if person.extension}
        return [
            (
                computer,
                review_computer(standard, computer, self._now(), phone=computer.login in phones),
            )
            for computer in self._glpi.computers()
            if computer.state in {None, IN_USE}
        ]

    def ask_about_problems(self) -> int:
        """One task per computer. It closes by itself when the agent reports that all is well."""
        access = self._store.access
        wrong = [(computer, problems) for computer, problems in self.review() if problems]
        for computer, problems in wrong:
            title = f"{self.label(computer)}: {'; '.join(problems)}"
            access.add_task(f"{_PROBLEM_TASK}{computer.name}", title, self._now())
        names = {computer.name for computer, _ in wrong}
        for key in access.open_keys(_PROBLEM_TASK):
            if key.removeprefix(_PROBLEM_TASK) not in names:
                access.withdraw_task(key, self._now())
        return len(wrong)

    def settle_handovers(self) -> None:
        """Close the tasks about equipment that GLPI shows as returned or handed over."""
        access = self._store.access
        waiting = [
            (action, key) for action, start in HANDOVER_TASKS.items()
            for key in access.open_keys(start)
        ]  # fmt: skip
        if not waiting:
            return
        equipment = self._glpi.equipment()
        for action, key in waiting:
            items = equipment.get(key.removeprefix(HANDOVER_TASKS[action]), ())
            has_computer = any(item.startswith(COMPUTER) for item in items)
            if (action is Action.PREPARE and has_computer) or (
                action is Action.COLLECT and not items
            ):
                access.withdraw_task(key, self._now())

    def label(self, computer: Computer) -> str:
        names = (person.name for person in self._company.people if person.login == computer.login)
        return f"{computer.name} ({next(names, computer.login or 'нічий')})"
