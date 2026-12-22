import re
import time

import pytest

from officeit.core.calls import Direction, Outcome
from officeit.core.company import Company
from officeit.fakes.sip import Phone
from tests.conftest import TODAY
from tests.pbx.office import Office

pytestmark = pytest.mark.pbx


def _dialled(provider: Phone) -> list[str]:
    invites = [dialog.invite for dialog in provider.received if dialog.invite]
    return [found[1] for invite in invites if (found := re.search(r"sip:([^@]+)@", invite.start))]


def test_a_manager_calls_a_client(office: Office) -> None:
    phone = office.phone("202")
    dialog = phone.call("0671110001")
    assert dialog.answered.wait(5)
    time.sleep(1.5)
    phone.hang_up(dialog)

    call = office.next_call()
    assert (call.direction, call.outcome) == (Direction.OUT, Outcome.ANSWERED)
    assert (call.client, call.extension) == ("+380671110001", "202")
    assert call.recording is not None
    assert _dialled(office.provider) == ["+380671110001"]
    invite = office.provider.received[0].invite
    assert invite is not None
    assert "+380440000100" in invite["from"], "the client sees the company's main number"


def test_a_client_who_does_not_pick_up(office: Office) -> None:
    office.provider.answer_after_s = None
    phone = office.phone("202")
    dialog = phone.call("+380671110001")
    office.wait(lambda: bool(office.provider.received))
    office.provider.decline()
    assert dialog.ended.wait(5)
    assert office.next_call().outcome is Outcome.NO_ANSWER


@pytest.mark.parametrize(
    "number", ["+79161234567", "+882161234567", "+18765551234", "0900123456", "+380900123456"]
)
def test_foreign_and_premium_numbers_are_refused(office: Office, number: str) -> None:
    dialog = office.phone("202").call(number)
    assert dialog.ended.wait(5)
    assert dialog.status >= 400
    assert not office.provider.received


def test_a_phone_without_the_right_cannot_call_outside(office: Office) -> None:
    accountant = office.phone("401")
    dialog = accountant.call("0671110001")
    assert dialog.ended.wait(5)
    assert dialog.status >= 400
    assert not office.provider.received


def test_every_phone_reaches_the_emergency_services(office: Office) -> None:
    dialog = office.phone("401").call("112")
    assert dialog.answered.wait(5)
    assert _dialled(office.provider) == ["112"]


def test_colleagues_call_each_other(office: Office) -> None:
    office.phone("201")
    dialog = office.phone("401").call("201")
    assert dialog.answered.wait(5)


def test_a_leaver_loses_the_phone_and_the_next_holder_gets_a_new_password(
    office: Office, company: Company
) -> None:
    old_password = office.pbx.password("205")
    everyone = company.staff_on(TODAY)
    office.pbx.deploy(office.company, [p for p in everyone if p.extension != "205"])
    leaver = Phone(office.server, "205", old_password)
    try:
        assert leaver.register() == 401
        office.pbx.deploy(office.company, everyone)
        assert office.pbx.password("205") != old_password
        assert leaver.register() == 401
    finally:
        leaver.close()
    office.phone("205")


def test_a_number_handed_straight_to_a_colleague_gets_a_new_password(
    office: Office, company: Company
) -> None:
    old_password = office.pbx.password("205")
    everyone = company.staff_on(TODAY)
    handed_over = [
        person.model_copy(update={"login": "newcomer"}) if person.extension == "205" else person
        for person in everyone
    ]
    office.pbx.deploy(office.company, handed_over)
    try:
        assert office.pbx.password("205") != old_password
    finally:
        office.pbx.deploy(office.company, everyone)
