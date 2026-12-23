"""The help desk: people write to the bot, technicians work in GLPI."""

import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest
from pydantic import SecretStr

from officeit.core.access import Action, Severity, System
from officeit.core.tickets import Status
from officeit.fakes.agents import Laptop, report
from officeit.fakes.glpi import FakeGlpi
from officeit.fakes.telegram import FakeTelegram
from officeit.fakes.world import AGENT_PASSWORD, GLPI_LOGIN, GLPI_PASSWORD, serving
from officeit.web.app import create_app
from officeit.wiring import Office
from tests.integration.conftest import KYIV, Clock, Lab, Run, commands

TARAS = "taras.melnyk"
IRYNA = "iryna.savchuk"
ANDRII = "andrii.kravets"
LEAVER = "dmytro.lysenko"
NEWCOMER = "maksym.rudenko"
PICTURE = b"\xff\xd8\xff" + bytes(200)


@dataclass
class Desk:
    office: Office
    glpi: FakeGlpi
    telegram: FakeTelegram
    clock: Clock
    glpi_url: str

    def round(self) -> None:
        """What the two background threads do, with half a minute gone by."""
        self.clock.forward(seconds=30)
        self.office.desk.listen(0)
        self.office.work_once()
        self.office.worker.run_due()

    def write(self, login: str, text: str, **more: Any) -> None:
        self.telegram.write(login, text, **more)
        self.round()

    def said(self, login: str = TARAS) -> str:
        return self.telegram.chat(login).said[-1]

    def tickets(self) -> list[dict[str, object]]:
        return self.glpi.items("Ticket")

    def notes(self, ticket_id: int) -> list[tuple[str, str]]:
        names = {user["id"]: user["name"] for user in self.glpi.items("User")}
        return [
            (names[note["users_id"]], note["content"])
            for note in self.glpi.items("ITILFollowup")
            if note["items_id"] == ticket_id and not note["is_private"]
        ]

    def card(self, ticket_id: int) -> str:
        (note,) = [
            note["content"]
            for note in self.glpi.items("ITILFollowup")
            if note["items_id"] == ticket_id and note["is_private"]
        ]
        return str(note)

    def status(self, ticket_id: int) -> Status:
        return Status(next(t["status"] for t in self.glpi.items("Ticket") if t["id"] == ticket_id))


@pytest.fixture
def desk(lab: Lab) -> Iterator[Desk]:
    lab.clock.moment = datetime(2026, 12, 21, 10, 0, tzinfo=KYIV)
    fakes_url = lab.office.settings.telegram_url.removesuffix("/telegram")
    glpi_url = f"{fakes_url}/glpi"
    with_glpi = {
        "glpi_url": glpi_url,
        "glpi_password": SecretStr(GLPI_PASSWORD),
        "glpi_agent_password": SecretStr(AGENT_PASSWORD),
    }
    settings = lab.office.settings.model_copy(update=with_glpi)
    office = Office(settings, company=lab.office.company, now=lab.clock, sleep=lab.slept.append)
    glpi = lab.world.glpi
    office.desk_setup.apply()
    for person in office.company.people:
        if person.mobile and person.login not in {NEWCOMER, IRYNA}:
            chat_id = lab.world.telegram.chat(person.login).id
            office.store.desk.link(chat_id, person.login, lab.clock())
    # The morning round is over, so its tasks do not take the first ticket numbers.
    office.store.notices.first_time(f"daily {office.today}", lab.clock())
    desk = Desk(office, glpi, lab.world.telegram, lab.clock, glpi_url)
    desk.round()
    yield desk
    office.close()


# Who is writing


def test_a_first_message_is_read_once_the_person_is_known(desk: Desk) -> None:
    desk.write(IRYNA, "Не друкує принтер")
    assert desk.said(IRYNA).startswith("Вітаю! Це ІТ-підтримка.")
    assert desk.tickets() == []
    desk.telegram.share_number(IRYNA)
    desk.round()
    known, accepted = desk.telegram.chat(IRYNA).said[-2:]
    assert known.startswith("Дякую, записав: Ірина Савчук.")
    assert accepted.startswith("Звернення №1 прийнято. Тема: Друк і сканування.")


def test_somebody_elses_number_proves_nothing(desk: Desk) -> None:
    desk.telegram.share_number(IRYNA, of=TARAS)
    desk.round()
    assert desk.said(IRYNA).startswith("Вітаю! Це ІТ-підтримка.")
    assert desk.office.store.desk.chat_of(TARAS) == desk.telegram.chat(TARAS).id


def test_a_stranger_is_not_served(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desk.telegram.chat(IRYNA), "mobile", "+380670009999")
    desk.write(IRYNA, "Дайте доступ до CRM")
    desk.telegram.share_number(IRYNA)
    desk.round()
    assert desk.said(IRYNA).startswith("Цього номера немає серед номерів працівників.")
    assert desk.tickets() == []


# A request and its ticket


def test_a_message_becomes_a_ticket(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує.\nГарнітура <нова>")
    (ticket,) = desk.tickets()
    assert ticket["name"] == "Клієнт мене не чує."
    assert ticket["content"] == "Клієнт мене не чує.<br>Гарнітура &lt;нова&gt;"
    assert ticket["takeintoaccountdate"] is None, "nobody has answered yet"
    assert desk.said() == (
        "Звернення №1 прийнято. Тема: Телефонія.\n"
        "Відповімо до 10:16, вирішимо до 12:01.\n\n"
        "Поки чекаєте, може допомогти. Клієнт мене не чує, або я не чую клієнта:\n"
        + "\n".join(
            f"{number}. {step}"
            for number, step in enumerate(desk.office.company.articles["no-sound"].steps, start=1)
        )
    )
    assert desk.card(1) == (
        "<p><b>Тарас Мельник</b>, Менеджер з продажу, внутрішній 202, +380 67 000 22 02</p>"
        "<p>LT-007: Microsoft Windows 11 Pro 25H2, вільно 9 ГБ з 475, RustDesk 348112007, "
        "на зв&#x27;язку 21.12 о 08:30</p>"
        "<p>Зауваження: мало місця на диску C: 9 ГБ з 475</p>"
    )


def test_the_next_messages_are_added_until_it_is_solved(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.write(TARAS, "гарнітура нова")
    assert desk.said() == "Додано до звернення №1."
    assert desk.notes(1) == [(TARAS, "гарнітура нова")]
    desk.write(TARAS, "А ще не друкує принтер")
    desk.telegram.press(TARAS, "Це інше питання")
    desk.round()
    assert desk.said().startswith("Звернення №2 прийнято. Тема: Друк і сканування.")
    assert "Раніше: №1 Клієнт мене не чує (21.12)" in desk.card(2)


def test_the_card_goes_by_the_clock_on_the_wall(desk: Desk) -> None:
    desk.clock.moment = datetime(2026, 12, 22, 0, 30, tzinfo=KYIV)  # in UTC it is still the 21st
    desk.write(TARAS, "Клієнт мене не чує")
    desk.write(TARAS, "А ще не друкує принтер")
    desk.telegram.press(TARAS, "Це інше питання")
    desk.round()
    assert "Раніше: №1 Клієнт мене не чує (22.12)" in desk.card(2)


def test_a_screenshot_goes_along(desk: Desk) -> None:
    desk.write(TARAS, "", photo=PICTURE)
    (document,) = desk.glpi.items("Document")
    assert document["content"] == PICTURE
    assert desk.tickets()[0]["name"] == "Без тексту, дивіться вкладення"
    desk.write(TARAS, "і ще один", photo=PICTURE)
    assert [link["items_id"] for link in desk.glpi.items("Document_Item")] == [1, 1]


def test_a_file_that_is_too_large_is_refused_politely(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("officeit.adapters.telegram._LARGEST_FILE", 100)
    desk.write(TARAS, "Немає інтернету", photo=PICTURE)
    refusal, accepted = desk.telegram.chat(TARAS).said[-2:]
    assert refusal.startswith("Файл завеликий")
    assert accepted.startswith("Звернення №1 прийнято. Тема: Інтернет.")


def test_a_file_that_glpi_refuses_does_not_cost_the_request(desk: Desk) -> None:
    desk.write(TARAS, "Немає інтернету", photo=b"\x89PNG" + bytes(200))
    refusal, accepted = desk.telegram.chat(TARAS).said[-2:]
    assert refusal.startswith("Цей файл додати не вдалося")
    assert accepted.startswith("Звернення №1 прийнято. Тема: Інтернет.")


def test_commands_get_help_and_no_ticket(desk: Desk) -> None:
    desk.write(TARAS, "/help")
    assert desk.said().startswith("Просто напишіть, що сталося")
    assert desk.tickets() == []


def test_what_cannot_be_read_is_said(desk: Desk) -> None:
    desk.write(TARAS, "")  # a sticker, a voice message
    assert desk.said().startswith("Прочитати можу лише текст")
    assert desk.tickets() == []


def test_somebody_without_a_computer(desk: Desk) -> None:
    desk.write("pavlo.hrytsenko", "Потрібна нова миша")
    assert desk.said("pavlo.hrytsenko").startswith("Звернення №1 прийнято. Тема: Нове обладнання.")
    assert "Комп'ютера за цією людиною в GLPI немає." in desk.card(1)


# What the technician does


def test_an_answer_reaches_the_person_and_a_remark_does_not(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    before = len(desk.telegram.chat(TARAS).said)
    desk.glpi.write(1, ANDRII, "<p>Можна підключитися?</p><p>Прийміть запит <b>RustDesk</b>.</p>")
    desk.glpi.write(1, ANDRII, "<p>Знову забув увімкнути гарнітуру</p>", private=True)
    desk.round()
    desk.round()
    assert desk.telegram.chat(TARAS).said[before:] == [
        "№1, Андрій Кравець:\nМожна підключитися?\n\nПрийміть запит RustDesk."
    ]


def test_the_person_confirms_that_it_works(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.glpi.solve(1, ANDRII, "<p>Вибрано гарнітуру в Linphone</p>")
    desk.round()
    assert desk.said() == (
        "Звернення №1 «Клієнт мене не чує» вирішено:\nВибрано гарнітуру в Linphone\n\nУсе працює?"
    )
    desk.telegram.press(TARAS, "Працює")
    desk.round()
    assert desk.said() == "Дякую! Звернення №1 закрито."
    assert desk.status(1) is Status.CLOSED
    desk.write(TARAS, "Немає інтернету")
    assert desk.said().startswith("Звернення №2 прийнято")


def test_what_does_not_work_is_opened_again(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.glpi.solve(1, ANDRII, "Перезавантажте")
    desk.round()
    desk.telegram.press(TARAS, "Не працює")
    desk.round()
    assert desk.said() == "Звернення №1 знову відкрито. Напишіть, що саме не працює."
    desk.write(TARAS, "так само тихо")
    assert desk.notes(1)[-1] == (TARAS, "так само тихо")
    desk.glpi.solve(1, ANDRII, "Замінили гарнітуру")
    desk.round()
    assert "Замінили гарнітуру" in desk.said()


def test_thanks_are_not_a_new_request(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.glpi.solve(1, ANDRII, "Замінили гарнітуру")
    desk.round()
    desk.write(TARAS, "дякую!")
    assert desk.said() == (
        "Звернення №1 «Клієнт мене не чує» вирішено, але ви цього ще не підтвердили. Це про нього?"
    )
    desk.telegram.press(TARAS, "Працює")
    desk.round()
    assert desk.status(1) is Status.CLOSED
    assert len(desk.tickets()) == 1


def test_words_instead_of_a_button(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.glpi.solve(1, ANDRII, "Перезавантажте")
    desk.round()
    desk.write(TARAS, "ні, так само")
    desk.telegram.press(TARAS, "Не працює")
    desk.round()
    assert desk.status(1).is_open
    assert desk.notes(1) == [(TARAS, "ні, так само")]


def test_another_matter_while_the_first_waits_for_a_word(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.glpi.solve(1, ANDRII, "Перезавантажте")
    desk.round()
    desk.write(TARAS, "Не друкує принтер")
    desk.telegram.press(TARAS, "Це інше питання")
    desk.round()
    assert desk.said().startswith("Звернення №2 прийнято. Тема: Друк і сканування.")
    assert desk.status(1) is Status.SOLVED


def test_an_answer_goes_to_the_ticket_it_answers(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.write(TARAS, "А ще не друкує принтер")
    desk.telegram.press(TARAS, "Це інше питання")
    desk.round()
    desk.glpi.write(1, ANDRII, "Яка у вас гарнітура?")
    desk.round()
    desk.round()
    desk.write(TARAS, "Jabra", answer_to="№1, Андрій Кравець")
    assert desk.notes(1)[-1] == (TARAS, "Jabra")
    desk.write(TARAS, "і блимає червоним")
    assert desk.notes(2) == [(TARAS, "і блимає червоним")]


def test_a_deleted_ticket_takes_no_more_messages(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.tickets()[0]["is_deleted"] = 1
    desk.write(TARAS, "Немає інтернету")
    assert desk.said().startswith("Звернення №2 прийнято")
    desk.glpi.purge("Ticket", 2)
    desk.write(TARAS, "Де всі?")
    assert desk.said().startswith("Звернення №3 прийнято")
    desk.clock.forward(days=4)
    desk.round()
    late = [text for text in desk.telegram.admin if "№1" in text or "№2" in text]
    assert late == [], "nobody waits for what was deleted"


def test_silence_for_three_days_means_that_it_works(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.glpi.solve(1, ANDRII, "Замінили гарнітуру")
    desk.round()
    desk.clock.forward(days=2, hours=23)
    desk.round()
    assert desk.status(1) is Status.SOLVED
    desk.clock.forward(hours=2)
    desk.round()
    assert desk.status(1) is Status.CLOSED


@pytest.mark.parametrize(
    ("status", "said"),
    [
        (Status.CLOSED, "Звернення №1 уже закрито. Якщо проблема повернулася, просто напишіть."),
        (Status.ASSIGNED, "Звернення №1 ще в роботі."),
    ],
)
def test_a_press_that_comes_too_late(desk: Desk, status: Status, said: str) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.glpi.solve(1, ANDRII, "Готово")
    desk.round()
    desk.tickets()[0]["status"] = status.value
    desk.telegram.press(TARAS, "Не працює")
    desk.round()
    assert desk.said() == said
    assert desk.status(1) is status


def test_nobody_answers_for_somebody_else(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.glpi.solve(1, ANDRII, "Готово")
    desk.round()
    # A forged press: Telegram would pass on whatever a modified client sends.
    olena = desk.telegram.chat("olena.kovalchuk")
    olena.messages.append(desk.telegram.chat(TARAS).messages[-1] | {"chat": {"id": olena.id}})
    desk.telegram.press("olena.kovalchuk", "Працює")
    desk.round()
    assert desk.status(1) is Status.SOLVED
    assert "which is not theirs" in caplog.text


def test_a_ticket_opened_after_a_call_gets_deadlines_too(desk: Desk) -> None:
    taras = desk.glpi.user(TARAS)
    topic = next(i["id"] for i in desk.glpi.items("ITILCategory") if i["name"] == "Інтернет")
    values = {"itilcategories_id": topic, "_users_id_requester": taras, "content": ""}
    ticket = desk.glpi.add("Ticket", name="Дзвонив: немає інтернету", **values)
    desk.round()
    known = desk.office.store.desk.get(ticket)
    assert known is not None
    assert known.login == TARAS
    assert known.answer_by == known.opened_at + timedelta(minutes=15)
    desk.glpi.write(ticket, ANDRII, "Перезапустіть роутер")
    desk.round()
    assert desk.said() == f"№{ticket}, Андрій Кравець:\nПерезапустіть роутер"


# Failures


def test_a_message_waits_while_glpi_is_down(desk: Desk) -> None:
    desk.glpi.down = True
    desk.write(TARAS, "Немає інтернету")
    desk.clock.forward(minutes=2)
    desk.round()
    (later,) = desk.telegram.chat(TARAS).said
    assert later.startswith("Отримав. Система звернень зараз не відповідає")
    desk.glpi.down = False
    desk.clock.forward(minutes=6)
    desk.round()
    assert desk.said().startswith("Звернення №1 прийнято")
    assert len(desk.tickets()) == 1


def test_a_message_waits_while_glpi_refuses_our_password(desk: Desk) -> None:
    desk.glpi.set_password("changed by somebody")
    desk.write(TARAS, "Немає інтернету")
    assert desk.said().startswith("Отримав. Система звернень зараз не відповідає")
    desk.glpi.set_password(GLPI_PASSWORD)
    desk.clock.forward(minutes=2)
    desk.round()
    assert desk.said().startswith("Звернення №1 прийнято")


def test_a_button_pressed_during_an_outage_counts(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    desk.glpi.solve(1, ANDRII, "Готово")
    desk.round()
    desk.glpi.down = True
    desk.telegram.press(TARAS, "Працює")
    desk.round()
    assert desk.status(1) is Status.SOLVED
    desk.glpi.down = False
    desk.clock.forward(minutes=2)
    desk.round()  # Telegram refuses to take the buttons away twice
    assert desk.status(1) is Status.CLOSED
    assert desk.said() == "Дякую! Звернення №1 закрито."


def test_a_reply_that_failed_does_not_double_the_ticket(desk: Desk) -> None:
    desk.telegram.write(TARAS, "Немає інтернету")
    desk.clock.forward(seconds=30)
    desk.office.desk.listen(0)
    desk.telegram.down = True
    desk.office.worker.run_due()
    assert len(desk.tickets()) == 1
    desk.telegram.down = False
    desk.clock.forward(minutes=2)
    desk.round()
    assert len(desk.tickets()) == 1
    assert desk.notes(1) == [], "the message must not be added to its own ticket"
    assert desk.said().startswith("Звернення №1 прийнято")


def test_the_administrator_hears_about_a_long_outage_once(desk: Desk) -> None:
    desk.glpi.down = True
    for _ in range(4):
        desk.clock.forward(minutes=6)
        desk.round()
    told = [text for text in desk.telegram.admin if "не оновлюється" in text]
    assert len(told) == 1
    assert "503" in told[0]
    assert desk.office.status(), "the rest of the program goes on"


def test_what_glpi_refuses_does_not_stop_the_rest(desk: Desk) -> None:
    desk.write(TARAS, "Клієнт мене не чує")
    (own,) = (item for item in desk.glpi.items("ITILCategory") if item["name"] == "Завдання ІТ")
    own["name"] = "Перейменовано"
    desk.office.store.access.add_task("payment 7", "Оплата 100 грн: який рахунок?", desk.clock())
    desk.glpi.write(1, ANDRII, "Дивлюся")
    desk.round()
    desk.round()
    assert desk.said() == "№1, Андрій Кравець:\nДивлюся"
    desk.clock.forward(minutes=11)
    desk.round()
    (told,) = (text for text in desk.telegram.admin if "не оновлюється" in text)
    assert told.endswith("GLPI has no ITILCategory named 'Завдання ІТ'; run `officeit desk apply`")


def test_without_a_bot_glpi_still_works(desk: Desk) -> None:
    changes = {"telegram_bot_token": SecretStr(""), "telegram_chat_id": ""}
    settings = desk.office.settings.model_copy(update=changes)
    office = Office(settings, company=desk.office.company, now=desk.clock)
    try:
        assert not office.listens
        office.store.access.add_task("payment 7", "Оплата 100 грн: який рахунок?", desk.clock())
        office.work_once()
        assert [ticket["name"] for ticket in desk.tickets()] == ["Оплата 100 грн: який рахунок?"]
    finally:
        office.close()


def test_the_running_service_listens_by_itself(desk: Desk) -> None:
    with serving(create_app(desk.office)):
        desk.telegram.write(TARAS, "Немає інтернету")
        deadline = time.monotonic() + 15
        while not desk.telegram.chat(TARAS).said and time.monotonic() < deadline:
            time.sleep(0.05)
    assert desk.said().startswith("Звернення №1 прийнято. Тема: Інтернет.")


def test_missed_deadlines_are_reported_once(desk: Desk) -> None:
    desk.write(TARAS, "Немає інтернету")
    desk.clock.forward(minutes=20)
    desk.round()
    desk.round()
    late = "Звернення №1 без відповіді, строк був 10:16: Немає інтернету (Тарас Мельник)"
    assert desk.telegram.admin == [late]
    desk.glpi.write(1, ANDRII, "Дивлюся")
    desk.clock.forward(hours=2)
    desk.round()
    assert desk.telegram.admin[1:] == [
        "Звернення №1 не вирішено, строк був 12:01: Немає інтернету (Тарас Мельник)"
    ]


# The administrator's own tasks


def test_a_task_becomes_a_ticket_and_is_done_there(desk: Desk) -> None:
    desk.office.people.apply(desk.office.today, ANDRII)
    desk.round()
    title = "Максим Руденко: надати доступ вручну (NetHunt: Менеджер)"
    (ticket,) = [ticket for ticket in desk.tickets() if ticket["name"] == title]
    ticket_id = int(str(ticket["id"]))
    desk.glpi.solve(ticket_id, ANDRII, "Готово")
    desk.round()
    access = desk.office.store.access
    assert access.grants()[NEWCOMER, System.NETHUNT] == "Менеджер"
    assert title not in [task.title for task in access.tasks()]
    assert desk.status(ticket_id) is Status.CLOSED
    assert (ANDRII, "виконано вручну", title) in [row[1:] for row in access.history()]


def test_a_task_that_solves_itself_closes_its_ticket(desk: Desk) -> None:
    access = desk.office.store.access
    access.add_task("payment 7", "Оплата 100 грн: який рахунок?", desk.clock())
    desk.round()
    access.add_task("payment 7", "Оплата 200 грн: який рахунок?", desk.clock())
    desk.round()
    (ticket,) = desk.tickets()
    assert ticket["name"] == "Оплата 200 грн: який рахунок?"
    access.withdraw_task("payment 7", desk.clock())
    desk.round()
    assert desk.status(1) is Status.CLOSED
    assert len(desk.tickets()) == 1


def test_a_renamed_task_ticket_keeps_its_new_name(desk: Desk) -> None:
    desk.office.store.access.add_task("payment 7", "Оплата 100 грн", desk.clock())
    desk.round()
    desk.glpi.items("Ticket")[0].update(name="Спитати Ларису", date_mod="2026-12-21 10:05:00")
    desk.round()
    desk.round()
    assert desk.tickets()[0]["name"] == "Спитати Ларису"


# People and their equipment


def test_a_newcomer_needs_a_computer(desk: Desk) -> None:
    steps = [step.action for step in desk.office.people.plan(desk.office.today)
             if step.login == NEWCOMER]  # fmt: skip
    assert Action.ADD_TO_DESK in steps
    assert Action.PREPARE in steps
    desk.office.people.apply(desk.office.today, ANDRII)
    desk.round()
    title = "Максим Руденко: підготувати комп'ютер"
    assert title in [task.title for task in desk.office.store.access.tasks()]
    report(desk.glpi_url, Laptop("LT-014", NEWCOMER), AGENT_PASSWORD)
    desk.round()
    assert title not in [task.title for task in desk.office.store.access.tasks()]
    plan = desk.office.people.plan(desk.office.today)
    assert {step.action for step in plan if step.login == NEWCOMER} == {Action.GRANT}


def test_a_leaver_returns_everything(desk: Desk) -> None:
    items = "комп'ютер LT-011, пристрій HS-07"
    finding = f"останній робочий день 18.12.2026, а обладнання не повернуто: {items}"
    review = desk.office.people.review(desk.office.today)
    assert (Severity.MEDIUM, LEAVER, finding) in [(f.severity, f.login, f.text) for f in review]

    desk.office.people.apply(desk.office.today, ANDRII)
    desk.round()
    title = f"Дмитро Лисенко: забрати обладнання ({items})"
    assert title in [task.title for task in desk.office.store.access.tasks()]
    desk.glpi.give("Computer", "LT-011", None)
    desk.round()
    assert title in [task.title for task in desk.office.store.access.tasks()]
    desk.glpi.give("Peripheral", "HS-07", None)
    desk.round()
    assert title not in [task.title for task in desk.office.store.access.tasks()]


def test_the_bot_does_not_serve_a_leaver(desk: Desk) -> None:
    desk.office.people.apply(desk.office.today, ANDRII)
    assert not desk.office.glpi.users()[LEAVER].active  # type: ignore[union-attr]
    desk.write(LEAVER, "Дайте доступ до CRM")
    assert desk.said(LEAVER).startswith("Вітаю! Це ІТ-підтримка.")
    desk.telegram.share_number(LEAVER)
    desk.round()
    assert desk.said(LEAVER).startswith("Цього номера немає серед номерів працівників.")
    assert desk.office.store.desk.chat_of(LEAVER) is None


def test_who_works_in_glpi_is_reviewed(desk: Desk) -> None:
    desk.glpi.add_user("glpi", "Super-Admin")
    desk.glpi.add_user("tech", "Technician", is_active=0)
    for link in desk.glpi.items("Profile_User"):
        if link["users_id"] == desk.glpi.user(IRYNA):
            link["profiles_id"] = 6
    found = {
        f.login: f.text for f in desk.office.people.review(desk.office.today) if "GLPI" in f.text
    }
    assert found == {
        "glpi": "активний обліковий запис GLPI (Super-Admin), а в people.yaml такої людини немає",
        IRYNA: "працює в GLPI як Technician, хоча роль цього не передбачає",
    }


def test_the_integration_does_not_touch_technicians(desk: Desk) -> None:
    plan = desk.office.people.plan(desk.office.today)
    desk_steps = {Action.ADD_TO_DESK, Action.REMOVE_FROM_DESK, Action.COLLECT, Action.PREPARE}
    assert not [step for step in plan if step.login == ANDRII and step.action in desk_steps]
    assert GLPI_LOGIN not in (desk.office.people.actual().desk or {})


# Commands


@pytest.fixture
def run(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> Run:
    return commands(desk.office.settings, desk.clock, monkeypatch)


def test_setting_glpi_up(run: Run, desk: Desk) -> None:
    assert run("desk", "plan").output == "GLPI налаштовано, змін не потрібно\n"
    sla = next(item for item in desk.glpi.items("SLA") if item["name"] == "Терміново: відповідь")
    sla["number_time"] = 30
    planned = run("desk", "plan").output
    assert planned == "змінити строк «Терміново: відповідь»: number_time\n"
    assert run("desk", "apply").output == planned
    assert sla["number_time"] == 15
    script = run("desk", "bootstrap").output
    assert f"user:create {GLPI_LOGIN} --password={GLPI_PASSWORD}" in script
    assert f"url_base {desk.glpi_url}" in script


def test_an_employee_played_from_the_command_line(run: Run, desk: Desk) -> None:
    run("desk", "write", IRYNA, "Немає інтернету")
    desk.round()
    run("desk", "write", IRYNA, "--share-number")
    desk.round()
    desk.glpi.solve(1, ANDRII, "Увімкнули роутер")
    desk.round()
    run("desk", "write", IRYNA, "--press", "Працює")
    desk.round()
    said = run("desk", "chat", IRYNA).output
    assert said.startswith(f"{IRYNA}:\n    Немає інтернету\nбот:\n    Вітаю! Це ІТ-підтримка.")
    assert "\n    [Поділитися своїм номером]\n" in said
    assert said.endswith("бот:\n    Дякую! Звернення №1 закрито.\n")
    assert run("desk", "write", IRYNA).exit_code == 2
    assert "404" in str(run("desk", "write", IRYNA, "--press", "Немає такої").exception)
    assert "404" in str(run("desk", "write", "nobody", "Агов").exception)


def test_the_stand_ins_are_not_mistaken_for_the_real_ones(run: Run, desk: Desk) -> None:
    desk.office.settings.telegram_url = "https://api.telegram.org"
    assert "is the real Telegram" in str(run("desk", "write", TARAS, "Агов").exception)
    desk.office.settings.glpi_url = "https://desk.example.com"
    assert "is not on this machine" in str(run("desk", "laptops").exception)


def test_the_state_of_the_help_desk(run: Run, desk: Desk) -> None:
    desk.write(TARAS, "Немає інтернету")
    desk.clock.forward(minutes=20)
    assert "  - №1 Немає інтернету, строк пропущено\n" in run("status").output
    assert run("desk", "report").output.startswith("Звернень: 1, ще відкрито: 1\n  - Інтернет: 1\n")
    computers = run("desk", "computers")
    assert "LT-003 (Олена Ковальчук): усе гаразд\n" in computers.output
    assert "LT-008 (Ірина Савчук): диск не зашифровано" in computers.output
    assert computers.exit_code == 1
    assert "LT-007: taras.melnyk\n" in run("desk", "laptops").output


def test_without_a_help_desk(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    run = commands(lab.office.settings, lab.clock, monkeypatch)
    assert "there is no help desk" in str(run("desk", "plan").exception)
    assert "Відкриті звернення: 0" in run("status").output


# Computers


def test_a_computer_with_problems_is_a_task_until_it_is_well(desk: Desk) -> None:
    assert desk.office.computers.ask_about_problems() == 2
    assert [task.title for task in desk.office.store.access.tasks()] == [
        "LT-007 (Тарас Мельник): мало місця на диску C: 9 ГБ з 475",
        "LT-008 (Ірина Савчук): диск не зашифровано; бракує програм: Linphone",
    ]
    report(desk.glpi_url, Laptop("LT-007", TARAS), AGENT_PASSWORD)
    assert desk.office.computers.ask_about_problems() == 1
    report(desk.glpi_url, Laptop("LT-008", IRYNA), AGENT_PASSWORD)
    assert desk.office.computers.ask_about_problems() == 0
    assert desk.office.store.access.tasks() == []


def test_a_computer_nobody_has_seen_for_long(desk: Desk) -> None:
    desk.clock.forward(days=15)
    problems = {computer.name: found for computer, found in desk.office.computers.review()}
    assert problems["LT-008"] == ("не виходив на зв'язок 15 дн.",)
    in_stock = next(i["id"] for i in desk.glpi.items("State") if i["name"] == "На складі")
    for computer in desk.glpi.items("Computer"):
        computer["states_id"] = in_stock
    assert desk.office.computers.review() == []
