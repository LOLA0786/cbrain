"""From the office's list of bills to a payment at the bank, and to the owner's yes when
a bill looks like an earlier one.

PrivateVault (secure profile), the book and the sidecar are processes of their own. The
phone is a key here, and a real page in tests/test_payments_browser.py. The numbers are
those of the attacks in PrivateVault's ADR 0082.
"""

from __future__ import annotations

import csv
import json
import time
import urllib.error
import urllib.request

import pytest

pytest.importorskip("agent_dna.bills.gate")
from bills_world import VERMA, BillsWorld, row  # noqa: E402
from payments_world import (  # noqa: E402
    ACCOUNTS,
    ASK_BILLS,
    BILLS,
    CFO,
    OWNER,
    READ,
    Account,
)

from cbrain.desk import register  # noqa: E402
from cbrain.desk.people import DeskError  # noqa: E402
from cbrain.execution.approval import QuestionState  # noqa: E402
from cbrain.payments.bills import COLUMNS  # noqa: E402
from cbrain.payments.cli import main  # noqa: E402


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        world = BillsWorld(tmp_path_factory.mktemp("bills"))
        for name, value in world.environment.items():
            patch.setenv(name, value)
        with world.privatevault(), world.book(), world.sidecar():
            yield world
        world.tally.shutdown()
        world.bank.shutdown()


@pytest.fixture()
def world(running):
    running.forget()
    return running


def waiting(world):
    return world.approvals.questions(QuestionState.WAITING)


def paid(world) -> list[str]:
    return [one["bill"] for one in world.bank.held]


def refused(result) -> bool:
    return (result.status.value, result.reason) == (
        "BLOCKED",
        "privatevault_block:bill",
    )


def test_a_bill_is_paid_exactly_and_once(world, capsys):
    assert world.bills(row("BILL-1", "INV-4821"), row("BILL-2", "V/7", "500")) == 0
    out = capsys.readouterr().out
    assert (
        "bills.csv: 2 new, 0 corrected, 0 as before" in out and "No bill waits" in out
    )
    assert refused(world.pay("BILL-1", 45_000_01))
    assert refused(world.pay("BILL-1", to=VERMA))
    assert refused(world.pay("bill-1"))
    done = world.pay("BILL-1")
    assert done.status.value == "EXECUTED", done.reason
    assert refused(world.pay("BILL-1"))
    # A corrected bill is still the same bill, and it was paid.
    assert world.bills(row("BILL-1", "INV-4821", "44000")) == 0
    assert refused(world.pay("BILL-1", 44_000_00))
    assert world.pay("BILL-2", 500_00).status.value == "EXECUTED"
    assert paid(world) == ["BILL-1", "BILL-2"]


@pytest.mark.parametrize(
    "second",
    [
        row("BILL-2", "inv 04821"),  # attack 17
        row("BILL-2", "INV-4821", vendor="Gupta & Sons"),  # attack 18
    ],
)
def test_one_invoice_in_the_books_twice_waits_for_the_owner(world, capsys, second):
    assert world.bills(row("BILL-1", "INV-4821"), second) == 1
    out = capsys.readouterr().out
    assert "LOOKS LIKE BILL-1: Gupta Traders, INV-4821 of 26-12-2026" in out
    assert "the approver is asked" in out and "STOP. 1 bills cannot be paid." in out
    assert world.pay("BILL-1").status.value == "EXECUTED"
    assert refused(world.pay("BILL-2"))

    (question,) = waiting(world)
    shown = world.desk_here.wording.presentation(question, "en")
    assert shown["ask"].endswith(" looks like an earlier bill. Are both to be paid?")
    signed = {name: text for name, _, text in shown["signed"]}
    assert signed["looks_like"].startswith("BILL-1: Gupta Traders, INV-4821 of ")
    assert signed["this_bill"].startswith("BILL-2: ")
    assert signed["to_pay_paise"] == "₹45,000"
    assert world.command("bills") == 1 and len(waiting(world)) == 1
    assert world.answer(ACCOUNTS, question.intent.request_id) == "APPROVED"
    (result,) = world.carry_out()
    assert result.status.value == "EXECUTED", result.reason
    assert world.command("bills") == 0
    assert world.pay("BILL-2").status.value == "EXECUTED"
    assert paid(world) == ["BILL-1", "BILL-2"]


def test_one_invoice_in_two_companies_of_one_owner_waits(world, capsys):
    """Each office enters it in its own company, and neither sees the other's books."""
    other_office = world.payments_config | {"firm": "exports"}
    other_office.pop("plant", None)
    world.write("payments-exports.json", other_office)
    listed = world.folder / "exports.csv"
    rows = [",".join(COLUMNS), row("EX-1", "INV-4821"), ""]
    listed.write_text("\n".join(rows), encoding="utf-8")
    config = str(world.folder / "payments-exports.json")
    assert main(["bills", config, str(listed)]) == 0
    assert world.pay("EX-1").status.value == "EXECUTED"

    capsys.readouterr()
    assert world.bills(row("BILL-1", "inv 04821")) == 1
    assert ", in the books of exports" in capsys.readouterr().out
    assert refused(world.pay("BILL-1"))
    (question,) = waiting(world)
    shown = world.desk_here.wording.presentation(question, "en")
    signed = {name: text for name, _, text in shown["signed"]}
    assert signed["looks_like"].startswith("EX-1: Gupta Traders, INV-4821 of ")
    assert signed["looks_like"].endswith(", in the books of exports")
    assert signed["firm"] == "steel"
    # The other office has nothing to answer.
    assert main(["bills", config]) == 0
    assert world.answer(ACCOUNTS, question.intent.request_id) == "APPROVED"
    assert [one.status.value for one in world.carry_out()] == ["EXECUTED"]
    assert world.pay("BILL-1").status.value == "EXECUTED"
    assert paid(world) == ["EX-1", "BILL-1"]


def test_the_auditor_sees_which_bill_it_was(world, tmp_path):
    world.bills(row("BILL-1", "INV-1"), row("BILL-2", "INV-1"))
    (question,) = waiting(world)
    world.answer(CFO, question.intent.request_id)
    world.carry_out()
    desk, out = world.desk_here, tmp_path / "december"
    register.export(desk.people, world.approvals, out, since=0, until=time.time() + 1)
    assert register.verify(out)[0] == 1
    with open(out / "register.csv", encoding="utf-8-sig", newline="") as table:
        (line,) = csv.DictReader(table)
    assert line["question"].startswith("BILL-2 of Gupta Traders looks like")
    assert (line["to_be_paid"], line["person"]) == ("₹45,000", "Ravi Iyer")
    assert (line["answer"], line["result"]) == ("YES", "done")


def test_a_no_holds_until_the_office_closes_the_bill(world, capsys):
    world.bills(row("BILL-1", "INV-1"), row("BILL-2", "INV-1"))
    (question,) = waiting(world)
    world.answer(OWNER, question.intent.request_id, "DENY")
    assert world.command("bills") == 1
    assert "the approver said NO" in capsys.readouterr().out
    assert waiting(world) == [] and refused(world.pay("BILL-2"))
    assert world.command("bills", "--ask-again") == 1
    assert "the approver is asked" in capsys.readouterr().out
    assert len(waiting(world)) == 1
    closed = row("BILL-2", "INV-1", closed="the same as BILL-1")
    assert world.bills(closed) == 0
    assert refused(world.pay("BILL-2"))
    assert world.pay("BILL-1").status.value == "EXECUTED"


def test_the_amount_says_who_is_asked(world):
    large = "20000000"
    world.bills(row("BILL-1", "INV-1", large), row("BILL-2", "INV-1", large))
    (question,) = waiting(world)
    assert question.intent.capability == "payments.two_bills.steel.step3"
    number = question.intent.request_id
    with pytest.raises(DeskError, match="somebody else"):
        world.answer(ACCOUNTS, number)
    assert world.answer(CFO, number) == "WAITING"
    assert world.carry_out() == [] and refused(world.pay("BILL-2", 2 * 10**9))
    assert world.answer(OWNER, number) == "APPROVED"
    world.carry_out()
    assert world.pay("BILL-2", 2 * 10**9).status.value == "EXECUTED"


def test_two_instalments_and_a_third_that_is_too_much(world, capsys):
    """Attack 16."""
    first = row("BILL-1", "INV-1", "60000", whole="100000")
    second = row("BILL-2", "INV-1", "40000", whole="100000")
    assert world.bills(first, second) == 0
    assert world.pay("BILL-1", 60_000_00).status.value == "EXECUTED"
    assert world.pay("BILL-2", 40_000_00).status.value == "EXECUTED"
    assert world.bills(row("BILL-3", "INV-1", "10", whole="100000")) == 2
    assert "the instalments of INV-1 come to ₹1,00,010" in capsys.readouterr().err
    assert refused(world.pay("BILL-3", 10_00))
    assert paid(world) == ["BILL-1", "BILL-2"]


@pytest.mark.parametrize("name", ["looks_like", "this_bill", "to_pay_paise"])
def test_an_office_that_was_taken_over_cannot_hide_what_it_looks_like(world, name):
    """It shows the owner another bill, and gets a yes for that. The book does not take
    it."""
    world.bills(row("BILL-1", "INV-1"), row("BILL-2", "INV-1"))
    (question,) = waiting(world)
    gateway = world.gateway()
    lie = {"looks_like": "nothing", "this_bill": "BILL-2: harmless", "to_pay_paise": 1}
    intent = gateway.intent(
        question.intent.capability,
        f"lied-{name}",
        arguments=question.intent.arguments | {name: lie[name]},
    )
    gateway.runtime.execute(intent, pytest.fail)
    world.answer(OWNER, intent.request_id)
    (result,) = world.carry_out()
    assert result.reason == "target_answered:409"
    assert refused(world.pay("BILL-2"))


def test_a_bill_that_changed_after_the_yes_is_asked_again(world):
    world.bills(row("BILL-1", "INV-1"), row("BILL-2", "INV-1", "100"))
    (question,) = waiting(world)
    world.answer(OWNER, question.intent.request_id)
    world.bills(row("BILL-2", "INV-1", "90000"))
    assert refused(world.pay("BILL-2", 90_000_00))
    assert [q.intent.arguments["to_pay_paise"] for q in waiting(world)] == [90_000_00]


def test_nobody_but_the_office_writes_a_bill(world):
    """Attack 21. The agent has PrivateVault's key, the check's token reads, and
    PrivateVault's asks."""
    listed = {"by": "agent", "bills": []}
    for token in (world.settings.api_keys[world.agent], READ, ASK_BILLS, ""):
        request = urllib.request.Request(
            f"https://localhost:{world.ports['book']}/v1/firms/steel/bills",
            data=json.dumps(listed).encode(),
            headers={"Authorization": f"Bearer {token}"},
            method="PUT",
        )
        with pytest.raises(urllib.error.HTTPError) as answer:
            urllib.request.urlopen(request, context=world.certificates.client(None))
        answer.value.close()
        assert answer.value.code == 401
    assert refused(world.pay("BILL-1"))


def test_the_office_cannot_say_by_itself_that_they_are_two(world):
    world.bills(row("BILL-1", "INV-1"), row("BILL-2", "INV-1"))
    (question,) = waiting(world)
    request = urllib.request.Request(
        f"https://localhost:{world.ports['book']}/v1/two-bills",
        data=json.dumps(question.intent.arguments).encode(),
        headers={"Authorization": f"Bearer {BILLS}"},
    )
    with pytest.raises(urllib.error.HTTPError) as answer:
        urllib.request.urlopen(request, context=world.certificates.client(None))
    answer.value.close()
    assert answer.value.code == 401 and refused(world.pay("BILL-2"))


def test_the_button_stops_the_agent_too(world, capsys):
    world.bills(row("BILL-1", "INV-1"), row("BILL-2", "INV-1"))
    world.stop(CFO)
    assert refused(world.pay("BILL-1"))
    assert world.command("bills") == 1
    assert "EVERYTHING IS STOPPED, by Ravi Iyer" in capsys.readouterr().out
    assert paid(world) == []


def test_what_the_office_should_look_at_is_said(world, capsys):
    stranger = Account("SBIN0004321", VERMA.number.lstrip("0"))
    assert world.bills(row("BILL-1", "A/1"), row("BILL-2", "A/2", to=stranger)) == 0
    assert "BILL-2: SBIN0004321 / 405060708 is no account" in capsys.readouterr().out
    assert world.bills(row("BILL-3", "A/3")) == 0
    out = capsys.readouterr().out
    assert "LOOK AT IT: BILL-3: the same amount to the same account as BILL-1" in out


def test_a_list_that_cannot_be_written_changes_nothing(world, monkeypatch, capsys):
    assert world.bills(row("BILL 1", "INV-1")) == 2
    assert "no bill ID" in capsys.readouterr().err
    config = {k: v for k, v in world.payments_config.items() if k != "bills"}
    world.write("payments-without.json", config)
    assert main(["bills", str(world.folder / "payments-without.json")]) == 2
    assert "bills is not in the configuration" in capsys.readouterr().err
    monkeypatch.setenv("VENDOR_BOOK_BILLS_TOKEN", READ)
    assert world.bills(row("BILL-1", "INV-1")) == 2
    assert "the book took no bill: 401" in capsys.readouterr().err
    monkeypatch.delenv("VENDOR_BOOK_BILLS_TOKEN")
    assert world.command("bills") == 2
    assert "VENDOR_BOOK_BILLS_TOKEN is not set" in capsys.readouterr().err
