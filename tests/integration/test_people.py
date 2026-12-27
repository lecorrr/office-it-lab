from dataclasses import replace
from datetime import timedelta

import pytest

from officeit.core.access import Action, Severity, Step, System, review
from officeit.core.company import Company
from officeit.errors import GuardError, OutcomeUnknownError
from officeit.services.people import PeopleService
from tests.integration.conftest import Lab

JOINER, LEAVER = "maksym.rudenko", "dmytro.lysenko"


def _plan(lab: Lab, login: str) -> list[Action]:
    return [step.action for step in lab.office.people.plan(lab.office.today) if step.login == login]


def _apply(lab: Lab) -> dict[str, str]:
    return lab.office.people.apply(lab.office.today, actor="andrii.kravets").passwords


def _with_people(lab: Lab, company: Company) -> PeopleService:
    office = lab.office
    return PeopleService(
        company, office.store, office.directory, office.pbx, office.crm, None, now=lab.clock
    )


def test_a_joiner_gets_everything_their_role_gives(lab: Lab) -> None:
    passwords = _apply(lab)

    user = lab.world.google.user(JOINER)
    assert user["orgUnitPath"] == "/Продажі"
    assert user["name"] == {"givenName": "Максим", "familyName": "Руденко"}
    assert user["changePasswordAtNextLogin"] is True
    assert lab.world.google.groups_of(JOINER) == {"all", "sales"}
    assert "205" in lab.pbx.extensions()
    assert len(passwords[JOINER]) >= 12
    tasks = [task.title for task in lab.office.store.access.tasks()]
    assert "Максим Руденко: надати доступ вручну (NetHunt: Менеджер)" in tasks


def test_a_first_password_is_shown_and_never_stored(lab: Lab) -> None:
    password = _apply(lab)[JOINER]
    stored = "\n".join(str(tuple(row)) for row in lab.office.store.db.rows("SELECT * FROM audit"))
    assert password not in stored


def test_manual_access_stays_in_the_plan_until_a_person_confirms_it(lab: Lab) -> None:
    _apply(lab)
    assert _plan(lab, JOINER) == [Action.GRANT]
    for task in lab.office.store.access.tasks():
        lab.office.store.access.close_task(task.id, "andrii.kravets", lab.clock())
    assert lab.office.people.plan(lab.office.today) == ()
    assert lab.office.store.access.grants()[JOINER, System.NETHUNT] == "Менеджер"


def test_a_leavers_manual_access_is_a_task_until_somebody_closes_it(lab: Lab) -> None:
    access = lab.office.store.access
    access.ask(Step(Action.GRANT, LEAVER, "Менеджер", System.NETHUNT), "earlier", lab.clock())
    access.close_task(access.tasks()[0].id, "andrii.kravets", lab.clock())
    _apply(lab)
    (task,) = [task for task in access.tasks() if "Дмитро Лисенко" in task.title]
    assert task.title == "Дмитро Лисенко: закрити доступ вручну (NetHunt: Менеджер)"
    assert LEAVER in {item.login for item in lab.office.people.review(lab.office.today)}

    access.close_task(task.id, "andrii.kravets", lab.clock())
    assert _plan(lab, LEAVER) == []
    assert LEAVER not in {item.login for item in lab.office.people.review(lab.office.today)}


def test_applying_twice_does_not_repeat_tasks(lab: Lab) -> None:
    _apply(lab)
    before = lab.office.store.access.tasks()
    _apply(lab)
    assert lab.office.store.access.tasks() == before


def test_a_leaver_is_shut_out_and_their_clients_are_handed_over(lab: Lab) -> None:
    contact = lab.record_id("contacts", "Романюк Світлана")
    _apply(lab)

    google = lab.world.google
    assert google.user(LEAVER)["suspended"] is True
    assert google.signed_out == [LEAVER]
    assert google.groups_of(LEAVER) == set()
    assert "204" not in lab.pbx.extensions()
    assert lab.deal("Підбір п'яти фургонів")["manager"] == "olena.kovalchuk@autolan.example"
    assert lab.world.nethunt.fields_of(contact)["Менеджер"] == "olena.kovalchuk@autolan.example"
    assert _plan(lab, LEAVER) == []


def test_somebody_who_comes_back_gets_the_same_account(lab: Lab, company: Company) -> None:
    _apply(lab)
    returned = tuple(
        person.model_copy(update={"end": None}) if person.login == LEAVER else person
        for person in company.people
    )
    people = _with_people(lab, company.model_copy(update={"people": returned}))
    applied = people.apply(lab.office.today, "andrii.kravets")
    assert applied.passwords == {}, "the account is the old one, and so is its password"
    assert lab.world.google.user(LEAVER)["suspended"] is False
    assert lab.world.google.groups_of(LEAVER) == {"all", "sales"}
    assert "204" in lab.pbx.extensions()


def test_closed_deals_stay_with_whoever_closed_them(lab: Lab) -> None:
    lab.edit_deal("Оновлення автопарку", stage="Програно")
    lab.office.crm.refresh()
    _apply(lab)
    assert lab.deal("Оновлення автопарку")["manager"] == f"{LEAVER}@autolan.example"


def test_a_damaged_people_file_cannot_lock_everyone_out(lab: Lab, company: Company) -> None:
    yesterday = lab.office.today - timedelta(days=1)
    gone = tuple(
        person.model_copy(update={"end": yesterday}) if person.role == "sales_manager" else person
        for person in company.people
        if person.login != JOINER
    )
    people = _with_people(lab, company.model_copy(update={"people": gone}))
    with pytest.raises(GuardError, match="closes access for 3 people"):
        people.apply(lab.office.today, "andrii.kravets")
    assert not lab.world.google.signed_out
    people.apply(lab.office.today, "andrii.kravets", max_closures=3)
    assert len(lab.world.google.signed_out) == 3


def test_google_is_given_time_to_notice_a_new_account(lab: Lab) -> None:
    lab.world.google.unseen_for = 2
    _apply(lab)
    assert lab.world.google.groups_of(JOINER) == {"all", "sales"}
    assert lab.clock.slept == [2, 4]


def test_a_run_that_broke_off_is_finished_by_the_next_one(lab: Lab) -> None:
    lab.world.google.users.pop(f"{JOINER}@autolan.example", None)
    original = lab.office.directory.create

    def answer_lost(login: str, name: str, org_unit: str, password: str) -> None:
        original(login, name, org_unit, password)
        raise OutcomeUnknownError("Google: POST /users: no answer")

    lab.office.directory.create = answer_lost  # type: ignore[method-assign]
    with pytest.raises(OutcomeUnknownError):
        _apply(lab)
    lab.office.directory.create = original  # type: ignore[method-assign]
    _apply(lab)
    assert lab.world.google.groups_of(JOINER) == {"all", "sales"}
    assert lab.world.google.user(LEAVER)["suspended"] is True


def test_a_promotion_moves_the_account_and_changes_the_groups(lab: Lab, company: Company) -> None:
    promoted = tuple(
        person.model_copy(update={"role": "logistics_lead"})
        if person.login == "taras.melnyk"
        else person
        for person in company.people
    )
    people = _with_people(lab, company.model_copy(update={"people": promoted}))
    people.apply(lab.office.today, "andrii.kravets")
    assert lab.world.google.user("taras.melnyk")["orgUnitPath"] == "/Логістика"
    assert lab.world.google.groups_of("taras.melnyk") == {"all", "management", "logistics"}


def test_groups_the_company_does_not_describe_are_left_alone(lab: Lab) -> None:
    lab.world.google.members["football@autolan.example"] = {f"{LEAVER}@autolan.example"}
    _apply(lab)
    assert lab.world.google.groups_of(LEAVER) == {"football"}


def test_long_lists_are_read_to_the_end(lab: Lab) -> None:
    lab.world.google.page_size = 3
    accounts = lab.office.directory.accounts(["all"])
    assert len(accounts) == len(lab.world.google.users)
    assert sum("all" in account.groups for account in accounts.values()) == 12


def test_the_review_watches_the_emergency_account_and_what_leavers_still_have(lab: Lab) -> None:
    _apply(lab)  # gives Dmytro's phone and NetHunt access no time to exist, so add them back
    emergency = lab.world.google.user("emergency.admin")
    emergency |= {"isEnrolledIn2Sv": False, "lastLoginTime": "2026-12-20T03:00:00.000Z"}
    actual = lab.office.people.actual()
    left = replace(
        actual,
        extensions={**actual.extensions, "204": LEAVER},
        grants={(LEAVER, System.NETHUNT): "Менеджер"},
    )
    texts = {item.text for item in review(lab.office.company, left, lab.office.today)}
    assert "аварійний обліковий запис без двоетапної перевірки" in texts
    assert "аварійним обліковим записом користувалися 20.12.2026" in texts
    assert "останній робочий день 18.12.2026, а внутрішній номер 204 досі працює" in texts
    assert "останній робочий день 18.12.2026, а доступ до NetHunt не закрито" in texts


def test_the_review_names_everything_that_should_worry_a_manager(lab: Lab) -> None:
    lab.world.google.user("taras.melnyk")["isAdmin"] = True
    lab.world.google.user("iryna.savchuk")["lastLoginTime"] = "2026-10-01T08:00:00.000Z"
    findings = lab.office.people.review(lab.office.today)
    found = {(item.severity, item.login) for item in findings}
    assert found == {
        (Severity.HIGH, LEAVER),  # still active
        (Severity.HIGH, "scanner"),  # nobody's
        (Severity.HIGH, "taras.melnyk"),  # an administrator, which a salesman must not be
        (Severity.MEDIUM, "roman.polishchuk"),  # no two-step sign-in
        (Severity.LOW, "iryna.savchuk"),  # has not signed in for months
    }
    assert [item.severity for item in findings] == sorted(
        (item.severity for item in findings), key=list(Severity).index
    )
