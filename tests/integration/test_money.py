from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest

from officeit.core.deals import plan_id
from officeit.errors import NotFoundError, UnavailableError
from officeit.fakes.hooks import silent
from tests.integration.conftest import Lab

SEDANS = "Три седани з Гданська"  # invoice АЛ-1041, 186 000, due in 4 days
TRUCK = "Автовоз на березень"  # invoice АЛ-1042, 94 500, 6 days overdue
VANS = "Підбір п'яти фургонів"  # invoice АЛ-1043, 47 000
UNPAID = (
    "Угода «Автовоз на березень» позначена як оплачена, але бракує 94500.00 грн: "
    "перевірте оплату та стадію"
)


@pytest.fixture(autouse=True)
def expected(lab: Lab) -> None:
    """The morning's reconciliation has planned every invoiced deal."""
    lab.office.money.reconcile(lab.office.today)
    lab.work()


def _planned(lab: Lab) -> dict[str, tuple[float, str]]:
    """Planned incomes in Finmap: amount and day, by deal."""
    crm = lab.office.company.crm
    titles = {
        plan_id(record.id, part): f"{record.fields[crm.field('deals', 'title')]}"
        + ("" if part == 1 else f" ({part})")
        for record in lab.world.nethunt.records.values()
        for part in (1, 2, 3)
    }
    zone = lab.office.zone
    return {
        titles[key]: (item.amount, f"{datetime.fromtimestamp(item.date / 1000, zone):%d.%m}")
        for key, item in lab.world.finmap.planned().items()
    }


def _open_tasks(lab: Lab) -> list[str]:
    return [task.title for task in lab.office.store.access.tasks()]


def _confirm(lab: Lab, title: str, amount: float | None = None) -> str:
    """The accountant marks the planned income of a deal as received."""
    return lab.world.finmap.confirm(plan_id(lab.record_id("deals", title), 1), amount)


@contextmanager
def _webhooks_lost(lab: Lab) -> Iterator[None]:
    hook, lab.world.finmap.hook = lab.world.finmap.hook, silent
    yield
    lab.world.finmap.hook = hook
    lab.clock.forward(minutes=1)


def test_every_invoice_is_expected_and_an_overdue_one_stays_in_the_future(lab: Lab) -> None:
    assert _planned(lab) == {
        SEDANS: (186000, "25.12"),
        VANS: (47000, "24.12"),  # due on the 23rd
        TRUCK: (94500, "24.12"),  # due on the 15th, and that would count as paid
    }
    operation = lab.world.finmap.planned()[plan_id(lab.record_id("deals", TRUCK), 1)]
    assert operation.comment == "Рахунок АЛ-1042 до 15.12.2026, Вектор Авто: Автовоз на березень"
    assert operation.category == "Перевезення"


def test_the_day_of_a_plan_never_comes(lab: Lab) -> None:
    """Nobody says whether Finmap takes a plan for money on its day, so it is moved on before."""
    for machine_is_on in (True, True, False, True, True):
        lab.clock.forward(days=1)
        first = min(day for _, day in _planned(lab).values())
        assert first > f"{lab.office.today:%d.%m}"
        if machine_is_on:
            lab.office.work_once()
    assert len(_planned(lab)) == 3


def test_a_morning_with_many_invoices_keeps_to_finmaps_limits(lab: Lab) -> None:
    crm = lab.office.company.crm
    for number in range(40):
        invoice = {
            "title": f"Рейс {number}",
            "company": "Гараж 12",
            "service": "Доставка авто",
            "stage": "Рахунок виставлено",
            "amount": 1000 + number,
            "invoice": f"АЛ-2{number:03}",
            "due_on": "2026-12-10",
        }
        fields = {crm.field("deals", key): value for key, value in invoice.items()}
        lab.world.nethunt.add("deals", fields)
    for morning in ("25.12", "26.12"):  # the first plans them, and the second moves them on
        lab.clock.forward(days=1)
        lab.office.work_once()
        assert [day for _, day in _planned(lab).values()] == [morning] * 43
    assert max(lab.clock.slept) == 5


def test_the_plan_follows_the_deal(lab: Lab) -> None:
    lab.edit_deal(SEDANS, amount=190000, due_on="2026-12-30")
    lab.work()
    assert _planned(lab)[SEDANS] == (190000, "30.12")
    lab.edit_deal(SEDANS, stage="Скасовано")
    lab.work()
    assert SEDANS not in _planned(lab)


def test_money_from_the_bank_closes_the_deal_and_is_not_expected_twice(lab: Lab) -> None:
    lab.world.finmap.receive(94500, "Оплата зг. рах. № АЛ-1042 від 01.12.2026, без ПДВ")
    lab.work()
    deal = lab.deal(TRUCK)
    assert (deal["stage"], deal["paid"], deal["paid_on"]) == ("Оплачено", 94500, "2026-12-21")
    assert TRUCK not in _planned(lab)


def test_part_of_the_money_leaves_the_rest_expected(lab: Lab) -> None:
    lab.world.finmap.receive(100000, "Рахунок-фактура АЛ-1041, перша частина")
    lab.work()
    deal = lab.deal(SEDANS)
    assert (deal["stage"], deal["paid"]) == ("Рахунок виставлено", 100000)
    assert _planned(lab)[SEDANS][0] == 86000
    lab.world.finmap.receive(86000, "Доплата за рахунком 1041")
    lab.work()
    assert lab.deal(SEDANS)["stage"] == "Оплачено"
    assert SEDANS not in _planned(lab)


def test_a_plan_the_accountant_confirms_in_part_is_kept_and_the_rest_planned_anew(lab: Lab) -> None:
    operation_id = _confirm(lab, SEDANS, amount=150000)
    lab.work()
    assert operation_id in lab.world.finmap.operations, "money received must not be deleted"
    assert lab.deal(SEDANS)["paid"] == 150000
    planned = _planned(lab)
    assert planned[f"{SEDANS} (2)"][0] == 36000
    assert SEDANS not in planned


def test_a_plan_the_accountant_confirms_in_full_closes_the_deal(lab: Lab) -> None:
    operation_id = _confirm(lab, SEDANS)
    lab.work()
    assert lab.world.finmap.operations[operation_id].amount == 186000
    assert (lab.deal(SEDANS)["stage"], lab.deal(SEDANS)["paid"]) == ("Оплачено", 186000)
    assert SEDANS not in _planned(lab)


@pytest.mark.parametrize(
    ("change", "stage", "still_expected"),
    [
        ({"stage": "Оплачено"}, "Оплачено", {}),
        ({"amount": 190000}, "Рахунок виставлено", {f"{SEDANS} (2)": 4000}),
        ({"due_on": "2026-12-30"}, "Оплачено", {}),
    ],
)
def test_money_received_is_never_changed_or_deleted_as_if_it_were_a_plan(
    lab: Lab, change: dict[str, object], stage: str, still_expected: dict[str, float]
) -> None:
    """The accountant confirms the income, Finmap's webhook is lost, and the manager edits the
    deal: the integration still believes that the income is only planned."""
    with _webhooks_lost(lab):
        operation_id = _confirm(lab, SEDANS)
    lab.edit_deal(SEDANS, **change)
    lab.work()
    assert lab.world.finmap.operations[operation_id].amount == 186000
    assert (lab.deal(SEDANS)["stage"], lab.deal(SEDANS)["paid"]) == (stage, 186000)
    expected = {title: amount for title, (amount, _) in _planned(lab).items() if SEDANS in title}
    assert expected == still_expected
    assert _open_tasks(lab) == []


@pytest.mark.parametrize("ending", ["cancelled", "deleted"])
def test_money_for_a_deal_that_is_gone_is_kept_and_asked_about(lab: Lab, ending: str) -> None:
    with _webhooks_lost(lab):
        operation_id = _confirm(lab, SEDANS)
    if ending == "cancelled":
        lab.edit_deal(SEDANS, stage="Скасовано")
        lab.work()
    else:
        record_id = lab.record_id("deals", SEDANS)
        del lab.world.nethunt.records[record_id]
        lab.office.money.deal_changed(record_id)
    assert operation_id in lab.world.finmap.operations
    (question,) = _open_tasks(lab)
    assert question.startswith("Оплата 186000.00 грн від 21.12.2026")


def test_the_rest_is_expected_once_after_a_confirmed_part_is_taken_back(lab: Lab) -> None:
    operation_id = _confirm(lab, SEDANS, amount=150000)
    lab.work()
    lab.world.finmap.remove(operation_id)
    lab.work()
    amounts = [amount for title, (amount, _) in _planned(lab).items() if title.startswith(SEDANS)]
    assert amounts == [186000]
    # Confirmed for a second time, the money is counted and nothing more is planned.
    (left,) = [key for key in lab.world.finmap.planned() if lab.record_id("deals", SEDANS) in key]
    lab.world.finmap.confirm(left)
    lab.work()
    assert (lab.deal(SEDANS)["stage"], lab.deal(SEDANS)["paid"]) == ("Оплачено", 186000)
    assert len(lab.world.finmap.planned()) == 2


def test_a_plan_deleted_by_hand_comes_back_when_the_deal_changes(lab: Lab) -> None:
    planned = lab.world.finmap.planned()[plan_id(lab.record_id("deals", SEDANS), 1)]
    lab.world.finmap.remove(planned.id)
    lab.work()
    assert SEDANS not in _planned(lab), "the accountant deleted it on purpose"
    lab.edit_deal(SEDANS, amount=190000)
    lab.work()
    assert _planned(lab)[SEDANS][0] == 190000


@pytest.mark.parametrize("confirmed", [False, True])
def test_a_database_that_lost_its_plans_does_no_harm(lab: Lab, confirmed: bool) -> None:
    """As after a restore from an older backup, or a write whose answer never came."""
    if confirmed:
        with _webhooks_lost(lab):
            _confirm(lab, SEDANS, amount=150000)
    lab.office.store.money._db.run("DELETE FROM plans")
    lab.edit_deal(SEDANS, amount=190000)
    lab.work()
    planned = {title: amount for title, (amount, _) in _planned(lab).items() if SEDANS in title}
    assert planned == ({f"{SEDANS} (2)": 40000} if confirmed else {SEDANS: 190000})
    assert lab.deal(SEDANS)["paid"] == (150000 if confirmed else None)


def test_a_payment_nobody_can_place_waits_for_a_person(lab: Lab) -> None:
    payment_id = lab.world.finmap.receive(47000, "За послуги")
    lab.work()
    lab.world.finmap.change(payment_id, 47000)  # a second webhook must not ask again
    lab.work()
    question = (
        "Оплата 47000.00 грн від 21.12.2026 «За послуги»: "
        "збігається лише сума: «Підбір п'яти фургонів»"
    )
    assert _open_tasks(lab) == [question]
    assert lab.world.messages == [question]
    assert lab.deal(VANS)["stage"] == "Рахунок виставлено"

    deal = lab.office.money.assign(payment_id, lab.record_id("deals", VANS), "larysa.shevchuk")
    assert deal.stage == "Оплачено"
    assert lab.deal(VANS)["stage"] == "Оплачено"
    assert _open_tasks(lab) == []


def test_a_question_answers_itself_when_the_deal_is_corrected(lab: Lab) -> None:
    lab.world.finmap.receive(5000, "Аванс за рахунком 2001")
    lab.work()
    assert len(_open_tasks(lab)) == 1
    lab.edit_deal(VANS, invoice="АЛ-2001")
    lab.work()
    assert lab.office.money.reconcile(lab.office.today) == 1
    assert lab.deal(VANS)["paid"] == 5000
    assert _open_tasks(lab) == []


def test_paying_the_same_invoice_twice_is_noticed(lab: Lab) -> None:
    for _ in range(2):
        lab.world.finmap.receive(94500, "Рахунок АЛ-1042")
        lab.work()
    assert lab.deal(TRUCK)["paid"] == 94500
    (question,) = _open_tasks(lab)
    assert "вже оплачено, можлива подвійна оплата" in question


def test_paying_too_much_is_noticed(lab: Lab) -> None:
    lab.world.finmap.receive(95000, "Рахунок АЛ-1042")
    lab.work()
    assert lab.deal(TRUCK)["stage"] == "Оплачено"
    assert _open_tasks(lab) == ["Переплата 500.00 грн за угодою «Автовоз на березень»"]


def test_a_payment_deleted_in_finmap_is_taken_back(lab: Lab) -> None:
    payment_id = lab.world.finmap.receive(94500, "Рахунок АЛ-1042")
    lab.work()
    lab.world.finmap.remove(payment_id)
    lab.work()
    assert lab.deal(TRUCK)["paid"] == 0
    assert _open_tasks(lab) == [UNPAID]
    # The money comes after all, and the question answers itself.
    lab.world.finmap.receive(94500, "Рахунок АЛ-1042")
    lab.work()
    assert lab.deal(TRUCK)["paid"] == 94500
    assert _open_tasks(lab) == []


def test_a_payment_is_moved_from_a_wrong_deal_to_the_right_one(lab: Lab) -> None:
    payment_id = lab.world.finmap.receive(47000, "За послуги")
    lab.work()
    lab.office.money.assign(payment_id, lab.record_id("deals", TRUCK), "larysa.shevchuk")
    assert (lab.deal(TRUCK)["paid"], _planned(lab)[TRUCK][0]) == (47000, 47500)
    lab.office.money.assign(payment_id, lab.record_id("deals", VANS), "larysa.shevchuk")
    assert (lab.deal(TRUCK)["paid"], _planned(lab)[TRUCK][0]) == (0, 94500)
    assert (lab.deal(VANS)["stage"], lab.deal(VANS)["paid"]) == ("Оплачено", 47000)
    assert _open_tasks(lab) == []


def test_a_deal_does_not_stay_paid_without_its_money(lab: Lab) -> None:
    payment_id = lab.world.finmap.receive(94500, "Рахунок АЛ-1042")
    lab.work()
    lab.office.money.assign(payment_id, lab.record_id("deals", SEDANS), "larysa.shevchuk")
    assert lab.deal(SEDANS)["paid"] == 94500
    assert _open_tasks(lab) == [UNPAID]


def test_a_payment_of_a_deleted_deal_can_still_change(lab: Lab) -> None:
    payment_id = lab.world.finmap.receive(94500, "Рахунок АЛ-1042")
    lab.work()
    record_id = lab.record_id("deals", TRUCK)
    del lab.world.nethunt.records[record_id]
    lab.office.money.deal_changed(record_id)
    lab.world.finmap.change(payment_id, 94000)
    lab.work()
    (question,) = _open_tasks(lab)
    assert question.startswith("Оплата 94000.00 грн")
    lab.world.finmap.remove(payment_id)
    lab.work()
    assert lab.office.money.unmatched() == []
    assert _open_tasks(lab) == [], "there is nothing left to ask about"


def test_a_payment_that_is_not_known_cannot_be_assigned(lab: Lab) -> None:
    with pytest.raises(NotFoundError, match="payment 77 is not known"):
        lab.office.money.assign("77", lab.record_id("deals", TRUCK), "larysa.shevchuk")


def test_an_income_nobody_can_explain_is_left_alone(lab: Lab) -> None:
    """Our id is taken in Finmap by money from long ago, and the database does not know it."""
    operation = lab.world.finmap.operations[_confirm(lab, SEDANS)]
    operation.date -= 3 * 365 * 24 * 3600 * 1000
    lab.world.finmap.list_delay = timedelta(0)
    lab.office.store.money._db.run("DELETE FROM plans")
    with pytest.raises(UnavailableError, match="neither as planned nor as received"):
        lab.office.money.deal_changed(lab.record_id("deals", SEDANS))
    assert operation.amount == 186000


def test_a_lost_webhook_is_made_up_for_by_the_daily_check(lab: Lab) -> None:
    with _webhooks_lost(lab):
        lab.world.finmap.receive(94500, "Рахунок АЛ-1042")
    lab.work()
    assert lab.deal(TRUCK)["stage"] == "Рахунок виставлено"
    assert lab.office.money.reconcile(lab.office.today) == 1
    assert lab.deal(TRUCK)["stage"] == "Оплачено"
    assert lab.office.money.reconcile(lab.office.today) == 0


def test_a_payment_arrives_without_any_webhook(lab: Lab) -> None:
    lab.office.work_once()
    with _webhooks_lost(lab):
        payment_id = lab.world.finmap.receive(94500, "Рахунок АЛ-1042")
    lab.office.work_once()
    assert lab.deal(TRUCK)["stage"] == "Рахунок виставлено", "one minute later"
    lab.clock.forward(minutes=4)
    lab.office.work_once()
    assert lab.deal(TRUCK)["stage"] == "Оплачено"
    with _webhooks_lost(lab):
        lab.world.finmap.operations[payment_id].amount = 90000  # the accountant corrects it
        lab.world.finmap.operations[payment_id].date -= 24 * 3600 * 1000
        lab.world.finmap.receive(1, "Кава")
    lab.clock.forward(minutes=5)
    lab.office.work_once()
    assert (lab.deal(TRUCK)["paid"], lab.deal(TRUCK)["paid_on"]) == (90000, "2026-12-20")


def test_a_finmap_that_is_down_does_not_stop_the_rest(
    lab: Lab, caplog: pytest.LogCaptureFixture
) -> None:
    lab.world.finmap.api_key = "another"
    lab.finish_call("+380670001101", talked_s=60, extension="202")
    lab.office.work_once()
    assert "Finmap was not asked about payments: Finmap: POST" in caplog.text
    assert len(lab.world.nethunt.call_logs) == 1


def test_finmap_may_be_left_to_its_webhook(lab: Lab, caplog: pytest.LogCaptureFixture) -> None:
    lab.world.finmap.api_key = "another"
    lab.office.settings.finmap_poll_min = 0
    lab.office.work_once()
    assert "Finmap was not asked" not in caplog.text


def test_the_daily_check_notices_what_was_deleted_or_moved(lab: Lab) -> None:
    finmap = lab.world.finmap
    deleted = finmap.receive(94500, "Рахунок АЛ-1042")
    moved = finmap.receive(186000, "Рахунок АЛ-1041")
    lab.work()
    with _webhooks_lost(lab):
        finmap.operations[moved].date -= 60 * 24 * 3600 * 1000  # the accountant corrects the day
        finmap.remove(deleted)
    assert lab.office.money.reconcile(lab.office.today) == 2
    assert lab.deal(TRUCK)["paid"] == 0
    assert lab.deal(SEDANS)["paid"] == 186000, "it is older now, and still there"
    assert lab.office.money.reconcile(lab.office.today) == 0


def test_a_long_list_of_payments_is_read_to_the_end(lab: Lab) -> None:
    with _webhooks_lost(lab):
        for number in range(150):
            lab.world.finmap.receive(10 + number, f"Різне {number}")
    lab.office.money.reconcile(lab.office.today)
    assert len(lab.office.money.unmatched()) == 150


def test_finmap_reports_a_payment_before_it_lists_it(lab: Lab) -> None:
    lab.world.finmap.receive(94500, "Рахунок АЛ-1042")
    lab.office.worker.run_due()
    assert lab.office.store.jobs.waiting() == 1, "nothing can be found yet"
    lab.clock.forward(seconds=15)
    lab.office.worker.run_due()
    assert lab.deal(TRUCK)["stage"] == "Оплачено"


@pytest.mark.parametrize(
    ("change", "expected"), [({"amount": 23000}, 23000), ({"stage": "Скасовано"}, None)]
)
def test_a_deal_that_changes_right_after_its_income_was_planned(
    lab: Lab, change: dict[str, object], expected: float | None
) -> None:
    """Finmap has the income and does not list it yet, as if it had been deleted by hand."""
    title = "Розмитнення електромобіля"
    lab.edit_deal(
        title, stage="Рахунок виставлено", amount=22000, invoice="АЛ-1050", due_on="2026-12-28"
    )
    lab.office.worker.run_due()
    lab.edit_deal(title, **change)
    lab.office.worker.run_due()
    lab.clock.forward(minutes=1)
    lab.work()
    assert _planned(lab).get(title, (None, ""))[0] == expected
    assert lab.world.messages == []


def test_a_plan_whose_answer_was_lost_is_found_again(lab: Lab) -> None:
    """The repeated request ends in "there is one already", which the list does not confirm yet."""
    title = "Розмитнення електромобіля"
    lab.world.finmap.lose_next_answer = True
    lab.edit_deal(
        title, stage="Рахунок виставлено", amount=22000, invoice="АЛ-1050", due_on="2026-12-28"
    )
    lab.office.worker.run_due()
    lab.clock.forward(minutes=1)
    lab.work()
    assert _planned(lab)[title] == (22000, "28.12")
    assert lab.world.messages == []


def test_a_manager_is_asked_once_for_what_the_deal_lacks(lab: Lab) -> None:
    title = "Розмитнення електромобіля"
    lab.edit_deal(title, stage="Рахунок виставлено")
    lab.work()
    lab.edit_deal(title, amount=22000)
    lab.work()
    comments = [str(item["text"]) for item in lab.world.nethunt.comments]
    assert comments == [
        "Рахунок виставлено, але для обліку оплати бракує: «Номер рахунку», «Оплатити до». "
        "Заповніть, будь ласка."
    ]
    lab.edit_deal(title, invoice="АЛ-1050", due_on="2026-12-28")
    lab.work()
    assert _planned(lab)[title] == (22000, "28.12")


def test_overdue_invoices_are_listed(lab: Lab) -> None:
    assert [deal.title for deal in lab.office.money.overdue(lab.office.today)] == [TRUCK]


def test_a_deal_deleted_in_the_crm_is_no_longer_expected(lab: Lab) -> None:
    record_id = lab.record_id("deals", SEDANS)
    del lab.world.nethunt.records[record_id]
    lab.office.money.deal_changed(record_id)
    assert SEDANS not in _planned(lab)
    assert len(lab.world.finmap.planned()) == 2
