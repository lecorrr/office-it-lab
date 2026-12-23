"""The Windows setup script on an invented computer. The pipeline also runs it on a real Windows."""

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from officeit.core.company import Company
from officeit.services.kit import KIT, standard

HERE = Path(__file__).parent
SCRIPT = KIT / "Set-Workstation.ps1"
SCREEN = r"HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
UPDATES = r"HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU"
AGENT = r"HKLM:\SOFTWARE\GLPI-Agent"
ADMINISTRATORS, USERS = "S-1-5-32-544", "S-1-5-32-545"
MSI = b"RustDesk"  # what our fake msiexec takes for the installed program's name

pytestmark = pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell is not installed")


@dataclass
class Machine:
    folder: Path
    state: dict[str, Any]

    def run(self, *options: str) -> tuple[int, list[str]]:
        state = self.folder / "state.json"
        state.write_text(json.dumps(self.state), encoding="utf-8")
        done = subprocess.run(
            ["pwsh", "-NoProfile", "-File", HERE / "fake_windows.ps1",
             self.folder / SCRIPT.name, state, ",".join(options)],
            capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
        assert done.stderr == ""
        self.state = json.loads(state.read_text(encoding="utf-8"))
        return done.returncode, done.stdout.splitlines()

    @property
    def rustdesk(self) -> dict[str, str]:
        lines = (self.folder / "rustdesk.conf").read_text().splitlines()
        return dict(line.split("=", 1) for line in lines)


@pytest.fixture
def machine(company: Company, tmp_path: Path) -> Callable[..., Machine]:
    """A new laptop as it comes out of its box."""
    import hashlib

    wanted = standard(company, "LT-014", company.person("maksym.rudenko"), "secret")
    programs = wanted["windows"]["programs"]
    download = next(program for program in programs if "url" in program)
    download["sha256"] = hashlib.sha256(MSI).hexdigest()
    (tmp_path / "standard.json").write_text(json.dumps(wanted), encoding="utf-8")
    shutil.copy(SCRIPT, tmp_path)
    rustdesk = tmp_path / "Program Files" / "RustDesk" / "rustdesk.exe"
    rustdesk.parent.mkdir(parents=True)
    rustdesk.write_text(
        f'#!/bin/sh\nconf={tmp_path}/rustdesk.conf; touch "$conf"\n'
        'if [ "$1" = --get-id ]; then echo 348112014\n'
        'elif [ $# = 2 ]; then sed -n "s/^$2=//p" "$conf"\n'
        'else sed -i "/^$2=/d" "$conf"; echo "$2=$3" >> "$conf"; fi\n'
    )
    rustdesk.chmod(0o755)

    def new(**changes: Any) -> Machine:
        state = {
            "name": "DESKTOP-4F2K",
            "elevated": True,
            "build": 26200,
            "program_files": str(tmp_path / "Program Files"),
            "programs": ["Microsoft Edge"],
            "winget": {
                program["id"]: f"{program['name']} 1.0" for program in programs if "id" in program
            },
            "downloads": {download["url"]: MSI.decode()},
            "registry": {SCREEN: {}},
            "users": ["setup"],
            "groups": {ADMINISTRATORS: ["setup"], USERS: []},
            "hangs": None,
            "firewall": {"Domain": True, "Private": True, "Public": True},
            "antivirus": True,
            "signature_age": 0,
            "disk": {
                "status": "FullyDecrypted",
                "protection": "Off",
                "percent": 0,
                "protectors": [],
            },
        }
        return Machine(tmp_path, {**state, **changes})

    return new


def test_a_look_changes_nothing(machine: Callable[..., Machine]) -> None:
    laptop = machine()
    before = json.dumps(laptop.state)
    code, said = laptop.run()
    assert code == 1
    assert said[0] == "Стандарт для LT-014, Максим Руденко"
    assert "НЕ ТАК    Назва комп'ютера: зараз DESKTOP-4F2K, а має бути LT-014" in said
    assert (
        "НЕ ТАК    Програми: бракує: Google Chrome, 7-Zip, Linphone, GLPI Agent, RustDesk" in said
    )
    assert "НЕ ТАК    Агент GLPI: не встановлено" in said
    assert "НЕ ТАК    Обліковий запис: немає maksym.rudenko" in said
    assert "НЕ ТАК    Блокування екрана: не вмикається саме" in said
    assert "НЕ ТАК    Шифрування диска: диск не зашифровано" in said
    assert "гаразд    Брандмауер" in said
    assert json.dumps(laptop.state) == before


def test_a_new_laptop_becomes_what_it_should_be(machine: Callable[..., Machine]) -> None:
    laptop = machine()
    code, said = laptop.run("Apply", "Yes")
    assert code == 1, "the disk is still being encrypted"
    assert [line for line in said if line.startswith("НЕ ТАК")] == [
        "НЕ ТАК    Шифрування диска: ще триває, готово 12%"
    ]
    state = laptop.state
    assert state["new_name"] == "LT-014"
    assert state["programs"][1:] == [
        "Google Chrome 1.0",
        "7-Zip 1.0",
        "Linphone 1.0",
        "GLPI Agent 1.0",
        "RustDesk",
    ]
    assert (state["users"][-1], state["full_name"]) == ("maksym.rudenko", "Максим Руденко")
    assert state["must_change_password"] == "maksym.rudenko"
    assert state["groups"] == {ADMINISTRATORS: ["setup"], USERS: ["maksym.rudenko"]}
    assert state["registry"][SCREEN] == {"InactivityTimeoutSecs": 600}
    assert state["registry"][AGENT] == {
        "server": "https://desk.autolan.example/front/inventory.php",
        "user": "agent",
        "password": "secret",
    }
    assert state["restarted"] == "glpi-agent"
    assert state["disk"]["protectors"] == ["RecoveryPassword", "Tpm"]
    assert laptop.rustdesk == {
        "custom-rendezvous-server": "help.autolan.example",
        "approve-mode": "click",
    }
    notes = said[said.index("Запишіть:") + 1 :]
    assert re.fullmatch(r"Перший пароль Windows для maksym\.rudenko: \S{16}-7", notes[0])
    assert notes[1:] == [
        "Ключ відновлення BitLocker {RecoveryPassword}: 111111-222222",
        "Нову назву LT-014 комп'ютер отримає після перезавантаження.",
        "RustDesk ID: 348112014",
    ]

    # The next morning.
    state["name"] = state.pop("new_name")
    state["disk"].update(status="FullyEncrypted", protection="On")
    done = json.dumps(state)
    code, said = laptop.run("Apply", "Yes")
    assert code == 0
    assert {line.split()[0] for line in said[1:14]} == {"гаразд"}
    assert json.dumps(laptop.state) == done, "a second run changes nothing"


def test_a_computer_that_has_drifted_away(machine: Callable[..., Machine]) -> None:
    laptop = machine(
        name="LT-014",
        build=22631,
        users=["setup", "maksym.rudenko"],
        groups={ADMINISTRATORS: ["setup", "maksym.rudenko"], USERS: ["maksym.rudenko"]},
        firewall={"Domain": True, "Private": False, "Public": False},
        antivirus=False,
        signature_age=9,
        registry={SCREEN: {"InactivityTimeoutSecs": 3600}, UPDATES: {"NoAutoUpdate": 1}},
        programs=["TeamViewer 15"],
        disk={"status": "FullyEncrypted", "protection": "Off", "percent": 100, "protectors": []},
    )
    _, said = laptop.run()
    for line in (
        "НЕ ТАК    Права: maksym.rudenko має права адміністратора",
        "НЕ ТАК    Брандмауер: вимкнено для: Private, Public",
        "НЕ ТАК    Антивірус: захист у реальному часі вимкнено",
        "НЕ ТАК    Оновлення Windows: автоматичні оновлення вимкнено",
        "НЕ ТАК    Блокування екрана: аж через 60 хв",
    ):
        assert line in said
    code, said = laptop.run("Apply", "Yes")
    assert code == 1
    assert [line for line in said if line.startswith("НЕ ТАК")] == [
        "НЕ ТАК    Версія Windows: збірка 22631, треба 26100: оновіть через Windows Update",
        "НЕ ТАК    Заборонені програми: вилучіть: TeamViewer",
    ]
    assert laptop.state["groups"][ADMINISTRATORS] == ["setup"]
    assert laptop.state["disk"]["protection"] == "On"


def test_what_cannot_be_installed(machine: Callable[..., Machine]) -> None:
    laptop = machine(winget=None, disk=None)
    _, said = laptop.run("Apply", "Yes")
    assert (
        "НЕ ТАК    Програми: Google Chrome, 7-Zip, Linphone, GLPI Agent: немає winget,"
        " оновіть «Інсталятор програм» у Microsoft Store"
    ) in said
    assert laptop.state["programs"][1:] == ["RustDesk"], "it does not come from winget"
    assert "НЕ ТАК    Шифрування диска: тут немає BitLocker, потрібна Windows Pro" in said
    laptop = machine(winget={"Google.Chrome": "Google Chrome"})
    _, said = laptop.run("Apply", "Yes")
    assert "НЕ ТАК    Програми: 7-Zip, Linphone, GLPI Agent: winget: код 0x8A150014" in said


def test_an_installer_that_never_ends(machine: Callable[..., Machine]) -> None:
    laptop = machine(hangs="BelledonneCommunications.Linphone")
    _, said = laptop.run("Apply", "Yes")
    assert "НЕ ТАК    Програми: Linphone: не завершилося за 15 хв, встановіть вручну" in said
    assert laptop.state["waited_min"] == 15
    assert laptop.state["killed"] == "/PID 4321 /T /F"
    assert laptop.state["programs"][-2:] == ["GLPI Agent 1.0", "RustDesk"], "the rest is there"


def test_a_download_that_is_not_what_was_promised(machine: Callable[..., Machine]) -> None:
    laptop = machine()
    laptop.state["downloads"] = dict.fromkeys(laptop.state["downloads"], "something else")
    _, said = laptop.run("Apply", "Yes")
    (line,) = (line for line in said if "Програми" in line)
    assert line.startswith("НЕ ТАК    Програми: RustDesk: завантажено не той файл: його SHA-256 ")
    assert "RustDesk" not in laptop.state["programs"]
    assert "Google Chrome 1.0" in laptop.state["programs"]


def test_without_an_administrators_rights(machine: Callable[..., Machine]) -> None:
    code, said = machine(elevated=False).run("Apply", "Yes")
    assert code == 2
    assert said == ["Запустіть PowerShell від імені адміністратора: інакше видно не все."]
