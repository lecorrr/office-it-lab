"""`officeit phones ring`, which stands in for a client and a telephony provider."""

import pytest

from officeit.core.calls import Outcome
from officeit.fakes.ring import Attempt, ring
from tests.pbx.office import PROVIDER_HOST, Office

pytestmark = pytest.mark.pbx

CLIENT = "+380670001101"


def _ring(office: Office, **details: object) -> tuple[bool, list[str]]:
    said: list[str] = []
    number = office.company.telephony.main_number
    attempt = Attempt(number, CLIENT, talk_s=0.5, **details)  # type: ignore[arg-type]
    return ring(office.server, PROVIDER_HOST, attempt, said.append), said


def _as_202(office: Office) -> tuple[str, str]:
    return "202", office.pbx.password("202")


def test_a_known_client_talks_to_their_manager(office: Office) -> None:
    office.owners[CLIENT] = "202:sales"
    assert _ring(office, answer=_as_202(office)) == (
        True,
        ["АТС відповіла", "Відповів внутрішній номер 202"],
    )
    call = office.next_call()
    assert (call.client, call.extension, call.outcome) == (CLIENT, "202", Outcome.ANSWERED)


def test_a_new_client_presses_a_key(office: Office) -> None:
    reached, said = _ring(office, press="1", press_after_s=1, answer=_as_202(office))
    assert reached
    assert said == ["АТС відповіла", "Клієнт натиснув 1", "Відповів внутрішній номер 202"]
    assert office.next_call().queue == "sales"


def test_nobody_picks_up(office: Office) -> None:
    # Accounting is asked for, and the phone that is on belongs to sales.
    reached, said = _ring(office, press="3", press_after_s=1, answer=_as_202(office))
    assert not reached
    assert said[-1] == "Ніхто не відповів"


def test_a_wrong_password_is_reported(office: Office) -> None:
    reached, said = _ring(office, answer=("202", "wrong"))
    assert not reached
    assert said == ["Телефон 202 не зареєстровано: перевірте пароль"]


def test_a_real_phone_is_given_time_to_answer(office: Office) -> None:
    office.owners[CLIENT] = "202:sales"
    office.phone("202", answer_after_s=0.2, hang_up_after_s=0.5)
    assert _ring(office) == (True, ["АТС відповіла", "Дзвінок завершено"])
