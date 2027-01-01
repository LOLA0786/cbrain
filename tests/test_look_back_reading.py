"""What the look-back page reads, and what it refuses to guess."""

from __future__ import annotations

import base64
import hashlib
import http.server
import os
import re
import threading
import time
import zipfile
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from desk_world import chromium
from look_back_world import DATA, HEAD, PAGE, LookBack, csv, playwright_api, xlsx

with_browser = pytest.mark.skipif(
    os.environ.get("CBRAIN_BROWSER") != "1", reason="set CBRAIN_BROWSER=1"
)
OLE = bytes.fromhex("d0cf11e0a1b11ae1")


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


def good(number: int, **other: object) -> list[object]:
    line = {
        "Date": (date(2025, 4, 1) + timedelta(days=number)).isoformat(),
        "Vendor": f"Sample Vendor {number}",
        "Account number": str(50100000000000 + number),
        "Invoice": f"INV-{number}",
        "Amount": str(1000 + number),
        "UTR": f"N0932500{number:05d}",
        "Status": "Paid",
    }
    return [{**line, **other}[name] for name in HEAD]


# ------------------------------------------------------------------ nothing leaves


def test_the_page_forbids_itself_the_network_and_strange_scripts() -> None:
    text = PAGE.read_text(encoding="utf-8")
    policy = re.search(r'Content-Security-Policy" content="([^"]*)"', text)
    assert policy is not None
    parts = dict(part.strip().split(" ", 1) for part in policy[1].split(";"))
    for tag in ("script", "style"):
        inside = re.findall(rf"<{tag}>(.*?)</{tag}>", text, re.DOTALL)
        assert len(inside) == 1
        digest = base64.b64encode(hashlib.sha256(inside[0].encode()).digest()).decode()
        right = f"'sha256-{digest}'"
        assert parts.pop(f"{tag}-src") == right, f"put {right} into the policy"
    assert parts == {
        "default-src": "'none'",
        "form-action": "'none'",
        "base-uri": "'none'",
    }


def test_the_page_never_leads_elsewhere_and_makes_no_page_of_a_cell() -> None:
    """The policy cannot forbid a page to send its reader to another address."""
    text = PAGE.read_text(encoding="utf-8")
    assert not re.search(r"https?:|//[a-z]+\.", text)
    # The one address on the page is a sheet that it makes and saves itself.
    assert re.findall(r".*href.*", text) == [
        '  const link = el("a", { download: name, href: URL.createObjectURL('
        'new Blob([text], { type: "text/csv" })) });',
        "  URL.revokeObjectURL(link.href);",
    ]
    for word in ("location", "open(\"", "innerHTML", "eval(", "cookie",
                 "insertAdjacent", "document.write", "localStorage"):  # fmt: skip
        assert word not in text, word


@with_browser
def test_nothing_reaches_a_server_that_listens(browser: Any) -> None:
    """With the network on, and code that tries: this is the policy alone."""
    heard: list[str] = []

    class Server(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            heard.append(self.path)
            self.send_response(200)
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *_: object) -> None:
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        at = f"http://127.0.0.1:{server.server_port}"
        look = LookBack(browser)
        look.context.set_offline(False)
        for tries in (
            "fetch(at + '/fetch').catch(() => 0)",
            "new Image().src = at + '/image'",
            "navigator.sendBeacon(at + '/beacon', 'x')",
            "document.body.appendChild(Object.assign(document.createElement('script'),"
            " {src: at + '/script'}))",
            "document.body.appendChild(Object.assign(document.createElement('iframe'),"
            " {src: at + '/frame'}))",
            "document.body.appendChild(Object.assign(document.createElement('form'),"
            " {action: at + '/form', method: 'post'})).submit()",
        ):
            look.page.evaluate(f"(at) => {{ {tries}; }}", at)
        look.page.wait_for_timeout(500)
        look.page.context.new_page().goto(at + "/the-server-does-listen")
        look.context.close()
        server.shutdown()
    assert set(heard) - {"/favicon.ico"} == {"/the-server-does-listen"}


# ----------------------------------------------------------------------- Excel files


@with_browser
@pytest.mark.parametrize("program", ["libreoffice", "openpyxl", "xlsxwriter"])
def test_a_file_of_each_program_is_read_the_same(page: LookBack, program: str) -> None:
    name = f"{program}.xlsx"
    page.give(name, (DATA / name).read_bytes())
    said = page.read()
    assert "3 payments to 3 vendors" in said
    assert "Vendor payments, 3 Apr 2025 to 31 Dec 2025" in said
    found = [
        [one[key] for key in ("line", "day", "vendor", "account", "invoice", "paise")]
        for one in page.payments()
    ]
    steel, sons = "Sample Steel Traders", "M/s. Sample & Sons (P) Ltd"
    assert found == [
        [4, "2025-04-03", steel, "50100012345678", "INV-0042", 12500050],
        [5, "2025-04-25", "Sample Roadways", "12345678901", "7", 4800000],
        [6, "2025-12-31", sons, "405060708", "26-27/0012", 9999999],
    ]  # fmt: skip


@with_browser
def test_a_number_is_a_day_only_if_its_format_says_so(page: LookBack) -> None:
    formats = '<numFmts><numFmt numFmtId="170" formatCode="{}"/></numFmts>'
    day = '<c s="2"><v>45750.75</v></c>'
    for code, is_day in (
        ("dd\\-mmm\\-yyyy", True),
        ("[$-409]d\\ mmmm;@", True),
        ("[Red]#,##0.00", False),
        ("&quot;days&quot; 0", False),
    ):
        content = xlsx(HEAD, [day, *good(1)[1:]], formats=formats.format(code))
        page.give("one.xlsx", content)
        if is_day:
            assert page.payments()[-1]["day"] == "2025-04-03"
        else:
            assert "the day is only the number 45750.75" in page.read()
        page.page.get_by_role("button", name="Take away").click()


@with_browser
@pytest.mark.parametrize("raw", ["-5", "1e12", "x"])
def test_a_day_that_cannot_be_is_named_and_breaks_nothing(
    page: LookBack, raw: str
) -> None:
    rows: list[list[object]] = [good(n) for n in range(30)]
    rows[3][0] = f'<c s="1"><v>{raw}</v></c>'
    page.give("one.xlsx", xlsx(HEAD, *rows))
    assert f'"{raw}" is no day' in page.read()


@with_browser
def test_a_file_from_an_old_mac_counts_its_days_from_1904(page: LookBack) -> None:
    content = xlsx(
        HEAD,
        [date(2021, 4, 2), *good(1)[1:]],
        settings='<workbookPr date1904="1"/>',
    )
    page.give("mac.xlsx", content)
    assert page.payments()[0]["day"] == "2025-04-03"


@with_browser
def test_cells_stand_where_their_letters_say(page: LookBack) -> None:
    """Excel leaves empty cells out."""
    line = "".join(
        f'<c r="{at}2" t="str"><v>{value}</v></c>'
        for at, value in (("A", "2025-04-03"), ("B", "Sample"), ("D", "7"), ("E", "5"))
    )
    page.give("gaps.xlsx", xlsx(HEAD, [line]))
    (one,) = page.payments()
    assert (one["account"], one["invoice"], one["paise"]) == ("", "7", 500)


@with_browser
@pytest.mark.parametrize(
    ("name", "content", "says"),
    [
        ("old.xls", OLE + b"\0" * 600, "old Excel file, or it has a password"),
        ("list.pdf", b"%PDF-1.7\n", "This is a PDF"),
        ("bank.xls", b"\n<table><tr><td>Date</td></tr></table>", "a web page"),
        ("cut.xlsx", xlsx(HEAD, good(1))[:-40], "damaged"),
        ("picture.csv", b"\x89PNG\r\n\x1a\n\0\0\0", "This is not a list"),
        ("quote.csv", b'Date,Vendor\n2025-04-01,"Sample\n', "opened in line 2"),
        ("entity.xlsx", xlsx(HEAD, before="<!DOCTYPE x>"), "DOCTYPE"),
        ("wide.xlsx", xlsx(['<c r="ZZZ1"><v>1</v></c>']), "500 columns"),
        ("empty.xlsx", xlsx(), "nothing in this Excel file"),
    ],
)
def test_a_file_that_is_no_list_is_refused(
    page: LookBack, name: str, content: bytes, says: str
) -> None:
    page.give(name, content)
    assert says in page.wrong()
    assert page.page.get_by_role("button", name="Look back").is_disabled()


@with_browser
def test_one_changed_digit_in_an_excel_file_is_noticed(page: LookBack) -> None:
    whole = xlsx(HEAD, good(1), packing=zipfile.ZIP_STORED)
    assert whole.count(b"<t>1001</t>") == 1
    page.give("changed.xlsx", whole.replace(b"<t>1001</t>", b"<t>1007</t>"))
    assert "damaged" in page.wrong()


@with_browser
def test_a_password_inside_the_file_is_named(page: LookBack) -> None:
    content = bytearray(xlsx(HEAD, good(1)))
    content[content.index(b"PK\x01\x02") + 8] |= 1
    page.give("locked.xlsx", bytes(content))
    assert "has a password" in page.wrong()


@with_browser
def test_what_is_too_big_is_refused_and_not_cut(page: LookBack) -> None:
    says = page.page.evaluate("sheetsOf({ size: 1e8 + 1 }).catch((e) => e.message)")
    assert says == "The file is bigger than 100 MB."
    page.give("bomb.xlsx", xlsx(["<c><v>1</v></c>"], before=" " * 400_000_001))
    assert "too big when unpacked" in page.wrong()
    for name, content in (
        ("long.csv", b"1\n" * 200_001),
        ("long.xlsx", xlsx(*([1] for _ in range(200_001)))),
    ):
        page.give(name, content)
        assert "more than 200000 lines" in page.wrong()


@with_browser
def test_a_hidden_sheet_is_not_offered_and_a_second_one_is(page: LookBack) -> None:
    hidden, second = (
        f'<sheet name="{name}" sheetId="{n}" {state} r:id="rId1"/>'
        for n, name, state in ((2, "Old", 'state="hidden"'), (3, "March", ""))
    )
    page.give("a.xlsx", xlsx(HEAD, good(1), sheets=hidden))
    assert page.page.get_by_label("Sheet").count() == 0
    page.page.get_by_role("button", name="Take away").click()
    page.give("b.xlsx", xlsx(HEAD, good(1), sheets=hidden + second))
    choice = page.page.get_by_label("Sheet")
    assert choice.locator("option").all_inner_texts() == ["Payments", "March"]
    choice.select_option(label="March")
    assert len(page.payments()) == 1


@with_browser
def test_reading_help_beside_a_text_is_not_part_of_it(page: LookBack) -> None:
    name = '<c t="inlineStr"><is><t>Sample</t><rPh><t>SAMP</t></rPh></is></c>'
    page.give("a.xlsx", xlsx(HEAD, good(1, Vendor=name)))
    assert page.payments()[0]["vendor"] == "Sample"


@with_browser
def test_a_hundred_thousand_payments_are_read(page: LookBack) -> None:
    page.give("year.xlsx", xlsx(HEAD, *(good(n % 360) for n in range(100_000))))
    began = time.monotonic()
    said = page.read()
    assert time.monotonic() - began < 30
    # Equal in everything, with the same bank reference: listed again, not paid again.
    assert "360 payments to 360 vendors" in said
    assert "99,640 payments, with the same bank reference" in said


# -------------------------------------------------------------------------- the days


@with_browser
def test_the_day_is_read_in_the_ways_that_lists_write_it(page: LookBack) -> None:
    for text in ("2025-04-03", "20250403", "03-Apr-2025", "3 April 25", "03/Apr/2025",
                 "2025/4/3", "03-Apr-25 14:05:09", "2025-04-03T00:00:00"):  # fmt: skip
        assert page.page.evaluate("(cell) => readDay(cell)", text) == "2025-04-03"
    for text in ("31-Feb-2025", "2025-13-01", "April 2025", "0", "3-Apx-2025", "2025",
                 "03-Apr-1985", "45750"):  # fmt: skip
        assert "error" in page.page.evaluate(
            "(cell) => { try { return readDay(cell); } catch (e) { return 'error'; } }",
            text,
        )


@with_browser
def test_a_day_that_could_be_two_is_asked_for(page: LookBack) -> None:
    page.give("a.csv", csv(good(1, Date="03/04/2025"), good(2, Date="05/06/2025")))
    assert "Say how the days are written" in page.wrong()
    assert page.page.get_by_role("button", name="Look back").is_disabled()
    asks = page.page.get_by_label("03/04/2025 in this list is")
    asks.select_option(label="4 March 2025")
    assert [one["day"] for one in page.payments()] == ["2025-03-04", "2025-05-06"]
    asks.select_option(label="3 April 2025")
    assert [one["day"] for one in page.payments()] == ["2025-04-03", "2025-06-05"]


@with_browser
def test_one_day_after_the_twelfth_settles_the_order(page: LookBack) -> None:
    page.give("a.csv", csv(good(1, Date="03/04/2025"), good(2, Date="25/04/2025")))
    assert [one["day"] for one in page.payments()] == ["2025-04-03", "2025-04-25"]
    page.page.get_by_role("button", name="Take away").click()
    page.give("b.csv", csv(good(1, Date="03/04/2025"), good(2, Date="04/25/2025")))
    assert [one["day"] for one in page.payments()] == ["2025-03-04", "2025-04-25"]


@with_browser
def test_days_that_excel_has_swapped_are_not_used(page: LookBack) -> None:
    """American Excel makes 4 March of 03/04/2025 and leaves 25/04/2025 as text."""
    dates = [date(2025, month, 4) for month in range(1, 7)]
    rows = [[day, *good(n)[1:]] for n, day in enumerate(dates)]
    page.give("s.xlsx", xlsx(HEAD, *rows, ["25/04/2025", *good(9)[1:]]))
    assert "Excel has swapped day and month" in page.wrong()
    page.page.get_by_role("button", name="Take away").click()
    page.give("t.xlsx", xlsx(HEAD, *rows, [date(2025, 4, 25), *good(9)[1:]]))
    assert len(page.payments()) == 7


# --------------------------------------------------------------- amounts and accounts


@with_browser
def test_amounts_are_read_exactly_or_not_at_all(page: LookBack) -> None:
    read = "(cell) => { try { return readPaise(cell); } catch (e) { return null; } }"
    for cell, paise in (
        (0.1 + 0.2, 30), (1.005e7, 1005000000), ("1,25,000.5", 12500050),
        ("125,000.50", 12500050), ("₹ 5,000/-", 500000), ("Rs. 12", 1200),
        ("(1,200.00)", -120000), ("1,200.00-", -120000), ("-5", -500),
        ("48,000.00 Dr", 4800000), ("48,000.00 Cr", -4800000), ("0", 0),
        ("1.250,50", None), ("1.250", None), ("12,34", None), ("1,2500", None),
        ("(5", None), ("5 lakh", None), ("5.01E+13", None), ("", None), ("#N/A", None),
        (1e15, None), ({"day": "2025-04-01"}, None),
    ):  # fmt: skip
        assert page.page.evaluate(read, cell) == paise, cell


@with_browser
def test_an_account_number_that_excel_has_cut_is_not_used(page: LookBack) -> None:
    read = (
        "(cell) => { try { return readAccount(cell) } catch (e) { return e.message } }"
    )
    for cell, says in (
        (50100012345678, "50100012345678"), ("00123456789", "123456789"),
        ("5010 0012 3456", "501000123456"), ("'000123456", "123456"), ("N/A", ""),
        ("-", ""), (5010001234567800, "its last digits are lost"),
        ("5.01E+13", "its last digits are lost"), ("XXXX1234", "is no account number"),
        ("12345", "is no account number"), (1.5, "is no account number"),
    ):  # fmt: skip
        found = page.page.evaluate(read, cell)
        assert found == says if says.isdigit() or not says else says in found, cell


@with_browser
def test_what_cannot_be_read_is_named_with_its_line(page: LookBack) -> None:
    rows = [good(n) for n in range(60)]
    rows[10] = good(10, Date="31-02-2025")
    rows[20] = good(20, **{"Account number": "5.01E+13"})
    rows[30] = good(30, Vendor="")
    page.give("a.csv", csv(*rows))
    said = page.read()
    assert "Could not be read: 3 lines" in said
    assert re.search(r'a\.csv, line 12\s+"31-02-2025" is no day', said)
    assert re.search(r"a\.csv, line 22\s+Excel has cut the account number", said)
    assert re.search(r"a\.csv, line 32\s+it has no vendor", said)
    # The second one is still a payment, without its account.
    assert "58 payments" in said
    assert re.search(r"Without an account\s+1 payment", said)


@with_browser
def test_too_much_that_cannot_be_read_ends_it(page: LookBack) -> None:
    bad = {n: good(n, Amount="5 lakh") for n in (7, 9)}
    page.give("a.csv", csv(*(bad.get(n, good(n)) for n in range(39))))
    said = page.read()
    assert "2 of 39 lines cannot be read" in said
    assert '2 times, first in line 9: "5 lakh" is no amount' in said
    assert "Vendor payments" not in said
    page.page.get_by_role("button", name="Take away").click()
    page.give("b.csv", csv(*(bad.get(n, good(n)) for n in range(40))))
    assert "38 payments" in page.read()


@with_browser
def test_an_amount_with_commas_and_no_quotes_does_not_move_the_columns(
    page: LookBack,
) -> None:
    lines = csv(*(good(n) for n in range(40))).decode().splitlines()
    lines[5] = "2025-04-05,Sample,501000000000,INV-9,1,25,000,N1,Paid"
    page.give("a.csv", "\n".join(lines).encode())
    said = page.read()
    assert re.search(r"a\.csv, line 6\s+it has more columns than the line", said)
    assert "39 payments" in said


# ------------------------------------------------------------------- lines and columns


@with_browser
def test_headings_totals_and_repeated_names_are_no_payments(page: LookBack) -> None:
    rows: list[list[object]] = [
        ["Example Steel, made up"],
        ["Payments of April"],
        HEAD,
        good(1),
        ["", "Page total", "", "", "1,001.00"],
        HEAD,
        good(2),
        ["Grand Total", "", "", "", "2,003.00"],
    ]
    page.give("a.xlsx", xlsx(*rows))
    said = page.read()
    assert "2 payments" in said and re.search(r"Could not be read\s+0 lines", said)
    assert [one["line"] for one in page.payments()] == [4, 7]


@with_browser
def test_a_person_says_what_a_column_is(page: LookBack) -> None:
    head = ["Dt", "Zahlungsempfaenger", "Konto", "Beleg", "Summe"]
    page.give("a.csv", csv(good(1)[:5], good(2)[:5], head=head))
    assert "Which column is this: Vendor, Amount, Account number or" in page.wrong()
    for column, use in enumerate(("Vendor", "Account number", "Invoice number"), 2):
        page.choose(column, use)
    page.choose(5, "Amount")
    assert "2 payments to 2 vendors" in page.read()
    # One column says one thing, and one thing stands in one column.
    page.choose(3, "Amount")
    assert page.page.get_by_label("Column 5", exact=True).input_value() == ""


@with_browser
def test_the_names_of_the_columns_suggest_their_use(page: LookBack) -> None:
    for names, uses in (
        (["Vendor Code", "Vendor Name", "Invoice Date", "Payment Date", "Bill No",
          "Bill Amount", "Amount Paid", "Bank Name", "Beneficiary A/c No"],
         ["", "vendor", "", "day", "invoice", "whole", "amount", "", "account"]),
        (["Vch Type", "Date", "Particulars", "Debit", "UTR/Cheque No"],
         ["", "day", "vendor", "amount", "reference"]),
    ):  # fmt: skip
        page.give("n.csv", csv(["x"] * len(names), head=names))
        found = [
            page.page.get_by_label(f"Column {n}", exact=True).input_value()
            for n in range(1, len(names) + 1)
        ]
        assert found == uses
        page.page.get_by_role("button", name="Take away").click()


@with_browser
def test_plain_csv_of_excel_and_other_marks_between_columns(page: LookBack) -> None:
    text = csv(good(1, Vendor="Café Sample")).decode()
    for content in (
        text.encode("windows-1252"),
        text.encode("utf-8-sig"),
        text.encode("utf-16"),
        text.replace(",", ";").encode(),
        text.replace(",", "\t").replace("\n", "\r\n").encode(),
    ):
        page.give("a.csv", content)
        (one,) = page.payments()
        assert (one["vendor"], one["paise"]) == ("Café Sample", 100100)
        page.page.get_by_role("button", name="Take away").click()


@with_browser
def test_a_text_in_a_list_stays_a_text(page: LookBack) -> None:
    bad = '<img src=x onerror="document.title=1">'
    page.give("a.xlsx", xlsx(HEAD, good(1, Vendor=bad, Status=bad), good(2, Date=bad)))
    assert bad in page.page.locator("#payments").inner_text()
    assert bad[:40] in page.read()
    assert page.page.locator("img").count() == 0
    assert page.page.title() == "Look back"


@with_browser
def test_a_line_without_a_bank_reference_is_never_taken_for_a_copy(
    page: LookBack,
) -> None:
    line = good(1, Invoice="ADVANCE", UTR="")
    page.give("a.csv", csv(line, line, good(2), good(2)))
    said = page.read()
    assert "3 payments to 2 vendors" in said
    assert re.search(r"In the lists twice\s+1 payment, with the same bank r", said)
    assert re.search(r"Without an invoice number\s+2 payments", said)


@with_browser
def test_a_click_right_after_typing_is_not_lost(page: LookBack) -> None:
    page.give("a.csv", csv(good(1), good(2)))
    page.page.get_by_label("The names of the columns are in line").fill("1")
    page.page.get_by_label("Company").type("Example Steel")
    page.page.get_by_role("button", name="Look back").click()
    assert "2 payments" in page.page.locator("#result").inner_text()


@with_browser
def test_a_fault_of_the_page_does_not_look_like_nothing_found(browser: Any) -> None:
    look = LookBack(browser)
    look.page.evaluate("setTimeout(() => { null.x; })")
    playwright_api.expect(look.page.locator("#end")).to_contain_text("has a fault")
    assert look.page.get_by_role("button", name="Look back").count() == 0
    look.context.close()


# -------------------------------------------------------------- what came back

STATEMENT = ["Txn Date", "Narration", "Withdrawal Amt", "Deposit Amt", "Ref No"]


@with_browser
def test_the_status_says_what_came_back_if_a_person_says_so(page: LookBack) -> None:
    rows = [good(1), good(2, Status="Returned by bank"), good(3, Status="Hold")]
    page.give("a.csv", csv(*rows))
    said = page.read()
    assert re.search(r"Came back\s+1 payment, not looked at", said)
    assert re.search(r"Paid\s+₹2,004", said)
    page.page.get_by_label("Hold").check()
    assert re.search(r"Came back\s+2 payments", page.read())


@with_browser
def test_the_bank_statement_says_what_came_back(page: LookBack) -> None:
    head = HEAD[:6]
    rows = [
        good(1, Vendor="Sample Steel Traders", Amount="5,000", UTR="N1000000001"),
        good(3, Vendor="Sample Steel Traders", Amount="5,000", UTR="N1000000002"),
        good(5, Vendor="Sample Roadways", Amount="5,000", UTR="N1000000003"),
        good(7, Vendor="Sample Gases", Amount="7,000", UTR="N1000000004"),
        good(8, Vendor="Sample Bearings", Amount="9,000", UTR="N1000000005"),
        good(9, Vendor="Sample Coal", Amount="4,000", UTR="N1000000006"),
        good(9, Vendor="Sample Sand", Amount="4,000", UTR="N1000000007"),
    ]
    page.give("a.csv", csv(*(row[:6] for row in rows), head=head))
    assert "For 7 payments nothing here says whether the bank" in page.read()
    page.give(
        "bank.csv",
        csv(
            ["2025-04-02", "NEFT/N1000000001", "5,000", "", ""],
            # By name, although a payment of the same amount is nearer.
            ["2025-04-07", "NEFT RTN SAMPLE STEEL TRADERS", "", "5,000", ""],
            ["2025-04-20", "REVERSAL N1000000003", "", "5,000", ""],  # by reference
            ["2025-04-09", "RTGS/RETURN/ACCOUNT CLOSED", "", "7,000", ""],  # only one
            ["2025-04-10", "NEFT CR SAMPLE BEARINGS", "", "9,000", ""],  # no return
            ["2025-04-10", "NEFT RETURN", "", "4,000", ""],  # one of two
            ["2025-04-30", "Closing", "", "", ""],
            head=STATEMENT,
        ),
        kind="statements",
    )
    said = page.read()
    assert "nothing here says" not in said
    assert re.search(r"Came back\s+3 payments", said)
    assert re.search(r"Money back without a payment\s+1 line, first bank.csv, l", said)
    found = {one["reference"]: one for one in page.payments()}
    back = {name for name, one in found.items() if one["back"]}
    assert back == {"N1000000002", "N1000000003", "N1000000004"}
    second = found["N1000000002"]["back"]
    assert second == "it came back on 7 Apr 2025, line 3 of bank.csv"
    # Money of the same amount came in, and nothing says that it is this.
    hints = {name for name, one in found.items() if one.get("hint")}
    assert hints == {"N1000000005", "N1000000006", "N1000000007"}


@with_browser
def test_a_statement_speaks_only_for_its_own_days(page: LookBack) -> None:
    page.give("a.csv", csv(good(1)[:6], good(100)[:6], head=HEAD[:6]))
    page.give(
        "bank.csv",
        csv(["2025-04-01", "x", "1", "", ""], ["2025-04-30", "x", "1", "", ""],
            head=STATEMENT),
        kind="statements",
    )  # fmt: skip
    said = page.read()
    assert "For 1 payment nothing here says" in said
    assert re.search(r"Bank statement\s+1 Apr 2025 to 30 Apr 2025", said)


@with_browser
def test_a_statement_with_one_column_needs_dr_and_cr(page: LookBack) -> None:
    page.give("a.csv", csv(good(1)[:6], head=HEAD[:6]))
    head = ["Date", "Description", "Amount", "Dr/Cr"]
    lines = [
        ["2025-04-02", "RETURN TO SAMPLE", "1,001.00", "DR"],
        ["2025-04-04", "RETURN", "1,001.00", "CR"],
    ]
    page.give("one.csv", csv(*lines, head=head), kind="statements")
    assert page.payments()[0]["back"].endswith("line 3 of one.csv")
    page.choose(4, "not used", "statements")
    assert "whether money came in or went out" in page.wrong("statements")
    page.page.locator("#statements").get_by_role("button", name="Take away").click()
    inside = [[day, text, f"{amount} {side}"] for day, text, amount, side in lines]
    page.give("two.csv", csv(*inside, head=head[:3]), kind="statements")
    assert page.payments()[0]["back"].endswith("line 3 of two.csv")


@with_browser
def test_a_return_is_not_given_to_a_payment_that_it_does_not_fit(
    page: LookBack,
) -> None:
    rows = [
        good(1, Vendor="Sample Steel", Amount="5,000"),
        good(1, Vendor="AB", Amount="6,000"),
        good(1, Vendor="Sample Coal", Amount="6,000"),
    ]
    page.give("a.csv", csv(*(row[:6] for row in rows), head=HEAD[:6]))
    lines = [
        ["2025-04-20", "RETURN SAMPLE STEEL", "", "5,000", ""],  # after 18 days
        ["2025-04-03", "RETURN OF ABOVE", "", "6,000", ""],  # "ab" is in "above"
        ["2025-04-01", "RETURN SAMPLE STEEL", "", "5,000", ""],  # before it was paid
    ]
    page.give("bank.csv", csv(*lines, head=STATEMENT), kind="statements")
    assert re.search(r"Came back\s+0 payments", page.read())


@with_browser
def test_a_minus_takes_the_vendors_last_payment_of_that_amount_back(
    page: LookBack,
) -> None:
    same: dict[str, object] = {"Vendor": "Sample", "Amount": "5,000"}
    rows = [
        good(1, **same),
        good(4, **same),
        good(6, Vendor="M/s Sample Pvt. Ltd.", Amount="-5,000"),
        good(8, **same),
        good(9, Vendor="Sample Other", Amount="-5,000"),
    ]
    page.give("a.csv", csv(*(row[:6] for row in rows), head=HEAD[:6]))
    said = page.read()
    assert "nothing here says" not in said
    assert re.search(r"Came back\s+1 payment, not looked at", said)
    assert re.search(r"Money back without a payment\s+1 line, first a.csv, l", said)
    back = [one["line"] for one in page.payments() if one["back"]]
    assert back == [3]
    page.page.get_by_role("button", name="Take away").click()
    # Two that came back are two.
    both = [*rows[:2], good(5, Vendor="Sample", Amount="-5,000"), rows[2]]
    page.give("c.csv", csv(*(row[:6] for row in both), head=HEAD[:6]))
    assert [bool(one["back"]) for one in page.payments()] == [True, True]
    page.page.get_by_role("button", name="Take away").click()
    # A book in which every payment has a minus.
    turned = [good(n, Amount=f"{1000 + n}.00 Cr")[:6] for n in range(5)]
    page.give("b.csv", csv(*turned, head=HEAD[:6]))
    assert [one["paise"] for one in page.payments()][:2] == [100000, 100100]


@with_browser
def test_the_vendor_list_is_read(page: LookBack) -> None:
    page.give("a.csv", csv(good(1)))
    page.give(
        "v.csv",
        csv(["Sample Vendor 1", "00050100000000001"], head=["Name", "A/c No"]),
        kind="vendors",
    )
    assert re.search(r"Vendor list\s+1 line", page.read())
    (one,) = page.gathered()["vendors"]
    assert (one["who"], one["account"]) == ("samplevendor1", "50100000000001")


def test_the_data_of_these_tests_is_made_up() -> None:
    for path in Path(DATA).iterdir():
        assert path.suffix == ".xlsx" and path.stat().st_size < 10_000
