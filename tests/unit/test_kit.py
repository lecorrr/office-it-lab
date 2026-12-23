"""What `officeit desk kit` packs."""

import json
import os
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest

from officeit.core.company import Company
from officeit.errors import ConfigError
from officeit.services.kit import KIT, pack, standard
from tests.conftest import ROOT

MAKSYM = "maksym.rudenko"


def test_a_kit_for_one_person(company: Company, tmp_path: Path) -> None:
    target = tmp_path / "LT-014.zip"
    wanted = standard(company, "LT-014", company.person(MAKSYM), "secret")
    target.write_bytes(b"an older one that everybody can read")
    pack(wanted, company, target)
    assert target.stat().st_mode & 0o077 == 0, "there is a password inside"
    with zipfile.ZipFile(target) as archive:
        modes = {
            entry.filename: stat.filemode(entry.external_attr >> 16) for entry in archive.infolist()
        }
        described = json.loads(archive.read("standard.json"))
        guide = archive.read("README.txt").decode()
    assert modes == {
        "Set-Workstation.ps1": "?rwxr-xr-x",
        "set-workstation.sh": "?rwxr-xr-x",
        "standard.json": "?rw-r--r--",
        "README.txt": "?rw-r--r--",
    }
    assert described["glpi_agent"] == {
        "server": "https://desk.autolan.example/front/inventory.php",
        "user": "agent",
        "password": "secret",
    }
    assert guide.startswith("Як підготувати комп'ютер для працівника\n\n")
    assert (described["computer"], described["person"]) == ("LT-014", "Максим Руденко")
    windows = {program["name"]: program for program in described["windows"]["programs"]}
    assert windows["Google Chrome"] == {"name": "Google Chrome", "id": "Google.Chrome"}
    assert set(windows["RustDesk"]) == {"name", "url", "sha256"}
    assert described["rustdesk"] == {
        "custom-rendezvous-server": "help.autolan.example",
        "approve-mode": "click",
    }, "there is no key yet, so the scripts leave it alone"
    assert "Google Chrome" not in {program["name"] for program in described["ubuntu"]["programs"]}


def test_a_softphone_only_for_those_with_a_number(company: Company) -> None:
    marketer = standard(company, "LT-016", company.person("roman.polishchuk"))
    assert "Linphone" not in {program["name"] for program in marketer["windows"]["programs"]}


@pytest.mark.parametrize("name", ["LT_014", "-LT", "LT-014-IS-TOO-LONG", "Ноутбук", ""])
def test_a_name_that_windows_does_not_take(company: Company, name: str) -> None:
    with pytest.raises(ConfigError, match="cannot be a computer's name"):
        standard(company, name, company.person(MAKSYM))


def test_a_login_that_windows_does_not_take(company: Company) -> None:
    person = company.person(MAKSYM).model_copy(update={"login": "maksymilian.rudenko.jr"})
    with pytest.raises(ConfigError, match="up to 20 letters"):
        standard(company, "LT-014", person)


def _needs(tool: str) -> None:
    if shutil.which(tool) is None:
        # On a laptop it may be missing, but the pipeline has to have it.
        (pytest.fail if os.environ.get("CI") else pytest.skip)(f"{tool} is not installed")


def test_the_shell_scripts_are_clean() -> None:
    _needs("shellcheck")
    scripts = [
        KIT / "set-workstation.sh",
        ROOT / "env.sh",
        *ROOT.glob("tests/**/*.sh"),
        ROOT / "pbx/entrypoint.sh",
    ]
    done = subprocess.run(
        ["shellcheck", *scripts],
        env={"LC_ALL": "C.UTF-8", "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.stdout == ""


_LINT = """
if (-not (Get-Module -ListAvailable PSScriptAnalyzer)) { exit 3 }
$settings = @{
    Severity     = @('Error', 'Warning')
    ExcludeRules = @('PSAvoidUsingWriteHost')
    Rules        = @{ PSUseCompatibleSyntax = @{ Enable = $true; TargetVersions = @('5.1') } }
}
foreach ($file in $args) {
    Invoke-ScriptAnalyzer -Path $file -Settings $settings |
        ForEach-Object { "$($_.ScriptName):$($_.Line) $($_.RuleName): $($_.Message)" }
}
"""


def test_the_powershell_scripts_are_clean(tmp_path: Path) -> None:
    """For the PowerShell 5.1 that Windows brings along, not for the newer one."""
    _needs("pwsh")
    lint = tmp_path / "lint.ps1"
    lint.write_text(_LINT)
    scripts = [KIT / "Set-Workstation.ps1", ROOT / "tests/workstations/windows.ps1"]
    done = subprocess.run(
        ["pwsh", "-NoProfile", "-File", lint, *scripts],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode == 3 and not os.environ.get("CI"):
        pytest.skip("PSScriptAnalyzer is not installed")
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert all(script.read_bytes().startswith(b"\xef\xbb\xbf") for script in scripts)
