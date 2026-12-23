"""What a technician takes to a new computer: the setup scripts, and the standard for one person."""

import json
import re
import time
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from officeit.core.company import Company, Person
from officeit.core.computers import Os, Package
from officeit.errors import ConfigError
from officeit.services.desk_console import AGENT_LOGIN

KIT = Path(__file__).parents[1] / "kit"
_SCRIPTS = ("Set-Workstation.ps1", "set-workstation.sh")
_ARTICLE = "prepare-computer"
# What Windows takes for a computer's name and for a user's.
_COMPUTER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,13}[A-Za-z0-9])?")
_LONGEST_LOGIN = 20


def standard(
    company: Company, computer: str, person: Person, agent_password: str = ""
) -> dict[str, Any]:
    """What this computer has to be like, for the scripts."""
    if _COMPUTER.fullmatch(computer) is None:
        raise ConfigError(
            f"{computer!r} cannot be a computer's name: use up to 15 letters, digits and dashes"
        )
    if len(person.login) > _LONGEST_LOGIN:
        raise ConfigError(
            f"Windows takes user names of up to {_LONGEST_LOGIN} letters: {person.login}"
        )
    rules = company.workstations
    remote_help = {
        "custom-rendezvous-server": rules.remote_help.server,
        "key": rules.remote_help.key,
        # Nobody connects to a computer until the person in front of it agrees.
        "approve-mode": "click",
    }
    agent = {"server": rules.inventory_url}
    if agent_password:
        agent |= {"user": AGENT_LOGIN, "password": agent_password}
    phone = person.extension is not None

    def programs(system: Os) -> list[Mapping[str, str]]:
        wanted = rules.programs_for(system, phone=phone)
        packages: list[tuple[str, Package]] = [(p.name, getattr(p, system)) for p in wanted]
        return [
            {"name": name, **package.model_dump(exclude_none=True)} for name, package in packages
        ]

    return {
        "computer": computer,
        "person": person.name,
        "login": person.login,
        "windows": {"build": rules.windows_build, "programs": programs(Os.WINDOWS)},
        "ubuntu": {"release": rules.ubuntu_release, "programs": programs(Os.UBUNTU)},
        "forbidden": rules.forbidden,
        "screen_lock_min": rules.screen_lock_min,
        "glpi_agent": agent,
        "rustdesk": {option: value for option, value in remote_help.items() if value},
    }


def pack(described: Mapping[str, Any], company: Company, target: Path) -> None:
    guide = company.articles[_ARTICLE]
    # The agents' password is inside, so the file is for its owner only.
    target.unlink(missing_ok=True)
    target.touch(mode=0o600)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in _SCRIPTS:
            _put(archive, name, (KIT / name).read_bytes(), 0o755)
        text = json.dumps(described, ensure_ascii=False, indent=2)
        _put(archive, "standard.json", text.encode(), 0o644)
        _put(archive, "README.txt", f"{guide.title}\n\n{guide.body}".encode(), 0o644)


def _put(archive: zipfile.ZipFile, name: str, content: bytes, mode: int) -> None:
    entry = zipfile.ZipInfo(name, time.localtime()[:6])
    entry.external_attr = mode << 16
    entry.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(entry, content)
