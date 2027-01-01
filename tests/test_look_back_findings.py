"""What the look-back page finds in a list of payments, and what it says about it."""

from __future__ import annotations

import csv as csv_file
import io
import json
import os
import random
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unicodedata import normalize

import pytest
from desk_world import chromium
from look_back_world import HEAD, PAGE, LookBack, csv
from look_back_year import LIMIT, Year

from cbrain.payments.bills import _comparable

pytestmark = pytest.mark.skipif(
    os.environ.get("CBRAIN_BROWSER") != "1", reason="set CBRAIN_BROWSER=1"
)
SAME = json.loads((Path(__file__).parent / "data" / "same_invoice.json").read_text())
STEEL, ROADS = "Sample Steel", "Sample Roadways"
OLD, NEW, THIRD = "50100000001111", "50100000002222", "50100000003333"


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    with chromium() as found:
        yield found


@pytest.fixture
def page(browser: Any) -> Iterator[LookBack]:
    look = LookBack(browser)
    yield look
    look.context.close()
    assert look.errors == []


def paid(
    day: str,
    vendor: str = STEEL,
    invoice: str = "",
    rupees: object = 50000,
    account: str = OLD,
    status: str = "Paid",
) -> list[object]:
    return [day, vendor, account, invoice, rupees, "", status]


def give(page: LookBack, *rows: list[object], firm: str = "") -> None:
    """Lines 2, 3, 4 and so on."""
    page.give(f"{firm or 'year'}.csv", csv(*rows))
    if firm:
        page.page.locator("#payments .file").last.get_by_label("Company").fill(firm)
        page.page.locator("#payments .file").last.get_by_label("Company").blur()


# ------------------------------------------------------------- one invoice paid twice


def test_the_page_and_the_bill_book_compare_invoices_alike(page: LookBack) -> None:
    dice = random.Random(7)
    made = [
        "".join(dice.choices("0012aB-/ .", k=dice.randint(1, 9))) for _ in range(800)
    ]
    texts = [text for a, b, _ in SAME for text in (a, b)]
    texts += [text for text in made if re.search(r"[0-9a-zA-Z]", text)]
    ours = page.page.evaluate("(texts) => texts.map(comparable)", texts)
    assert ours == [list(_comparable(text)) for text in texts]
    for a, b, same in SAME:
        (one, two), (three, four) = _comparable(a), _comparable(b)
        assert (one == three or two == four) is same, (a, b)


def test_one_invoice_paid_twice_is_found_in_every_spelling(page: LookBack) -> None:
    give(
        page,
        paid("2025-04-03", invoice="INV-0042"),
        paid("2025-08-14", invoice="inv/42"),
        paid("2025-08-15", invoice="INV-43"),
        paid("2025-08-16", ROADS, "INV-42", account=NEW),
    )
    found = page.look()["findings"]
    assert [(one["kind"], one["lines"], one["marked"]) for one in found] == [
        ("twice", [2, 3], [3])
    ]
    assert found[0]["paise"] == 5_000_000
    assert "The invoice number is typed in two ways." in found[0]["asks"]
    assert "one invoice, two, or two parts of one?" in found[0]["asks"]


def test_the_signs_in_a_number_may_be_missing(page: LookBack) -> None:
    give(
        page,
        paid("2025-04-03", invoice="26-27/0012"),
        paid("2025-08-14", invoice="26270012"),
    )
    assert page.kinds() == [("twice", [2, 3])]


@pytest.mark.parametrize("account", [NEW, ""])
def test_the_second_payment_may_have_gone_elsewhere(
    page: LookBack, account: str
) -> None:
    give(
        page,
        paid("2025-04-03", invoice="INV-42"),
        paid("2025-08-14", invoice="INV-42", account=account),
    )
    assert page.kinds()[0] == ("twice", [2, 3])


def test_another_name_with_the_same_account_is_the_same_vendor(page: LookBack) -> None:
    give(
        page,
        paid("2025-04-03", "Sample Steel", "INV-42"),
        paid("2025-06-03", "S. S. Traders", "INV-42"),
    )
    twice, shared = page.look()["findings"]
    assert (twice["kind"], twice["lines"], shared["kind"]) == (
        "twice",
        [2, 3],
        "shared",
    )
    assert "The vendor has two names, and the account is the same." in twice["asks"]


def test_two_companies_of_one_owner_that_pay_one_invoice(page: LookBack) -> None:
    give(page, paid("2025-04-03", invoice="INV-42"), firm="Sample Forge")
    give(page, paid("2025-04-20", invoice="INV-42"), firm="Sample Castings")
    (one,) = page.look()["findings"]
    assert one["kind"] == "twice"
    assert one["asks"].startswith("Two companies paid it.")
    said = page.read()
    assert "Sample Forge, Sample Castings" in said
    assert re.search(r"20 Apr 2025\s+Sample Castings\s+INV-42", said)


def test_a_bill_paid_in_full_and_once_after_tax(page: LookBack) -> None:
    give(
        page,
        paid("2025-04-03", invoice="A-1", rupees=118000),
        paid("2025-04-20", invoice="A-1", rupees=108000),
        paid("2025-04-03", invoice="B-1", rupees=118000),
        paid("2025-04-20", invoice="B-1", rupees=106000),  # more than a tenth less
        paid("2025-04-03", invoice="C-1", rupees=118000),
        paid("2025-08-02", invoice="C-1", rupees=108000),  # the numbers began again
        paid("2025-04-03", invoice="D-1", rupees=118000),
        paid("2026-03-20", invoice="D-1", rupees=118000),
    )
    look = page.look()
    twice = [one for one in look["findings"] if one["kind"] == "twice"]
    assert sorted(one["lines"] for one in twice) == [[2, 3], [8, 9]]
    (near,) = [one for one in twice if one["lines"] == [2, 3]]
    assert "differ by ₹10,000. Was tax held back" in near["asks"]
    assert near["paise"] == 10_800_000
    assert look["left"] == [
        "2 invoices with more than one payment, of different amounts:"
        " taken for instalments."
    ]


def test_the_full_amount_of_the_invoice_settles_it(page: LookBack) -> None:
    head = [*HEAD[:5], "Bill amount"]
    rows = [
        # Two halves, and an advance with a rest: together not more than the invoice.
        [*paid("2025-04-03", invoice="A-1", rupees=50000)[:5], 100000],
        [*paid("2025-05-03", invoice="A-1", rupees=50000)[:5], 100000],
        [*paid("2025-04-03", invoice="B-1", rupees=30000)[:5], 100000],
        [*paid("2025-05-03", invoice="B-1", rupees=70000)[:5], 100000],
        # An advance, and then all of it.
        [*paid("2025-04-03", invoice="C-1", rupees=30000)[:5], 100000],
        [*paid("2025-05-03", invoice="C-1", rupees=100000)[:5], 100000],
        # Another name: its sum does not settle that.
        [*paid("2025-04-03", invoice="D-1", rupees=60000)[:5], 60000],
        [*paid("2025-05-03", "S. S. Traders", "D-1", 60000)[:5], 60000],
    ]
    page.give("a.csv", csv(*rows, head=head))
    look = page.look()
    twice = [one for one in look["findings"] if one["kind"] == "twice"]
    assert [(one["lines"], one["paise"]) for one in twice] == [
        ([8, 9], 6_000_000),
        ([6, 7], 3_000_000),
    ]
    assert "for ₹1,00,000, and ₹1,30,000 went out" in twice[1]["asks"]
    assert look["left"] == [
        "2 invoices with more than one payment, of different amounts:"
        " taken for instalments."
    ]


def test_a_text_that_stands_at_every_month_is_no_invoice(page: LookBack) -> None:
    months = [paid(f"2025-{n:02d}-05", invoice="RENT 25-26") for n in range(4, 8)]
    give(page, *months)
    look = page.look()
    assert look["findings"] == []
    assert look["left"] == [
        'Sample Steel: "RENT 25-26" stands at 4 payments of the same amount,'
        " ₹2,00,000 together. Taken for a text, not for an invoice."
    ]
    page.page.get_by_role("button", name="Take away").click()
    give(page, *months[:3])
    assert page.kinds() == [("twice", [2, 3, 4])]


def test_what_came_back_was_not_paid_twice(page: LookBack) -> None:
    first = paid("2025-04-03", invoice="INV-42", status="Returned")
    give(page, first, paid("2025-04-05", invoice="INV-42"))
    assert page.kinds() == []


def test_the_report_says_when_it_does_not_know_what_came_back(page: LookBack) -> None:
    rows = [paid("2025-04-03", invoice="INV-42"), paid("2025-04-09", invoice="INV-42")]
    page.give("a.csv", csv(*(row[:6] for row in rows), head=HEAD[:6]))
    (one,) = page.look()["findings"]
    assert "First look whether the bank sent one of them back." in one["asks"]
    assert "For 2 payments nothing here says whether the bank" in page.read()
    # The statement has the same amount coming in, and does not say why.
    lines = [["2025-04-01", "x", ""], ["2025-04-04", "NEFT CR", "50,000"],
             ["2025-04-30", "x", ""]]  # fmt: skip
    page.give("b.csv", csv(*lines, head=["Date", "Text", "Money in"]), "statements")
    page.choose(2, "Text", "statements")
    (one,) = page.look()["findings"]
    assert "₹50,000 came in on 4 Apr 2025 (b.csv, line 3): is that one" in one["asks"]
    assert "First look" not in one["asks"]
    assert "nothing here says" not in page.read()


def test_two_equal_lines_of_one_day_may_be_one_payment(page: LookBack) -> None:
    line = paid("2025-04-03", invoice="INV-42")
    give(page, line, line)
    (one,) = page.look()["findings"]
    assert "is it one payment that stands in the list twice?" in one["asks"]


# --------------------------------------------------------------------------- accounts


def test_one_payment_to_a_strange_account(page: LookBack) -> None:
    days = ["2025-04-03", "2025-05-03", "2025-06-03", "2025-07-03"]
    give(
        page,
        *(paid(day, rupees=1000 + n) for n, day in enumerate(days)),
        paid("2025-05-20", rupees=400000, account=NEW),
    )
    (one,) = page.look()["findings"]
    assert (one["kind"], one["lines"], one["marked"]) == ("strange", [3, 6, 4], [6])
    assert one["paise"] == 40_000_000
    assert one["title"] == "Sample Steel: one payment to a strange account"


def test_an_account_that_changed(page: LookBack) -> None:
    give(
        page,
        paid("2025-04-03", rupees=1000),
        paid("2025-05-03", rupees=2000),
        paid("2025-06-03", rupees=3000, account=NEW),
        paid("2025-07-03", rupees=4000, account=NEW),
    )
    (one,) = page.look()["findings"]
    assert (one["kind"], one["lines"], one["marked"]) == ("changed", [3, 4], [4])
    assert (one["title"], one["paise"]) == ("Sample Steel: the account changed", 700000)
    assert "2 payments, ₹7,000 together, to the account of 3 Jun 2025." in one["asks"]


def test_a_strange_account_on_the_last_day_is_a_change(page: LookBack) -> None:
    """Nobody knows yet whether the money goes back to the old one."""
    give(
        page,
        *(paid(f"2025-0{n}-03", rupees=n) for n in range(4, 8)),
        paid("2025-08-03", rupees=9, account=NEW),
    )
    assert page.kinds() == [("changed", [5, 6])]


def test_two_accounts_in_use_side_by_side(page: LookBack) -> None:
    give(
        page,
        *(
            paid(f"2025-{n:02d}-03", rupees=n, account=OLD if n % 2 else NEW)
            for n in range(4, 11)
        ),
    )
    (one,) = page.look()["findings"]
    assert (one["kind"], one["title"]) == (
        "changed",
        "Sample Steel: 2 accounts side by side",
    )


def test_an_account_as_much_in_use_as_the_other_is_not_strange(page: LookBack) -> None:
    accounts = [OLD, NEW, NEW, OLD]
    give(page, *(paid(f"2025-0{n + 4}-03", rupees=n + 1, account=account)
                 for n, account in enumerate(accounts)))  # fmt: skip
    assert [kind for kind, _ in page.kinds()] == ["changed"]


def test_a_name_for_many_people_is_left_out(page: LookBack) -> None:
    rows = [
        paid("2025-04-03", "Salary", rupees=1000 + n, account=str(600000000 + n))
        for n in range(7)
    ]
    give(page, *rows)
    look = page.look()
    assert look["findings"] == []
    assert look["left"] == [
        "Salary: 7 accounts, ₹7,021 together. Taken for a name that stands for many."
    ]
    page.page.get_by_role("button", name="Take away").click()
    give(page, *rows[:6])
    assert [kind for kind, _ in page.kinds()] == ["changed"]


def test_one_account_with_two_names(page: LookBack) -> None:
    give(
        page,
        paid("2025-04-03", "Sample Steel Pvt Ltd", rupees=900),
        paid("2025-05-03", "M/s. Sample Steel (P) Limited", rupees=700),
        paid("2025-06-03", "Shree Sample", rupees=500),
        paid("2025-07-03", ROADS, rupees=300, account=NEW),
    )
    (one,) = page.look()["findings"]
    assert (one["kind"], one["lines"], one["paise"]) == ("shared", [2, 4], 50000)
    assert "Shree Sample: 1 payment, ₹500." in one["asks"]


# ----------------------------------------------------- pieces, and the same sum again


def test_payments_cut_into_pieces_under_the_limit(page: LookBack) -> None:
    give(
        page,
        paid("2025-04-03", rupees=490000),
        paid("2025-04-03", rupees=455000),
        paid("2025-04-03", rupees=30000),
        paid("2025-04-03", rupees=2000000),  # above the limit: somebody said yes to it
        paid("2025-05-03", rupees=490001),
        paid("2025-05-03", rupees=440000),  # not close under it
        paid("2025-06-03", rupees=490002),
        paid("2025-06-04", rupees=490003),  # the next day
        paid("2025-06-03", ROADS, rupees=490004, account=NEW),
        paid("2025-07-03", rupees=199000),
        paid("2025-07-03", rupees=185000),
        *(paid("2025-08-03", rupees=n) for n in (495000, 494000, 199001, 198000)),
    )
    # The last ones are close under both limits. The higher one has all four of them.
    last = ("pieces", [13, 14, 15, 16])
    assert page.kinds("5,00,000") == [last, ("pieces", [2, 3, 4])]
    assert page.kinds("2,00,000 ; 5,00,000") == [
        last,
        ("pieces", [2, 3, 4]),
        ("pieces", [11, 12]),
    ]
    assert page.kinds("5,00,000 ; 2,00,000") == page.kinds("2,00,000 ; 5,00,000")
    assert page.look()["blind"] == ["twice", "pieces", "unlisted"]
    asks = page.look("500000")["findings"][1]["asks"]
    assert "within the limit of ₹5,00,000, and together they are ₹9,75,000" in asks


def test_two_companies_have_a_limit_each(page: LookBack) -> None:
    give(page, paid("2025-04-03", rupees=490000), firm="Sample Forge")
    give(page, paid("2025-04-03", rupees=480000), firm="Sample Castings")
    assert page.kinds("500000") == []


def test_the_same_amount_again_without_an_invoice_number(page: LookBack) -> None:
    give(
        page,
        paid("2025-04-03", invoice="INV-1", rupees=1000),
        paid("2025-05-03", rupees=1000),
        paid("2025-04-03", invoice="INV-2", rupees=2000),
        paid("2025-04-20", invoice="INV-3", rupees=2000),  # two invoices
        paid("2025-04-03", rupees=3000),
        paid("2025-05-04", rupees=3000),  # 31 days
        *(paid(f"2025-04-{n:02d}", rupees=4000) for n in (1, 8, 15, 22)),  # a habit
        paid("2025-04-03", invoice="INV-5", rupees=5000),
        paid("2025-04-09", invoice="INV-5", rupees=5000),
        paid("2025-04-12", rupees=5000),
    )
    assert page.kinds() == [
        ("twice", [12, 13]),
        ("again", [13, 14]),
        ("again", [2, 3]),
    ]


# -------------------------------------------------------------------- the vendor list


def test_what_is_not_as_in_the_vendor_list(page: LookBack) -> None:
    give(
        page,
        paid("2025-04-03", rupees=1000),
        paid("2025-05-03", rupees=2000, account=NEW),
        paid("2025-06-03", rupees=3000, account=NEW),
        paid("2025-04-03", "Shree Sample", rupees=500, account=THIRD),
        paid("2025-06-04", rupees=11, account=""),  # a cheque
        paid("2025-04-03", "Sample Cash", rupees=40, account=""),
        paid("2025-04-03", ROADS, rupees=70, account=""),
    )
    assert "unlisted" in page.look()["blind"]
    page.give(
        "v.csv",
        csv([STEEL, OLD], [ROADS, THIRD], head=["Vendor", "Account no"]),
        "vendors",
    )
    look = page.look()
    odd = [one for one in look["findings"] if one["kind"] == "unlisted"]
    assert [(one["title"], one["lines"], one["paise"]) for one in odd] == [
        ("Sample Steel: another account than in the vendor list", [3], 500000),
        ("Shree Sample: not in the vendor list", [5], 50000),
        ("Sample Cash: not in the vendor list", [7], 4000),
    ]
    assert "The list has this account for Sample Roadways." in odd[1]["asks"]
    assert look["blind"] == ["twice", "pieces"]


# ------------------------------------------------------------------------- the report


def test_not_looked_at_is_not_none(page: LookBack) -> None:
    rows = [paid("2025-04-03", invoice="INV-1")[:5], paid("2025-05-09")[:5]]
    page.give("a.csv", csv(*rows, head=HEAD[:5]))
    page.choose(3, "not used")
    said = page.read()
    for line in (
        r"One invoice paid twice\s+0\s+₹0",
        r"One strange account, then back to the old one\s+not looked at: no account n",
        r"Cut into pieces under the approval limit\s+not looked at: no approval limit",
        r"The account changed\s+not looked at: no account numbers",
        r"One account, two vendor names\s+not looked at: no account numbers",
        r"Same amount in 30 days, without an invoice number\s+0\s+₹0",
        r"Not as in the vendor list\s+not looked at: no vendor list",
    ):
        assert re.search(line, said), line
    page.choose(4, "not used")
    page.choose(3, "Account number")
    assert re.search(r"paid twice\s+not looked at: no invoice numbers", page.read())


def test_an_approval_limit_that_is_no_amount_is_refused(page: LookBack) -> None:
    give(page, paid("2025-04-03"))
    for text in ("five lakh", "2,00,000, 5,00,000", "0", "-5"):
        page.page.get_by_label("Rupees").fill(text)
        assert "The approval limits are amounts" in page.report(), text
    page.page.get_by_label("Rupees").fill("2,00,000 ; 5,00,000")
    assert re.search(r"Cut into pieces.*\s+0\s+₹0", page.report())


def test_accounts_are_shown_by_their_end_and_told_apart(page: LookBack) -> None:
    accounts = ["50100077001111", "50100088001111"]
    give(
        page,
        *(paid(f"2025-0{n + 4}-03", rupees=n + 1, account=accounts[n // 2])
          for n in range(4)),
        paid("2025-04-03", ROADS, "INV-1", rupees=9, account=NEW),
        paid("2025-04-09", ROADS, "INV-1", rupees=9, account=NEW),
    )  # fmt: skip
    said = page.report()
    assert "…7001111" in said and "…8001111" in said and "…2222" in said
    assert "…02222" not in said
    assert not re.search(r"\d{10}", said)


def test_the_answers_go_into_the_sheet(page: LookBack) -> None:
    formula = '=HYPERLINK("x")'
    give(page, paid("2025-04-03", invoice="INV-1"), paid("2025-04-09", invoice="INV-1"))
    page.give(
        "b.csv",
        b"Date,Vendor,Account number,Invoice,Amount\n"
        b'2025-04-01,"=HYPERLINK(""x"")",600000000,A-1,"5,00,000.50"\n'
        b'2025-04-02,"=HYPERLINK(""x"")",600000000,A-1,"5,00,000.50"\n',
    )
    page.report()
    article = page.page.locator("article").nth(1)
    article.get_by_label("Money to get back").check()
    article.get_by_label("Note on 2").fill('The vendor says "yes"')
    article.get_by_label("Note on 2").blur()
    with page.page.expect_download() as download:
        page.page.get_by_role("button", name="Save as a sheet").click()
    assert download.value.suggested_filename == "look-back.csv"
    content = Path(download.value.path()).read_bytes()
    assert content.startswith(b"\xef\xbb\xbf")
    rows = list(csv_file.DictReader(io.StringIO(content[3:].decode(), newline="")))
    assert [
        (row["Finding"], row["Vendor"], row["Day"], row["Account"], row["Amount"],
         row["File"], row["Line"], row["Answer"], row["Note"])
        for row in rows
    ] == [
        ("1", f"'{formula}", "2025-04-01", "…0000", "500000.50", "b.csv", "2", "", ""),
        ("1", f"'{formula}", "2025-04-02", "…0000", "500000.50", "b.csv", "3", "", ""),
        ("2", STEEL, "2025-04-03", "…1111", "50000.00", "year.csv", "2",
         "Money to get back", 'The vendor says "yes"'),
        ("2", STEEL, "2025-04-09", "…1111", "50000.00", "year.csv", "3",
         "Money to get back", 'The vendor says "yes"'),
    ]  # fmt: skip


def test_the_printed_report_has_the_note_on_every_page(page: LookBack) -> None:
    pypdf = pytest.importorskip("pypdf")
    page.give("year.csv", csv(*(one.row() for one in Year(1).payments)))
    page.report()
    assert not page.page.locator("#lists").is_visible()
    printed = pypdf.PdfReader(io.BytesIO(page.page.pdf(prefer_css_page_size=True)))
    assert len(printed.pages) > 2
    texts = [normalize("NFKC", sheet.extract_text()) for sheet in printed.pages]
    for number, sheet in enumerate(texts, 1):
        text = " ".join(sheet.split())
        assert "Not an audit and not a certificate." in text
        assert re.search(rf"(?<!\d){number}(?!\d)", text)
        assert "Back to the lists" not in text
    # A finding is not cut in two.
    for text in texts:
        titles = re.findall(r"^\d+\. (?:Sample|Shree|One account)", text, re.M)
        assert len(titles) == len(re.findall(r"In order", text))
    page.page.get_by_role("button", name="Back to the lists").click()
    assert page.page.locator("#lists").is_visible()


def test_the_report_calls_nothing_fraud(page: LookBack) -> None:
    source = Path(page.page.url.removeprefix("file://")).read_text(encoding="utf-8")
    assert not re.search(r"fraud|suspicious|theft|\bloss\b|\bsaved\b", source, re.I)


def test_the_sample_lists_give_the_report_that_we_show(page: LookBack) -> None:
    sample = PAGE.parent / "sample"
    for kind, name in (
        ("payments", "payments.xlsx"),
        ("statements", "bank-statement.csv"),
        ("vendors", "vendors.csv"),
    ):
        page.give(name, (sample / name).read_bytes(), kind)
    look = page.look("5,00,000")
    kinds = Counter(one["kind"] for one in look["findings"])
    assert kinds == {"twice": 3, "strange": 1, "pieces": 1, "changed": 1,
                     "shared": 1, "again": 1, "unlisted": 3}  # fmt: skip
    said = page.report()
    assert "524 payments to 33 vendors" in said
    assert re.search(r"Came back\s+15 payments", said)
    assert re.search(r'line 310\s+"31-02-2026" is no day', said)
    assert re.search(r"line 200\s+Excel has cut the account number 5.01E\+12", said)
    vendors = {one["vendor"] for one in page.payments()}
    assert all("Sample" in name for name in vendors)


# --------------------------------------------------------------------- made-up years


@pytest.mark.parametrize("seed", range(4))
def test_the_mistakes_of_a_made_up_year_are_found(page: LookBack, seed: int) -> None:
    year = Year(seed).payments
    page.give("year.csv", csv(*(one.row() for one in year)))
    findings = page.look(str(LIMIT))["findings"]
    planted = {one.line: one.planted for one in year if one.planted}
    seen: dict[str, set[int]] = {}
    for one in findings:
        seen.setdefault(one["kind"], set()).update(one["lines"])

    def missed(kind: str, *looks: str) -> int:
        found = set().union(*(seen.get(look, set()) for look in looks))
        return len({line for line, name in planted.items() if name == kind} - found)

    assert missed("twice", "twice") == 0
    assert missed("pieces", "pieces") == 0
    assert missed("strange", "strange", "changed") == 0
    # The first payment to an account stands for all of them.
    assert missed("shared", "shared") == 4
    # Without a number and with a vendor who often gets that amount: not always seen.
    assert missed("again", "again") <= 2

    wrong = Counter(
        one["kind"] for one in findings if not planted.keys() & set(one["lines"])
    )
    assert wrong["twice"] == 0
    assert wrong["strange"] <= 1
    assert wrong["pieces"] <= 3
    assert wrong.total() <= 40, wrong
    assert len(year) > 7000
