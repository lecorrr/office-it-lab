import shutil
from pathlib import Path

import pytest

from officeit.company import load_company
from officeit.errors import ConfigError
from tests.conftest import ROOT


@pytest.fixture
def files(tmp_path: Path) -> Path:
    folder = tmp_path / "company"
    shutil.copytree(ROOT / "company", folder)
    return folder


@pytest.mark.parametrize(
    ("name", "old", "new", "message"),
    [
        ("people.yaml", "role: accountant", "role: acountant", "unknown role 'acountant'"),
        ("people.yaml", "login: taras.melnyk", "login: iryna.savchuk", "is listed 2 times"),
        ("people.yaml", "end: 2026-12-18", "end: 2023-12-18", "before starting"),
        ("people.yaml", "manager: nadiia.tkach", "manager: nobody", "who is not listed"),
        ("people.yaml", 'extension: "303"', 'extension: "302"', "share extension 302"),
        ("people.yaml", 'extension: "303"', 'extension: "103"', "103 is an emergency number"),
        ("people.yaml", ', extension: "401"', "", "larysa.shevchuk needs an extension"),
        ("people.yaml", "start: 2025-09-01", "start: 2025-09-01, extension: \"501\"",
         "roman.polishchuk must not have an extension"),
        ("people.yaml", "start: 2025-09-01", "started: 2025-09-01", "Extra inputs"),
        ("access.yaml", "queues: [accounting]", "queues: [money]", "answers 'money'"),
        ("access.yaml", "nethunt: Керівник", "nethunt: Бос", "'Бос', which is not described"),
        ("telephony.yaml", '"3": accounting', '"3": finance', "leads to 'finance'"),
        ("telephony.yaml", 'open: "09:00"', 'open: "19:00"', "not before 18:00:00"),
        ("telephony.yaml", "lead: larysa.shevchuk", "lead: nobody", "led by nobody"),
        ("telephony.yaml", '"+370"', '"+370", "+1"', "list area codes, such as \\+1212"),
        ("finance.yaml", "paid: Оплачено", "paid: Сплачено", "the CRM has no stage 'Сплачено'"),
        ("finance.yaml", "Підбір авто:", "Підбір:", "the CRM has no service 'Підбір'"),
        ("nethunt.yaml", "phone: {name: Телефон", "tel: {name: Телефон", "lacks phone"),
        ("nethunt.yaml", "type: select, options: [Сайт, ", "type: text, options: [Сайт, ",
         "options belong to a select"),
        ("nethunt.yaml", "time_zone: Europe/Kyiv", "time_zone: [", "is not valid YAML"),
        ("people.yaml", "+380670002203", "+380670002202", "share the mobile"),
        ("support.yaml", "level: urgent", "level: urgently", "unknown level 'urgently'"),
        ("support.yaml", "article: no-sound", "article: no-noise",
         "'no-noise', which does not exist"),
        ("support.yaml", "default_topic: other", "default_topic: others",
         "default topic 'others' is not described"),
        ("support.yaml", "solve_min: 120", "solve_min: 15", "solved before it is answered"),
        ("workstations.yaml", "id: Google.Chrome", "name: Google.Chrome", "Extra inputs"),
        ("articles/no-sound.md", "audience: staff", "audience: stuff", "should be 'staff' or 'it'"),
        ("articles/no-sound.md", "---\naudience", "audience", "no-sound"),
    ],
)  # fmt: skip
def test_a_mistake_is_named(files: Path, name: str, old: str, new: str, message: str) -> None:
    path = files / name
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_company(files)


def test_a_missing_file_is_named(files: Path) -> None:
    (files / "finance.yaml").unlink()
    with pytest.raises(ConfigError, match=r"cannot read .*finance\.yaml"):
        load_company(files)


def test_an_extension_can_go_to_the_next_person(files: Path) -> None:
    path = files / "people.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('extension: "205"', 'extension: "204"'), encoding="utf-8")
    assert load_company(files)  # Dmytro left before Maksym started
