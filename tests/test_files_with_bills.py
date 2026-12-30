"""A file for net banking and a payment by an API never pay one bill twice, and a file
that never went to the bank gives its bills back when somebody has signed that.

PrivateVault, the book, the sidecar and a stand-in bank are all running. PrivateVault's
ADR 0082, step 4.
"""

from __future__ import annotations

import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("agent_dna.bills.gate")
from bills_world import BillsWorld, row  # noqa: E402
from payments_world import ACCOUNTS, CFO, OWNER, STRANGE, payment_file  # noqa: E402

from cbrain.desk.people import DeskError  # noqa: E402
from cbrain.execution.approval import QuestionState  # noqa: E402
from cbrain.payments.bills import COLUMNS  # noqa: E402
from cbrain.payments.cli import main  # noqa: E402


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        world = BillsWorld(tmp_path_factory.mktemp("files"))
        for name, value in world.environment.items():
            patch.setenv(name, value)
        with world.privatevault(), world.book(), world.sidecar():
            yield world
        world.tally.shutdown()
        world.bank.shutdown()


@pytest.fixture()
def world(running, capsys):
    running.forget()
    rows = [row(f"BILL-{n}", f"INV-{n}", f"{n}000") for n in range(1, 5)]
    assert running.bills(*rows) == 0
    capsys.readouterr()
    return running


def check(world, *payments: tuple[str, str], name: str = "today.csv") -> int:
    return world.command("check", str(world.file(*payments, name=name)))


def ready(world) -> list[bytes]:
    return [path.read_bytes() for path in world.ready.iterdir() if path.is_file()]


def waiting(world):
    return world.approvals.questions(QuestionState.WAITING)


ONE, TWO, THREE = ("BILL-1", "1000"), ("BILL-2", "2000"), ("BILL-3", "3000")


# ------------------------------------------------------------------ once, by either way


def test_what_goes_by_file_is_not_paid_by_an_agent(world, capsys):
    assert check(world, ONE, TWO) == 0
    assert "2 bills, each paid with this file only" in capsys.readouterr().out
    assert ready(world) == [world.file(ONE, TWO).read_bytes()]
    for bill, amount in (ONE, TWO):
        refused = world.pay(bill, int(amount) * 100)
        assert refused.reason == "privatevault_block:bill"
    assert world.pay("BILL-3", 3000_00).status.value == "EXECUTED"
    # The same file once more is the same file.
    assert check(world, ONE, TWO) == 0
    assert [one["bill"] for one in world.bank.held] == ["BILL-3"]


def test_what_an_agent_has_paid_does_not_go_by_file(world, capsys):
    assert world.pay("BILL-1", 1000_00).status.value == "EXECUTED"
    assert check(world, ONE, TWO) == 1
    out = capsys.readouterr().out
    assert "BILL-1, ₹1,000: no permit for this bill. Another payment has it" in out
    assert "BILL-2" not in out and "STOP. Do not upload this file." in out
    assert ready(world) == []
    # BILL-2 was taken for a file, and goes with the next one.
    assert check(world, TWO) == 0 and len(ready(world)) == 1


def test_a_bill_goes_with_one_file(world, capsys):
    assert check(world, ONE, TWO) == 0
    assert check(world, TWO, THREE, name="again.csv") == 1
    out = capsys.readouterr().out
    assert "BILL-2, ₹2,000: it is in today.csv, let through on " in out
    assert len(ready(world)) == 1
    # Nothing was taken for a file that cannot go.
    assert world.pay("BILL-3", 3000_00).status.value == "EXECUTED"


@pytest.mark.parametrize(
    ("payment", "says"),
    [
        (("BILL-9", "1000"), "the bill book has no bill of this name"),
        (("BILL-1", "1000.01"), "another amount than in the bill book"),
        (("bill-1", "1000"), "the bill book has no bill of this name"),
    ],
)
def test_a_payment_that_is_not_its_bill_stops_the_file(world, capsys, payment, says):
    assert check(world, payment, TWO) == 1
    assert says in capsys.readouterr().out
    assert ready(world) == [] and check(world, TWO) == 0


def test_a_file_that_names_no_bill_is_not_read(world, capsys):
    assert check(world, ONE, ("", "2000"), ("rent", "5"), ("a b", "5")) == 2
    err = capsys.readouterr().err
    assert "line 3: '' is no bill ID" in err and "line 5: 'a b' is no bill ID" in err


def test_a_bill_twice_in_one_file(world, capsys):
    for amount in ("1000", "5"):
        assert check(world, ONE, ("BILL-1", amount)) == 1
        assert "TWICE: the same payment is on line 2" in capsys.readouterr().out
    # Two bills of one amount are two payments.
    world.bills(row("BILL-5", "INV-5", "1000"))
    assert check(world, ONE, ("BILL-5", "1000")) == 0


def test_a_bill_that_the_book_holds_does_not_go_by_file(world, capsys):
    world.bills(row("BILL-5", "inv 1", "5"))
    assert check(world, ("BILL-5", "5")) == 1
    assert "it looks like an earlier one" in capsys.readouterr().out


def test_an_account_that_nobody_knows_takes_no_bill(world):
    world.bills(row("BILL-5", "INV-5", "1000", to=STRANGE))
    path = world.folder / "strange.csv"
    path.write_text(payment_file(("Gupta Traders", STRANGE, "1000", "BILL-5")))
    assert world.command("check", str(path)) == 1
    assert world.pay("BILL-5", 1000_00, STRANGE).status.value == "EXECUTED"


def test_an_agent_and_a_file_at_the_same_moment(world):
    """Whoever comes first, one of them."""
    for n in range(8):
        world.forget()
        world.bills(row("BILL-1", "INV-1", "1000"))
        path = str(world.file(ONE))
        with ThreadPoolExecutor(2) as pool:
            file = pool.submit(world.command, "check", path)
            agent = pool.submit(world.pay, "BILL-1", 1000_00)
        paid = (file.result() == 0) + (agent.result().status.value == "EXECUTED")
        assert paid == len(ready(world)) + len(world.bank.held) <= 1, n


def test_two_files_at_the_same_moment(world):
    first, second = world.file(ONE, TWO), world.file(TWO, THREE, name="other.csv")
    with ThreadPoolExecutor(2) as pool:
        ends = list(pool.map(lambda f: world.command("check", str(f)), (first, second)))
    assert ends.count(0) == len(ready(world)) <= 1


def test_a_privatevault_from_yesterdays_backup_and_a_file(world, capsys):
    """It has forgotten that an agent has paid. The sidecar has not."""
    assert world.pay("BILL-1", 1000_00).status.value == "EXECUTED"
    with sqlite3.connect(world.folder / "privatevault.db") as db:
        db.execute("DELETE FROM bill_attempts")
    assert check(world, ONE) == 1 and ready(world) == []
    assert "BILL-1, ₹1,000: PrivateVault: CONTROL_FAILURE" in capsys.readouterr().out


def test_privatevault_may_hold_one_and_the_highest_step_answers(world, capsys):
    config = {k: v for k, v in world.payments_config.items() if k != "plant"}
    world.write("exports.json", config | {"firm": "exports"})
    exports = str(world.folder / "exports.json")

    def bill(amount: str) -> None:
        path = world.folder / "bills.csv"
        path.write_text(
            "\n".join([",".join(COLUMNS), row("EXP-1", "E/1", amount)]), "utf-8"
        )
        assert main(["bills", exports, str(path)]) == 0

    bill("10")
    file = str(world.file(("EXP-1", "10")))
    assert main(["check", exports, file]) == 1
    assert "PrivateVault holds it, and the approver" in capsys.readouterr().out
    (question,) = waiting(world)
    shown = world.desk_here.wording.presentation(question, "en")
    assert shown["ask"] == "Pay bill EXP-1 with a file for net banking?"
    world.answer(CFO, question.intent.request_id, "DENY")
    assert main(["check", exports, file]) == 1
    assert "the approver said NO" in capsys.readouterr().out and waiting(world) == []

    # The no was for the bill as it was.
    bill("9")
    file = str(world.file(("EXP-1", "9")))
    assert main(["check", exports, file]) == 1
    (question,) = waiting(world)
    for who in (CFO, OWNER):
        world.answer(who, question.intent.request_id)
    assert main(["check", exports, file, "--wait", "1"]) == 0
    assert len(ready(world)) == 1


# ------------------------------------------------------------ it was not paid after all


def test_a_file_that_was_never_uploaded_gives_its_bills_back(world, capsys):
    assert check(world, ONE, TWO) == 0
    file = str(world.file(ONE, TWO))
    assert world.command("not-paid", file) == 1
    out = capsys.readouterr().out
    assert "Not paid? all 2 payments of today.csv, let through on " in out
    assert "the approver is asked" in out
    # Before anybody is asked, the ready file is out of the way.
    assert ready(world) == [] and len(list((world.ready / "stopped").iterdir())) == 1

    (question,) = waiting(world)
    shown = world.desk_here.wording.presentation(question, "en")
    signed = {name: text for name, _, text in shown["signed"]}
    assert shown["ask"] == "Is it certain that this was not paid?"
    assert signed["what"].endswith(": ₹3,000") and "BILL-2" in signed["bills"]
    assert world.pay("BILL-1", 1000_00).status.value == "BLOCKED"
    assert world.answer(ACCOUNTS, question.intent.request_id) == "APPROVED"
    assert world.command("not-paid", file, "--wait", "1") == 0

    # The sidecar has it. PrivateVault gets it when its operator asks.
    assert world.pay("BILL-1", 1000_00).status.value == "BLOCKED"
    assert world.ask_the_sidecar("vendor-book") == 0
    assert capsys.readouterr().out.count("free (RECEIVER_NOT_EXECUTED)") == 2
    assert world.pay("BILL-1", 1000_00).status.value == "EXECUTED"
    assert check(world, TWO, THREE, name="tomorrow.csv") == 0
    assert world.command("not-paid", file) == 2
    assert "no bill has gone with this file" in capsys.readouterr().err


def test_only_that_file_is_taken_out_of_the_way(world):
    assert check(world, ONE) == 0
    assert check(world, TWO, name="other.csv") == 0
    assert world.command("not-paid", str(world.file(ONE))) == 1
    assert ready(world) == [world.file(TWO, name="other.csv").read_bytes()]


def test_one_bill_that_the_bank_sent_back(world, capsys):
    assert check(world, ONE, TWO) == 0
    assert world.command("not-paid", "--bill", "BILL-2") == 1
    assert "Not paid? BILL-2: Gupta Traders, INV-2 of 26-12-2026" in (
        capsys.readouterr().out
    )
    assert len(ready(world)) == 1  # the file was uploaded, and is where it was
    (question,) = waiting(world)
    world.answer(CFO, question.intent.request_id)
    assert world.command("not-paid", "--bill", "BILL-2", "--wait", "1") == 0
    assert world.ask_the_sidecar("vendor-book") == 1  # BILL-1 is on its way
    assert check(world, TWO, name="again.csv") == 0
    assert world.pay("BILL-1", 1000_00).status.value == "BLOCKED"


def test_a_corrected_bill_goes_again_only_after_a_signature(world, capsys):
    """The usual reason why a file is not uploaded."""
    assert check(world, ONE) == 0
    world.bills(row("BILL-1", "INV-1", "900"))
    assert check(world, ("BILL-1", "900"), name="right.csv") == 1
    assert "it was corrected, and as it was before it is in today.csv" in (
        capsys.readouterr().out
    )
    assert world.command("not-paid", str(world.file(ONE))) == 1
    world.answer(OWNER, waiting(world)[0].intent.request_id)
    world.carry_out()
    assert check(world, ("BILL-1", "900"), name="right.csv") == 1
    world.ask_the_sidecar("vendor-book")
    assert check(world, ("BILL-1", "900"), name="right.csv") == 0


def test_a_no_leaves_it_paid(world):
    assert check(world, ONE) == 0
    file = str(world.file(ONE))
    world.command("not-paid", file)
    world.answer(OWNER, waiting(world)[0].intent.request_id, "DENY")
    begun = time.monotonic()
    assert world.command("not-paid", file, "--wait", "1") == 1
    assert time.monotonic() - begun < 30  # it is an answer, and nobody waits for more
    assert world.ask_the_sidecar("vendor-book") == 1
    assert world.pay("BILL-1", 1000_00).status.value == "BLOCKED"


def test_when_the_bank_did_not_answer_an_agent_a_person_can_say_it(world, capsys):
    world.bank.status = 500
    world.pay("BILL-1", 1000_00)
    world.bank.status = 200
    assert world.ask_the_sidecar("bank") == 1
    assert world.command("not-paid", "--bill", "BILL-1") == 1
    assert "not in a file: an agent has asked for it" in capsys.readouterr().out
    world.answer(CFO, waiting(world)[0].intent.request_id)
    assert world.command("not-paid", "--bill", "BILL-1", "--wait", "1") == 0
    assert world.ask_the_sidecar("bank") == 0
    assert world.pay("BILL-1", 1000_00).status.value == "EXECUTED"


def test_what_an_agent_has_paid_cannot_be_signed_away(world, capsys):
    """The bank said yes. That is not the owner's to change, and the sidecar knows."""
    assert world.pay("BILL-1", 1000_00).status.value == "EXECUTED"
    world.command("not-paid", "--bill", "BILL-1")
    world.answer(OWNER, waiting(world)[0].intent.request_id)
    (result,) = world.carry_out()
    assert (result.status.value, result.tool_executed) == ("CONTROL_FAILURE", False)
    assert world.ask_the_sidecar("bank") == 0
    assert world.pay("BILL-1", 1000_00).status.value == "BLOCKED"


def test_nobody_has_asked_for_this_bill(world, capsys):
    assert world.command("not-paid", "--bill", "BILL-1") == 2
    assert "nobody has asked for BILL-1" in capsys.readouterr().err
    for both_or_none in ([], ["x.csv", "--bill", "BILL-1"]):
        assert world.command("not-paid", *both_or_none) == 2
        assert "name a file, or a bill with --bill" in capsys.readouterr().err


@pytest.mark.parametrize(
    "lie", [{"bills": ["BILL-1", "BILL-3"]}, {"what": "nothing"}, {"to_pay_paise": 1}]
)
def test_an_office_that_was_taken_over_frees_nothing_with_a_lie(world, lie):
    assert check(world, ONE, THREE) == 0
    world.command("not-paid", "--bill", "BILL-1")
    (question,) = waiting(world)
    gateway = world.gateway()
    intent = gateway.intent(
        question.intent.capability,
        f"lied-{next(iter(lie))}",
        arguments=question.intent.arguments | lie,
    )
    gateway.runtime.execute(intent, pytest.fail)
    world.answer(OWNER, intent.request_id)
    (result,) = world.carry_out()
    assert result.reason == "target_answered:409"
    assert world.ask_the_sidecar("vendor-book") == 1  # nothing has ended there either
    for bill, amount in (ONE, THREE):
        assert world.pay(bill, int(amount) * 100).status.value == "BLOCKED"


def test_the_amount_says_who_signs(world):
    world.bills(row("BILL-7", "INV-7", "600000"))
    assert check(world, ("BILL-7", "600000")) == 0
    world.command("not-paid", "--bill", "BILL-7")
    (question,) = waiting(world)
    assert question.intent.capability == "payments.not_paid.steel.step2"
    with pytest.raises(DeskError, match="somebody else"):
        world.answer(ACCOUNTS, question.intent.request_id)


# -------------------------------------------------------------- only looking, and stops


def test_observing_stops_nothing_and_takes_what_it_can(world, capsys):
    raw = world.payments_config | {"mode": "observe"}
    world.write("observe.json", raw)
    world.pay("BILL-1", 1000_00)
    file = str(world.file(ONE, TWO, ("BILL-9", "1")))
    assert main(["check", str(world.folder / "observe.json"), file]) == 0
    out = capsys.readouterr().out
    assert "BILL-1, ₹1,000: no permit for this bill" in out
    assert "BILL-9, ₹1: the bill book has no bill of this name" in out
    assert "This would have been stopped" in out and ready(world) == []
    # The file went to the bank all the same, and BILL-2 with it.
    assert world.pay("BILL-2", 2000_00).status.value == "BLOCKED"


def test_the_button_keeps_a_file_from_its_bills(world, capsys):
    world.stop(CFO)
    assert check(world, ONE) == 1
    assert "EVERYTHING IS STOPPED" in capsys.readouterr().out and ready(world) == []


def test_the_whole_company_file_is_one_privatevault_takes(world):
    names = json.loads((world.folder / "privatevault/routes.json").read_text())
    assert {"payments.by_file.steel", "payments.by_file.exports"} <= set(names)
