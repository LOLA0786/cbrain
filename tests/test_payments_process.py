"""From a payment file, or from Tally, to the owner's yes, and into the vendor book.

PrivateVault (secure profile), the sidecar and the vendor book are processes of their
own, and PrivateVault runs on the files made from the company's one. The people sign
with keys of the test here, and on a phone in tests/test_payments_browser.py.
"""

from __future__ import annotations

import csv
import json
import shutil
import socket
import sqlite3
import threading
import time

import pytest
from payments_world import (
    ACCOUNTS,
    CFO,
    KNOWN,
    OWNER,
    READ,
    STRANGE,
    Account,
    PaymentsWorld,
    example,
    payment_file,
)
from sidecar_world import ORG, free_port, process

from cbrain.deploy import gateway as gateway_file
from cbrain.desk import register
from cbrain.desk.people import DeskError, fingerprint
from cbrain.execution.approval import ApprovalError, QuestionState, run_approved
from cbrain.payments.book import Book
from cbrain.payments.cli import main

authority = pytest.importorskip("agent_dna.authority_v01")
SigningKey = pytest.importorskip("nacl.signing").SigningKey

GUPTA, VERMA = KNOWN["Gupta Traders"], KNOWN["Verma Steel"]


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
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
        db.execute("DELETE FROM passed")
        db.execute("DELETE FROM stops")
        db.execute(
            "DELETE FROM vendors WHERE vendor_id NOT IN"
            " (SELECT vendor_id FROM accounts)"
        )
    with sqlite3.connect(running.folder / "desk/desk.db") as db:
        db.execute("DELETE FROM signatures")
        db.execute("DELETE FROM stops")
    (running.folder / "findings.db").unlink(missing_ok=True)
    shutil.rmtree(running.ready)
    running.ready.mkdir()
    running.desk_here.switch.tell()
    running.tally.accounts = dict(KNOWN)
    return running


def put(world, *payments) -> str:
    path = world.folder / "today.csv"
    path.write_text(payment_file(*payments), encoding="utf-8")
    return str(path)


def ready(world) -> list[bytes]:
    return [path.read_bytes() for path in world.ready.iterdir() if path.is_file()]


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
    assert question.intent.capability == "payments.accept_account.steel.step1"
    assert question.execution_action["parameters"] == {
        "firm": "steel",
        "vendor_id": question.intent.arguments["vendor_id"],
        "vendor_name": "Gupta Traders",
        "ifsc": STRANGE.ifsc,
        "account": STRANGE.number,
        "up_to_paise": 5_00_000_00,
    }
    evidence = question.intent.evidence
    assert evidence.pop("checked_by")
    assert evidence == {
        "firm_name": "Sharma Steel Pvt Ltd",
        "plant": "Rajkot",
        "found_in": "today.csv, line 3",
        "old_account": str(GUPTA),
        "name_there": "M/s GUPTA TRADERS",
        "to_be_paid": "₹1,25,000.50",
    }

    assert world.answer(ACCOUNTS, question.intent.request_id) == "APPROVED"
    capsys.readouterr()
    assert world.command("check", file, "--wait", "1") == 0
    assert "Every account is known" in capsys.readouterr().out
    assert len(ready(world)) == 1
    with sqlite3.connect(world.folder / "book.db") as db:
        rows = db.execute(
            "SELECT firm, number, up_to_paise FROM accounts WHERE how='APPROVED'"
        ).fetchall()
    assert rows == [("steel", STRANGE.number, 5_00_000_00)]


def test_the_owners_no_stays_a_no(world, capsys):
    file = put(world, ("Gupta Trader", STRANGE, "500", "INV 1"))
    assert world.command("check", file) == 1
    assert "the name looks like Gupta Traders, and is not" in capsys.readouterr().out
    (question,) = waiting(world)
    assert question.intent.capability == "payments.accept_vendor.steel.step1"
    assert question.intent.evidence["looks_like"] == "Gupta Traders"
    assert world.answer(OWNER, question.intent.request_id, "DENY") == "REFUSED"

    assert world.command("check", file, "--wait", "1") == 1  # and does not wait
    assert "the approver said NO" in capsys.readouterr().out
    assert waiting(world) == [] and ready(world) == []
    assert world.command("check", file, "--ask-again") == 1
    assert len(waiting(world)) == 1
    capsys.readouterr()
    assert world.command("check", file) == 1  # the new question counts, not the old no
    assert "the approver said NO" not in capsys.readouterr().out
    assert len(waiting(world)) == 1


def test_nobody_is_asked_to_accept_a_broken_number(world, capsys):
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
            db.executemany("INSERT INTO accounts VALUES (?,?,?,?,?,?,?)", accounts)


def test_the_first_list_comes_from_tally(world, tmp_path, capsys):
    from cbrain.payments.book import read_list

    saved = tmp_path / "vendors.csv"
    assert world.command("tally", "--save", str(saved)) == 0
    claims = read_list(saved.read_bytes())
    assert {claim.name: claim.account for claim in claims} == KNOWN
    assert Book(tmp_path / "new.db").learn("steel", claims) == 2
    assert world.command("tally", "--save", str(saved)) == 2  # never over another file
    assert world.command("tally-fields") == 0
    said = capsys.readouterr().out
    assert "ENVELOPE/LEDGER/PAYMENTDETAILS.LIST/ACCOUNTNUMBER" in said
    assert GUPTA.number not in said


def test_the_check_cannot_write_into_the_book(world):
    """Taken over, it has one token, and that one reads."""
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
    refused.value.close()
    assert refused.value.code == 401


@pytest.mark.parametrize("server", ("vendor book", "desk"))
def test_a_line_that_stays_open_does_not_hold_up_a_restart(world, tmp_path, server):
    """Whoever reaches the port can open one, without a token."""
    if server == "desk":
        program = "cbrain.desk.cli"
        config = example("desk.example.json") | {
            "organisation_id": ORG,
            "folder": str(world.folder / "desk"),
            "approvals": str(tmp_path / "approvals.db"),
            "wording": str(world.folder / "wording.json"),
        }
        for part in ("notify", "approval_policy", "stop"):
            del config[part]
    else:
        program = "cbrain.payments.book_cli"
        config = example("vendor-book.example.json")
        config["database"] = str(tmp_path / "book.db")
    config["listen"] = {"host": "127.0.0.1", "port": (port := free_port())}
    config["tls"] = {
        "certificate": world.certificates.path("accounts.pem"),
        "key": world.certificates.path("accounts.key"),
    }
    path = tmp_path / "server.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    tokens = {
        f"VENDOR_BOOK_{name}_TOKEN": name * 11
        for name in ("READ", "WRITE", "STOP", "ASK", "BILLS", "ASK_BILLS")
    }
    command = ["-m", program, "serve", str(path)]
    with process(command, port, tokens, tmp_path / "server.log") as running:
        line = socket.create_connection(("127.0.0.1", port), 5)
        tls = world.certificates.client(None)
        with tls.wrap_socket(line, server_hostname="localhost"):
            running.terminate()
            running.wait(15)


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
        world.answer(CFO, question.intent.request_id)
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
    assert "NOBODY COULD BE ASKED: CONTROL_FAILURE" in capsys.readouterr().out
    assert ready(world) == [] and waiting(world) == []


# ------------------------------------------------------------ who, and how much


def asked(world, amount: str, name: str = "Gupta Traders", account=STRANGE):
    assert world.command("check", put(world, (name, account, amount, "INV 1"))) == 1
    (question,) = waiting(world)
    return question


def allowed(world) -> dict[str, int]:
    with sqlite3.connect(world.folder / "book.db") as db:
        return dict(
            db.execute("SELECT number, up_to_paise FROM accounts WHERE how='APPROVED'")
        )


def test_each_amount_has_its_people(world):
    question = asked(world, "2000000")
    assert question.intent.capability.endswith("steel.step2")
    with pytest.raises(DeskError, match="somebody else"):
        world.answer(ACCOUNTS, question.intent.request_id)
    # The accounts head does not even see it.
    desk = world.desk_here
    for who, count in {ACCOUNTS: 0, CFO: 1, OWNER: 1}.items():
        public = authority.encode_public_key(world.keys[who])
        person = desk.people.person(public)
        assert len(desk.questions(person, {"language": "en"})["waiting"]) == count
    assert world.answer(CFO, question.intent.request_id) == "APPROVED"
    (result,) = world.carry_out()
    assert result.status.value == "EXECUTED", result.reason
    assert allowed(world) == {STRANGE.number: 50_00_000_00}


def test_a_large_payment_takes_two(world):
    question = asked(world, "20000000.00")
    number = question.intent.request_id
    assert question.intent.capability.endswith("steel.step3")
    assert world.answer(CFO, number) == "WAITING"
    assert world.carry_out() == [] and allowed(world) == {}
    assert world.approvals.question(number).signed_by == (CFO,)
    with pytest.raises(ApprovalError, match="signed already"):
        world.answer(CFO, number)
    assert world.answer(OWNER, number) == "APPROVED"
    (result,) = world.carry_out()
    assert result.status.value == "EXECUTED", result.reason
    assert allowed(world) == {STRANGE.number: 100_00_00_000_00}


def test_one_no_outweighs_a_yes(world):
    number = asked(world, "20000000").intent.request_id
    world.answer(CFO, number)
    assert world.answer(OWNER, number, "DENY") == "REFUSED"
    assert world.carry_out() == [] and allowed(world) == {}


def test_who_said_yes_can_still_say_no(world):
    number = asked(world, "20000000").intent.request_id
    world.answer(CFO, number)
    assert world.answer(CFO, number, "DENY") == "REFUSED"


def test_what_the_book_refused_is_not_called_done(world):
    """The account belongs to another vendor since the question was put."""
    number = asked(world, "100").intent.request_id
    world.answer(CFO, number)
    Book(world.folder / "book.db").accept("steel", "V-9", "Another", STRANGE, 1)
    (result,) = world.carry_out()
    assert result.reason == "target_answered:422"
    assert world.approvals.question(number).state is QuestionState.UNKNOWN


def test_an_amount_that_nobody_may_approve(world, capsys):
    file = put(world, ("Gupta Traders", STRANGE, "1000000001", "INV 1"))
    assert world.command("check", file) == 1
    assert "nobody at Sharma Steel Pvt Ltd may approve" in capsys.readouterr().out
    assert waiting(world) == []


def test_a_yes_for_small_payments_is_not_one_for_large_ones(world, capsys):
    world.answer(ACCOUNTS, asked(world, "100000").intent.request_id)
    world.carry_out()
    question = asked(world, "500000.01")
    said = capsys.readouterr().out
    assert "ABOVE THE LIMIT" in said and "up to ₹5,00,000 in 30 days" in said
    assert question.intent.capability == "payments.raise_limit.steel.step2"
    assert question.intent.evidence["until_now"] == "₹5,00,000"
    world.answer(CFO, question.intent.request_id)
    world.carry_out()
    assert allowed(world) == {STRANGE.number: 50_00_000_00}
    # A smaller yes that comes later takes nothing away.
    file = put(world, ("Gupta Traders", STRANGE, "4000000", "INV 3"))
    assert world.command("check", file) == 0


def pieces(world, *amounts: str, first: int = 1) -> str:
    return put(
        world,
        *(
            ("Gupta Traders", STRANGE, amount, f"INV {number}")
            for number, amount in enumerate(amounts, first)
        ),
    )


def test_a_large_payment_in_small_pieces_goes_to_the_same_people(world, capsys):
    """12.5 lakh is for the CFO. So are three times 4.2."""
    file = pieces(world, "420000", "420000", "410000")
    assert world.command("check", file) == 1
    said = capsys.readouterr().out
    assert "3 payments to this account, ₹12,50,000 together" in said
    assert said.count("the approver is asked") == 1
    assert said.count("to the same account") == 2
    (question,) = waiting(world)
    assert question.intent.capability.endswith("steel.step2")
    assert question.intent.evidence["to_be_paid"] == "₹12,50,000"
    assert question.intent.evidence["found_in"] == "today.csv, line 2, 3 payments"
    with pytest.raises(DeskError, match="somebody else"):
        world.answer(ACCOUNTS, question.intent.request_id)
    world.answer(CFO, question.intent.request_id)
    assert world.command("check", file, "--wait", "1") == 0


def test_one_small_yes_is_not_one_for_110_payments(world, capsys):
    world.answer(ACCOUNTS, asked(world, "330000").intent.request_id)
    world.carry_out()
    assert world.command("check", pieces(world, *["330000"] * 110)) == 1
    assert ready(world) == []
    (question,) = waiting(world)
    assert question.intent.capability == "payments.raise_limit.steel.step3"
    assert question.intent.evidence["to_be_paid"] == "₹3,63,00,000"


def test_pieces_in_several_files_count_together(world, capsys):
    world.answer(ACCOUNTS, asked(world, "300000").intent.request_id)
    world.carry_out()
    first = pieces(world, "150000", "150000")
    assert world.command("check", first) == 0
    assert world.command("check", first) == 0  # the same file counts once
    second = pieces(world, "300000", first=3)
    assert world.command("check", second) == 1
    assert "₹3,00,000 went to it before" in capsys.readouterr().out
    assert len(ready(world)) == 1
    (question,) = waiting(world)
    assert question.intent.capability == "payments.raise_limit.steel.step2"
    assert question.intent.evidence["went_before"] == "₹3,00,000"
    world.answer(CFO, question.intent.request_id)
    assert world.command("check", second, "--wait", "1") == 0


def another_plant(world) -> str:
    """A computer of its own: it knows nothing of what the first one let pass."""
    world.write(
        "pune.json",
        world.payments_config
        | {"plant": "Pune", "findings": str(world.folder / "pune-findings.db")},
    )
    return str(world.folder / "pune.json")


def test_two_plants_of_a_firm_have_one_limit(world):
    world.answer(ACCOUNTS, asked(world, "300000").intent.request_id)
    world.carry_out()
    assert world.command("check", pieces(world, "300000")) == 0
    assert main(["check", another_plant(world), pieces(world, "300000", first=2)]) == 1


def test_when_two_plants_check_at_once_the_book_decides(world, monkeypatch, capsys):
    from cbrain.payments import cli

    world.answer(ACCOUNTS, asked(world, "300000").intent.request_id)
    world.carry_out()
    mine, theirs = pieces(world, "300000"), world.folder / "theirs.csv"
    theirs.write_text(payment_file(("G", STRANGE, "300000", "INV 2")), "utf-8")
    pune, compare = another_plant(world), cli._compare

    def slow(*arguments):
        """Pune is done between our question and our file."""
        monkeypatch.setattr(cli, "_compare", compare)
        seen = compare(*arguments)
        assert main(["check", pune, str(theirs)]) == 0
        return seen

    monkeypatch.setattr(cli, "_compare", slow)
    assert world.command("check", mine) == 2
    assert "its limit was used up meanwhile. Check again" in capsys.readouterr().err
    assert ready(world) == [theirs.read_bytes()]


@pytest.mark.parametrize(
    "answer", [{"passed": False}, {}, None, OSError("away"), ValueError("no JSON")]
)
def test_a_file_that_the_book_did_not_count_is_not_ready(world, monkeypatch, answer):
    from cbrain.payments.book import BookClient

    call = BookClient._call

    def broken(self, path, body=None):
        if body is None:
            return call(self, path)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(BookClient, "_call", broken)
    file = put(world, ("Gupta Traders", GUPTA, "5", "INV 1"))
    assert world.command("check", file) == 2
    assert ready(world) == []


def test_many_new_accounts_in_one_file_are_weighed_together(world):
    """Twelve times 4.4 lakh, each to another account: two people have to look."""
    strangers = [Account("WXYZ0004321", f"9120100555{n:05}") for n in range(12)]
    file = put(
        world, *((f"Mule {n}", a, "440000", "") for n, a in enumerate(strangers))
    )
    assert world.command("check", file) == 1
    asked_for = waiting(world)
    assert len(asked_for) == 12
    for question in asked_for:
        assert question.intent.capability == "payments.accept_vendor.steel.step3"
        assert question.intent.evidence["file_total"] == "₹52,80,000 / 12"
        # And each yes is still for this account's small amount only.
        assert question.intent.arguments["up_to_paise"] == 5_00_000_00
    # One at a time does not make it smaller for the rest.
    (first, *_), rest = (
        asked_for,
        put(
            world,
            *((f"Mule {n}", a, "440000", "") for n, a in enumerate(strangers[:1])),
        ),
    )
    assert world.command("check", rest) == 1
    assert len(waiting(world)) == 12
    assert world.answer(CFO, first.intent.request_id) == "WAITING"


def test_a_no_from_above_is_not_taken_to_somebody_below(world, capsys):
    large = pieces(world, "2000000")
    assert world.command("check", large) == 1
    (question,) = waiting(world)
    world.answer(CFO, question.intent.request_id, "DENY")
    small = pieces(world, "100")
    assert world.command("check", small) == 1
    assert "the approver said NO" in capsys.readouterr().out and waiting(world) == []
    assert world.command("check", small, "--ask-again") == 1
    (question,) = waiting(world)
    assert question.intent.capability.endswith("steel.step2")
    assert question.intent.arguments["up_to_paise"] == 5_00_000_00


@pytest.mark.parametrize(
    "changed",
    [
        {"up_to_paise": 100_00_00_000_00},
        {"up_to_paise": 5_00_000_01},
        {"firm": "exports"},
        {"up_to_paise": -1},
    ],
)
def test_a_check_that_was_taken_over_cannot_stretch_a_small_yes(world, changed):
    """It asks under the small step for something larger, or for another firm.
    PrivateVault stops that before anybody is asked."""
    gateway = gateway_file.load(
        json.loads((world.folder / "gateway.json").read_text("utf-8"))
    )
    intent = gateway.intent(
        "payments.accept_account.steel.step1",
        "taken-over-1",
        arguments={
            "firm": "steel",
            "vendor_id": "V-1",
            "vendor_name": "Gupta Traders",
            "ifsc": STRANGE.ifsc,
            "account": STRANGE.number,
            "up_to_paise": 5_00_000_00,
        }
        | changed,
    )
    result = gateway.runtime.execute(intent, pytest.fail)
    assert result.status.value == "BLOCKED"
    assert result.reason == "privatevault_block:operation_registry"
    assert waiting(world) == [] and allowed(world) == {}


def test_one_firm_does_not_know_the_accounts_of_the_other(world):
    world.answer(OWNER, asked(world, "100").intent.request_id)
    world.carry_out()
    file = put(world, ("Gupta Traders", STRANGE, "100", "INV 1"))
    assert world.command("check", file) == 0
    exports = {"firm": "exports"}
    raw = {k: v for k, v in world.payments_config.items() if k != "plant"} | exports
    world.write("exports.json", raw)
    assert main(["check", str(world.folder / "exports.json"), file]) == 1
    (question,) = waiting(world)
    # And it has its own steps: here the accounts head has no say at all.
    assert question.intent.capability == "payments.accept_account.exports.step1"
    with pytest.raises(DeskError, match="somebody else"):
        world.answer(ACCOUNTS, question.intent.request_id)


# ---------------------------------------------------------------- stop everything


def known_file(world) -> str:
    return put(world, ("Gupta Traders", GUPTA, "5", "INV 1"))


def aside(world) -> int:
    folder = world.ready / "stopped"
    return len(list(folder.iterdir())) if folder.exists() else 0


def test_one_stops_everything_and_two_start_it_again(world, capsys):
    file = known_file(world)
    assert world.command("check", file) == 0 and len(ready(world)) == 1
    before = asked(world, "300000").intent.request_id
    world.answer(CFO, before)  # a yes that was not carried out yet

    # The accounts head may approve little. To stop, that is enough.
    world.stop(ACCOUNTS)
    assert world.approvals.question(before).state is QuestionState.STOPPED
    assert world.carry_out() == [] and allowed(world) == {}
    capsys.readouterr()
    assert world.command("check", known_file(world)) == 1
    said = capsys.readouterr().out
    assert "EVERYTHING IS STOPPED, by Meena Shah" in said
    # What was ready is out of the way.
    assert ready(world) == [] and aside(world) == 1 and "Put aside" in said
    # A strange account is not asked about meanwhile. Neither is Tally.
    assert world.command("check", pieces(world, "5")) == 1
    world.tally.accounts["Gupta Traders"] = STRANGE
    assert world.command("tally") == 1
    assert waiting(world) == []

    assert world.command("restart") == 1
    (question,) = waiting(world)
    number = question.intent.request_id
    assert question.intent.evidence["stopped_by"] == "Meena Shah"
    with pytest.raises(DeskError, match="somebody else"):
        world.answer(ACCOUNTS, number)
    assert world.answer(CFO, number) == "WAITING"
    assert world.command("restart") == 1
    assert world.command("check", known_file(world)) == 1
    assert world.answer(OWNER, number) == "APPROVED"
    assert world.command("restart", "--wait", "1") == 0
    assert world.command("check", known_file(world)) == 0
    assert len(ready(world)) == 1
    # The yes from before the stop does not come back.
    assert world.command("check", pieces(world, "300000")) == 1
    (question,) = waiting(world)
    assert question.intent.request_id != before


def test_a_no_leaves_it_stopped(world):
    world.stop(CFO)
    world.command("restart")
    (question,) = waiting(world)
    world.answer(CFO, question.intent.request_id)
    assert world.answer(OWNER, question.intent.request_id, "DENY") == "REFUSED"
    begin = time.monotonic()
    assert world.command("restart", "--wait", "1") == 1
    assert time.monotonic() - begin < 30  # it does not wait for another answer
    assert waiting(world) == []
    assert world.command("restart", "--ask-again") == 1
    assert len(waiting(world)) == 1
    world.answer(OWNER, waiting(world)[0].intent.request_id, "DENY")
    # That no was for this stop, and not for the next one.
    world.stop(CFO)
    assert world.command("restart") == 1
    assert len(waiting(world)) == 1


def test_a_second_stop_ends_the_votes_for_going_on(world):
    world.stop(ACCOUNTS)
    world.command("restart")
    (first,) = waiting(world)
    world.answer(CFO, first.intent.request_id)
    world.answer(OWNER, first.intent.request_id)
    world.stop(OWNER)  # he has seen something
    assert world.carry_out() == []
    assert world.command("restart") == 1
    (second,) = waiting(world)
    assert second.intent.arguments != first.intent.arguments
    assert second.signed_by == ()


def restart_intent(world, stop: str):
    gateway = gateway_file.load(
        json.loads((world.folder / "gateway.json").read_text("utf-8"))
    )
    intent = gateway.intent(
        "payments.restart", f"taken-over-{stop[:4]}", arguments={"stop": stop}
    )
    return gateway.runtime.execute(intent, pytest.fail)


def test_nobody_starts_it_again_without_the_two(world):
    """A check that was taken over: it has the key of the agent, and one token."""
    import urllib.error
    import urllib.request

    world.stop(ACCOUNTS)
    with sqlite3.connect(world.folder / "book.db") as db:
        ((stop,),) = db.execute("SELECT id FROM stops").fetchall()
    for path, body in (
        ("/v1/restart", {"stop": stop}),
        ("/v1/stop", {"id": "0" * 64, "by": "x"}),
    ):
        request = urllib.request.Request(
            f"https://localhost:{world.ports['book']}{path}",
            data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {READ}"},
        )
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(request, context=world.certificates.client(None))
        refused.value.close()
        assert refused.value.code == 401
    assert restart_intent(world, stop).status.value == "REVIEW_REQUIRED"
    assert restart_intent(world, "no number").status.value == "BLOCKED"
    # Two who say yes to a stop of the past have not ended this one.
    assert restart_intent(world, "f" * 64).status.value == "REVIEW_REQUIRED"
    for who in (CFO, OWNER):
        world.answer(who, "taken-over-ffff")
    (result,) = world.carry_out()
    assert (result.status.value, result.reason) == (
        *("INDETERMINATE", "target_answered:422"),
    )
    assert world.approvals.question("taken-over-ffff").state is QuestionState.UNKNOWN
    assert world.desk_here.switch.now().by == "Meena Shah"


@pytest.mark.parametrize("moment", ["let_pass", "stopped"])
def test_a_stop_in_the_middle_of_a_check(world, monkeypatch, moment):
    """Before the book has counted the file, and after it."""
    from cbrain.payments.book import BookClient

    calls, method = [], getattr(BookClient, moment)

    def late(self, *arguments):
        calls.append(moment)
        # `stopped` is asked before the file, and once more after it.
        if len(calls) == {"let_pass": 1, "stopped": 2}[moment]:
            world.stop(OWNER)
        return method(self, *arguments)

    monkeypatch.setattr(BookClient, moment, late)
    assert world.command("check", known_file(world)) in (1, 2)
    assert ready(world) == []
    assert aside(world) == (moment == "stopped")


def test_the_runner_puts_ready_files_aside(world, capsys):
    from cbrain.payments.cli import load, run

    config = load(world.payments_config)
    assert world.command("check", known_file(world)) == 0
    stop = threading.Event()
    thread = threading.Thread(target=run, args=(config, stop))
    thread.start()
    try:
        world.stop(OWNER)
        for _ in range(100):
            if aside(world):
                break
            time.sleep(0.05)
    finally:
        stop.set()
        thread.join(10)
    assert ready(world) == [] and aside(world) == 1


def test_the_runner_waits_for_a_book_that_is_away(world, monkeypatch, capsys):
    from cbrain.payments.accounts import PaymentDataError
    from cbrain.payments.book import BookClient
    from cbrain.payments.cli import load, run

    config, stop, tries = load(world.payments_config), threading.Event(), []

    def away(self):
        tries.append(1)
        if len(tries) == 3:
            stop.set()
        raise PaymentDataError("the vendor book does not answer")

    monkeypatch.setattr(BookClient, "stopped", away)
    assert run(config, stop) == 0
    assert capsys.readouterr().err.count("does not answer") == 1


def test_observing_a_stop_stops_nothing_and_says_so(world, capsys):
    world.write("observe.json", world.payments_config | {"mode": "observe"})
    world.stop(OWNER)
    (world.ready / "somebody-elses.csv").write_text("x")
    observe = str(world.folder / "observe.json")
    assert main(["check", observe, known_file(world)]) == 0
    assert len(ready(world)) == 1 and aside(world) == 0
    said = capsys.readouterr().out
    assert "EVERYTHING IS STOPPED" in said and "Nothing was." in said


# ---------------------------------------------------------------- the first weeks


def test_observing_stops_nothing_and_counts(world, capsys):
    world.write("observe.json", world.payments_config | {"mode": "observe"})

    def run(command: str, *more: str) -> tuple[int, str]:
        capsys.readouterr()
        code = main([command, str(world.folder / "observe.json"), *more])
        return code, capsys.readouterr().out

    right = put(world, ("Gupta Traders", STRANGE, "100", "INV 1"))
    code, said = run("check", right)
    assert code == 0 and "This would have been stopped. Nothing was" in said
    assert run("check", right)[0] == 0  # the same file: counted once
    (question,) = waiting(world)
    world.answer(ACCOUNTS, question.intent.request_id)
    world.carry_out()

    other = Account("ICIC0000009", "123123123123")
    code, _ = run(
        "check",
        put(
            world,
            ("Verma Steel", other, "200", "INV 2"),
            ("Verma Steel", VERMA, "300", "INV 3"),
            ("Verma Steel", VERMA, "300", "INV 3"),
        ),
    )
    (question,) = waiting(world)
    world.answer(OWNER, question.intent.request_id, "DENY")
    run("check", put(world, ("Newcomer", Account("ICIC0000009", "777777777"), "1", "")))
    broken = world.folder / "broken.csv"
    broken.write_text("what is this")
    assert run("check", str(broken))[0] == 2

    fine = put(world, ("Gupta Traders", GUPTA, "50", "INV 9"))
    code, said = run("check", fine)
    assert code == 0 and "OBSERVING. Every account is known" in said

    assert ready(world) == []
    said = run("report", "--days", "7")[1]
    assert "Sharma Steel Pvt Ltd, the last 7 days" in said
    for name, value in {
        "files, and Tally": "5",
        "not readable": "1",
        "payments": "6, ₹951",
        "accounts asked about": "3",
        "they said: right": "1",
        "they said: NO": "1",
        "no answer yet": "1",
        "same payment twice": "1",
    }.items():
        (line,) = [line for line in said.splitlines() if name in line]
        assert line.split(name)[1].split("<-")[0].strip() == value, said


def test_what_went_while_observing_counts_once_it_stops(world):
    """Nothing was stopped, so the money went, whatever we thought of it."""
    world.write("observe.json", world.payments_config | {"mode": "observe"})
    observe = str(world.folder / "observe.json")
    assert main(["check", observe, pieces(world, "400000")]) == 0
    (question,) = waiting(world)
    world.answer(ACCOUNTS, question.intent.request_id)
    world.carry_out()
    assert world.command("check", pieces(world, "200000", first=2)) == 1
    (question,) = waiting(world)
    assert question.intent.evidence["went_before"] == "₹4,00,000"


# ------------------------------------------------------------------- the auditor


@pytest.fixture()
def exported(world, tmp_path):
    """A yes, a yes of two, a no; and one of the phones is gone since."""
    small = asked(world, "100").intent.request_id
    world.answer(ACCOUNTS, small)
    world.carry_out()
    big = asked(world, "20000000", "Verma Steel", Account("ICIC0000009", "1" * 12))
    for who in (CFO, OWNER):
        world.answer(who, big.intent.request_id)
    world.carry_out()
    no = asked(world, "7", "Newcomer", Account("ICIC0000009", "2" * 12))
    world.answer(OWNER, no.intent.request_id, "DENY")
    folder = tmp_path / "december"
    count = register.export(
        world.desk_here.people, world.approvals, folder, since=0, until=time.time() + 1
    )
    assert count == 4
    return folder


def test_the_auditor_sees_who_what_when_and_on_which_phone(world, exported):
    with open(exported / "register.csv", encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert [(r["person"], r["answer"], r["result"]) for r in rows] == [
        ("Meena Shah", "YES", "done"),
        ("Ravi Iyer", "YES", "done"),
        ("Mr Sharma", "YES", "done"),
        ("Mr Sharma", "NO", "not done"),
    ]
    first, second, third, _ = rows
    assert first["new_account"] == str(STRANGE)
    assert first["account_until_now"] == str(GUPTA)
    assert first["approved_up_to"] == "₹5,00,000" and first["to_be_paid"] == "₹100"
    assert first["firm"] == "Sharma Steel Pvt Ltd" and first["plant"] == "Rajkot"
    assert first["phone"] == "Test phone" and first["phone_key"].startswith("phone-")
    assert first["privatevault_decision"] and second["request"] == third["request"]
    count, root = register.verify(exported)
    people = world.desk_here.people
    assert (count, root) == (4, fingerprint(people.bundle()["keys"][0]["public_key"]))


def change(folder, work) -> None:
    path = folder / "papers.json"
    document = json.loads(path.read_text("utf-8"))
    work(document)
    path.write_text(json.dumps(document), encoding="utf-8")
    # A careful forger: the register fits the changed papers.
    text = register._register(document)
    (folder / "register.csv").write_text(text, encoding="utf-8-sig")


def forge(document) -> None:
    """Another key in the place of the phone's, and a new signature with it."""
    thief = SigningKey.generate()
    artifact = document["papers"][0]["approval"]["artifact"]
    for key in document["approvers"]["keys"]:
        if key["key_id"] == artifact["approver_key_id"]:
            key["public_key"] = authority.encode_public_key(thief)
    document["papers"][0]["approval"]["artifact"] = authority.sign_document(
        artifact, thief, signature_field="signature"
    )


def another_text(document) -> None:
    document["papers"][0]["presentation"]["ask"] = "Something else?"


def another_account(document) -> None:
    action = document["papers"][0]["approval"]["request"]["action"]
    action["parameters"]["account"] = "999999999999"


def another_answer(document) -> None:
    document["papers"][3]["approval"]["artifact"]["decision"] = "APPROVE"


def another_person(document) -> None:
    document["papers"][3]["approval"]["artifact"]["approver_principal"] = CFO


@pytest.mark.parametrize(
    "work", [forge, another_text, another_account, another_answer, another_person]
)
def test_papers_that_were_changed_do_not_hold(exported, work):
    change(exported, work)
    with pytest.raises(DeskError):
        register.verify(exported)


def test_a_register_that_says_something_else_does_not_hold(exported):
    path = exported / "register.csv"
    text = path.read_text("utf-8-sig")
    path.write_text(text.replace("Meena Shah", "Mr Sharma"), "utf-8-sig")
    with pytest.raises(DeskError, match="does not say what the papers say"):
        register.verify(exported)


def test_what_a_removed_phone_signed_stays_provable(world, tmp_path):
    """The last one: the accounts head has left."""
    world.answer(ACCOUNTS, asked(world, "100").intent.request_id)
    people = world.desk_here.people
    assert people.remove(ACCOUNTS) == 1
    assert ACCOUNTS not in {key["principal"] for key in people.bundle()["keys"]}
    folder = tmp_path / "later"
    register.export(people, world.approvals, folder, since=0, until=time.time() + 1)
    assert register.verify(folder)[0] == 1
