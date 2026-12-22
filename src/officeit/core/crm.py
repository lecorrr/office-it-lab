"""The CRM workspace against its description: what differs, and how to set it up by hand."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from difflib import get_close_matches

from officeit.core.company import Crm, CrmField

_TYPES = {
    "text": "Текст",
    "number": "Число",
    "date": "Дата",
    "phone": "Телефон",
    "email": "Email",
    "select": "Список",
    "user": "Користувач",
    "link": "Зв'язок із записом",
    "checkbox": "Прапорець",
}


@dataclass(frozen=True)
class Drift:
    folder: str
    field: str | None
    text: str
    breaks: bool  # an integration reads or writes what is missing


def find_drift(crm: Crm, live: Mapping[str, Collection[str]]) -> tuple[Drift, ...]:
    """Compare the description with the live workspace: folder name -> its field names."""
    found: list[Drift] = []
    for folder in crm.folders.values():
        if folder.name not in live:
            found.append(Drift(folder.name, None, "папки немає", breaks=True))
            continue
        described = {field.name: field for field in folder.fields.values()}
        extra = [name for name in live[folder.name] if name not in described]
        for name in described:
            if name not in live[folder.name]:
                hint = get_close_matches(name, extra, n=1, cutoff=0.6)
                text = "поля немає" + (f", можливо, його назвали «{hint[0]}»" if hint else "")
                found.append(Drift(folder.name, name, text, breaks=True))
        for name in extra:
            text = "поле є в NetHunt, але не описане в nethunt.yaml"
            found.append(Drift(folder.name, name, text, breaks=False))
    known = {folder.name for folder in crm.folders.values()}
    for name in live:
        if name not in known:
            text = "папка є в NetHunt, але не описана в nethunt.yaml"
            found.append(Drift(name, None, text, breaks=False))
    return tuple(found)


def setup_guide(crm: Crm) -> str:
    """Step-by-step setup in Ukrainian, for what NetHunt's API cannot create."""
    lines = [
        "# Налаштування NetHunt",
        "",
        "Цей файл створено командою `officeit crm guide` з `company/nethunt.yaml`.",
        "Зміни вносьте там, а не тут. Після налаштування запустіть `officeit crm check`.",
    ]
    for number, folder in enumerate(crm.folders.values(), start=1):
        lines += ["", f"## {number}. Папка «{folder.name}»", "", folder.purpose, ""]
        lines += ["| Поле | Тип | Обов'язкове | Примітка |", "|---|---|---|---|"]
        lines += [_field_row(field) for field in folder.fields.values()]
    lines += ["", f"## {len(crm.folders) + 1}. Ролі", "", "| Роль | Доступ |", "|---|---|"]
    lines += [f"| {name} | {rights} |" for name, rights in crm.roles.items()]
    lines += ["", f"## {len(crm.folders) + 2}. Автоматизації", ""]
    for automation in crm.automations:
        place = crm.folders[automation.folder].name
        lines.append(f"**{automation.name}** (папка «{place}»)")
        lines += ["", f"- Коли: {automation.when}", "- Тоді:"]
        lines += [f"  {number}. {step}" for number, step in enumerate(automation.then, start=1)]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _field_row(field: CrmField) -> str:
    notes = [f"Варіанти: {', '.join(field.options)}"] if field.options else []
    notes += [field.note] if field.note else []
    required = "так" if field.required else ""
    return f"| {field.name} | {_TYPES[field.type]} | {required} | {'. '.join(notes)} |"
