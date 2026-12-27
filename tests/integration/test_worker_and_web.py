import logging
import shutil
import threading
import time
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from officeit.errors import ConfigError
from officeit.fakes.world import FINMAP_KEY, NETHUNT_KEY, TELEGRAM_TOKEN, serving
from officeit.services.status import describe
from officeit.services.worker import RETRY_AFTER
from officeit.web.app import create_app
from officeit.wiring import Office, set_up_logging
from tests.integration.conftest import HOOK_TOKEN, Lab

KNOWN = "+380670001101"


def test_calls_wait_out_a_crm_that_is_down(lab: Lab) -> None:
    good_key, lab.world.nethunt.token = lab.world.nethunt.token, "revoked"
    lab.finish_call(KNOWN, talked_s=60, extension="202")
    lab.work()
    assert not lab.world.nethunt.call_logs
    lab.world.nethunt.token = good_key
    lab.office.worker.run_due()
    assert not lab.world.nethunt.call_logs, "it is not time to try again yet"
    lab.clock.forward(minutes=2)
    lab.work()
    assert len(lab.world.nethunt.call_logs) == 1


def test_a_job_that_never_succeeds_is_given_to_a_person(lab: Lab) -> None:
    lab.world.nethunt.token = "revoked"
    lab.finish_call(KNOWN, talked_s=60, extension="202")
    for _ in range(len(RETRY_AFTER) + 1):
        lab.work()
        lab.clock.forward(hours=13)
    (job,) = lab.office.store.jobs.failed()
    assert job.attempts == len(RETRY_AFTER) + 1
    assert len(lab.world.messages) == 1
    assert "не змогла обробити call pbx 1797900000.1" in lab.world.messages[0]
    lab.world.nethunt.token = "fake-nethunt-key"
    assert lab.office.store.jobs.retry_failed(lab.clock()) == 1
    lab.work()
    assert len(lab.world.nethunt.call_logs) == 1


def test_one_broken_job_does_not_stop_the_others(lab: Lab) -> None:
    lab.office.store.jobs.add_once("call", "broken", {"source": "pbx", "id": "none"}, lab.clock())
    lab.finish_call(KNOWN, talked_s=60, extension="202")
    lab.work()
    assert len(lab.world.nethunt.call_logs) == 1
    assert [job.key for job in lab.office.store.jobs.failed()] == ["broken"]


def test_a_change_that_arrives_while_the_job_runs_is_not_lost(lab: Lab) -> None:
    jobs = lab.office.store.jobs
    jobs.add_again("deal", "d1", {}, lab.clock())
    running = jobs.next_due(lab.clock())
    assert running is not None
    jobs.add_again("deal", "d1", {}, lab.clock())
    jobs.finish(running)
    assert jobs.waiting() == 1


def test_the_daily_round_runs_once_a_day_after_its_hour(lab: Lab) -> None:
    lab.clock.moment = lab.clock.moment.replace(hour=6, minute=0)
    assert not lab.office.worker.run_daily()
    lab.clock.forward(minutes=40)
    assert lab.office.worker.run_daily()
    assert not lab.office.worker.run_daily()
    lab.clock.forward(days=1)
    assert lab.office.worker.run_daily()
    names = {path.name for path in (lab.office.settings.data_dir / "backups").iterdir()}
    assert names == {
        "nethunt-2026-12-21.jsonl.gz", "nethunt-2026-12-22.jsonl.gz",
        "office-2026-12-21.db", "office-2026-12-22.db",
    }  # fmt: skip


def test_a_backup_brings_everything_back(lab: Lab, tmp_path: Path) -> None:
    lab.finish_call(KNOWN)  # missed, so somebody is owed a call
    lab.world.finmap.receive(47000, "За послуги")  # and a person has to say which deal this is
    lab.work()
    before = describe(lab.office.status())
    lab.office.back_up()
    (copy,) = (lab.office.settings.data_dir / "backups").glob("office-*.db")

    restored = lab.office.settings.model_copy(update={"data_dir": tmp_path / "restored"})
    restored.data_dir.mkdir()
    shutil.copy(copy, restored.data_dir / "office.db")
    office = Office(restored, company=lab.office.company, now=lab.clock)
    try:
        assert describe(office.status()) == before
        assert "Треба передзвонити: 1" in before
        assert "За послуги" in before
    finally:
        office.close()


def test_backups_are_kept_for_a_month(lab: Lab) -> None:
    folder = lab.office.settings.data_dir / "backups"
    folder.mkdir(parents=True)
    for number in range(40):
        day = lab.office.today - timedelta(days=number + 1)
        (folder / f"office-{day}.db").touch()
    lab.office.back_up()
    kept = sorted(path.name for path in folder.glob("office-*.db"))
    assert (len(kept), kept[0], kept[-1]) == (30, "office-2026-11-22.db", "office-2026-12-21.db")


def test_tokens_stay_out_of_the_log(lab: Lab, caplog: pytest.LogCaptureFixture) -> None:
    set_up_logging()
    caplog.set_level(logging.INFO)
    lab.finish_call(KNOWN, talked_s=60, extension="202")
    lab.world.finmap.receive(47000, "За послуги")  # ends in a message to Telegram
    lab.world.finmap.receive(94500, "Рахунок АЛ-1042")
    lab.work()
    assert lab.world.messages
    assert "goes to deal" in caplog.text
    for secret in (TELEGRAM_TOKEN, HOOK_TOKEN, NETHUNT_KEY, FINMAP_KEY):
        assert secret not in caplog.text


def test_a_failing_daily_task_is_reported_and_the_rest_still_run(lab: Lab) -> None:
    lab.world.finmap.api_key = "revoked"
    lab.office.worker.run_daily()
    assert len(lab.world.messages) == 1
    assert "«звірка з Finmap» не вдалася" in lab.world.messages[0]
    assert (lab.office.settings.data_dir / "backups").exists()


@pytest.mark.parametrize(
    "path",
    ["/hooks/nethunt/wrong", "/hooks/finmap/wrong", "/hooks/telephony/unitalk/wrong"],
)
def test_a_wrong_token_looks_like_a_wrong_address(lab: Lab, path: str) -> None:
    assert httpx.post(lab.url + path, json={}).status_code == 404
    query = {"client": KNOWN, "token": "wrong"}
    assert httpx.get(f"{lab.url}/pbx/route", params=query).status_code == 404


@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        ("nethunt", b"{", 400),
        ("nethunt", b"[]", 422),
        ("nethunt", b'{"folder": "people", "recordId": "1"}', 422),
        ("nethunt", b'{"folder": "deals", "recordId": "../x"}', 422),
        ("nethunt", b'"' + b"x" * 70_000 + b'"', 413),
        ("finmap", b'{"eventType": "operation_create"}', 422),
        ("telephony/unitalk", b'{"event": "CALL_END", "call": {}}', 422),
        ("telephony/unitalk", b'{"event": "CALL_NEW"}', 202),
        ("telephony/unitalk", b"[]", 422),
        ("telephony/nobody", b"{}", 404),
    ],
)
def test_a_wrong_body_is_refused(lab: Lab, path: str, body: bytes, status: int) -> None:
    response = httpx.post(f"{lab.url}/hooks/{path}/{HOOK_TOKEN}", content=body)
    assert response.status_code == status
    assert lab.office.store.jobs.waiting() == 0


def test_a_webhook_is_only_a_hint(lab: Lab) -> None:
    """A forged payment event makes the program look, and what it finds is what counts."""
    event = {
        "eventType": "operation_create",
        "content": {"operationId": "forged", "type": "income", "amount": 94500,
                    "comment": "Рахунок АЛ-1042"},
    }  # fmt: skip
    assert httpx.post(f"{lab.url}/hooks/finmap/{HOOK_TOKEN}", json=event).status_code == 202
    lab.work()
    assert lab.deal("Автовоз на березень")["stage"] == "Рахунок виставлено"


def test_the_service_works_on_its_own_and_reports_its_health(lab: Lab) -> None:
    lab.finish_call(KNOWN, talked_s=60, extension="202")
    with serving(create_app(lab.office)) as url:
        deadline = time.monotonic() + 10
        while not lab.world.nethunt.call_logs and time.monotonic() < deadline:
            time.sleep(0.05)
        _wait_for_health(url, 200)
    assert len(lab.world.nethunt.call_logs) == 1
    assert "worker" not in {thread.name for thread in threading.enumerate()}


def test_a_service_whose_work_fails_is_not_healthy(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise RuntimeError("no time zone")

    monkeypatch.setattr(lab.office, "work_once", broken)
    monkeypatch.setattr("officeit.web.app._PAUSE_S", 0.01)
    with serving(create_app(lab.office)) as url:
        time.sleep(0.2)
        assert httpx.get(f"{url}/health").status_code == 503


def _wait_for_health(url: str, status: int) -> None:
    deadline = time.monotonic() + 10
    while httpx.get(f"{url}/health").status_code != status:
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_the_service_refuses_to_start_without_a_token(lab: Lab) -> None:
    lab.office.settings.hook_token = SecretStr("")
    with pytest.raises(ConfigError, match="OFFICEIT_HOOK_TOKEN is not set"):
        create_app(lab.office)
