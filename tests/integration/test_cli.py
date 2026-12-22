import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from typer.testing import CliRunner, Result

from officeit import __version__, cli
from officeit.fakes.world import serving
from officeit.wiring import Office
from tests.conftest import ROOT
from tests.integration.conftest import Lab


@pytest.fixture
def run(lab: Lab, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """Runs commands against the lab: same settings, same clock."""
    monkeypatch.setattr(cli, "load_settings", lambda: lab.office.settings)
    monkeypatch.setattr(lab.office.settings, "company_dir", ROOT / "company")
    monkeypatch.setattr(cli, "Office", lambda settings: Office(settings, now=lab.clock))

    def invoke(*arguments: str) -> Result:
        return CliRunner().invoke(cli.app, arguments)

    return invoke


def test_a_joiner_from_the_plan_to_an_empty_plan(run, lab: Lab) -> None:  # type: ignore[no-untyped-def]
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


def test_the_plan_can_look_ahead(run) -> None:  # type: ignore[no-untyped-def]
    friday = run("people", "plan", "--on", "2026-12-18").output
    assert "Максим" not in friday
    assert "заблокувати" not in friday
    assert "Максим" in run("people", "plan", "--on", "2026-12-21").output


def test_the_crm_commands(run, lab: Lab, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    assert run("crm", "check").exit_code == 0
    lab.world.nethunt.folders[0].fields.remove("ЄДРПОУ")
    broken = run("crm", "check")
    assert (broken.exit_code, "ПОМИЛКА  Компанії / ЄДРПОУ" in broken.output) == (1, True)
    assert "Угоди: 8" in run("crm", "refresh").output
    assert "дублікат: Контакти / Гнатюк Віктор" in run("crm", "audit").output
    guide = tmp_path / "guide.md"
    run("crm", "guide", "--out", str(guide))
    assert guide.read_text(encoding="utf-8") == run("crm", "guide").output
    assert "backups" in run("crm", "backup").output


def test_the_phone_commands(run, lab: Lab) -> None:  # type: ignore[no-untyped-def]
    assert "Внутрішніх номерів: 10" in run("phones", "deploy").output
    assert "202  на зв’язку  Тарас Мельник" in run("phones", "list").output
    assert re.fullmatch(r"[0-9a-f]{32}\n", run("phones", "password", "202").output)
    run("phones", "mode", "closed")
    assert lab.pbx.mode == "closed"
    assert run("phones", "mode", "asleep").exit_code == 2


def test_the_money_commands(run, lab: Lab) -> None:  # type: ignore[no-untyped-def]
    payment = lab.world.finmap.receive(47000, "За послуги")
    assert "Виправлено: 1" in run("money", "reconcile").output
    assert payment in run("money", "review").output
    done = run("money", "assign", payment, lab.record_id("deals", "Підбір п'яти фургонів"))
    assert "лишилося 0.00 грн" in done.output or "лишилося 0 грн" in done.output
    assert run("money", "review").output == ""


def test_the_status_names_what_needs_attention(run, lab: Lab) -> None:  # type: ignore[no-untyped-def]
    lab.finish_call("+380670001101")
    text = run("status").output
    assert "Дзвінки сьогодні: 1, без відповіді: 1" in text
    assert "  - +380 67 000 11 01, до 21.12 09:15" in text
    assert "Автовоз на березень (Вектор Авто): 94500.00 грн, термін 15.12.2026" in text
    assert run("retry").output == "Повернуто в чергу: 0\n"
    assert run("version").output == f"{__version__}\n"


def test_the_long_running_commands_start(run, lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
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


def test_the_credentials_for_n8n(run, lab: Lab) -> None:  # type: ignore[no-untyped-def]
    lab.office.settings.lead_token = SecretStr("lead")
    nethunt, lead = json.loads(run("n8n-credentials").output)
    assert nethunt["data"]["baseUrl"] == lab.office.settings.nethunt_url
    assert lead["data"] == {"name": "X-Lead-Token", "value": "lead"}


def test_a_real_provider_is_not_impersonated(run, lab: Lab) -> None:  # type: ignore[no-untyped-def]
    lab.office.settings.trunk_host = "203.0.113.7"
    assert "is a real provider" in str(run("phones", "ring", "+380670001101").exception)


def test_the_demo_plays_to_the_end(run) -> None:  # type: ignore[no-untyped-def]
    text = run("demo").output
    assert "забрати внутрішній номер (204)" in text
    assert "стадія «Оплачено»" in text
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
