"""From a payment file, or from Tally, to the owner's yes, and into the vendor book.

PrivateVault (secure profile), the sidecar and the vendor book are processes of their
own. The owner's signature is made by PrivateVault's own `pv approve` code here, and on
a phone in tests/test_desk_browser.py.
"""

from __future__ import annotations

import sqlite3
import threading
import time

import pytest
from payments_world import (
    KNOWN,
    STRANGE,
    Account,
    PaymentsWorld,
    payment_file,
    signer,
)
from sidecar_world import ORG

from cbrain.execution.approval import QuestionState, run_approved
from cbrain.payments.book import Book

GUPTA, VERMA = KNOWN["Gupta Traders"], KNOWN["Verma Steel"]


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(signer, "ORGANISATION", ORG)
        world = PaymentsWorld(tmp_path_factory.mktemp("payments"))
        for name, value in world.environment.items():
            patch.setenv(name, value)
        with world.privatevault(), world.book(), world.sidecar():
            yield world
        world.tally.shutdown()


@pytest.fixture()
def world(running):
    """The same vendors as at the start, no question, nothing ready."""
    with sqlite3.connect(running.folder / "approvals.db") as db:
        db.execute("DELETE FROM approval_questions")
    with sqlite3.connect(running.folder / "book.db") as db:
        db.execute("DELETE FROM accounts WHERE how='APPROVED'")
        db.execute(
            "DELETE FROM vendors WHERE vendor_id NOT IN"
            " (SELECT vendor_id FROM accounts)"
        )
    for path in running.ready.iterdir():
        path.unlink()
    running.tally.accounts = dict(KNOWN)
    return running


def put(world, *payments) -> str:
    path = world.folder / "today.csv"
    path.write_text(payment_file(*payments), encoding="utf-8")
    return str(path)


def ready(world) -> list[bytes]:
    return [path.read_bytes() for path in world.ready.iterdir()]


def waiting(world):
    return world.approvals.questions(QuestionState.WAITING)


def test_a_file_with_known_accounts_only_is_ready(world, capsys):
    file = put(
        world,
        ("GUPTA TRADERS", GUPTA, "125000.50", "INV 1"),
        ("Verma Steel", VERMA, "9999", "INV 2"),
    )
    assert world.command("check", file) == 0
    said = capsys.readouterr().out
    assert "2 payments, ₹1,34,999.50" in said and "Upload this one" in said
    with open(file, "rb") as original:
        assert ready(world) == [original.read()]
    assert waiting(world) == []
    assert world.command("check", file) == 0  # once more is no harm
    (path,) = world.ready.iterdir()
    path.chmod(0o600)
    path.write_bytes(b"changed")
    assert world.command("check", file) == 2


def test_a_changed_account_stops_the_file_until_the_owner_signs(world, capsys):
    file = put(
        world,
        ("Verma Steel", VERMA, "9999", "INV 2"),
        ("M/s GUPTA TRADERS", STRANGE, "125000.50", "INV 1"),
    )
    assert world.command("check", file) == 1
    said = capsys.readouterr().out
    assert "line 3: M/s GUPTA TRADERS, ₹1,25,000.50" in said
    assert "ACCOUNT CHANGED" in said and str(GUPTA) in said and str(STRANGE) in said
    assert "STOP. Do not upload" in said and ready(world) == []

    # Asked once, however often the file is checked.
    assert world.command("check", file) == 1
    (question,) = waiting(world)
    assert question.execution_action["parameters"] == {
        "vendor_id": question.intent.arguments["vendor_id"],
        "vendor_name": "Gupta Traders",
        "ifsc": STRANGE.ifsc,
        "account": STRANGE.number,
    }
    assert question.intent.evidence == {
        "found_in": "today.csv, line 3",
        "old_account": str(GUPTA),
        "name_there": "M/s GUPTA TRADERS",
        "to_be_paid": "₹1,25,000.50",
    }

    world.sign(question.intent.request_id)
    capsys.readouterr()
    assert world.command("check", file, "--wait", "1") == 0
    assert "Every account is known" in capsys.readouterr().out
    assert len(ready(world)) == 1
    with sqlite3.connect(world.folder / "book.db") as db:
        rows = db.execute("SELECT number FROM accounts WHERE how='APPROVED'").fetchall()
    assert rows == [(STRANGE.number,)]


def test_the_owners_no_stays_a_no(world, capsys):
    file = put(world, ("Gupta Trader", STRANGE, "500", "INV 1"))
    assert world.command("check", file) == 1
    assert "the name looks like Gupta Traders, and is not" in capsys.readouterr().out
    (question,) = waiting(world)
    assert question.intent.capability == "payments.vendor.accept_vendor"
    assert question.intent.evidence["looks_like"] == "Gupta Traders"
    with sqlite3.connect(world.folder / "approvals.db") as db:
        db.execute("UPDATE approval_questions SET state='REFUSED'")

    assert world.command("check", file, "--wait", "1") == 1  # and does not wait
    assert "the owner said NO" in capsys.readouterr().out
    assert waiting(world) == [] and ready(world) == []
    assert world.command("check", file, "--ask-again") == 1
    assert len(waiting(world)) == 1


def test_the_owner_is_not_asked_to_accept_a_broken_number(world, capsys):
    file = put(
        world,
        ("Verma Steel", Account(VERMA.ifsc, VERMA.number.lstrip("0")), "5", "INV 1"),
        ("Gupta Traders", GUPTA, "7", "INV 2"),
        ("Gupta Traders", GUPTA, "7", "INV 2"),
    )
    assert world.command("check", file) == 1
    said = capsys.readouterr().out
    assert "zeros at the start are missing" in said and "Correct the file" in said
    assert "TWICE: the same payment is on line 3" in said
    assert waiting(world) == [] and ready(world) == []


def test_an_unknown_layout_is_not_checked_and_not_ready(world, capsys):
    path = world.folder / "other.csv"
    path.write_text("Name,Acc,IFSC,Amt\nGupta Traders,50100011112222,HDFC0001234,5\n")
    assert world.command("check", str(path)) == 2
    assert "nothing in it was checked" in capsys.readouterr().err
    assert ready(world) == [] and waiting(world) == []


def test_an_account_that_was_changed_in_tally_is_found(world, capsys):
    assert world.command("tally") == 0
    assert "Every account in Tally is known" in capsys.readouterr().out

    world.tally.accounts["Gupta Traders"] = STRANGE
    assert world.command("tally") == 1
    assert "ACCOUNT CHANGED" in capsys.readouterr().out
    (question,) = waiting(world)
    assert question.intent.evidence["found_in"] == "Tally"
    # The payment file with the same account finds the question already asked.
    file = put(world, ("Gupta Traders", STRANGE, "5", "INV 1"))
    assert world.command("check", file) == 1
    assert len(waiting(world)) == 1


def test_an_account_in_tally_that_cannot_be_read_is_not_passed_over(world, capsys):
    world.tally.accounts["Broken"] = Account("HDFC0001234", "5.01E+13")
    assert world.command("tally") == 1
    said = capsys.readouterr().out
    assert "cannot be read: 'Broken'" in said and "STOP" in said


def test_an_empty_book_is_an_error_and_not_a_book_of_strangers(world, capsys):
    with sqlite3.connect(world.folder / "book.db") as db:
        accounts = db.execute("SELECT * FROM accounts").fetchall()
        db.execute("DELETE FROM accounts")
    try:
        file = put(world, ("Gupta Traders", GUPTA, "5", "INV 1"))
        assert world.command("check", file) == 2
        assert "the vendor book is empty" in capsys.readouterr().err
    finally:
        with sqlite3.connect(world.folder / "book.db") as db:
            db.executemany("INSERT INTO accounts VALUES (?,?,?,?,?)", accounts)


def test_the_first_list_comes_from_tally(world, tmp_path, capsys):
    from cbrain.payments.book import read_list

    saved = tmp_path / "vendors.csv"
    assert world.command("tally", "--save", str(saved)) == 0
    claims = read_list(saved.read_bytes())
    assert {claim.name: claim.account for claim in claims} == KNOWN
    assert Book(tmp_path / "new.db").learn(claims) == 2
    assert world.command("tally", "--save", str(saved)) == 2  # never over another file
    assert world.command("tally-fields") == 0
    said = capsys.readouterr().out
    assert "ENVELOPE/LEDGER/PAYMENTDETAILS.LIST/ACCOUNTNUMBER" in said
    assert GUPTA.number not in said


def test_the_check_cannot_write_into_the_book(world):
    """Taken over, it has one token, and that one reads."""
    import json
    import urllib.error
    import urllib.request

    request = urllib.request.Request(
        f"https://localhost:{world.ports['book']}/v1/accounts",
        data=json.dumps(
            {"vendor_id": "V-9", "vendor_name": "T", "ifsc": "A", "account": "1"}
        ).encode(),
        headers={
            "Authorization": f"Bearer {world.environment['VENDOR_BOOK_READ_TOKEN']}"
        },
    )
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, context=world.certificates.client(None))
    assert refused.value.code == 401


def test_the_runner_does_what_was_signed(world):
    from cbrain.payments.cli import load, run

    config = load(world.payments_config)
    file = put(world, ("Gupta Traders", STRANGE, "5", "INV 1"))
    assert world.command("check", file) == 1
    (question,) = waiting(world)
    stop = threading.Event()
    thread = threading.Thread(target=run, args=(config, stop))
    thread.start()
    try:
        world.sign(question.intent.request_id)
        for _ in range(200):
            if (
                world.approvals.question(question.intent.request_id).state
                is QuestionState.DONE
            ):
                break
            time.sleep(0.05)
    finally:
        stop.set()
        thread.join(10)
    assert world.command("check", file) == 0
    assert run_approved(config.gateway.runtime, config.gateway.approvals) == []


def test_when_a_part_is_away_nothing_is_ready(world, monkeypatch, capsys):
    known = put(world, ("Gupta Traders", GUPTA, "5", "INV 1"))
    monkeypatch.setenv("VENDOR_BOOK_READ_TOKEN", "x" * 40)
    assert world.command("check", known) == 2
    assert "the vendor book does not answer" in capsys.readouterr().err
    monkeypatch.undo()
    monkeypatch.setenv(
        "VENDOR_BOOK_READ_TOKEN", world.environment["VENDOR_BOOK_READ_TOKEN"]
    )
    monkeypatch.setenv("PV_API_KEY", "wrong")
    changed = put(world, ("Gupta Traders", STRANGE, "5", "INV 1"))
    assert world.command("check", changed) == 1
    assert "COULD NOT BE ASKED: CONTROL_FAILURE" in capsys.readouterr().out
    assert ready(world) == [] and waiting(world) == []
