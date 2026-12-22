import gzip
import json
from pathlib import Path

import pytest

from officeit.core.audit import Problem
from officeit.errors import AuthError, BudgetError, NotFoundError
from tests.integration.conftest import Lab


def test_a_workspace_set_up_from_the_guide_has_no_drift(lab: Lab) -> None:
    assert lab.office.crm.check() == ()


def test_a_renamed_field_is_reported_with_its_likely_new_name(lab: Lab) -> None:
    contacts = next(folder for folder in lab.world.nethunt.folders if folder.key == "contacts")
    contacts.fields[contacts.fields.index("Телефон")] = "Телефони"
    missing, extra = lab.office.crm.check()
    assert (missing.field, missing.breaks) == ("Телефон", True)
    assert "«Телефони»" in missing.text
    assert (extra.field, extra.breaks) == ("Телефони", False)


def test_the_audit_finds_the_usual_mess(lab: Lab) -> None:
    issues = lab.office.crm.audit(lab.office.today)
    found = {(issue.problem, issue.title) for issue in issues}
    assert (Problem.DUPLICATE, "Гнатюк Віктор") in found
    assert (Problem.WRONG_VALUE, "Савенко Петро") in found
    assert (Problem.NO_OWNER, "Підбір п'яти фургонів") in found  # its manager has left
    assert (Problem.FORGOTTEN, "Оновлення автопарку") in found  # overdue
    assert (Problem.FORGOTTEN, "Мікроавтобуси для СТО") in found  # no date at all
    assert not any(title == "Пробна партія" for _, title in found)  # paid, so done


def test_a_phone_is_found_however_it_was_typed(lab: Lab) -> None:
    record = lab.office.store.crm.by_phone("contacts", "+380670001105")
    assert record is not None
    assert record.fields["Name"] == "Чорний Олег"


def test_a_record_deleted_in_the_crm_disappears_from_the_copy(lab: Lab) -> None:
    record_id = lab.record_id("contacts", "Чорний Олег")
    del lab.world.nethunt.records[record_id]
    lab.office.crm.refresh()
    assert lab.office.store.crm.by_phone("contacts", "+380670001105") is None


def test_the_backup_can_be_read_without_this_program(lab: Lab, tmp_path: Path) -> None:
    path = lab.office.crm.backup(tmp_path, lab.clock())
    lines = gzip.decompress(path.read_bytes()).decode().splitlines()
    records = [json.loads(line) for line in lines]
    assert len(records) == len(lab.world.nethunt.records)
    assert {record["folder"] for record in records} == {"Компанії", "Контакти", "Угоди"}


def test_copies_stop_before_the_monthly_requests_run_out(lab: Lab) -> None:
    usage = lab.office.store.usage
    while usage.this_month("NetHunt", lab.clock()) < 800:
        usage.add("NetHunt", lab.clock())
    with pytest.raises(BudgetError, match="800 of 1000"):
        lab.office.crm.refresh()
    lab.finish_call("+380670001101", talked_s=60, extension="202")
    lab.work()  # a call is urgent, and is still written
    assert lab.world.nethunt.logs_of(lab.record_id("contacts", "Гнатюк Віктор"))


def test_every_request_is_counted_and_a_new_month_starts_from_zero(lab: Lab) -> None:
    usage = lab.office.store.usage
    assert usage.this_month("NetHunt", lab.clock()) == lab.world.nethunt.requests == 4
    lab.clock.forward(days=31)
    assert usage.this_month("NetHunt", lab.clock()) == 0


def test_a_wrong_key_is_said_plainly(lab: Lab) -> None:
    lab.world.nethunt.api_key = "changed"
    with pytest.raises(AuthError, match="NetHunt: GET /triggers/auth-test: 401"):
        lab.office.nethunt.whoami()


def test_a_missing_folder_is_named(lab: Lab) -> None:
    with pytest.raises(NotFoundError, match="NetHunt has no folder «Архів»"):
        lab.office.nethunt.fields("Архів")


def test_folders_on_one_side_only_are_reported(lab: Lab) -> None:
    lab.world.nethunt.folders[0].name = "Фірми"
    missing, extra = lab.office.crm.check()
    assert (missing.folder, missing.text, missing.breaks) == ("Компанії", "папки немає", True)
    assert (extra.folder, extra.field, extra.breaks) == ("Фірми", None, False)
