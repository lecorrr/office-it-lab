"""The CRM workspace against its description: what differs, and what has to be created."""

from collections.abc import Iterator, Mapping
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
class LiveField:
    """A field as the workspace has it. A type that nethunt.yaml does not know keeps its name."""

    name: str
    type: str
    options: tuple[str, ...] = ()
    to: str | None = None  # the name of the folder that a link leads to
    many: bool = False  # holds several values, which is fine wherever one is expected
    required: bool = False


type LiveCrm = Mapping[str, Mapping[str, LiveField]]  # folder name -> field name -> field


@dataclass(frozen=True)
class Drift:
    folder: str
    field: str | None
    text: str
    breaks: bool  # an integration reads or writes what is missing


def find_drift(crm: Crm, live: LiveCrm) -> tuple[Drift, ...]:
    """Compare the description with the live workspace."""
    found: list[Drift] = []
    for folder in crm.folders.values():
        if folder.name not in live:
            found.append(Drift(folder.name, None, "папки немає", breaks=True))
            continue
        fields = live[folder.name]
        described = {field.name: field for field in folder.fields.values()}
        extra = [name for name in fields if name not in described]
        for name, field in described.items():
            if name not in fields:
                hint = get_close_matches(name, extra, n=1, cutoff=0.6)
                text = "поля немає" + (f", можливо, його назвали «{hint[0]}»" if hint else "")
                found.append(Drift(folder.name, name, text, breaks=True))
                continue
            found += [
                Drift(folder.name, name, text, breaks=True)
                for text in _differences(crm, field, fields[name])
            ]
            if field.required and not fields[name].required:
                found.append(Drift(folder.name, name, "можна лишити порожнім", breaks=False))
        for name in extra:
            text = "поле є в NetHunt, але не описане в nethunt.yaml"
            found.append(Drift(folder.name, name, text, breaks=False))
    known = {folder.name for folder in crm.folders.values()}
    for name in live:
        if name not in known:
            text = "папка є в NetHunt, але не описана в nethunt.yaml"
            found.append(Drift(name, None, text, breaks=False))
    return tuple(found)


def _differences(crm: Crm, field: CrmField, live: LiveField) -> Iterator[str]:
    if live.type != field.type:
        yield f"тип «{_TYPES.get(live.type, live.type)}», а має бути «{_TYPES[field.type]}»"
        return
    if missing := _missing_options(field, live):
        yield f"бракує варіантів: {', '.join(missing)}"
    if field.to is not None and live.to != crm.folders[field.to].name:
        yield f"веде до «{live.to}», а має вести до «{crm.folders[field.to].name}»"


def _missing_options(field: CrmField, live: LiveField) -> tuple[str, ...]:
    return tuple(option for option in field.options if option not in live.options)


# Setting it up


@dataclass(frozen=True)
class SetupStep:
    """One thing to create. Nothing is ever renamed, retyped or deleted."""

    folder: str  # its key
    field: str | None = None  # its key; None creates the folder
    options: tuple[str, ...] = ()  # when the field is there: all the options it should have


def setup_steps(crm: Crm, live: LiveCrm) -> tuple[SetupStep, ...]:
    """What the workspace lacks. Folders come first, because links lead to them."""
    folders = [SetupStep(key) for key, folder in crm.folders.items() if folder.name not in live]
    fields = []
    for key, folder in crm.folders.items():
        # A new folder has the record's name from the start.
        title = folder.fields["title"]
        there = live.get(folder.name, {title.name: LiveField(title.name, title.type)})
        for name, field in folder.fields.items():
            found = there.get(field.name)
            if found is None:
                fields.append(SetupStep(key, name))
            elif found.type == field.type and (missing := _missing_options(field, found)):
                fields.append(SetupStep(key, name, (*found.options, *missing)))
    return (*folders, *fields)


def describe_step(crm: Crm, step: SetupStep) -> str:
    folder = crm.folders[step.folder]
    if step.field is None:
        return f"створити папку «{folder.name}»"
    field = folder.fields[step.field]
    if step.options:
        return f"«{folder.name}», поле «{field.name}»: варіанти {', '.join(step.options)}"
    return f"«{folder.name}»: додати поле «{field.name}» ({_TYPES[field.type]})"


def setup_guide(crm: Crm) -> str:
    """The whole workspace in Ukrainian, and the steps that NetHunt's API has nothing for."""
    lines = [
        "# Налаштування NetHunt",
        "",
        "Цей файл створено командою `officeit crm guide` з `company/nethunt.yaml`.",
        "Зміни вносьте там, а не тут.",
        "",
        "Папки та поля створює команда `officeit crm apply`. Ролі й автоматизації налаштовують",
        "вручну. Після цього запустіть `officeit crm check`.",
    ]
    for number, folder in enumerate(crm.folders.values(), start=1):
        lines += ["", f"## {number}. Папка «{folder.name}»", "", folder.purpose, ""]
        lines += ["| Поле | Тип | Обов'язкове | Примітка |", "|---|---|---|---|"]
        lines += [_field_row(field) for field in folder.fields.values()]
    lines += ["", f"## {len(crm.folders) + 1}. Ролі", "", "| Роль | Доступ |", "|---|---|"]
    lines += [f"| {name} | {rights} |" for name, rights in crm.roles.items()]
    lines += ["", f"## {len(crm.folders) + 2}. Автоматизації", ""]
    lines += [
        "Необов'язкові: програма й сама кожні п'ять хвилин питає, що змінилося. З ними зміни",
        "приходять одразу, але потрібні тариф NetHunt із Workflows та адреса, доступна ззовні.",
        "",
    ]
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
