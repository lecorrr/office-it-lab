import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from officeit.core.calls import Direction, Outcome
from tests.integration.conftest import HOOK_TOKEN, KYIV, Lab

KNOWN = "+380670001101"  # Гнатюк Віктор, whose manager is Taras, extension 202
STRANGER = "+380501112233"


def test_an_answered_call_is_on_the_clients_card(lab: Lab) -> None:
    lab.finish_call(KNOWN, talked_s=192, extension="202", recording="1.wav")
    lab.work()
    (text,) = lab.world.nethunt.logs_of(lab.record_id("contacts", "Гнатюк Віктор"))
    assert text.startswith("Вхідний дзвінок, 3 хв 12 с. На зв'язку: Тарас Мельник (202). Запис: ")
    assert text.endswith("[pbx 1797900000.1]")
    assert lab.world.nethunt.call_logs[0]["duration"] == 192_000


def test_a_new_number_becomes_a_contact_of_whoever_answered(lab: Lab) -> None:
    lab.finish_call(STRANGER, talked_s=30, extension="203")
    lab.work()
    contact = lab.world.nethunt.fields_of(
        lab.record_id("contacts", "Новий клієнт +380 50 111 22 33")
    )
    assert contact == {
        "Name": "Новий клієнт +380 50 111 22 33",
        "Телефон": STRANGER,
        "Менеджер": "iryna.savchuk@autolan.example",
        "Джерело": "Телефон",
    }


def test_a_missed_new_number_goes_to_the_head_of_the_department(lab: Lab) -> None:
    lab.finish_call(STRANGER, queue="logistics")
    lab.work()
    contact = lab.world.nethunt.fields_of(
        lab.record_id("contacts", "Новий клієнт +380 50 111 22 33")
    )
    assert contact["Менеджер"] == "nadiia.tkach@autolan.example"


def test_a_second_call_from_a_new_number_finds_the_contact(lab: Lab) -> None:
    lab.finish_call(STRANGER, talked_s=30, extension="203")
    lab.finish_call(STRANGER, talked_s=40, extension="203")
    lab.work()
    record_id = lab.record_id("contacts", "Новий клієнт +380 50 111 22 33")
    assert len(lab.world.nethunt.logs_of(record_id)) == 2


def test_calling_a_number_outside_the_crm_leaves_no_trace_in_it(lab: Lab) -> None:
    records = len(lab.world.nethunt.records)
    lab.finish_call(STRANGER, direction=Direction.OUT, talked_s=30, extension="203")
    lab.finish_call(None, talked_s=30, extension="203")
    lab.work()
    assert len(lab.world.nethunt.records) == records
    assert not lab.world.nethunt.call_logs


@pytest.mark.parametrize("client", [KNOWN, STRANGER])
def test_an_answer_lost_on_the_way_back_does_not_double_anything(lab: Lab, client: str) -> None:
    lab.world.nethunt.lose_next_answer = True  # it writes, and then the connection breaks
    lab.finish_call(client, talked_s=60, extension="202")
    lab.work()
    lab.world.nethunt.lose_next_answer = client == STRANGER  # and once more, on the call log
    for _ in range(3):
        lab.clock.forward(minutes=20)
        lab.work()
    assert len(lab.world.nethunt.call_logs) == 1
    same = [r for r in lab.world.nethunt.records.values() if r.fields.get("Телефон") == client]
    assert len(same) == 1
    assert lab.office.store.jobs.waiting() == 0


def test_the_contact_is_found_even_if_somebody_has_tidied_up_the_number(lab: Lab) -> None:
    known = set(lab.world.nethunt.records)
    lab.world.nethunt.lose_next_answer = True
    lab.finish_call(STRANGER, talked_s=60, extension="202")
    lab.work()
    (contact_id,) = set(lab.world.nethunt.records) - known
    lab.world.nethunt.fields_of(contact_id)["Телефон"] = "+380 (50) 111-22-33"
    lab.clock.forward(minutes=20)
    lab.work()
    assert len(lab.world.nethunt.logs_of(contact_id)) == 1
    assert set(lab.world.nethunt.records) - known == {contact_id}


def test_a_missed_call_is_owed_a_callback_within_working_time(lab: Lab) -> None:
    lab.finish_call(KNOWN)
    (callback,) = lab.office.store.calls.open_callbacks()
    # It is 8:30 and the office opens at 9:00, so the 15 minutes run from then.
    assert callback.due_at.astimezone(KYIV) == datetime(2026, 12, 21, 9, 15, tzinfo=KYIV)


def test_the_department_hears_once_about_a_client_nobody_called_back(lab: Lab) -> None:
    lab.finish_call(KNOWN)
    lab.finish_call(KNOWN)
    assert lab.office.calls.alert_overdue(lab.clock()) == 0
    lab.clock.forward(hours=1)
    assert lab.office.calls.alert_overdue(lab.clock()) == 1
    assert lab.office.calls.alert_overdue(lab.clock()) == 0
    assert lab.world.messages == [
        "Клієнту не передзвонили: +380 67 000 11 01, Гнатюк Віктор. Телефонував 21.12 о 08:29, "
        "Відділ продажу. Дзвінків без відповіді: 2. Відповідає Олена Ковальчук."
    ]


@pytest.mark.parametrize(
    ("direction", "talked_s"),
    [(Direction.OUT, 40), (Direction.OUT, 0), (Direction.IN, 40)],
    ids=["we reached them", "we tried", "they got through"],
)
def test_a_callback_is_settled(lab: Lab, direction: Direction, talked_s: int) -> None:
    lab.finish_call(KNOWN)
    lab.clock.forward(minutes=10)
    lab.finish_call(KNOWN, direction=direction, talked_s=talked_s, extension="202")
    assert not lab.office.store.calls.open_callbacks()


def test_a_call_before_the_missed_one_settles_nothing(lab: Lab) -> None:
    missed = lab.finish_call(KNOWN)
    lab.office.store.calls.settle_callback(KNOWN, missed.started.replace(hour=1))
    assert lab.office.store.calls.open_callbacks()


def _spool(lab: Lab, name: str, body: object) -> Path:
    folder = lab.office.settings.pbx_spool_dir
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(body if isinstance(body, str) else json.dumps(body))
    return path


def _raw_call(**changes: object) -> dict[str, object]:
    return {
        "id": "1797900001.5", "direction": "in", "client": "380670001101",
        "started": 1797900001, "answered": 1797900011, "ended": 1797900071, "extension": "202",
        "queue": "sales", "recording": "1797900001.5.wav", "hours": "open", **changes,
    }  # fmt: skip


def test_the_pbx_files_are_taken_in_once(lab: Lab) -> None:
    for _ in range(2):  # the second time as if the program had died before deleting the file
        path = _spool(lab, "1797900001.5.json", _raw_call())
        lab.office.calls.collect(lab.office.spool, lab.clock())
        assert not path.exists()
    lab.work()
    assert len(lab.world.nethunt.call_logs) == 1


@pytest.mark.parametrize("body", ["", "{", {"id": "1"}, _raw_call(ended=1), _raw_call(extra="x")])
def test_a_damaged_file_is_set_aside_and_the_rest_go_on(lab: Lab, body: object) -> None:
    _spool(lab, "1797900000.1.json", body)
    _spool(lab, "1797900001.5.json", _raw_call())
    assert lab.office.calls.collect(lab.office.spool, lab.clock()) == 1
    aside = lab.office.settings.pbx_spool_dir / "unreadable" / "1797900000.1.json"
    assert aside.exists()


@pytest.mark.parametrize(
    ("number", "answer"),
    [
        ("0670001101", "202:sales"),
        ("+380670001108", "302:logistics"),
        ("+380670001104", ""),  # the manager has left and the client is not handed over yet
        (STRANGER, ""),
        ("anonymous", ""),
    ],
)
def test_the_pbx_learns_whose_client_is_calling(lab: Lab, number: str, answer: str) -> None:
    query = {"client": number, "token": HOOK_TOKEN}
    response = httpx.get(f"{lab.url}/pbx/route", params=query)
    assert (response.status_code, response.text) == (200, answer)


def _recorded(lab: Lab) -> str:
    folder = lab.office.settings.pbx_recordings_dir
    folder.mkdir(parents=True)
    (folder / "7.wav").write_bytes(b"RIFF")
    lab.finish_call(KNOWN, talked_s=60, extension="202", recording="7.wav")
    lab.work()
    text = str(lab.world.nethunt.call_logs[0]["text"])
    return text.partition("Запис: ")[2].split()[0].replace("http://127.0.0.1:8830", lab.url)


def test_a_recording_opens_from_the_crm_and_only_with_its_link(lab: Lab) -> None:
    link = _recorded(lab)
    assert httpx.get(link).content == b"RIFF"
    assert httpx.get(link[:-1] + ("0" if link[-1] != "0" else "1")).status_code == 404
    other = link.replace("1797900000.1", "1797900000.2")
    assert httpx.get(other).status_code == 404


def test_recordings_are_deleted_when_their_time_is_up(lab: Lab) -> None:
    link = _recorded(lab)
    folder = lab.office.settings.pbx_recordings_dir
    lab.clock.forward(days=89)
    assert lab.office.calls.purge_recordings(folder, lab.clock()) == 0
    lab.clock.forward(days=2)
    assert lab.office.calls.purge_recordings(folder, lab.clock()) == 1
    assert list(folder.iterdir()) == []
    assert httpx.get(link).status_code == 404


UNITALK = {
    "event": "CALL_END",
    "call": {
        "id": "u-1", "from": "380670001101", "to": "9578", "direction": "in", "state": "ANSWER",
        "secondsFullTime": 120, "secondsTalk": 90, "date": "2026-12-21T10:00:00.000Z",
        "link": "https://example.test/u-1.mp3", "utmSource": "google",
    },
}  # fmt: skip
RINGOSTAT = {
    "call_id": "r-1", "type": "in", "caller": "380670001101", "callee": "380440000100",
    "status": "NO ANSWER", "date": "2026-12-21 12:00:00", "call_duration": 25, "dialog": 0,
}  # fmt: skip


@pytest.mark.parametrize(
    ("provider", "body", "outcome", "text"),
    [
        ("unitalk", UNITALK, Outcome.ANSWERED, "Вхідний дзвінок, 1 хв 30 с."),
        ("ringostat", RINGOSTAT, Outcome.MISSED, "Пропущений дзвінок, клієнт чекав 25 с."),
    ],
)
def test_hosted_providers_work_the_same_way(
    lab: Lab, provider: str, body: dict[str, object], outcome: Outcome, text: str
) -> None:
    url = f"{lab.url}/hooks/telephony/{provider}/{HOOK_TOKEN}"
    assert [httpx.post(url, json=body).status_code for _ in range(2)] == [202, 202]
    lab.work()
    (log,) = lab.world.nethunt.logs_of(lab.record_id("contacts", "Гнатюк Віктор"))
    assert log.startswith(text)
    day = lab.clock.moment.replace(hour=0)
    calls = lab.office.store.calls.outcomes_between(day, day.replace(day=22))
    assert calls == {outcome: 1}
