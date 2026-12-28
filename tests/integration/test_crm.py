import gzip
import json
from datetime import timedelta
from pathlib import Path

import pytest

from officeit.core.audit import Problem
from officeit.errors import (
    AuthError,
    BudgetError,
    NotFoundError,
    RejectedError,
    UnavailableError,
)
from officeit.fakes.hooks import silent
from tests.integration.conftest import Lab

STRANGER = "+380501112233"


def test_a_complete_workspace_has_no_drift(lab: Lab) -> None:
    assert lab.office.crm.check() == ()
    assert lab.office.crm.plan() == ()


def test_an_empty_workspace_is_set_up_by_one_command(lab: Lab) -> None:
    lab.world.nethunt.folders.clear()
    done = lab.office.crm.apply()
    assert len(done) == 3 + 3 + 5 + 10
    assert not any(refusal for _, refusal in done)
    assert lab.office.crm.check() == ()
    made = {folder.name: folder for folder in lab.world.nethunt.folders}
    assert [item.name for item in made["Контакти"].fields if item.required] == [
        "Телефон",
        "Менеджер",
    ]
    assert lab.office.crm.apply() == []  # and the second time there is nothing left to do


def test_a_field_that_nethunt_refuses_does_not_hold_up_the_others(lab: Lab) -> None:
    lab.world.nethunt.folders.clear()
    lab.world.nethunt.reserved = {"Джерело"}
    refused = [
        (step.field, str(error)) for step, error in lab.office.crm.apply() if error is not None
    ]
    ((field, reason),) = refused
    assert field == "source"
    assert "LABEL_RESERVED" in reason
    (left,) = lab.office.crm.check()
    assert left.field == "Джерело"


def test_what_a_person_has_set_up_is_kept(lab: Lab) -> None:
    contacts = next(folder for folder in lab.world.nethunt.folders if folder.key == "contacts")
    source = contacts.field("Джерело")
    assert source is not None
    source.presets = ["Реклама", "Сайт"]
    lab.world.nethunt.drop_field("Контакти", "Email")
    lab.office.crm.apply()
    assert source.presets == ["Реклама", "Сайт", "Телефон", "Рекомендація", "Виставка"]
    assert contacts.field("Email") is not None
    assert lab.office.crm.check() == ()


def test_a_renamed_field_is_reported_with_its_likely_new_name(lab: Lab) -> None:
    contacts = next(folder for folder in lab.world.nethunt.folders if folder.key == "contacts")
    phone = contacts.field("Телефон")
    assert phone is not None
    phone.name = "Телефони"
    missing, extra = lab.office.crm.check()
    assert (missing.field, missing.breaks) == ("Телефон", True)
    assert "«Телефони»" in missing.text
    assert (extra.field, extra.breaks) == ("Телефони", False)


def test_a_workspace_with_several_phones_per_person_works_too(lab: Lab) -> None:
    contacts = next(folder for folder in lab.world.nethunt.folders if folder.key == "contacts")
    phone = contacts.field("Телефон")
    assert phone is not None
    phone.many = True
    for record in lab.world.nethunt.records.values():
        if record.folder is contacts:
            record.fields["Телефон"] = [record.fields["Телефон"], "+380501112200"]
    assert lab.office.crm.check() == ()
    lab.office.crm.refresh()
    known = lab.office.store.crm.by_phone("contacts", "+380501112200")
    assert known is not None
    lab.finish_call(STRANGER, talked_s=60, extension="202")
    lab.work()
    new = lab.world.nethunt.fields_of(lab.record_id("contacts", "Новий клієнт +380 50 111 22 33"))
    assert new["Телефон"] == [STRANGER]


def test_the_audit_finds_the_usual_mess(lab: Lab) -> None:
    issues = lab.office.crm.audit(lab.office.today)
    found = {(issue.problem, issue.title) for issue in issues}
    assert (Problem.DUPLICATE, "Гнатюк Віктор") in found
    assert (Problem.WRONG_VALUE, "Савенко Петро") in found
    assert (Problem.NO_OWNER, "Підбір п'яти фургонів") in found  # its manager has left
    assert (Problem.FORGOTTEN, "Оновлення автопарку") in found  # overdue
    assert (Problem.FORGOTTEN, "Мікроавтобуси для СТО") in found  # no date at all
    assert not any(title == "Пробна партія" for _, title in found)  # paid, so done


def test_the_copy_holds_names_and_dates_instead_of_ids_and_numbers(lab: Lab) -> None:
    record = lab.office.store.crm.get("deals", lab.record_id("deals", "Три седани з Гданська"))
    assert record is not None
    assert record.fields["Компанія"] == "Автодім Полісся"
    assert record.fields["Оплатити до"] == (lab.office.today + timedelta(days=4)).isoformat()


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


# Changes


def test_a_change_is_noticed_without_a_webhook(lab: Lab) -> None:
    lab.world.nethunt.hook = silent
    lab.clock.forward(minutes=5)
    lab.office.work_once()  # the first look only remembers the time
    lab.clock.forward(minutes=3)
    contact = lab.record_id("contacts", "Чорний Олег")
    lab.world.nethunt.edit(contact, {"Телефон": STRANGER})
    lab.clock.forward(minutes=1)
    lab.office.work_once()
    assert lab.office.store.crm.by_phone("contacts", STRANGER) is None, "it asks every 5 minutes"
    lab.clock.forward(minutes=1)
    lab.office.work_once()
    found = lab.office.store.crm.by_phone("contacts", STRANGER)
    assert found is not None
    assert found.id == contact


def test_a_change_made_while_the_program_was_off_is_not_lost(lab: Lab) -> None:
    lab.world.nethunt.hook = silent
    lab.clock.forward(minutes=5)
    assert lab.office.crm.look_for_changes(lab.clock()) == 0
    lab.clock.forward(hours=1)
    lab.edit_deal("Оновлення автопарку", stage="Рахунок виставлено", amount=30000)
    lab.clock.forward(days=2)
    assert lab.office.crm.look_for_changes(lab.clock()) == 1
    lab.work()
    record = lab.office.store.crm.get("deals", lab.record_id("deals", "Оновлення автопарку"))
    assert record is not None
    assert record.fields["Сума"] == 30000


def test_the_same_change_is_taken_in_once(lab: Lab) -> None:
    lab.world.nethunt.hook = silent
    lab.clock.forward(minutes=5)
    lab.office.crm.look_for_changes(lab.clock())
    lab.clock.forward(minutes=5)
    lab.edit_deal("Доставка підйомника", stage="Прорахунок")
    assert lab.office.crm.look_for_changes(lab.clock()) == 1
    lab.work()
    lab.clock.forward(minutes=5)
    assert lab.office.crm.look_for_changes(lab.clock()) == 0


def test_an_import_of_many_contacts_costs_few_requests(lab: Lab) -> None:
    lab.world.nethunt.hook = silent
    lab.clock.forward(minutes=5)
    lab.office.crm.look_for_changes(lab.clock())
    lab.clock.forward(minutes=5)
    for number in range(500):
        phone = f"+38050200{number:04}"
        lab.world.nethunt.add("contacts", {"Name": "x", "Телефон": phone, "Компанія": "Гараж 12"})
    before = lab.world.nethunt.requests
    assert lab.office.crm.look_for_changes(lab.clock()) == 500
    assert lab.world.nethunt.requests - before <= 3
    assert lab.office.store.jobs.waiting() == 0
    found = lab.office.store.crm.by_phone("contacts", "+380502000499")
    assert found is not None
    assert found.fields["Компанія"] == "Гараж 12"


def test_two_changes_at_the_same_moment_are_both_taken_in(lab: Lab) -> None:
    lab.world.nethunt.hook = silent
    lab.clock.forward(minutes=5)
    lab.office.crm.look_for_changes(lab.clock())
    lab.clock.forward(minutes=5)
    lab.edit_deal("Доставка підйомника", stage="Прорахунок")
    assert lab.office.crm.look_for_changes(lab.clock()) == 1
    lab.edit_deal("Мікроавтобуси для СТО", stage="Прорахунок")  # saved a moment after the look
    assert lab.office.crm.look_for_changes(lab.clock()) == 1
    assert lab.office.store.jobs.waiting() == 2


def test_a_workspace_that_reports_its_changes_is_not_asked(lab: Lab) -> None:
    lab.office.settings.nethunt_poll_min = 0
    before = lab.world.nethunt.requests
    lab.office._watch_crm()
    lab.clock.forward(hours=1)
    lab.office._watch_crm()
    assert lab.world.nethunt.requests == before


def test_a_crm_that_is_down_does_not_stop_the_rest(
    lab: Lab, caplog: pytest.LogCaptureFixture
) -> None:
    lab.office.work_once()
    lab.world.nethunt.token = "revoked"
    lab.clock.forward(minutes=5)
    lab.office.work_once()
    assert "NetHunt was not asked what changed: NetHunt: GET" in caplog.text


# Limits


def test_copies_stop_before_the_weeks_requests_run_out(lab: Lab) -> None:
    usage = lab.office.store.usage
    for _ in range(16_000):
        usage.add("NetHunt", lab.clock())
    with pytest.raises(BudgetError, match="of 20000 NetHunt requests are used this week"):
        lab.office.crm.refresh()
    lab.finish_call("+380670001101", talked_s=60, extension="202")
    lab.work()  # a call is urgent, and is still written
    assert lab.world.nethunt.logs_of(lab.record_id("contacts", "Гнатюк Віктор"))


def test_every_request_is_counted_and_a_new_week_starts_from_zero(lab: Lab) -> None:
    usage = lab.office.store.usage
    # The list of folders, and for each of the three its fields and its records.
    assert usage.this_week("NetHunt", lab.clock()) == lab.world.nethunt.requests == 1 + 3 * 2
    lab.clock.forward(days=7)
    assert usage.this_week("NetHunt", lab.clock()) == 0


def test_a_copy_goes_on_after_a_short_wait(lab: Lab) -> None:
    before = lab.world.nethunt.requests
    lab.world.nethunt.refuse("contacts", times=1)
    assert lab.office.crm.refresh() == {"companies": 9, "contacts": 11, "deals": 8}
    assert lab.world.nethunt.requests == before + 7  # one of the six was refused at first


def test_the_queue_does_not_wait_for_the_minute_to_end(lab: Lab) -> None:
    lab.world.nethunt.per_minute = 1
    with pytest.raises(UnavailableError, match="429") as caught:
        lab.office.crm.refresh()
    assert caught.value.retry_after_s == 60
    assert lab.clock.slept == []


# Mistakes


def test_a_wrong_key_is_said_plainly(lab: Lab) -> None:
    lab.world.nethunt.token = "changed"
    with pytest.raises(AuthError, match="NetHunt: GET /folders: 401"):
        lab.office.nethunt.folders()


def test_a_missing_folder_is_named(lab: Lab) -> None:
    with pytest.raises(NotFoundError, match="NetHunt has no folder «Архів»"):
        lab.office.nethunt.fields("Архів")


def test_a_link_to_nothing_is_named(lab: Lab) -> None:
    with pytest.raises(RejectedError, match="there is no «Привид» in the folder «Компанії»"):
        lab.office.nethunt.create_record("Контакти", {"Name": "Хтось", "Компанія": "Привид"})


def test_folders_on_one_side_only_are_reported(lab: Lab) -> None:
    lab.world.nethunt.folders[0].name = "Фірми"
    missing, *_, extra = lab.office.crm.check()
    assert (missing.folder, missing.text, missing.breaks) == ("Компанії", "папки немає", True)
    assert (extra.folder, extra.field, extra.breaks) == ("Фірми", None, False)
