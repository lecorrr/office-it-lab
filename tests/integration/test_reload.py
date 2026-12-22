import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from officeit.wiring import Office
from tests.conftest import ROOT
from tests.integration.conftest import Lab

CLIENT = "+380670001101"  # Taras's client


@pytest.fixture
def files(tmp_path: Path) -> Path:
    folder = tmp_path / "company"
    shutil.copytree(ROOT / "company", folder)
    return folder


@pytest.fixture
def office(lab: Lab, files: Path) -> Iterator[Office]:
    """The running service, reading the company from files that a person edits."""
    lab.office.settings.company_dir = files
    office = Office(lab.office.settings, now=lab.clock)
    yield office
    office.close()


def _edit(files: Path, old: str, new: str) -> None:
    path = files / "people.yaml"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")
    later = path.stat().st_mtime_ns + 1_000_000  # as if a moment had passed
    os.utime(path, ns=(later, later))


def test_a_changed_file_is_used_without_a_restart(office: Office, files: Path) -> None:
    office.work_once()  # opens every connection it needs
    assert office.calls.route(CLIENT, office.today) == "202:sales"
    connections = len(office._apis)
    _edit(files, 'extension: "202"', 'extension: "222"')
    office.work_once()
    assert office.calls.route(CLIENT, office.today) == "222:sales"
    assert len(office._apis) == connections, "a reload must not leave old connections behind"


def test_a_mistake_in_a_file_leaves_the_running_version(
    office: Office, files: Path, lab: Lab
) -> None:
    office.work_once()
    lab.world.messages.clear()
    _edit(files, "login: taras.melnyk", "login: Тарас")
    office.work_once()
    office.work_once()
    assert office.calls.route(CLIENT, office.today) == "202:sales"
    (message,) = lab.world.messages
    assert message.startswith("У файлах компанії помилка, діє попередня версія.")
    assert "people.yaml" in message
