from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given
from hypothesis import strategies as st

from officeit.core.access import Account, Action, Actual, System, heir, make_plan
from officeit.core.calls import Call, Direction, call_log
from officeit.core.company import Company
from officeit.core.crm import setup_guide
from officeit.core.deals import Deal, Payment, deal_of_plan, match_payment, plan_id
from officeit.core.hours import Schedule
from officeit.core.phones import pretty, to_e164
from officeit.core.records import day, money, texts
from tests.conftest import TODAY

KYIV = ZoneInfo("Europe/Kyiv")


@pytest.mark.parametrize(
    ("raw", "number"),
    [
        ("+380 (67) 123-45-67", "+380671234567"),
        ("067 123 45 67", "+380671234567"),
        ("80671234567", "+380671234567"),
        ("380671234567", "+380671234567"),
        ("00380671234567", "+380671234567"),
        ("+48 22 123 45 67", "+48221234567"),
        ("+38067123456", None),  # a digit short
        ("+3806712345678", None),
        ("202", None),
        ("anonymous", None),
        ("٠٦٧١٢٣٤٥٦٧", None),  # digits, but not ones a phone can dial
        ("", None),
    ],
)
def test_phone_numbers(raw: str, number: str | None) -> None:
    assert to_e164(raw) == number


@given(st.from_regex(r"\+380[3-9][0-9]{8}", fullmatch=True))
def test_every_way_of_writing_a_number_means_the_same(number: str) -> None:
    local = number.removeprefix("+38")
    spellings = [number, local, number[1:], f"00{number[1:]}", pretty(number), f"8{local}"]
    assert {to_e164(spelling) for spelling in spellings} == {number}


@given(st.text(max_size=20))
def test_reading_a_number_twice_changes_nothing(raw: str) -> None:
    number = to_e164(raw)
    assert number is None or to_e164(number) == number


SCHEDULE = Schedule(
    days=("mon", "tue", "wed", "thu", "fri"),
    opens=time(9),
    closes=time(18),
    closed_dates=(date(2026, 12, 25),),
    zone=KYIV,
)


@pytest.mark.parametrize(
    ("moment", "minutes", "due"),
    [
        ("2026-12-21 10:00", 15, "2026-12-21 10:15"),
        ("2026-12-21 07:00", 15, "2026-12-21 09:15"),
        ("2026-12-21 17:50", 15, "2026-12-22 09:05"),  # ten minutes today, five tomorrow
        ("2026-12-21 17:45", 15, "2026-12-21 18:00"),
        ("2026-12-24 20:00", 15, "2026-12-28 09:15"),  # Friday is a holiday, then a weekend
        ("2026-12-21 10:00", 600, "2026-12-22 11:00"),
        ("2027-03-26 17:50", 15, "2027-03-29 09:05"),  # the clocks change on the Sunday
    ],
)
def test_working_minutes(moment: str, minutes: int, due: str) -> None:
    start = datetime.fromisoformat(moment).replace(tzinfo=KYIV)
    expected = datetime.fromisoformat(due).replace(tzinfo=KYIV)
    assert SCHEDULE.add_working_minutes(start.astimezone(UTC), minutes) == expected


@given(
    st.integers(0, 2 * 365 * 24 * 60).map(
        lambda m: datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=m)
    ),
    st.integers(1, 2000),
)
def test_a_deadline_is_always_in_office_time(moment: datetime, minutes: int) -> None:
    due = SCHEDULE.add_working_minutes(moment, minutes)
    assert due >= moment + timedelta(minutes=minutes)
    assert SCHEDULE.is_open(due) or due.astimezone(KYIV).time() == time(18)


@pytest.mark.parametrize(
    ("moment", "is_open"),
    [
        ("2026-12-21 08:59", False),
        ("2026-12-21 09:00", True),
        ("2026-12-21 17:59", True),
        ("2026-12-21 18:00", False),
        ("2026-12-25 12:00", False),  # a holiday
        ("2026-12-26 12:00", False),  # a Saturday
    ],
)
def test_opening_hours(moment: str, is_open: bool) -> None:
    assert SCHEDULE.is_open(datetime.fromisoformat(moment).replace(tzinfo=KYIV)) is is_open


def test_an_office_that_never_opens_is_an_error() -> None:
    with pytest.raises(ValueError, match="closed for 60 days"):
        replace(SCHEDULE, days=()).add_working_minutes(datetime.now(UTC), 1)


@pytest.mark.parametrize(
    ("value", "amount"),
    [(1500, "1500.00"), (0.1, "0.10"), ("12 500,50", "12500.50"), ("1\u00a0000", "1000.00"),
     (None, None), ("", None), ("домовимось", None), ([1, 2], None), ("NaN", None)],
)  # fmt: skip
def test_amounts(value: object, amount: str | None) -> None:
    assert money(value) == (None if amount is None else Decimal(amount))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-25", date(2026, 12, 25)),
        ("2026-12-24T22:00:00.000Z", date(2026, 12, 25)),  # midnight in Kyiv
        ("25.12.2026", None),
        (None, None),
    ],
)
def test_dates(value: str | None, expected: date | None) -> None:
    assert day(value, KYIV) == expected


def test_a_field_with_several_values() -> None:
    assert texts(["a", None, " ", 5]) == ("a", "5")


def test_the_plan_is_empty_once_it_has_been_carried_out(company: Company) -> None:
    """Whatever the starting point, carrying out the plan leaves nothing to do."""
    start = Actual(
        accounts={
            "dmytro.lysenko": Account("dmytro.lysenko", True, "/Продажі", frozenset({"sales"})),
            "taras.melnyk": Account("taras.melnyk", False, "/", frozenset({"logistics"})),
        },
        extensions={"204": "dmytro.lysenko", "202": "iryna.savchuk"},
        grants={("dmytro.lysenko", System.NETHUNT): "Менеджер",
                ("roman.polishchuk", System.FINMAP): "Власник"},
        clients={"dmytro.lysenko": 3},
    )  # fmt: skip
    plan = make_plan(company, start, TODAY)
    assert plan
    assert make_plan(company, _after(company, start, plan), TODAY) == ()


def _after(company: Company, actual: Actual, plan: object) -> Actual:
    accounts = {login: account for login, account in actual.accounts.items()}
    extensions, grants = dict(actual.extensions), dict(actual.grants)
    clients = dict(actual.clients)
    for step in plan:  # type: ignore[attr-defined]
        account = accounts.get(step.login, Account(step.login, True, step.target))
        match step.action:
            case Action.CREATE_ACCOUNT:
                accounts[step.login] = account
            case Action.SUSPEND_ACCOUNT:
                accounts[step.login] = replace(account, active=False)
            case Action.REACTIVATE_ACCOUNT:
                accounts[step.login] = replace(account, active=True)
            case Action.MOVE_ACCOUNT:
                accounts[step.login] = replace(account, org_unit=step.target)
            case Action.ADD_TO_GROUP:
                accounts[step.login] = replace(account, groups=account.groups | {step.target})
            case Action.REMOVE_FROM_GROUP:
                accounts[step.login] = replace(account, groups=account.groups - {step.target})
            case Action.REMOVE_EXTENSION if extensions.get(step.target) == step.login:
                del extensions[step.target]
            case Action.ADD_EXTENSION:
                extensions[step.target] = step.login
            case Action.HAND_OVER:
                clients[step.target] = clients.pop(step.login)
            case Action.GRANT:
                grants[step.login, step.system] = step.target
            case Action.REVOKE:
                del grants[step.login, step.system]
            case _:
                pass
    return Actual(accounts, extensions, grants, clients)


def test_access_is_closed_before_any_is_opened(company: Company) -> None:
    accounts = {"dmytro.lysenko": Account("dmytro.lysenko", True, "/Продажі")}
    actions = [step.action for step in make_plan(company, Actual(accounts=accounts), TODAY)]
    assert actions[0] is Action.SUSPEND_ACCOUNT
    assert actions == sorted(actions, key=list(Action).index)


def test_nobody_gets_access_before_their_first_day(company: Company) -> None:
    friday = date(2026, 12, 18)
    plan = make_plan(company, Actual(), friday)
    assert not [step for step in plan if step.login == "maksym.rudenko"]
    assert [step for step in plan if step.login == "dmytro.lysenko"], "it is Dmytro's last day"


def test_clients_go_to_the_nearest_manager_still_here(company: Company) -> None:
    leaver = company.person("dmytro.lysenko")
    assert heir(company, leaver, TODAY) == company.person("olena.kovalchuk")
    without_olena = company.model_copy(
        update={
            "people": tuple(
                person.model_copy(update={"end": date(2026, 12, 1)})
                if person.login == "olena.kovalchuk"
                else person
                for person in company.people
            )
        }
    )
    assert heir(without_olena, leaver, TODAY) == company.person("ihor.bondarenko")


def _deal(
    number: str, invoice: str, amount: str, company: str = "Автодім", paid: str = "0"
) -> Deal:
    return Deal(
        id=number, title=f"Угода {number}", company=company, service="Доставка авто",
        stage="Рахунок виставлено", manager="", invoice=invoice, due_on=None,
        amount=Decimal(amount), paid=Decimal(paid),
    )  # fmt: skip


DEALS = [
    _deal("a", "АЛ-1042", "50000.00"),
    _deal("b", "АЛ-1043", "12000.00", "Вектор Авто"),
    _deal("c", "АЛ-0044", "12000.00", "Поліс"),
    _deal("d", "АЛ-1045", "700.00", paid="700.00"),
]


@pytest.mark.parametrize(
    ("comment", "amount", "deal"),
    [
        ("Оплата зг. рахунку-фактури № АЛ-1042 від 12.12.2026, без ПДВ", "50000", "a"),
        ("оплата рах.1043", "5000", "b"),
        ("Invoice AL-1043", "5000", "b"),
        ("сплата за рахунком №44", "12000", "c"),
        ("ТОВ Поліс, за послуги", "12000", "c"),
        ("за послуги", "12000", None),  # two deals have this amount
        ("Полісся, за послуги", "12000", None),  # not the same company
        ("рахунок 1042 та рахунок 1043", "62000", None),
        ("рахунок 1045", "700", None),  # paid already
        ("договір від 10.42.2026", "1", None),
        ("", "1", None),
    ],
)
def test_matching_payments(comment: str, amount: str, deal: str | None) -> None:
    payment = Payment("p", Decimal(amount).quantize(Decimal("0.01")), TODAY, comment)
    match = match_payment(payment, DEALS)
    assert (match.deal.id if match.deal else None) == deal
    assert match.reason


def test_a_plan_remembers_its_deal() -> None:
    assert deal_of_plan(plan_id("5dbc-10f2", 2)) == "5dbc-10f2"
    assert deal_of_plan("ee397c1e-7cc3-4094-beda-d94ef72a86eb") is None


NOON = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def _call(**changes: object) -> Call:
    base = Call("pbx", "1.1", Direction.IN, "+380671234567", NOON, NOON + timedelta(seconds=45))
    return replace(base, **changes)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("call", "text"),
    [
        (_call(answered=NOON + timedelta(seconds=5), extension="202"),
         "Вхідний дзвінок, 40 с. На зв'язку: Тарас (202). [pbx 1.1]"),
        (_call(), "Пропущений дзвінок, клієнт чекав 45 с. Напрям: Продажі. [pbx 1.1]"),
        (_call(during_hours=False), "Дзвінок у неробочий час. Напрям: Продажі. [pbx 1.1]"),
        (_call(direction=Direction.OUT, extension="202"),
         "Вихідний дзвінок, клієнт не відповів. На зв'язку: Тарас (202). [pbx 1.1]"),
    ],
)  # fmt: skip
def test_what_a_manager_reads_about_a_call(call: Call, text: str) -> None:
    who = "Тарас" if call.extension else None
    assert call_log(call, who=who, queue="Продажі") == text


@pytest.mark.parametrize(
    "changes",
    [{"started": NOON.replace(tzinfo=None)}, {"ended": NOON - timedelta(seconds=1)},
     {"answered": NOON - timedelta(seconds=1)}],
)  # fmt: skip
def test_a_call_that_cannot_be_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"call 1\.1"):
        _call(**changes)


def test_the_setup_guide_names_every_folder_field_and_role(company: Company) -> None:
    guide = setup_guide(company.crm)
    for folder in company.crm.folders.values():
        assert f"Папка «{folder.name}»" in guide
        assert all(f"| {field.name} | " in guide for field in folder.fields.values())
    assert all(f"| {role} | " in guide for role in company.crm.roles)
