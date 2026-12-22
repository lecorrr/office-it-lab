"""Asterisk's configuration, generated from the company's files."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, PackageLoader, StrictUndefined

from officeit.core.company import EMERGENCY_NUMBERS, Company, Person

_TEMPLATES = ("pjsip.conf", "queues.conf", "extensions.conf")


@dataclass(frozen=True)
class Trunk:
    """The line to the telephony provider."""

    host: str
    port: int = 5060
    username: str = ""
    password: str = ""


@dataclass(frozen=True)
class PbxOptions:
    """Where the PBX finds things. The paths are the ones Asterisk itself sees."""

    trunk: Trunk
    route_url: str
    route_token: str
    spool_dir: Path = Path("/var/spool/officeit/calls")
    recordings_dir: Path = Path("/var/spool/officeit/recordings")
    sounds_dir: Path = Path("/usr/share/officeit/sounds")


@dataclass(frozen=True)
class Phone:
    extension: str
    name: str
    password: str
    outside: bool
    queues: tuple[str, ...]


def phones(company: Company, staff: Sequence[Person], passwords: Mapping[str, str]) -> list[Phone]:
    found = []
    for person in staff:
        rights = company.role_of(person).phone
        if rights is not None and person.extension is not None:
            found.append(
                Phone(
                    extension=person.extension,
                    name=person.name,
                    password=passwords[person.extension],
                    outside=rights.outside,
                    queues=rights.queues,
                )
            )
    return found


def render(company: Company, office_phones: Sequence[Phone], options: PbxOptions) -> dict[str, str]:
    """The generated files, by name. They are included by the ones in pbx/etc."""
    environment = Environment(
        loader=PackageLoader("officeit.pbx"),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        autoescape=False,  # noqa: S701 - these are Asterisk files, not HTML
    )
    environment.filters["conf"] = _conf
    telephony = company.telephony
    context = {
        "phones": office_phones,
        "telephony": telephony,
        "options": options,
        "days": "&".join(telephony.hours.days),
        "emergency_numbers": EMERGENCY_NUMBERS,
    }
    return {name: environment.get_template(f"{name}.j2").render(context) for name in _TEMPLATES}


def _conf(value: str) -> str:
    """A value that is safe inside a config line: a line break or a ';' would end it early."""
    if any(character in value for character in '\r\n;"'):
        raise ValueError(f"{value!r} cannot be written to an Asterisk config file")
    return value
