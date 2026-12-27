"""The scripts for real accounts, tried on the stand-ins, so that they work when they are needed."""

import json
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from officeit.adapters.nethunt import BASE_URL
from officeit.core.company import Company
from officeit.fakes.world import NETHUNT_KEY, TELEGRAM_TOKEN, World, serving
from tests.conftest import ROOT
from tests.live import bot, form, keys
from tests.makecom.scenario import Scenario

TARAS = "taras.melnyk"


@pytest.fixture
def world(company: Company) -> World:
    world = World(company, lambda: datetime.now(UTC))
    world.populate()
    return world


@pytest.fixture
def url(world: World) -> Iterator[str]:
    with serving(world.app()) as url:
        yield url


@pytest.fixture
def key_file(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".env.live"
    values = {
        "LIVE_MANAGER": "me@example.com",
        "OFFICEIT_NETHUNT_API_KEY": NETHUNT_KEY,
        "OFFICEIT_NETHUNT_URL": f"{url}/nethunt",
        "OFFICEIT_FINMAP_API_KEY": "not-used",
        "OFFICEIT_TELEGRAM_BOT_TOKEN": TELEGRAM_TOKEN,
        "OFFICEIT_TELEGRAM_URL": f"{url}/telegram",
    }
    keys.write_keys(values, path)
    assert keys.read_keys(path) == values
    for script in (bot, form):
        monkeypatch.setattr(script, "KEYS", path)
    monkeypatch.setattr(bot, "read_keys", lambda: values)
    return path


def _answers(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    """What the person at the keyboard types, in order."""
    waiting = iter(answers)
    for where in ("builtins.input", "tests.live.keys.getpass", "tests.live.form.getpass"):
        monkeypatch.setattr(where, lambda _question: next(waiting))


def test_keys_are_checked_kept_and_shown_to_nobody(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / ".env.live"
    monkeypatch.setattr(keys, "KEYS", path)
    monkeypatch.setattr(keys.read_keys, "__defaults__", (path,))
    monkeypatch.setattr(keys.write_keys, "__defaults__", (path,))
    refused = ["old-key", "nh_live_1234...", "nh_live_12••••"]
    _answers(monkeypatch, "me@example.com", *refused, "nh_live_1", "", "")
    keys.main()
    _answers(monkeypatch, "", "", "finmap-key", "")
    keys.main()
    assert path.stat().st_mode & 0o777 == 0o600
    assert keys.read_keys(path) == {
        "LIVE_MANAGER": "me@example.com",
        "OFFICEIT_NETHUNT_API_KEY": "nh_live_1",
        "OFFICEIT_FINMAP_API_KEY": "finmap-key",
    }
    said = capsys.readouterr().out
    assert said.count("does not look right") == len(refused)
    assert "7 characters. It begins with nh_live_" in said
    assert ".env.live has 3 of 4 keys" in said
    assert not any(answer in said for answer in (*refused, "nh_live_1", "finmap-key"))


def test_the_bot_is_led_through_one_request(
    world: World,
    key_file: Path,
    company: Company,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert key_file.exists()
    telegram = world.telegram
    done: list[str] = []

    def on_the_phone() -> None:
        def when(words: str, act: Callable[[], None]) -> None:
            deadline = time.monotonic() + 60
            while not any(words in text for text in telegram.chat(TARAS).said):
                if time.monotonic() > deadline:
                    return
                time.sleep(0.05)
            act()
            done.append(words)

        telegram.write(TARAS, "/start")
        when("поділіться своїм", lambda: telegram.share_number(TARAS))
        when("Дякую, записав", lambda: telegram.write(TARAS, "Клієнт мене не чує"))
        picture = b"\xff\xd8\xff" + b"0" * 2000
        when("прийнято", lambda: telegram.write(TARAS, photo=picture))
        when("Усе працює?", lambda: telegram.press(TARAS, "Працює"))

    _answers(monkeypatch, company.person(TARAS).mobile or "")
    phone = threading.Thread(target=on_the_phone)
    phone.start()
    bot.main()
    phone.join()
    assert len(done) == 4
    said = capsys.readouterr().out
    assert "https://t.me/autolan_it_bot" in said
    assert "PASSED: ticket" in said


@pytest.fixture
def crm(url: str, key_file: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[httpx.Client]:
    """What Make sends to NetHunt. The webhook in front of it knows one key, `form-key`."""
    assert key_file.exists()
    blueprint = json.loads(
        (ROOT / "makecom" / "lead-form.blueprint.json").read_text(encoding="utf-8")
    )
    headers = {"Authorization": f"Bearer {NETHUNT_KEY}"}
    with httpx.Client(base_url=f"{url}/nethunt", headers=headers) as client:
        scenario = Scenario(blueprint, client, BASE_URL)

        def post(
            _url: str, json: dict[str, Any], headers: dict[str, str], **_: Any
        ) -> httpx.Response:
            if headers.get("x-make-apikey") != "form-key":
                return httpx.Response(401, text="Unauthorized.")
            answer = scenario.receive(json)
            if answer is None:  # no module has answered, so Make does
                return httpx.Response(200, text="Accepted")
            return httpx.Response(answer.status, json=answer.body)

        monkeypatch.setattr(httpx, "post", post)
        yield client


def test_the_form_is_tried_and_tidied_up_after(
    world: World,
    crm: httpx.Client,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert not crm.is_closed
    before = set(world.nethunt.records)
    _answers(monkeypatch, "https://hook.eu2.make.com/abc", "form-key")
    form.main()
    said = capsys.readouterr().out
    assert said.count("OK ") == 4
    assert "['Заявка з сайту: Потрібен автовоз', 'Заявка з сайту: Потрібен автовоз']" in said
    assert said.endswith("PASSED\n")
    assert set(world.nethunt.records) == before


@pytest.mark.parametrize(
    ("form_key", "nethunt_key", "hint"),
    [
        ("another", f"Bearer {NETHUNT_KEY}", "Make has another key for this webhook"),
        ("form-key", NETHUNT_KEY, "it has to be «Bearer nh_live_...»"),
    ],
)
def test_a_wrong_key_is_named_at_once(
    crm: httpx.Client,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    form_key: str,
    nethunt_key: str,
    hint: str,
) -> None:
    crm.headers["Authorization"] = nethunt_key
    _answers(monkeypatch, "https://hook.eu2.make.com/abc", form_key)
    with pytest.raises(SystemExit, match="FAILED"):
        form.main()
    said = capsys.readouterr().out
    assert hint in said
    assert "the same client again" not in said


def test_a_key_that_was_not_pasted_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(monkeypatch, "https://hook.eu2.make.com/abc", "")
    with pytest.raises(SystemExit, match="nothing was pasted"):
        form.main()
