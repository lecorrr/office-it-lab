"""What has to be created in NetHunt, and what only a person may decide about."""

from collections.abc import Iterator
from dataclasses import replace

import pytest

from officeit.core.company import Company, Crm
from officeit.core.crm import (
    LiveCrm,
    LiveField,
    SetupStep,
    describe_step,
    find_drift,
    setup_steps,
)


def _complete(crm: Crm) -> dict[str, dict[str, LiveField]]:
    """The workspace exactly as it is described."""
    return {
        folder.name: {
            field.name: LiveField(
                field.name,
                field.type,
                field.options,
                crm.folders[field.to].name if field.to else None,
                required=field.required,
            )
            for field in folder.fields.values()
        }
        for folder in crm.folders.values()
    }


def _change(crm: Crm, folder: str, field: str, **changes: object) -> LiveCrm:
    live = _complete(crm)
    live[folder][field] = replace(live[folder][field], **changes)  # type: ignore[arg-type]
    return live


def test_a_complete_workspace_needs_nothing(company: Company) -> None:
    live = _complete(company.crm)
    assert setup_steps(company.crm, live) == ()
    assert find_drift(company.crm, live) == ()


def test_folders_come_before_the_links_between_them(company: Company) -> None:
    folders, fields = setup_steps(company.crm, {})[:3], setup_steps(company.crm, {})[3:]
    assert folders == (SetupStep("companies"), SetupStep("contacts"), SetupStep("deals"))
    assert SetupStep("contacts", "company") in fields
    assert not any(step.field == "title" for step in fields), "a new folder has it already"
    assert [step.field for step in fields if step.folder == "contacts"] == [
        "phone", "email", "company", "manager", "source",
    ]  # fmt: skip


def test_an_option_is_added_to_the_ones_that_are_there(company: Company) -> None:
    live = _change(company.crm, "Контакти", "Джерело", options=("Сайт", "Реклама"))
    (step,) = setup_steps(company.crm, live)
    assert step.options == ("Сайт", "Реклама", "Телефон", "Рекомендація", "Виставка")
    assert "варіанти Сайт, Реклама" in describe_step(company.crm, step)


def _wrong(crm: Crm) -> Iterator[tuple[LiveCrm, str]]:
    yield (
        _change(crm, "Угоди", "Сума", type="text"),
        "тип «Текст», а має бути «Число»",
    )
    yield (
        _change(crm, "Угоди", "Сума", type="percent"),
        "тип «percent», а має бути «Число»",
    )
    yield (
        _change(crm, "Угоди", "Компанія", to="Контакти"),
        "веде до «Контакти», а має вести до «Компанії»",
    )
    yield (
        _change(crm, "Контакти", "Джерело", options=("Сайт", "Телефон", "Рекомендація")),
        "бракує варіантів: Виставка",
    )


def test_what_is_set_up_differently_is_reported(company: Company) -> None:
    for live, text in _wrong(company.crm):
        (drift,) = find_drift(company.crm, live)
        assert (drift.text, drift.breaks) == (text, True)


def test_a_field_that_may_stay_empty_is_only_mentioned(company: Company) -> None:
    live = _change(company.crm, "Угоди", "Менеджер", required=False)
    (drift,) = find_drift(company.crm, live)
    assert (drift.field, drift.breaks) == ("Менеджер", False)


@pytest.mark.parametrize("changes", [{"type": "text"}, {"to": "Контакти"}])
def test_a_field_that_is_there_is_never_replaced(
    company: Company, changes: dict[str, object]
) -> None:
    live = _change(company.crm, "Угоди", "Компанія", **changes)
    assert setup_steps(company.crm, live) == ()
