"""Work computers: what each has to look like, and what is wrong with the ones there are."""

from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, StringConstraints, model_validator

from officeit.core.model import Model


class Os(StrEnum):
    WINDOWS = "windows"
    UBUNTU = "ubuntu"
    OTHER = "other"


class Package(Model):
    """Where a program comes from: the system's catalogue, or a download checked by its hash."""

    id: str | None = None
    url: Annotated[str, StringConstraints(pattern=r"^https://\S+$")] | None = None
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None

    @model_validator(mode="after")
    def _comes_from_somewhere(self) -> Self:
        if (self.url is None) != (self.sha256 is None):
            raise ValueError("a download needs both url and sha256")
        if self.id is None and self.url is None:
            raise ValueError("a package needs an id or a url")
        return self


class Program(Model):
    name: str = Field(min_length=2)
    windows: Package | None = None
    ubuntu: Package | None = None
    only_with_phone: bool = False

    @model_validator(mode="after")
    def _ubuntu_knows_it_by_its_id(self) -> Self:
        if self.ubuntu is not None and self.ubuntu.id is None:
            raise ValueError(f"{self.name}: ubuntu needs the package's id")
        return self


class RemoteHelp(Model):
    server: str
    key: str = ""


class Workstations(Model):
    windows_build: int = Field(ge=22000)
    ubuntu_release: Annotated[str, StringConstraints(pattern=r"^\d\d\.\d\d$")]
    free_disk_gb: int = Field(ge=1)
    seen_within_days: int = Field(ge=1)
    screen_lock_min: int = Field(ge=1, le=60)
    programs: tuple[Program, ...]
    forbidden: tuple[str, ...] = ()
    remote_help: RemoteHelp
    inventory_url: str

    def programs_for(self, system: Os, *, phone: bool) -> tuple[Program, ...]:
        return tuple(
            program
            for program in self.programs
            if (phone or not program.only_with_phone) and getattr(program, system, None)
        )


@dataclass(frozen=True)
class Disk:
    name: str
    total_gb: int
    free_gb: int
    encrypted: bool
    system: bool


@dataclass(frozen=True)
class Computer:
    """A computer as its GLPI Agent described it."""

    id: int
    name: str
    login: str | None
    os: Os
    os_name: str
    build: int | None  # Windows' build number
    seen_at: datetime | None
    disks: tuple[Disk, ...] = ()
    programs: frozenset[str] = frozenset()
    antivirus_on: bool = False
    antivirus_fresh: bool = False
    remote_id: str | None = None  # for RustDesk
    state: str | None = None  # in use, in stock and so on


def review_computer(
    standard: Workstations, computer: Computer, now: datetime, *, phone: bool
) -> tuple[str, ...]:
    """What is wrong with one computer, most serious first."""
    if computer.seen_at is None:
        return ("агент ще не надіслав жодного звіту",)
    unseen = now - computer.seen_at
    if unseen > timedelta(days=standard.seen_within_days):
        # Older data says little about the present, so this is the only finding.
        return (f"не виходив на зв'язок {unseen.days} дн.",)
    return (
        *_protection(computer),
        *_system(standard, computer),
        *_programs(standard, computer, phone=phone),
    )


def _protection(computer: Computer) -> Iterator[str]:
    if any(disk.system and not disk.encrypted for disk in computer.disks):
        yield "диск не зашифровано"
    if computer.os is Os.WINDOWS:
        if not computer.antivirus_on:
            yield "антивірус вимкнено"
        elif not computer.antivirus_fresh:
            yield "антивірус давно не оновлювався"


def _system(standard: Workstations, computer: Computer) -> Iterator[str]:
    if computer.os is Os.WINDOWS and (computer.build or 0) < standard.windows_build:
        yield f"застаріла Windows: збірка {computer.build or '?'}, треба {standard.windows_build}"
    for disk in computer.disks:
        if disk.system and disk.free_gb < standard.free_disk_gb:
            name = disk.name.rstrip(":")
            yield f"мало місця на диску {name}: {disk.free_gb} ГБ з {disk.total_gb}"


def _programs(standard: Workstations, computer: Computer, *, phone: bool) -> Iterator[str]:
    installed = {name.lower() for name in computer.programs}
    missing = [
        program.name
        for program in standard.programs_for(computer.os, phone=phone)
        if not _installed(program, computer.os, installed)
    ]
    if missing:
        yield f"бракує програм: {', '.join(missing)}"
    surplus = [name for name in standard.forbidden if _starts(installed, name)]
    if surplus:
        yield f"заборонені програми: {', '.join(surplus)}"


def _installed(program: Program, system: Os, installed: Collection[str]) -> bool:
    if system is Os.UBUNTU and program.ubuntu is not None:
        return program.ubuntu.id in installed
    return _starts(installed, program.name)


def _starts(installed: Collection[str], beginning: str) -> bool:
    return any(name.startswith(beginning.lower()) for name in installed)
