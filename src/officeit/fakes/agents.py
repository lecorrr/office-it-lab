"""Inventories as the GLPI Agent sends them, for invented computers."""

import uuid
from dataclasses import dataclass
from typing import Any

import httpx

LOGIN = "agent"
_AGENT = "GLPI-Agent_v1.22"
_USUAL = ("Google Chrome", "7-Zip 26.06 (x64)", "GLPI Agent 1.22", "RustDesk")
_MB_PER_GB = 1024


@dataclass(frozen=True)
class Laptop:
    """A work laptop. By default everything about it is as it should be."""

    name: str
    login: str
    build: int = 26200
    version: str = "25H2"
    free_gb: int = 212
    encrypted: bool = True
    antivirus_on: bool = True
    antivirus_fresh: bool = True
    remote_id: str = ""
    programs: tuple[str, ...] = (*_USUAL, "Linphone")

    def inventory(self) -> dict[str, Any]:
        """Only the parts that the project looks at, in the agent's own words."""
        remote = [{"id": self.remote_id, "type": "rustdesk"}] if self.remote_id else []
        return {
            "action": "inventory",
            "deviceid": f"{self.name}-2026-01-12-09-00-00",
            "itemtype": "Computer",
            "content": {
                "versionclient": _AGENT,
                "hardware": {
                    "name": self.name,
                    "lastloggeduser": self.login,
                    "chassis_type": "Notebook",
                    "memory": 16184,
                    "uuid": str(uuid.uuid5(uuid.NAMESPACE_DNS, self.name)),
                },
                "bios": {
                    "smanufacturer": "LENOVO",
                    "smodel": "ThinkPad E14 Gen 6",
                    "ssn": f"PF{self.name.replace('-', '')}",
                },
                "operatingsystem": {
                    "name": "Windows",
                    "full_name": "Microsoft Windows 11 Pro",
                    "version": self.version,
                    "kernel_name": "MSWin32",
                    "kernel_version": f"10.0.{self.build}",
                    "arch": "64-bit",
                },
                "drives": [
                    {
                        "letter": "C:",
                        "type": "Local Disk",
                        "filesystem": "NTFS",
                        "total": 475 * _MB_PER_GB,
                        "free": self.free_gb * _MB_PER_GB,
                        "systemdrive": True,
                        "encrypt_name": "BitLocker",
                        "encrypt_status": "Yes" if self.encrypted else "No",
                    }
                ],
                "antivirus": [
                    {
                        "name": "Windows Defender",
                        "company": "Microsoft Corporation",
                        "enabled": self.antivirus_on,
                        "uptodate": self.antivirus_fresh,
                    }
                ],
                "softwares": [{"name": name} for name in self.programs],
                "remote_mgmt": remote,
            },
        }


LAPTOPS = (
    Laptop("LT-003", "olena.kovalchuk", remote_id="348112003"),
    Laptop("LT-007", "taras.melnyk", free_gb=9, remote_id="348112007"),
    Laptop("LT-008", "iryna.savchuk", encrypted=False, programs=_USUAL, remote_id="348112008"),
    Laptop("LT-011", "dmytro.lysenko", remote_id="348112011"),
    Laptop("LT-012", "nadiia.tkach", remote_id="348112012"),
    Laptop("LT-013", "andrii.kravets", remote_id="348112013"),
)


def report(glpi_url: str, laptop: Laptop, password: str) -> None:
    """Send the inventory the way the agent does, and expect the answer it expects."""
    headers = {
        "User-Agent": _AGENT,
        "GLPI-Agent-ID": str(uuid.uuid5(uuid.NAMESPACE_URL, laptop.name)),
        "Accept": "application/json",
    }
    url = f"{glpi_url}/front/inventory.php"
    auth = (LOGIN, password)
    answer = httpx.post(url, json=laptop.inventory(), headers=headers, auth=auth, timeout=30)
    if answer.is_error or answer.json().get("status") != "ok":
        raise RuntimeError(f"GLPI did not take the inventory: {answer.status_code} {answer.text}")
