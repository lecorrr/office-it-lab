"""The rules of the help desk: topics, tickets, texts, computers and who works in GLPI."""

import json
import re
import subprocess
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from officeit.adapters import finmap, google, nethunt, telegram
from officeit.core.access import Action, Actual, DeskUser, System, make_plan, review
from officeit.core.company import Company
from officeit.core.computers import Computer, Disk, Os, Package, Program, review_computer
from officeit.core.support import Article, Audience, Level
from officeit.core.tickets import Status, from_html, title_of, to_html
from officeit.errors import ConfigError
from officeit.services.desk_console import DeskSecrets, console_script
from officeit.services.desk_report import describe_tickets
from officeit.services.sorting import interval, load_cases
from officeit.settings import Settings
from officeit.store import KnownTicket
from tests.conftest import ROOT, TODAY

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv"))
TARAS, ANDRII, LEAVER = "taras.melnyk", "andrii.kravets", "dmytro.lysenko"


# Topics and texts


@pytest.mark.parametrize(
    ("text", "topic"),
    [
        ("Клієнт мене не чує, гарнітура нова", "telephony"),
        ("не можу додзвонитися до складу", "telephony"),
        ("Прийшов підозрілий лист з банку, просять пароль", "security"),
        ("Забула пароль від пошти", "access"),
        ("немає Wi-Fi на складі", "internet"),
        ("Комп\N{RIGHT SINGLE QUOTATION MARK}ютер дуже повільний", "computer"),
        ("Не бачу свою угоду в NetHunt", "nethunt"),
        ("Принтер друкує смуги", "printing"),
        ("Потрібна нова миша", "equipment"),
        ("Коли корпоратив?", "other"),
        ("", "other"),
    ],
)
def test_what_a_request_is_about(company: Company, text: str, topic: str) -> None:
    assert company.support.topic_for(text) == topic


def test_a_word_counts_only_from_its_beginning(company: Company) -> None:
    assert company.support.topic_for("Підскажіть, де взяти відскановане?") == "other"


def test_a_share_comes_with_its_uncertainty() -> None:
    low, high = interval(19, 20)
    assert (round(low, 2), round(high, 2)) == (0.76, 0.99)
    assert interval(0, 5)[0] == 0
    assert interval(5, 5)[1] == 1


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("plain: {weather: [Дощ]}", "support.yaml has no topic weather"),
        ("plain: [Немає інтернету]", "valid dictionary"),
        ("plain: {internet: Немає інтернету}", "valid tuple"),
    ],
)
def test_requests_that_measure_nothing(
    company: Company, tmp_path: Path, text: str, problem: str
) -> None:
    path = tmp_path / "requests.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=problem):
        load_cases(path, company.support)


def test_a_title_is_the_first_line_cut_at_a_word() -> None:
    assert title_of("\n  Немає звуку  \nзовсім") == "Немає звуку"
    title = title_of("Слово, " * 30)
    assert len(title) <= 80
    assert title.endswith("Слово…")
    assert title_of("   ") == "Без тексту"


def test_what_a_technician_types_becomes_plain_text() -> None:
    typed = (
        "<p>Зробіть так:</p><ol><li>Вимкніть</li><li>Увімкніть</li></ol>"
        "<p>Дякую &amp; <b>успіхів</b><br><img src='x'></p>"
    )
    assert (
        from_html(typed) == "Зробіть так:\n\n- Вимкніть\n- Увімкніть\nДякую & успіхів\n[зображення]"
    )


@given(st.lists(st.text(st.characters(categories=("L", "N", "P", "S")), min_size=1), min_size=1))
def test_a_message_survives_the_way_there_and_back(lines: list[str]) -> None:
    text = "\n".join(lines)
    assert from_html(to_html(text)) == text


def test_steps_for_a_chat() -> None:
    body = (
        "Спершу:\n\n1. **Вимкніть** `Wi-Fi`\n   на хвилину.\n2. Увімкніть.\n\nДалі:\n\n1. Інше.\n"
    )
    article = Article(title="Т", audience=Audience.STAFF, body=body)
    assert article.steps == ("Вимкніть Wi-Fi на хвилину.", "Увімкніть.")


def test_every_article_for_staff_has_steps_for_the_chat(company: Company) -> None:
    articles = company.articles.items()
    assert not [slug for slug, a in articles if a.audience is Audience.STAFF and not a.steps]


def test_a_level_that_solves_before_it_answers_is_refused() -> None:
    with pytest.raises(ValidationError, match="solved before it is answered"):
        Level(name="Т", answer_min=60, solve_min=60, urgency=3)


# Computers


@pytest.fixture
def laptop(company: Company) -> Computer:
    """A Windows laptop with nothing wrong with it."""
    names = (program.name for program in company.workstations.programs_for(Os.WINDOWS, phone=True))
    return Computer(
        id=1,
        name="LT-007",
        login=TARAS,
        os=Os.WINDOWS,
        os_name="Microsoft Windows 11 Pro",
        build=26200,
        seen_at=NOW - timedelta(hours=1),
        disks=(Disk("C:", 475, 200, encrypted=True, system=True),
               Disk("D:", 900, 1, encrypted=False, system=False)),
        programs=frozenset(f"{name} 1.2.3" for name in names),
        antivirus_on=True,
        antivirus_fresh=True,
    )  # fmt: skip


def _wrong(company: Company, computer: Computer, *, phone: bool = True) -> tuple[str, ...]:
    return review_computer(company.workstations, computer, NOW, phone=phone)


@pytest.mark.parametrize(
    ("changes", "problems"),
    [
        ({}, ()),
        ({"seen_at": None}, ("агент ще не надіслав жодного звіту",)),
        ({"antivirus_on": False}, ("антивірус вимкнено",)),
        ({"antivirus_fresh": False}, ("антивірус давно не оновлювався",)),
        ({"build": 22631}, ("застаріла Windows: збірка 22631, треба 26100",)),
        ({"build": None}, ("застаріла Windows: збірка ?, треба 26100",)),
        (
            {"seen_at": NOW - timedelta(days=15), "antivirus_on": False},
            ("не виходив на зв'язок 15 дн.",),
        ),
    ],
)
def test_what_is_wrong_with_a_computer(
    company: Company, laptop: Computer, changes: dict[str, object], problems: tuple[str, ...]
) -> None:
    assert _wrong(company, replace(laptop, **changes)) == problems  # type: ignore[arg-type]


def test_programs_that_are_missing_and_that_must_not_be(company: Company, laptop: Computer) -> None:
    found = replace(laptop, programs=frozenset({"Google Chrome", "TeamViewer 15"}))
    missing, surplus = _wrong(company, found, phone=False)
    assert missing == "бракує програм: 7-Zip, GLPI Agent, RustDesk"
    assert surplus == "заборонені програми: TeamViewer"
    assert "Linphone" in _wrong(company, found)[0]


def test_ubuntu_goes_by_the_names_of_packages(company: Company, laptop: Computer) -> None:
    packages = frozenset({"7zip", "linphone-desktop", "glpi-agent", "rustdesk"})
    ubuntu = replace(
        laptop, os=Os.UBUNTU, build=None, antivirus_on=False, programs=packages,
        disks=(Disk("/", 475, 200, encrypted=True, system=True),),
    )  # fmt: skip
    assert _wrong(company, ubuntu) == ()


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"url": "https://example.com/x.deb"}, "needs both url and sha256"),
        ({}, "needs an id or a url"),
        ({"url": "http://example.com/x.deb", "sha256": "0" * 64}, "should match pattern"),
    ],
)
def test_a_program_from_nowhere_is_refused(values: dict[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Package.model_validate(values)


def test_a_program_for_ubuntu_needs_the_name_of_its_package() -> None:
    download = Package(url="https://example.com/x.deb", sha256="0" * 64)
    with pytest.raises(ValidationError, match="ubuntu needs the package's id"):
        Program(name="Програма", ubuntu=download)


# Who works in GLPI


def _in_glpi(login: str, *profiles: str, active: bool = True) -> dict[str, DeskUser]:
    return {login: DeskUser(login, profiles=frozenset(profiles), active=active)}


def _by_hand(company: Company, actual: Actual, login: str) -> list[tuple[Action, str]]:
    return [
        (step.action, step.target)
        for step in make_plan(company, actual, TODAY)
        if step.login == login and step.system is System.GLPI
    ]


def test_rights_in_glpi_are_seen_and_not_asked_about(company: Company) -> None:
    grant = [(Action.GRANT, "Адміністратор")]
    assert _by_hand(company, Actual(desk={}), ANDRII) == grant
    assert _by_hand(company, Actual(desk=_in_glpi(ANDRII, "Self-Service")), ANDRII) == grant
    # Somebody has closed the task without doing it.
    said_so = {(ANDRII, System.GLPI): "Адміністратор"}
    assert _by_hand(company, Actual(desk={}, grants=said_so), ANDRII) == grant
    assert _by_hand(company, Actual(desk=_in_glpi(ANDRII, "Super-Admin")), ANDRII) == []
    assert _by_hand(company, Actual(desk=None), ANDRII) == [], "there is no help desk"


@pytest.mark.parametrize("login", [TARAS, LEAVER])
def test_rights_in_glpi_that_nobody_should_have(company: Company, login: str) -> None:
    actual = Actual(desk=_in_glpi(login, "Self-Service", "Technician"))
    assert _by_hand(company, actual, login) == [(Action.REVOKE, "Технік")]
    (finding,) = (found for found in review(company, actual, TODAY) if found.login == login)
    assert "GLPI" in finding.text
    actual = Actual(desk=_in_glpi(login, "Technician", active=False))
    assert _by_hand(company, actual, login) == []


# What the console and the report say


def test_a_new_glpi_is_prepared_by_its_console(company: Company, tmp_path: Path) -> None:
    """The script runs against a PHP that only writes down what it is asked."""
    asked = tmp_path / "asked"
    stub = tmp_path / "php"
    stub.write_text(
        "#!/bin/bash\n"
        'if [ "$1" = -r ]; then shift 2; echo "code: $*" >> "$ASKED"; exit; fi\n'
        'echo "${@:3}" >> "$ASKED"\n'
        'case "$*" in *user:create*"$KNOWN"*) exit 1 ;; esac\n'
    )
    stub.chmod(0o755)
    andrii = company.person(ANDRII).model_copy(update={"name": "Андрій Кра'вець"})
    others = tuple(person for person in company.people if person.login != ANDRII)
    company = company.model_copy(update={"people": (*others, andrii)})
    access = DeskSecrets("officeit", "pass word", "agent's")

    def run(known: str) -> tuple[str, list[str]]:
        asked.write_text("")
        script = console_script(company, TODAY, "http://127.0.0.1:8835", access)
        env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "ASKED": str(asked), "KNOWN": known}
        done = subprocess.run(
            ["/bin/sh"], input=script, env=env, capture_output=True, text=True, check=True
        )
        return done.stdout, asked.read_text().splitlines()

    said, commands = run(known="nobody-at-all")
    assert "config:set enable_api 1" in commands
    assert "code: agent agent's" in commands
    assert "user:create officeit --password=pass word" in commands
    assert "user:grant officeit --profile=3 --entity=0 --recursive" in commands
    assert "Перший пароль для andrii.kravets: " in said
    (about,) = (line for line in commands if line.startswith("code: andrii.kravets "))
    assert json.loads(about.removeprefix("code: andrii.kravets ")) == {
        "profiles_id": 4,
        "firstname": "Андрій",
        "realname": "Кра'вець",
        "mobile": "+380670002601",
    }
    # GLPI keeps its last administrator, so ours has to exist before its own is switched off.
    assert commands.index("user:grant andrii.kravets --profile=4 --entity=0 --recursive") < (
        commands.index("user:disable glpi")
    )

    said, commands = run(known="--password")
    assert said == "", "nobody's password is changed the second time"
    assert not [command for command in commands if "user:grant" in command]
    assert "user:reset_password officeit --password=pass word" in commands


def _known(number: int, **changes: object) -> KnownTicket:
    opened = NOW - timedelta(hours=3)
    ticket = KnownTicket(
        id=number, login=TARAS, task_id=None, title=f"Звернення {number}", topic="Телефонія",
        status=Status.NEW, opened_at=opened, answer_by=opened + timedelta(minutes=15),
        solve_by=opened + timedelta(hours=2), answered_at=None, solved_at=None, seen_note=0,
        first_topic="Телефонія",
    )  # fmt: skip
    return replace(ticket, **changes)  # type: ignore[arg-type]


def test_the_weekly_report() -> None:
    opened = NOW - timedelta(hours=3)
    in_time = {
        "answered_at": opened + timedelta(minutes=5),
        "solved_at": opened + timedelta(hours=1),
    }
    tickets = [
        _known(1, status=Status.CLOSED, **in_time),
        _known(2, status=Status.WAITING, topic="Інтернет"),  # it was taken for a call problem
        _known(3, status=Status.NEW, task_id=7),
        _known(4, status=Status.NEW, answer_by=NOW + timedelta(hours=1), solve_by=None),
    ]
    assert describe_tickets(tickets, NOW).splitlines() == [
        "Звернень: 3, ще відкрито: 2",
        "  - Телефонія: 2",
        "  - Інтернет: 1",
        "Тему виправлено: 1",
        "  - №2 Звернення 2: Інтернет, а було Телефонія",
        "Відповіли вчасно: 1 з 2",
        "Вирішили вчасно: 1 з 2",
        "  - №2 Звернення 2: строк пропущено",
    ]
    assert "ще нічого рахувати" in describe_tickets([], NOW)


# .env


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    for name in ("env.sh", ".env.example"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes())
    return tmp_path


def _make_env(folder: Path) -> dict[str, str]:
    subprocess.run(["/bin/sh", "env.sh"], cwd=folder, check=True, capture_output=True)
    lines = (folder / ".env").read_text().splitlines()
    pairs = [line.partition("=") for line in lines if line and not line.startswith("#")]
    assert len({name for name, _, _ in pairs}) == len(pairs), "a variable is there twice"
    return {name: value for name, _, value in pairs}


def test_a_new_env_has_new_secrets(folder: Path) -> None:
    values = _make_env(folder)
    secrets = [
        values[name]
        for name in ("OFFICEIT_HOOK_TOKEN", "OFFICEIT_GLPI_PASSWORD", "GLPI_DB_PASSWORD")
    ]
    assert len(set(secrets)) == 3
    assert {len(secret) for secret in secrets} == {48}
    assert values["OFFICEIT_TRUNK_PASSWORD"] == "", "the provider gives this one"
    assert (folder / ".env").stat().st_mode & 0o077 == 0
    assert _make_env(folder) == values


def test_an_old_env_gets_what_it_lacks(folder: Path) -> None:
    (folder / ".env").write_text("# mine\nOFFICEIT_HOOK_TOKEN=mine\nOFFICEIT_SIP_PORT=5070")
    values = _make_env(folder)
    assert (values["OFFICEIT_HOOK_TOKEN"], values["OFFICEIT_SIP_PORT"]) == ("mine", "5070")
    assert len(values["OFFICEIT_GLPI_PASSWORD"]) == 48
    assert values["OFFICEIT_GLPI_LOGIN"] == "officeit"


def test_an_empty_address_means_the_service_itself_and_stays_empty(folder: Path) -> None:
    _make_env(folder)
    env = folder / ".env"
    services = {"NETHUNT": nethunt, "FINMAP": finmap, "GOOGLE": google, "TELEGRAM": telegram}
    text = env.read_text()
    for name in services:
        assert "127.0.0.1" in getattr(Settings(_env_file=env), f"{name.lower()}_url")
        text = re.sub(rf"(?m)^(OFFICEIT_{name}_URL=).+$", r"\1", text)
    env.write_text(text)
    _make_env(folder)
    settings = Settings(_env_file=env)
    for name, service in services.items():
        assert getattr(settings, f"{name.lower()}_url") == service.BASE_URL
