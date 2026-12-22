import time
from datetime import datetime
from datetime import time as time_of_day
from zoneinfo import ZoneInfo

import pytest

from officeit.adapters.asterisk import OfficeMode
from officeit.core.calls import Direction, Outcome
from officeit.core.company import Company, Hours
from officeit.core.hours import WEEKDAYS
from officeit.fakes.sip import Dialog, Phone, heard
from tests.conftest import TODAY
from tests.pbx.office import TONES, Office

pytestmark = pytest.mark.pbx

CLIENT = "+380671110001"
MAIN_NUMBER = "380440000100"


def _talk(caller: Phone, dialog: Dialog, seconds: float = 1.5) -> None:
    time.sleep(seconds)
    caller.hang_up(dialog)


def _picked_up(phone: Phone) -> bool:
    return any(dialog.answered.is_set() for dialog in phone.received)


def test_a_key_in_the_menu_leads_to_that_department(office: Office) -> None:
    logistics = office.phone("302")
    dialog = office.provider.call(MAIN_NUMBER, CLIENT)
    assert dialog.answered.wait(5)
    office.wait(lambda: heard(dialog, TONES)[-1:] == ["menu"])
    office.provider.press(dialog, "2")
    office.wait(lambda: _picked_up(logistics))
    _talk(office.provider, dialog)

    call = office.next_call()
    assert (call.direction, call.outcome) == (Direction.IN, Outcome.ANSWERED)
    assert (call.client, call.queue, call.extension) == (CLIENT, "logistics", "302")
    assert call.talk_s in range(1, 4)
    assert call.recording is not None
    assert (office.recordings / call.recording).stat().st_size > 8000


def test_a_caller_who_presses_nothing_reaches_the_default_queue(office: Office) -> None:
    sales = office.phone("201")
    dialog = office.provider.call(MAIN_NUMBER, CLIENT)
    office.wait(lambda: _picked_up(sales), 15)
    assert heard(dialog, TONES)[:2] == ["greeting", "menu"]
    _talk(office.provider, dialog)
    assert office.next_call().queue == "sales"


def test_a_known_client_reaches_their_manager_without_the_menu(office: Office) -> None:
    manager, colleague = office.phone("202"), office.phone("203")
    office.owners[CLIENT] = "202:sales"
    dialog = office.provider.call(MAIN_NUMBER, CLIENT)
    office.wait(lambda: _picked_up(manager))
    _talk(office.provider, dialog)

    call = office.next_call()
    assert (call.extension, call.outcome) == ("202", Outcome.ANSWERED)
    assert "menu" not in heard(dialog, TONES)
    assert not colleague.received


def test_a_busy_manager_is_covered_by_the_department(office: Office) -> None:
    manager = office.phone("202", answer_after_s=None)
    colleague = office.phone("203")
    office.owners[CLIENT] = "202:sales"
    dialog = office.provider.call(MAIN_NUMBER, CLIENT)
    office.wait(lambda: _picked_up(colleague), 15)
    _talk(office.provider, dialog)

    assert manager.received
    assert office.next_call().extension == "203"


def test_a_call_nobody_answers_is_missed_and_not_recorded(office: Office) -> None:
    office.phone("202", answer_after_s=None)
    office.owners[CLIENT] = "202:sales"
    dialog = office.provider.call(MAIN_NUMBER, CLIENT)
    assert dialog.ended.wait(20)

    call = office.next_call()
    assert (call.outcome, call.extension, call.recording) == (Outcome.MISSED, None, None)
    assert heard(dialog, TONES)[-1] == "busy"


def test_with_every_phone_off_the_caller_is_not_kept_waiting(office: Office) -> None:
    office.owners[CLIENT] = "202:sales"
    dialog = office.provider.call(MAIN_NUMBER, CLIENT)
    assert dialog.ended.wait(5)
    assert heard(dialog, TONES) == ["greeting", "busy"]
    assert office.next_call().outcome is Outcome.MISSED


def test_a_caller_who_gives_up_waiting_is_a_missed_call(office: Office) -> None:
    waiting = office.phone("201", answer_after_s=None)
    office.owners[CLIENT] = "201:sales"
    dialog = office.provider.call(MAIN_NUMBER, CLIENT)
    office.wait(lambda: bool(waiting.received))
    office.provider.hang_up(dialog)
    assert office.next_call().outcome is Outcome.MISSED


def test_a_closed_office_says_so(office: Office) -> None:
    phone = office.phone("201")
    office.pbx.set_mode(OfficeMode.CLOSED)
    dialog = office.provider.call(MAIN_NUMBER, CLIENT)
    assert dialog.ended.wait(5)

    assert heard(dialog, TONES) == ["closed"]
    assert office.next_call().outcome is Outcome.AFTER_HOURS
    assert not phone.received


@pytest.mark.parametrize("answer", ["Internal Server Error", "202", "202:sales\nx", "9:sales"])
def test_a_broken_answer_about_the_client_leads_to_the_menu(office: Office, answer: str) -> None:
    office.owners[CLIENT] = answer
    dialog = office.provider.call(MAIN_NUMBER, CLIENT)
    office.wait(lambda: "menu" in heard(dialog, TONES))
    office.provider.hang_up(dialog)
    office.next_call()


def test_a_withheld_number_is_still_served(office: Office) -> None:
    office.phone("201")
    dialog = office.provider.call(MAIN_NUMBER, "anonymous")
    office.wait(lambda: "menu" in heard(dialog, TONES))
    office.provider.hang_up(dialog)
    assert office.next_call().client is None


def _hours(office: Office, **changes: object) -> Company:
    telephony = office.company.telephony
    return office.company.model_copy(update={"telephony": telephony.model_copy(update=changes)})


_ALL_DAY = Hours(days=WEEKDAYS, open=time_of_day(0, 0), close=time_of_day(23, 59))  # type: ignore[arg-type]


@pytest.mark.parametrize("case", ["working day", "another day", "holiday", "before opening"])
def test_the_office_keeps_its_hours_by_kyiv_time(office: Office, case: str) -> None:
    now = datetime.now(ZoneInfo("Europe/Kyiv"))
    if now.hour == 23:
        pytest.skip("too close to midnight to tell the cases apart")
    today = WEEKDAYS[now.weekday()]
    other_days = tuple(day for day in WEEKDAYS if day != today)
    later = Hours(days=WEEKDAYS, open=time_of_day(now.hour + 1), close=time_of_day(23, 59))  # type: ignore[arg-type]
    company = {
        "working day": _hours(office, hours=_ALL_DAY, closed_dates=()),
        "another day": _hours(office, hours=_ALL_DAY.model_copy(update={"days": other_days})),
        "holiday": _hours(office, hours=_ALL_DAY, closed_dates=(now.date(),)),
        "before opening": _hours(office, hours=later, closed_dates=()),
    }[case]
    staff = company.staff_on(TODAY)
    office.pbx.deploy(company, staff)
    office.pbx.set_mode(OfficeMode.AUTO)
    try:
        dialog = office.provider.call(MAIN_NUMBER, CLIENT)
        expected = "greeting" if case == "working day" else "closed"
        office.wait(lambda: heard(dialog, TONES)[:1] == [expected])
        office.provider.hang_up(dialog)
        office.next_call()
    finally:
        office.pbx.deploy(office.company, staff)
