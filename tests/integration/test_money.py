from datetime import datetime

import pytest

from officeit.core.deals import plan_id
from tests.integration.conftest import Lab

SEDANS = "Три седани з Гданська"  # invoice АЛ-1041, 186 000, due in 4 days
TRUCK = "Автовоз на березень"  # invoice АЛ-1042, 94 500, 6 days overdue
VANS = "Підбір п'яти фургонів"  # invoice АЛ-1043, 47 000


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


def test_every_invoice_is_expected_and_an_overdue_one_stays_in_the_future(lab: Lab) -> None:
    assert _planned(lab) == {
        SEDANS: (186000, "25.12"),
        VANS: (47000, "23.12"),
        TRUCK: (94500, "22.12"),  # due on the 15th; dated tomorrow, or it would count as paid
    }
    operation = lab.world.finmap.planned()[plan_id(lab.record_id("deals", TRUCK), 1)]
    assert operation.comment == "Рахунок АЛ-1042 до 15.12.2026, Вектор Авто: Автовоз на березень"
    assert operation.category == "Перевезення"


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
    first = plan_id(lab.record_id("deals", SEDANS), 1)
    operation_id = lab.world.finmap.confirm(first, amount=150000)
    lab.work()
    assert operation_id in lab.world.finmap.operations, "money received must not be deleted"
    assert lab.deal(SEDANS)["paid"] == 150000
    planned = _planned(lab)
    assert planned[f"{SEDANS} (2)"][0] == 36000
    assert SEDANS not in planned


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
    assert _open_tasks(lab) == [
        "Оплату 94500.00 грн за угодою «Автовоз на березень» видалено у Finmap: "
        "перевірте стадію угоди"
    ]


def test_a_lost_webhook_is_made_up_for_at_night(lab: Lab) -> None:
    hook, lab.world.finmap.hook = lab.world.finmap.hook, lambda system, body: None
    lab.world.finmap.receive(94500, "Рахунок АЛ-1042")
    lab.world.finmap.hook = hook
    lab.work()
    assert lab.deal(TRUCK)["stage"] == "Рахунок виставлено"
    assert lab.office.money.reconcile(lab.office.today) == 1
    assert lab.deal(TRUCK)["stage"] == "Оплачено"
    assert lab.office.money.reconcile(lab.office.today) == 0


def test_a_long_list_of_payments_is_read_to_the_end(lab: Lab) -> None:
    lab.world.finmap.hook = lambda system, body: None
    for number in range(150):
        lab.world.finmap.receive(10 + number, f"Різне {number}")
    lab.office.money.reconcile(lab.office.today)
    assert len(lab.office.money.unmatched()) == 150


def test_finmap_asking_to_slow_down_is_obeyed(lab: Lab) -> None:
    lab.world.finmap.throttle = 2
    lab.world.finmap.receive(94500, "Рахунок АЛ-1042")
    lab.work()
    assert lab.deal(TRUCK)["stage"] == "Оплачено"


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
