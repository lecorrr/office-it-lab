import json
import re
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from typer.testing import CliRunner

from officeit import __version__, cli
from officeit.fakes.nethunt import folder_id
from officeit.fakes.world import serving
from tests.integration.conftest import Lab, Run, commands


@pytest.fixture
def run(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> Run:
    """Runs commands against the lab: same settings, same clock."""
    return commands(lab.office.settings, lab.clock, monkeypatch)


def test_a_joiner_from_the_plan_to_an_empty_plan(run: Run, lab: Lab) -> None:
    planned = run("people", "plan")
    assert "Максим Руденко (maksym.rudenko)\n  - створити обліковий запис Google" in planned.output
    assert "maksym.rudenko@autolan.example" not in lab.world.google.users

    applied = run("people", "apply")
    password = re.search(r"maksym\.rudenko@autolan\.example: (\S+)", applied.output)
    assert password is not None
    assert "Максим Руденко" in applied.output
    for number in re.findall(r"№(\d+)", run("tasks", "list").output):
        assert "Виконано" in run("tasks", "done", number).output
    assert "змін не потрібно" in run("people", "plan").output
    assert run("people", "review").exit_code == 1  # the forgotten scanner account is still there
    log = run("log").output.splitlines()
    assert re.fullmatch(r"21\.12\.2026 08:30  \S+  .+: виконано вручну", log[0])
    assert any("dmytro.lysenko: заблокувати обліковий запис" in line for line in log)


def test_the_plan_can_look_ahead(run: Run) -> None:
    friday = run("people", "plan", "--on", "2026-12-18").output
    assert "Максим" not in friday
    assert "заблокувати" not in friday
    assert "Максим" in run("people", "plan", "--on", "2026-12-21").output


def test_the_crm_commands(run: Run, lab: Lab, tmp_path: Path) -> None:
    assert run("crm", "check").exit_code == 0
    assert f"{folder_id('contacts')}  Контакти" in run("crm", "folders").output
    lab.world.nethunt.drop_field("Компанії", "ЄДРПОУ")
    broken = run("crm", "check")
    assert (broken.exit_code, "ПОМИЛКА  Компанії / ЄДРПОУ" in broken.output) == (1, True)
    assert run("crm", "plan").output == "«Компанії»: додати поле «ЄДРПОУ» (Текст)\n"
    assert run("crm", "apply").output == "«Компанії»: додати поле «ЄДРПОУ» (Текст)\n"
    assert "створювати нічого" in run("crm", "apply").output
    assert "створювати нічого" in run("crm", "plan").output
    assert run("crm", "check").exit_code == 0
    lab.world.nethunt.drop_field("Компанії", "ЄДРПОУ")
    lab.world.nethunt.reserved = {"ЄДРПОУ"}
    refused = run("crm", "apply")
    assert (refused.exit_code, "ВІДМОВА: NetHunt: POST" in refused.output) == (1, True)
    assert "Угоди: 8" in run("crm", "refresh").output
    assert "дублікат: Контакти / Гнатюк Віктор" in run("crm", "audit").output
    guide = tmp_path / "guide.md"
    run("crm", "guide", "--out", str(guide))
    assert guide.read_text(encoding="utf-8") == run("crm", "guide").output
    assert "backups" in run("crm", "backup").output


def test_a_trial_with_its_30_requests_a_minute_is_set_up_too(run: Run, lab: Lab) -> None:
    lab.world.nethunt.folders.clear()
    lab.world.nethunt.per_minute = 30
    began = lab.clock()
    assert len(run("crm", "plan").output.splitlines()) == 21
    assert run("crm", "apply").exit_code == 0
    assert "створювати нічого" in run("crm", "apply").output
    assert run("crm", "check").exit_code == 0
    assert timedelta(minutes=1) <= lab.clock() - began < timedelta(minutes=2)


def test_the_phone_commands(run: Run, lab: Lab) -> None:
    assert "Внутрішніх номерів: 10" in run("phones", "deploy").output
    assert "202  на зв’язку  Тарас Мельник" in run("phones", "list").output
    assert re.fullmatch(r"[0-9a-f]{32}\n", run("phones", "password", "202").output)
    run("phones", "mode", "closed")
    assert lab.pbx.mode == "closed"
    assert run("phones", "mode", "asleep").exit_code == 2


def test_the_money_commands(run: Run, lab: Lab) -> None:
    payment = lab.world.finmap.receive(47000, "За послуги")
    lab.clock.forward(minutes=1)
    assert "Виправлено: 1" in run("money", "reconcile").output
    assert payment in run("money", "review").output
    done = run("money", "assign", payment, lab.record_id("deals", "Підбір п'яти фургонів"))
    assert "лишилося 0.00 грн" in done.output or "лишилося 0 грн" in done.output
    assert run("money", "review").output == ""


def test_finmap_is_prepared_as_far_as_its_api_allows(run: Run, lab: Lab) -> None:
    assert run("money", "setup").output == "У Finmap є рахунок і категорії з finance.yaml\n"
    lab.world.finmap.categories.pop("Перевезення")
    lab.world.finmap.accounts.clear()
    lacking = run("money", "setup")
    assert "створити категорію доходів «Перевезення»" in lacking.output
    assert "рахунку «Розрахунковий рахунок» немає" in lacking.output
    assert lacking.exit_code == 1
    assert "Перевезення" in lab.world.finmap.categories


def test_the_status_names_what_needs_attention(run: Run, lab: Lab) -> None:
    lab.finish_call("+380670001101")
    text = run("status").output
    assert "Дзвінки сьогодні: 1, без відповіді: 1" in text
    assert "  - +380 67 000 11 01, до 21.12 09:15" in text
    assert "Автовоз на березень (Вектор Авто): 94500.00 грн, термін 15.12.2026" in text
    assert run("retry").output == "Повернуто в чергу: 0\n"
    assert run("version").output == f"{__version__}\n"


def test_the_long_running_commands_start(
    run: Run, lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`officeit serve` and `officeit fakes`, up to the web server and back down again."""
    answers: list[object] = []

    def start(app: FastAPI, **_options: object) -> None:
        with serving(app) as url:
            answers.append(httpx.get(f"{url}/health", timeout=5).json())

    monkeypatch.setattr("uvicorn.run", start)
    monkeypatch.setattr(lab.office.settings, "trunk_port", 0)
    assert run("serve").exit_code == 0
    assert run("fakes", "--hooks", "http://127.0.0.1:9").exit_code == 0
    assert answers[1] == {"ok": True}
    assert len(answers) == 2


def test_the_credentials_for_n8n(run: Run, lab: Lab) -> None:
    lab.office.settings.lead_token = SecretStr("lead")
    nethunt, lead = json.loads(run("n8n-credentials").output)
    assert nethunt["data"] == {
        "apiToken": "fake-nethunt-key",
        "baseUrl": lab.office.settings.nethunt_url,
    }
    assert lead["data"] == {"name": "X-Lead-Token", "value": "lead"}


def test_a_real_provider_is_not_impersonated(run: Run, lab: Lab) -> None:
    lab.office.settings.trunk_host = "203.0.113.7"
    assert "is a real provider" in str(run("phones", "ring", "+380670001101").exception)


def test_the_demo_plays_to_the_end(run: Run) -> None:
    text = run("demo").output
    assert "забрати внутрішній номер (204)" in text
    assert "стадія «Оплачено»" in text
    assert "Дякую! Звернення №1 закрито." in text
    assert "Підсумок дня" in text


def test_an_error_is_one_line_and_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("OFFICEIT_COMPANY_DIR", str(tmp_path))
    monkeypatch.setattr("sys.argv", ["officeit", "people", "plan"])
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2
    assert capsys.readouterr().err.startswith("officeit: cannot read ")


def test_a_wrong_setting_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OFFICEIT_TRUNK_PORT", "many")
    result = CliRunner().invoke(cli.app, ["people", "plan"])
    assert "OFFICEIT_TRUNK_PORT" in str(result.exception)
