"""The bill book by itself: what it takes, what it holds back, and what it says to
PrivateVault. With the real PrivateVault it is in tests/test_bills_process.py. The
numbers are those of the attacks in PrivateVault's ADR 0082.
"""

from __future__ import annotations

import random
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest

from cbrain.payments.accounts import Account, Claim, PaymentDataError
from cbrain.payments.bills import COLUMNS, Bill, Bills, BillsClient, read_bills
from cbrain.payments.book import Book, create_app

ROOT = Path(__file__).resolve().parents[1]
GUPTA = Account("HDFC0001234", "50100011112222")
VERMA = Account("SBIN0004321", "000405060708")
HELD = "it looks like an earlier one, and nobody has signed"


def bill(number: str = "BILL-1", invoice: str = "INV-4821", **more: Any) -> Bill:
    account = more.pop("to", GUPTA)
    values: dict[str, Any] = {
        "vendor": "Gupta Traders",
        "date": "26-12-2026",
        "ifsc": account.ifsc,
        "account": account.number,
        "paise": 4500000,
        "whole": None,
        "closed": "",
    }
    return Bill.read(bill=number, invoice=invoice, **values | more)


class Clock:
    now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def bills(tmp_path):
    book = Book(tmp_path / "book.db")
    book.learn("steel", [Claim("", "Gupta Traders", GUPTA), Claim("", "Verma", VERMA)])
    return Bills(tmp_path / "book.db", clock=Clock())


def write(bills: Bills, *found: Bill) -> Any:
    return bills.write("steel", found, by="meena")


def why_not(bills: Bills, number: str) -> str | None:
    said = bills.ask("steel", number)
    assert said is not None
    assert said["payable"] is ("why" not in said)
    why: str | None = said.get("why")
    return why


def sign(bills: Bills, number: str) -> None:
    (one,) = [w for w in bills.waiting("steel") if w.signed["bill"] == number]
    bills.two_bills("steel", one.signed)


# ------------------------------------------------------------ what PrivateVault hears


def test_a_bill_is_told_as_the_books_have_it(bills):
    said = write(bills, bill(), bill("BILL-2", "V/77", vendor="Verma", to=VERMA))
    assert (said.new, said.corrected, said.as_before) == (2, 0, 0)
    assert bills.ask("steel", "BILL-2") == {
        "id": "BILL-2",
        "version": 1,
        "payable": True,
        "minor_units": 4500000,
        "currency": "INR",
        "to": {"bank account": ["000405060708"], "IFSC": ["SBIN0004321"]},
    }
    # The first time that PrivateVault heard it is kept.
    first, bills._clock.now = bills._clock.now, bills._clock.now + 60
    bills.ask("steel", "BILL-2")
    with sqlite3.connect(bills.path) as db:
        told = db.execute("SELECT bill, told_at FROM bills ORDER BY seq").fetchall()
    assert told == [("BILL-1", None), ("BILL-2", first)]
    for other in ("bill-1", "BILL-1 ", "BILL-01", "1"):
        assert bills.ask("steel", other) is None
    with pytest.raises(LookupError, match="no bills of exports"):
        bills.ask("exports", "BILL-1")


def test_a_correction_is_a_new_version_of_the_same_bill(bills):
    write(bills, bill())
    assert write(bills, bill()).as_before == 1
    assert write(bills, bill(paise=4400000)).corrected == 1
    said = bills.ask("steel", "BILL-1")
    assert (said["version"], said["minor_units"]) == (2, 4400000)
    write(bills, bill(paise=4400000, closed="paid by cheque 004821"))
    assert why_not(bills, "BILL-1") == "the office has closed it: paid by cheque 004821"
    assert bills.waiting("steel") == []
    write(bills, bill(paise=4400000))
    assert why_not(bills, "BILL-1") is None
    assert bills.ask("steel", "BILL-1")["version"] == 4


# --------------------------------------------------- 17 and 18: one invoice, two bills


@pytest.mark.parametrize(
    "number",
    [
        *("INV-4821", "inv 04821", "INV\u20134821", "INV4821", "INV/48-21"),
        *("inv.4821.", "\uff29\uff2e\uff36-\uff14821", "INV-004821"),
    ],
)
def test_the_same_invoice_in_the_books_twice_waits(bills, number):
    write(bills, bill(), bill("BILL-2", number, paise=100))
    assert why_not(bills, "BILL-1") is None
    assert (why_not(bills, "BILL-2") or "").startswith(HELD)
    (one,) = bills.waiting("steel")
    assert one.by == "meena"
    assert one.signed == {
        "bill": "BILL-2",
        "vendor_name": "Gupta Traders",
        "to_pay_paise": 100,
        "this_bill": f"BILL-2: Gupta Traders, {number} of 26-12-2026, \u20b91 to"
        f" {GUPTA}",
        "looks_like": f"BILL-1: Gupta Traders, INV-4821 of 26-12-2026, \u20b945,000 to"
        f" {GUPTA}",
    }
    sign(bills, "BILL-2")
    assert why_not(bills, "BILL-1") is why_not(bills, "BILL-2") is None


@pytest.mark.parametrize(
    ("one", "other"), [("26-27/0012", "26-27/12"), ("26-27/0012", "26270012")]
)
def test_signs_and_zeros_in_the_middle(bills, one, other):
    write(bills, bill("BILL-1", one), bill("BILL-2", other))
    assert len(bills.waiting("steel")) == 1


def test_the_same_invoice_under_two_names_with_one_account_waits(bills):
    moved = Account("UTIB0000001", f"00{GUPTA.number}")  # their bank has merged
    write(
        bills,
        bill(),
        bill("BILL-2", vendor="Gupta & Sons"),
        bill("BILL-3", vendor="G Trading", to=moved),
    )
    assert [w.signed["bill"] for w in bills.waiting("steel")] == ["BILL-2", "BILL-3"]
    # One signature is about all that it looks like.
    assert bills.waiting("steel")[1].signed["looks_like"].count("BILL-") == 2
    sign(bills, "BILL-3")
    assert why_not(bills, "BILL-3") is None and why_not(bills, "BILL-2")


def test_a_vendor_that_has_moved_to_another_account_waits_too(bills):
    write(bills, bill(), bill("BILL-2", to=Account("UTIB0000001", "912010055556666")))
    assert [w.signed["bill"] for w in bills.waiting("steel")] == ["BILL-2"]


def test_each_firm_has_its_own_bills(bills, group):
    with pytest.raises(LookupError, match="no bills of any firm"):
        bills.ask(None, "BILL-1")
    write(bills, bill())
    bills.write("exports", [bill("BILL-2", "INV-1")], by="ravi")
    assert bills.waiting("steel") == bills.waiting("exports") == []
    assert bills.ask("steel", "BILL-2") is None
    # One PrivateVault for both firms knows a bill by its ID alone.
    assert bills.ask(None, "BILL-2")["payable"] and bills.ask(None, "BILL-1")["payable"]
    assert bills.ask(None, "BILL-9") is None
    with pytest.raises(PaymentDataError, match="BILL-1 is a bill of steel"):
        bills.write("exports", [bill("BILL-4", "X"), bill(paise=7)], by="ravi")
    assert bills.ask(None, "BILL-4") is None


# ------------------------------------------- one invoice, two companies of one owner


@pytest.fixture()
def group(bills):
    """A second firm in the same book, with the same vendors."""
    Book(bills.path).learn(
        "exports", [Claim("", "Gupta Traders", GUPTA), Claim("", "Verma", VERMA)]
    )

    def write_there(*found: Bill) -> Any:
        return bills.write("exports", found, by="ravi")

    return write_there


def exports_waits(bills: Bills, number: str) -> bool:
    said = bills.ask("exports", number)
    assert said is not None
    return bool(said.get("why", "").startswith(HELD))


@pytest.mark.parametrize(
    "there",
    [
        bill("EX-1"),
        bill("EX-1", "inv 04821", paise=100),
        bill("EX-1", vendor="Gupta & Sons"),
        bill("EX-1", to=Account("UTIB0000001", "912010055556666")),
        bill("EX-1", whole=9000000),
    ],
)
def test_one_invoice_in_two_companies_waits(bills, group, there):
    write(bills, bill())
    group(there)
    assert why_not(bills, "BILL-1") is None and exports_waits(bills, "EX-1")
    assert bills.waiting("steel") == []
    (one,) = bills.waiting("exports")
    assert one.by == "ravi" and one.signed["this_bill"].startswith("EX-1: ")
    assert one.signed["looks_like"] == (
        f"BILL-1: Gupta Traders, INV-4821 of 26-12-2026, \u20b945,000 to {GUPTA},"
        " in the books of steel"
    )
    with pytest.raises(PaymentDataError, match="not as they were signed"):
        bills.two_bills("steel", one.signed)
    bills.two_bills("exports", one.signed)
    assert not exports_waits(bills, "EX-1")


def test_the_other_companys_paid_bill_counts_after_a_correction(bills, group):
    write(bills, bill())
    assert why_not(bills, "BILL-1") is None  # and PrivateVault has it paid
    write(bills, bill(invoice="INV-9"))
    group(bill("EX-1"))
    (one,) = bills.waiting("exports")
    assert one.signed["looks_like"].endswith(
        ", in the books of steel, before it was corrected"
    )


def test_an_invoice_booked_in_the_wrong_company(bills, group):
    """Closed there and entered here. It may have been paid there, so somebody says."""
    write(bills, bill(closed="belongs to exports"))
    group(bill("EX-1"))
    (one,) = bills.waiting("exports")
    assert "closed: belongs to exports, in the books of" in one.signed["looks_like"]
    bills.two_bills("exports", one.signed)
    assert not exports_waits(bills, "EX-1")


def test_instalments_in_two_companies_do_not_count_as_one_invoice(bills, group):
    """Each list alone is right: 60 and 100 of an invoice of 100."""
    write(bills, part("BILL-1", 60))
    group(part("EX-1", 100))
    assert exports_waits(bills, "EX-1")
    write(bills, part("BILL-2", 40))  # its own second part asks nobody ...
    assert [w.signed["bill"] for w in bills.waiting("steel")] == ["BILL-2"]
    assert bills.waiting("steel")[0].signed["looks_like"].startswith("EX-1: ")


def test_the_same_sum_in_the_other_company_is_pointed_out(bills, group):
    write(bills, bill(), bill("BILL-2", "INV-5", paise=7))
    said = group(bill("EX-1", "INV-6"), bill("EX-2", "INV-7", vendor="Verma", to=VERMA))
    assert said.same_sum == [
        "EX-1: the same amount to the same account as BILL-1, in the books of steel"
    ]
    assert bills.waiting("exports") == []


def test_ordinary_bills_of_two_companies_wait_for_nobody(bills, group):
    write(bills, bill(), bill("BILL-2", "V/1", vendor="Verma", to=VERMA))
    group(bill("EX-1", "INV-4822"), bill("EX-2", "V/2", vendor="Verma", to=VERMA))
    group(bill("EX-3", vendor="Verma", to=VERMA))  # the number of another vendor's bill
    assert bills.waiting("exports") == bills.waiting("steel") == []


def test_two_companies_at_the_same_moment(bills, group):
    with ThreadPoolExecutor(8) as pool:
        for n in range(20):
            one = pool.submit(write, bills, bill(f"A-{n}", f"X-{n}"))
            other = pool.submit(group, bill(f"B-{n}", f"x {n}"))
            one.result(), other.result()
    waiting = len(bills.waiting("steel")) + len(bills.waiting("exports"))
    payable = [
        x for n in range(20) for x in "AB" if bills.ask(None, f"{x}-{n}")["payable"]
    ]
    assert waiting == len(payable) == 20


def test_a_book_from_before_is_compared_too(bills, group):
    """Two firms could have the same invoice, and once even the same ID."""
    write(bills, bill())
    with sqlite3.connect(bills.path) as db:
        columns = "vendor_id, vendor, invoice, parts, joined, day, ifsc, number, paise"
        db.execute(
            f"INSERT INTO bills (firm, bill, version, latest, {columns}, closed, by,"
            f" at) SELECT 'exports', bill, 1, 1, {columns}, closed, by, at FROM bills"
        )
        db.execute("CREATE INDEX bills_by_parts ON bills (firm, parts)")
    again = Bills(bills.path, clock=Clock())
    assert why_not(again, "BILL-1") is None and exports_waits(again, "BILL-1")
    with sqlite3.connect(bills.path) as db:
        indexes = {row[1] for row in db.execute("PRAGMA index_list(bills)")}
    assert "bills_by_parts" not in indexes and "bills_same_parts" in indexes


@pytest.mark.parametrize(
    "other",
    [
        bill("BILL-2", "INV-4822"),
        bill("BILL-2", vendor="Verma", to=VERMA),  # attack 15
        bill("BILL-2", "INV-48210"),
        bill("BILL-2", "INW-4821"),
    ],
)
def test_two_ordinary_bills_wait_for_nobody(bills, other):
    write(bills, bill(), other)
    assert bills.waiting("steel") == []
    assert why_not(bills, "BILL-2") is None


def test_the_same_amount_again_is_shown_and_let_through(bills):
    said = write(
        bills,
        bill(),
        bill("BILL-2", "INV-5000", date="25-01-2027"),
        bill("BILL-3", "INV-5001", date="26-02-2027"),
        bill("BILL-4", "INV-5002", paise=4500001),
    )
    assert said.same_sum == [
        "BILL-1: the same amount to the same account as BILL-2",
        "BILL-2: the same amount to the same account as BILL-1",
    ]
    assert why_not(bills, "BILL-2") is None
    assert write(bills, bill("BILL-2", "INV-5000", date="25-01-2027")).same_sum == []
    # One that waits is not pointed out as well.
    assert write(bills, bill("BILL-5", "INV-5002", paise=4500001)).same_sum == []


def test_an_account_that_the_owner_does_not_know_is_named(bills):
    lost = Account("SBIN0004321", "405060708")  # Excel drops the zeros at the start
    said = write(bills, bill(), bill("BILL-2", "V/1", vendor="Verma", to=lost))
    assert said.unknown_accounts == ["BILL-2: SBIN0004321 / 405060708"]


# ----------------------------------------------------- a correction is no way around it


def test_a_paid_bill_that_is_corrected_away_is_not_forgotten(bills):
    """The office does it by mistake: an export that numbers its lines anew."""
    write(bills, bill())
    assert why_not(bills, "BILL-1") is None  # and PrivateVault has it paid
    write(bills, bill("BILL-1", "INV-9"), bill("BILL-2", "INV-4821"))
    assert (why_not(bills, "BILL-2") or "").startswith(HELD)
    (one,) = bills.waiting("steel")
    assert one.signed["looks_like"].endswith("before it was corrected")


def test_a_typing_mistake_that_nobody_has_paid_asks_nobody(bills):
    write(bills, bill("BILL-1", "INV-4281"))
    write(bills, bill("BILL-1", "INV-4821"), bill("BILL-2", "INV-4281"))
    assert bills.waiting("steel") == []
    assert why_not(bills, "BILL-1") is why_not(bills, "BILL-2") is None


def test_a_correction_of_the_first_does_not_free_the_second(bills):
    write(bills, bill(), bill("BILL-2"))
    assert why_not(bills, "BILL-1") is None
    write(bills, bill(paise=4400000))
    waiting = [w.signed["bill"] for w in bills.waiting("steel")]
    assert waiting == ["BILL-2", "BILL-1"]


def test_a_yes_is_for_the_bills_as_they_were(bills):
    write(bills, bill(), bill("BILL-2"))
    (asked,) = bills.waiting("steel")
    write(bills, bill("BILL-2", paise=99))
    with pytest.raises(PaymentDataError, match="not as they were signed"):
        bills.two_bills("steel", asked.signed)
    sign(bills, "BILL-2")
    assert bills.waiting("steel") == []
    with pytest.raises(PaymentDataError, match="not as they were signed"):
        sign_again = asked.signed | {"to_pay_paise": 99}
        bills.two_bills("steel", sign_again)
    # And a change after the yes is asked about once more.
    write(bills, bill("BILL-2", paise=98))
    assert len(bills.waiting("steel")) == 1


@pytest.mark.parametrize("name", ["bill", "vendor_name", "this_bill", "looks_like"])
def test_other_words_than_the_books_are_not_taken(bills, name):
    write(bills, bill(), bill("BILL-2"))
    (asked,) = bills.waiting("steel")
    with pytest.raises(PaymentDataError, match="not as they were signed"):
        bills.two_bills("steel", asked.signed | {name: "BILL-7: another one"})
    with pytest.raises(PaymentDataError, match="not as they were signed"):
        bills.two_bills("exports", asked.signed)
    assert len(bills.waiting("steel")) == 1


def test_a_closed_bill_still_counts(bills):
    """It was paid by cheque. The same invoice again is not to be paid as well."""
    write(bills, bill(closed="paid by cheque"), bill("BILL-2"))
    (one,) = bills.waiting("steel")
    assert one.signed["looks_like"].endswith("closed: paid by cheque")
    write(bills, bill("BILL-2", closed="the same as BILL-1"))
    assert bills.waiting("steel") == []


# --------------------------------------------------------------------- 16: instalments


def part(number: str, paise: int, whole: int = 100, **more: Any) -> Bill:
    return bill(number, paise=paise, whole=whole, **more)


def test_instalments_are_never_more_than_the_invoice(bills):
    write(bills, part("BILL-1", 60), part("BILL-2", 40))
    assert why_not(bills, "BILL-1") is why_not(bills, "BILL-2") is None
    with pytest.raises(PaymentDataError) as refused:
        write(bills, bill("BILL-9", "V/9"), part("BILL-3", 1, invoice="inv 04821"))
    assert str(refused.value) == (
        "BILL-3: the instalments of inv 04821 come to \u20b91.01, and the invoice to"
        " \u20b91: BILL-1, BILL-2, BILL-3"
    )
    assert bills.ask("steel", "BILL-9") is None  # all of the file or none


def test_the_whole_is_one_number(bills):
    write(bills, part("BILL-1", 60))
    with pytest.raises(PaymentDataError, match="comes to .*2 here, and to .*1 at BILL"):
        write(bills, part("BILL-2", 60, 200))
    # The office corrects the invoice, on all of its parts at once.
    write(bills, part("BILL-1", 60, 200), part("BILL-2", 140, 200))


def test_a_part_that_may_be_paid_counts_with_the_most_it_was(bills):
    write(bills, part("BILL-1", 60))
    write(bills, part("BILL-1", 10), part("BILL-2", 90))  # nobody had asked for it
    assert why_not(bills, "BILL-2") is None
    write(bills, part("BILL-2", 10))
    with pytest.raises(PaymentDataError, match="come to .*1.10"):
        write(bills, part("BILL-3", 10))
    write(bills, part("BILL-2", 10, closed="cancelled"))
    with pytest.raises(PaymentDataError, match="come to .*1.10"):
        write(bills, part("BILL-3", 10))


def test_a_part_and_a_whole_of_one_number_wait(bills):
    write(bills, bill(paise=100), part("BILL-2", 50), part("BILL-3", 50))
    waiting = bills.waiting("steel")
    assert [w.signed["bill"] for w in waiting] == ["BILL-2", "BILL-3"]
    assert ", a part of \u20b91" in waiting[0].signed["this_bill"]


# ------------------------------------------------------------------ all of it at random


def test_no_way_through_pays_one_invoice_twice(tmp_path):
    """Whatever is written, corrected and asked in whatever order, by two companies of
    one owner: of two bills with one number, both are told as payable only after a
    signature about them, and the parts of an invoice never come to more than it."""
    firms = {"B": "steel", "E": "exports"}
    for seed in range(60):
        dice = random.Random(seed)
        path = tmp_path / f"{seed}.db"
        for firm in firms.values():
            Book(path).learn(firm, [Claim("", "Gupta Traders", GUPTA)])
        bills = Bills(path)
        write(bills, bill("B-0", "INV-0"))
        bills.write("exports", [bill("E-0", "INV-7")], by="ravi")
        for _ in range(60):
            number = f"{dice.choice('BE')}-{dice.randrange(3)}"
            firm = firms[number[0]]
            what = dice.random()
            if what < 0.5:
                whole = dice.choice([None, None, 100])
                new = bill(
                    number,
                    dice.choice(["INV-1", "inv 01", "INV-2"]),
                    paise=dice.choice([30, 50, 70]),
                    whole=whole,
                    vendor=dice.choice(["Gupta Traders", "Gupta & Sons"]),
                    closed=dice.choice(["", "", "", "cheque"]),
                )
                try:
                    bills.write(firm, [new], by="meena")
                except PaymentDataError as exc:
                    assert "the instalments of" in str(exc)
            elif what < 0.9:
                bills.ask(dice.choice([firm, None]), number)
            else:
                for one in bills.waiting(firm)[:1]:
                    bills.two_bills(firm, one.signed)
        with sqlite3.connect(path) as db:
            signed = set(db.execute("SELECT earlier, later FROM two_bills"))
            told = db.execute(
                "SELECT seq, bill, invoice, whole, paise, vendor FROM bills"
                " WHERE told_at IS NOT NULL ORDER BY seq"
            ).fetchall()
        parts: dict[tuple[str, str, str], dict[str, int]] = {}
        for _, name, invoice, whole, paise, vendor in told:
            if whole is not None:
                key = (name[0], vendor, invoice[-1])
                most = parts.setdefault(key, {})
                most[name] = max(paise, most.get(name, 0))
        assert all(sum(most.values()) <= 100 for most in parts.values()), seed
        for a, b in combinations(told, 2):
            one_invoice = a[2][-1] == b[2][-1] and a[1] != b[1]
            both_parts = (
                a[3] is not None
                and b[3] is not None
                and (a[1][0], a[5]) == (b[1][0], b[5])
            )
            if one_invoice and not both_parts:
                assert (a[0], b[0]) in signed, (seed, a, b)


def test_two_offices_at_the_same_moment(bills):
    with ThreadPoolExecutor(8) as pool:
        for n in range(20):
            pair = [bill(f"A-{n}", f"X-{n}"), bill(f"B-{n}", f"x {n}")]
            list(pool.map(lambda one: write(bills, one), pair))
    waiting = bills.waiting("steel")
    assert len(waiting) == 20
    payable = [n for n in range(20) for x in "AB" if why_not(bills, f"{x}-{n}") is None]
    assert payable == list(range(20))


# --------------------------------------------------------------------------- the button


def test_the_button_stops_the_bills_too(bills, tmp_path):
    write(bills, bill(), bill("BILL-2"))
    (asked,) = bills.waiting("steel")
    book = Book(tmp_path / "book.db")
    book.stop("1" * 64, "Mr Sharma")
    assert why_not(bills, "BILL-1") == "everything is stopped, by Mr Sharma"
    with pytest.raises(PaymentDataError, match="stopped, by Mr Sharma"):
        bills.two_bills("steel", asked.signed)
    book.restart("1" * 64)
    assert why_not(bills, "BILL-1") is None


# ------------------------------------------------------------------------- the file


def lines(*rows: str, header: str = ",".join(COLUMNS)) -> bytes:
    return "\n".join([header, *rows, ""]).encode()


GOOD = 'BILL-1,"Gupta, Ram",INV-1,26-12-2026,HDFC0001234,50100011112222,45000.50,,'


def test_a_file_of_bills_is_read():
    content = lines(
        GOOD,
        "BILL-2,Verma,V/2,01-01-2027,sbin0004321,000405060708,500,1000,",
        "BILL-3,Verma,V/3,01-01-2027,SBIN0004321,000405060708,500,,paid by hand",
        "",
    )
    first, second, third = read_bills(b"\xef\xbb\xbf" + content)
    assert (first.vendor, first.paise, first.whole) == ("Gupta, Ram", 4500050, None)
    assert (second.account, second.whole, second.closed) == (VERMA, 100000, "")
    assert (second.day, third.closed) == ("2027-01-01", "paid by hand")


def test_the_example_is_one(bills):
    content = (ROOT / "deploy/bills.example.csv").read_bytes()
    assert write(bills, *read_bills(content)).new == 4
    assert bills.waiting("steel") == []


@pytest.mark.parametrize(
    ("changed", "complaint"),
    [
        (("BILL-1,", "BILL 1,"), "no bill ID"),
        (("BILL-1,", ","), "no bill ID"),
        (("INV-1", "\u092c\u093f\u0932-1"), "English letters and digits"),
        (("INV-1", "\u0410-1"), "English letters and digits"),
        (("INV-1", "--"), "formula|only signs"),
        (("INV-1", "./"), "only signs"),
        (("INV-1", ""), "empty"),
        (("26-12-2026", "12-26-2026"), "not like 31-12-2026"),
        (("26-12-2026", "26/12/2026"), "not like 31-12-2026"),
        (("26-12-2026", "6-12-2026"), "not like 31-12-2026"),
        (("26-12-2026", "2026-12-26"), "not like 31-12-2026"),
        (("HDFC0001234", "HDFC1234"), "not an IFSC"),
        (("50100011112222", "5.01E+13"), "Excel has rounded"),
        (("45000.50", "45,000.50"), "columns"),
        (("45000.50", "0"), "zero"),
        (("45000.50", "-45000"), "not like 125000.50"),
        (("45000.50,,", "45000.50,45000,"), "not more than the whole"),
        (('"Gupta, Ram"', "=cmd"), "formula"),
        (('"Gupta, Ram"', "Gupta\u202e"), "hidden character"),
    ],
)
def test_a_line_that_is_not_certain_stops_the_file(changed, complaint):
    with pytest.raises(PaymentDataError, match=complaint) as refused:
        read_bills(lines(GOOD.replace(*changed)))
    assert str(refused.value).startswith("line 2: ")


def test_all_bad_lines_are_told_at_once():
    with pytest.raises(PaymentDataError, match="(?s)line 3: .*line 4: .*on line 2 a"):
        read_bills(lines(GOOD, GOOD.replace("INV-1", "?"), GOOD))


@pytest.mark.parametrize(
    ("content", "complaint"),
    [
        (b"", "the first line must be"),
        (lines(GOOD, header="bill,vendor"), "the first line must be"),
        (lines(), "no bill in the file"),
        (b"PK\x03\x04", "an Excel file"),
        (b"\xff\xfe", "utf-8"),
        (lines(GOOD + '"x"y'), "CSV"),
    ],
)
def test_what_is_no_file_of_bills_is_named(content, complaint):
    with pytest.raises(PaymentDataError, match=complaint):
        read_bills(content)


# ---------------------------------------------------------------- 21: who may do what


READ, WRITE, STOP, ASK = "r" * 32, "w" * 32, "s" * 32, "a" * 32
BILLS, ASK_BILLS = "b" * 32, "q" * 32
HERE = "/v1/firms/steel/bills"


@pytest.fixture()
def call(bills, tmp_path):
    testclient = pytest.importorskip("starlette.testclient")
    tokens = {
        "read_token": READ,
        "write_token": WRITE,
        "stop_token": STOP,
        "ask_token": ASK,
        "bills_token": BILLS,
        "ask_bills_token": ASK_BILLS,
    }
    http = testclient.TestClient(
        create_app(Book(tmp_path / "book.db"), bills=bills, **tokens)
    )

    def call(method: str, path: str, token: str, body: Any = None) -> Any:
        headers = {"Authorization": f"Bearer {token}"}
        return http.request(method, path, headers=headers, json=body)

    return call


ROW = {
    "bill": "BILL-1",
    "vendor": "Gupta Traders",
    "invoice": "INV-1",
    "date": "26-12-2026",
    "ifsc": GUPTA.ifsc,
    "account": GUPTA.number,
    "paise": 100,
    "whole": None,
    "closed": "",
}
QUESTION = {"spec": "pv-bill-question/0.1", "question": "1" * 64, "bill": "BILL-1"}


def test_each_token_opens_its_own_door(call, bills):
    listed = {"by": "meena", "bills": [ROW]}
    for token in ("", "None", READ, WRITE, STOP, ASK, ASK_BILLS):
        assert call("PUT", HERE, token, listed).status_code == 401
        assert call("GET", HERE, token).status_code == 401
    assert bills.waiting("steel") == []
    assert call("PUT", HERE, BILLS, listed).json()["new"] == 1
    for token in ("", READ, WRITE, STOP, ASK, BILLS):
        assert call("POST", HERE, token, QUESTION).status_code == 401
    assert call("POST", HERE, ASK_BILLS, QUESTION).json()["bill"]["payable"] is True
    for token in ("", READ, STOP, ASK, BILLS, ASK_BILLS):
        assert call("POST", "/v1/two-bills", token, {}).status_code == 401
    # And the two new ones open nothing that was there before.
    for method, path in (
        ("GET", "/v1/vendors?firm=steel"),
        ("GET", "/v1/stop"),
        ("POST", "/v1/stop"),
        ("POST", "/v1/restart"),
        ("POST", "/v1/accounts"),
        ("POST", "/v1/passed"),
        ("POST", "/v1/firms/steel/payments"),
    ):
        for token in (BILLS, ASK_BILLS):
            assert call(method, path, token, {}).status_code == 401, path


def test_what_is_no_question_gets_no_answer(call, bills):
    write(bills, bill())
    answer = call("POST", HERE, ASK_BILLS, QUESTION).json()
    assert set(answer) == {"spec", "question", "bill"}
    assert (answer["spec"], answer["question"]) == ("pv-bill-answer/0.1", "1" * 64)
    unknown = call("POST", HERE, ASK_BILLS, QUESTION | {"bill": "BILL-7"})
    assert (unknown.status_code, unknown.json()["bill"]) == (200, None)
    elsewhere = HERE.replace("steel", "exports")
    assert call("POST", elsewhere, ASK_BILLS, QUESTION).status_code == 404
    assert call("POST", "/v1/bills", ASK_BILLS, QUESTION).json() == answer
    assert call("POST", "/v1/bills", BILLS, QUESTION).status_code == 401
    for wrong in (
        {},
        [],
        None,
        QUESTION | {"spec": "pv-bill-question/9"},
        QUESTION | {"question": "today"},
        QUESTION | {"question": 1},
        QUESTION | {"bill": 1},
        QUESTION | {"more": 1},
    ):
        assert call("POST", HERE, ASK_BILLS, wrong).status_code == 422, wrong


def test_what_is_no_list_of_bills_is_not_taken(call, bills):
    for wrong in (
        {},
        [],
        None,
        {"by": "", "bills": [ROW]},
        {"by": "meena", "bills": [ROW], "more": 1},
        {"by": "meena", "bills": {"BILL-1": ROW}},
        *(
            {"by": "meena", "bills": [ROW | change]}
            for change in (
                {"more": 1},
                {"bill": 1},
                {"paise": "100"},
                {"paise": 100.0},
                {"paise": True},
                {"paise": 0},
                {"whole": 99},
                {"whole": "100"},
                {"account": 50100011112222},
                {"date": "2026-12-26"},
                {"vendor": "\u202e"},
                {"closed": None, "invoice": None},
            )
        ),
    ):
        assert call("PUT", HERE, BILLS, wrong).status_code == 422, wrong
    twice = {"by": "meena", "bills": [ROW, ROW]}
    assert "twice" in call("PUT", HERE, BILLS, twice).json()["error"]
    elsewhere = HERE.replace("steel", "exports")
    listed = {"by": "meena", "bills": [ROW]}
    assert call("PUT", elsewhere, BILLS, listed).status_code == 409
    write(bills, bill(), bill("BILL-2"))
    (asked,) = call("GET", HERE, BILLS).json()["waiting"]
    signed = {"firm": "steel", **asked["signed"]}
    for wrong in (
        {},
        None,
        signed | {"more": 1},
        asked["signed"],
        signed | {"bill": []},
    ):
        assert call("POST", "/v1/two-bills", WRITE, wrong).status_code == 422, wrong
    lied = signed | {"looks_like": "BILL-9: something else"}
    assert call("POST", "/v1/two-bills", WRITE, lied).status_code == 409
    assert call("POST", "/v1/two-bills", WRITE, signed).json() == {"two_bills": True}
    assert call("POST", "/v1/two-bills", WRITE, signed).status_code == 409


@pytest.mark.parametrize(
    "answer",
    [None, {}, {"waiting": [{}]}, {"new": 1}, OSError("away"), ValueError("x")],
)
def test_an_answer_that_is_none_is_no_list(monkeypatch, answer):
    def call(*_: Any, **__: Any) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    office = BillsClient("https://book.example", firm="steel", token=BILLS)
    monkeypatch.setattr(BillsClient, "_call", call)
    with pytest.raises(PaymentDataError, match="does not answer"):
        office.write([bill()], by="meena")
    with pytest.raises(PaymentDataError, match="does not answer"):
        office.waiting()


def test_a_book_without_bills_has_no_such_door(tmp_path):
    testclient = pytest.importorskip("starlette.testclient")
    book = Book(tmp_path / "book.db")
    http = testclient.TestClient(create_app(book, read_token=READ, write_token=WRITE))
    headers = {"Authorization": f"Bearer {WRITE}"}
    assert http.post("/v1/two-bills", headers=headers, json={}).status_code == 404
    with pytest.raises(ValueError, match="must differ"):
        create_app(book, read_token=READ, write_token=WRITE, bills_token=WRITE)
