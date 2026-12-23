"""What the help desk bot says to people, and what the technician reads about them."""

from collections.abc import Sequence
from datetime import datetime
from html import escape

from officeit.core.company import Person, Role
from officeit.core.computers import Computer
from officeit.core.phones import pretty
from officeit.core.support import Article
from officeit.core.tickets import Ticket

WHO_ARE_YOU = (
    "Вітаю! Це ІТ-підтримка. Щоб я знав, хто пише, натисніть кнопку внизу й поділіться своїм "
    "робочим номером."
)
UNKNOWN_NUMBER = (
    "Цього номера немає серед номерів працівників. Напишіть або зателефонуйте адміністраторові."
)
HELP = (
    "Просто напишіть, що сталося, одним чи кількома повідомленнями. Можна додати знімок екрана. "
    "Я відкрию звернення й скажу, коли чекати на відповідь."
)
NOTHING_TO_READ = "Прочитати можу лише текст, фото й файли. Опишіть, будь ласка, текстом."
TOO_LARGE = "Файл завеликий, я прийняв лише текст. Надішліть менший або посилання на Диск."
NOT_TAKEN = "Цей файл додати не вдалося, я прийняв лише текст. Надішліть його як фото."
LATER = (
    "Отримав. Система звернень зараз не відповідає, тож номер надішлю, щойно вона запрацює. "
    "Якщо це терміново, зателефонуйте адміністраторові."
)
OTHER_MATTER = "Це інше питання"
DOES_IT_WORK, WORKS, DOES_NOT = "Усе працює?", "Працює", "Не працює"


def greeting(person: Person) -> str:
    return f"Дякую, записав: {person.name}. {HELP}"


def accepted(ticket: Ticket, now: datetime, article: Article | None) -> str:
    lines = [f"Звернення №{ticket.id} прийнято. Тема: {ticket.topic}."]
    if ticket.answer_by and ticket.solve_by:
        answer, solve = when(ticket.answer_by, now), when(ticket.solve_by, now)
        lines.append(f"Відповімо до {answer}, вирішимо до {solve}.")
    if article is not None:
        lines += ["", f"Поки чекаєте, може допомогти. {article.title}:"]
        lines += [f"{number}. {step}" for number, step in enumerate(article.steps, start=1)]
    return "\n".join(lines)


def not_confirmed(ticket_id: int, title: str) -> str:
    return (
        f"Звернення №{ticket_id} «{title}» вирішено, але ви цього ще не підтвердили. Це про нього?"
    )


def added(ticket_id: int) -> str:
    return f"Додано до звернення №{ticket_id}."


def answered(ticket_id: int, author: str, text: str) -> str:
    return f"№{ticket_id}, {author}:\n{text}"


def solved(ticket_id: int, title: str, text: str) -> str:
    return f"Звернення №{ticket_id} «{title}» вирішено:\n{text}"


def closed(ticket_id: int) -> str:
    return f"Дякую! Звернення №{ticket_id} закрито."


def reopened(ticket_id: int) -> str:
    return f"Звернення №{ticket_id} знову відкрито. Напишіть, що саме не працює."


def closed_earlier(ticket_id: int) -> str:
    return f"Звернення №{ticket_id} уже закрито. Якщо проблема повернулася, просто напишіть."


def in_work(ticket_id: int) -> str:
    return f"Звернення №{ticket_id} ще в роботі."


def when(moment: datetime, now: datetime) -> str:
    """10:15 today, or with the date on any other day."""
    local = moment.astimezone(now.tzinfo)
    return f"{local:%H:%M}" if local.date() == now.date() else f"{local:%H:%M %d.%m}"


def card(
    person: Person,
    role: Role,
    computers: Sequence[tuple[Computer, Sequence[str]]],
    earlier: Sequence[tuple[int, str, datetime]],
) -> str:
    """For the technician: whom to call, what they work on, and what they asked before."""
    contacts = [role.title]
    if person.extension:
        contacts.append(f"внутрішній {person.extension}")
    if person.mobile:
        contacts.append(pretty(person.mobile))
    lines = [f"<b>{escape(person.name)}</b>, {escape(', '.join(contacts))}"]
    if not computers:
        lines.append("Комп'ютера за цією людиною в GLPI немає.")
    for computer, problems in computers:
        lines.append(escape(_describe(computer)))
        if problems:
            lines.append(f"Зауваження: {escape('; '.join(problems))}")
    if earlier:
        items = (f"№{number} {title} ({day:%d.%m})" for number, title, day in earlier)
        lines.append(f"Раніше: {escape(', '.join(items))}")
    return "".join(f"<p>{line}</p>" for line in lines)


def _describe(computer: Computer) -> str:
    parts = [f"{computer.name}: {computer.os_name or 'система невідома'}"]
    parts += [
        f"вільно {disk.free_gb} ГБ з {disk.total_gb}" for disk in computer.disks if disk.system
    ]
    if computer.remote_id:
        parts.append(f"RustDesk {computer.remote_id}")
    if computer.seen_at:
        parts.append(f"на зв'язку {computer.seen_at:%d.%m о %H:%M}")
    return ", ".join(parts)
