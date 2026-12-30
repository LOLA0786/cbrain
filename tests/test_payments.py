"""Payment files, Tally's answer and the vendor book, each by itself."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from cbrain.deploy.config import ConfigurationError
from cbrain.payments.accounts import Account, Claim, PaymentDataError, same_name
from cbrain.payments.book import Book, Stop, create_app, read_list, write_list
from cbrain.payments.book_cli import main as book_command
from cbrain.payments.check import Finding, Hint, Vendor, check, vendor_id_for
from cbrain.payments.company import Company
from cbrain.payments.layouts import Layouts, describe
from cbrain.payments.tally import Tally, fields, ledgers

ROOT = Path(__file__).resolve().parents[1]
LAYOUTS = json.loads((ROOT / "deploy/bank-layouts.example.json").read_text("utf-8"))
NAME = "example-no-real-bank"
HEADER = ",".join(LAYOUTS[NAME]["columns"])
GUPTA = Account("HDFC0001234", "50100011112222")
OTHER = Account("WXYZ0004321", "000405060708")


def line(
    name: str = "Gupta Traders",
    number: str = GUPTA.number,
    ifsc: str = GUPTA.ifsc,
    amount: str = "125000.50",
    date: str = "26/12/2026",
    kind: str = "NEFT",
    remarks: str = "INV 881",
) -> str:
    return f"{kind},{name},{number},{ifsc},{amount},{date},{remarks},a@b.example"


def payment_file(*lines: str, header: str = HEADER, end: str = "\n") -> bytes:
    return (end.join([header, *lines]) + end).encode()


def read(content: bytes, layouts: Any = LAYOUTS, name: str | None = None):
    return Layouts(layouts).read(content, name)


# ---------------------------------------------------------------- payment files


@pytest.mark.parametrize("end", ["\n", "\r\n"])
@pytest.mark.parametrize("mark", [b"", b"\xef\xbb\xbf"])
def test_a_file_of_a_known_layout_is_read(end, mark):
    name, claims = read(mark + payment_file(line(), line(amount="7"), end=end))
    assert name == NAME
    assert claims[0] == Claim("line 2", "Gupta Traders", GUPTA, 12500050, "INV 881")
    assert claims[1].paise == 700


@pytest.mark.parametrize(
    "header",
    [
        HEADER.replace("Account Number", "Account No"),
        HEADER.replace("Account Number,IFSC", "IFSC,Account Number"),
        HEADER + ",Extra",
        HEADER.rsplit(",", 1)[0],
        HEADER.lower(),
        HEADER.replace(",", ";"),
        "",
    ],
)
def test_a_header_that_is_not_exactly_known_is_refused(header):
    with pytest.raises(PaymentDataError, match="nothing in it was checked"):
        read(payment_file(line(), header=header))


@pytest.mark.parametrize(
    ("content", "complaint"),
    [
        (b"PK\x03\x04rest", "an Excel file"),
        (b"\xd0\xcf\x11\xe0rest", "an old Excel file"),
        (b"%PDF-1.7", "a PDF"),
        (b"", "no layout knows"),
        (b"\xff\xfe\x00", "no layout knows"),
    ],
)
def test_what_is_no_text_file_is_named(content, complaint):
    with pytest.raises(PaymentDataError, match=complaint):
        read(content)


@pytest.mark.parametrize(
    ("changed", "complaint"),
    [
        ({"number": "5.01E+13"}, "Excel has rounded"),
        ({"number": "5.01000111122E+13"}, "Excel has rounded"),
        ({"number": "५०१०००१११२२२२"}, "not an account number"),
        ({"number": "12345678"}, "not an account number"),
        ({"number": "1234567890123456789"}, "not an account number"),
        ({"number": "50100011112222.0"}, "not an account number"),
        ({"number": "'50100011112222"}, "not an account number"),
        ({"ifsc": "HDFC1001234"}, "not an IFSC"),
        ({"ifsc": ""}, "not an IFSC"),
        ({"amount": "1E5"}, "amount"),
        ({"amount": "-5"}, "amount"),
        ({"amount": "0.00"}, "zero"),
        ({"amount": "12.345"}, "amount"),
        ({"amount": ""}, "amount"),
        ({"date": "12/26/2026"}, "date"),
        ({"date": "2026-12-26"}, "date"),
        ({"kind": "RTGS"}, "only 'NEFT' is known"),
        ({"name": " "}, "name is empty"),
        ({"name": "Gupta\u200b Traders"}, "U\\+200B"),
        ({"name": "=cmd()"}, "formula"),
        ({"remarks": "a,b"}, "9 columns"),
        ({"name": '"Gupta Traders"'}, "has quotes"),
    ],
)
def test_a_cell_that_is_not_certain_stops_the_file(changed, complaint):
    with pytest.raises(PaymentDataError, match=complaint):
        read(payment_file(line(), line(**changed)), name=NAME)


def test_all_bad_lines_are_told_at_once():
    bad = payment_file(line(), line(amount="x"), line(ifsc="x"))
    with pytest.raises(PaymentDataError, match="(?s)line 3: .*line 4: "):
        read(bad)
    with pytest.raises(PaymentDataError, match="and 30 more"):
        read(payment_file(*[line(amount="x")] * 50))


def test_a_file_without_payments_is_no_good_file():
    with pytest.raises(PaymentDataError, match="no payment"):
        read(payment_file())


def test_quotes_count_only_where_the_bank_reads_them():
    layout = LAYOUTS[NAME] | {"quotes": True}
    _, (claim,) = read(payment_file(line(name='"Gupta, Traders"')), {NAME: layout})
    assert claim.name == "Gupta, Traders"
    with pytest.raises(PaymentDataError, match="more than one line"):
        read(payment_file(line(name='"Gupta\nTraders"')), {NAME: layout})


def test_a_file_without_a_header_needs_its_layout_named():
    layouts = {"bare": LAYOUTS[NAME] | {"has_header": False}}
    content = (line() + "\n").encode()
    with pytest.raises(PaymentDataError, match="nothing in it was checked"):
        read(content, layouts)
    name, (claim,) = read(content, layouts, "bare")
    assert (name, claim.where) == ("bare", "line 1")
    with pytest.raises(PaymentDataError, match="no layout has the name"):
        read(content, layouts, "another")


@pytest.mark.parametrize(
    ("change", "complaint"),
    [
        ({"unused": []}, "Look at: Email"),
        ({"unused": ["Email", "IFSC"]}, "Look at: IFSC"),
        ({"unused": ["Email", "Nothing"]}, "Look at: Nothing"),
        ({"columns": ["A", "A"]}, "different names"),
        ({"delimiter": ","}, "delimiter"),
        ({"encoding": "latin-1"}, "encoding"),
        ({"has_header": "yes"}, "has_header"),
        ({"quotes": 1}, "quotes"),
        ({"guess": True}, "unknown guess"),
    ],
)
def test_a_layout_explains_every_column(change, complaint):
    with pytest.raises(ConfigurationError, match=complaint):
        Layouts({NAME: LAYOUTS[NAME] | change})


def test_two_layouts_cannot_claim_the_same_file():
    with pytest.raises(ConfigurationError, match="the same header"):
        Layouts({NAME: LAYOUTS[NAME], "twin": LAYOUTS[NAME]})
    with pytest.raises(ConfigurationError, match="no bank layout"):
        Layouts({})


def test_the_start_for_a_new_layout_guesses_nothing(tmp_path):
    template = tmp_path / "template.csv"
    template.write_bytes(payment_file())
    start = describe(template)
    assert start["columns"] == LAYOUTS[NAME]["columns"]
    assert set(start["fields"].values()) == {""}
    with pytest.raises(ConfigurationError):
        Layouts({"new": start})


# --------------------------------------------------------------- the comparison

VENDORS = [
    Vendor("V-1", "Gupta Traders", (GUPTA,)),
    Vendor("V-2", "Verma Steel", (OTHER,)),
]


def claim(name: str, account: Account, paise: int | None = 100, ref="") -> Claim:
    return Claim("line 2", name, account, paise, ref)


@pytest.mark.parametrize(
    ("asked", "finding", "vendor", "hint"),
    [
        (claim("M/s. GUPTA  TRADERS", GUPTA), Finding.KNOWN, "V-1", None),
        # The bank looks at the number only, and so does this.
        (claim("Gupta Traders", OTHER), Finding.KNOWN, "V-2", Hint.OTHER_NAME),
        (
            claim("Gupta Traders", Account("ICIC0000001", "123456789")),
            Finding.CHANGED,
            "V-1",
            None,
        ),
        (
            claim("Gupta Traders", Account("HDFC0009999", GUPTA.number)),
            Finding.CHANGED,
            "V-1",
            Hint.IFSC_ONLY,
        ),
        (
            claim("Verma Steel", Account(OTHER.ifsc, "405060708")),
            Finding.CHANGED,
            "V-2",
            Hint.ZEROS_LOST,
        ),
        (
            claim("Gupta Trader", Account("ICIC0000001", "123456789")),
            Finding.NEW,
            "V-1",
            Hint.LOOKS_LIKE,
        ),
        (
            claim("Somebody Else", Account("ICIC0000001", "123456789")),
            Finding.NEW,
            None,
            None,
        ),
    ],
)
def test_only_a_known_account_passes(asked, finding, vendor, hint):
    (result,) = check([asked], VENDORS)
    assert (result.finding, result.hint) == (finding, hint)
    assert (result.vendor.vendor_id if result.vendor else None) == vendor
    assert result.stops is (finding is not Finding.KNOWN)


def test_letters_that_only_look_the_same_are_another_name():
    cyrillic = claim("Guptа Traders", Account("ICIC0000001", "123456789"))
    (result,) = check([cyrillic], VENDORS)
    assert (result.finding, result.hint) == (Finding.NEW, Hint.LOOKS_LIKE)
    assert same_name("गुप्ता  ट्रेडर्स") != same_name("गुप्ता स्टील")


def test_the_same_payment_twice_stops():
    results = check(
        [
            claim("Gupta Traders", GUPTA, ref="INV 1"),
            claim("Gupta Traders", GUPTA, ref="INV 2"),
            claim("Gupta Traders", GUPTA, ref="INV 1"),
        ],
        VENDORS,
    )
    assert [r.finding for r in results] == ["KNOWN", "KNOWN", "TWICE"]


LIMITED = Vendor("V-1", "Gupta Traders", (GUPTA, OTHER), {OTHER: 500})


@pytest.mark.parametrize(
    ("amounts", "before", "finding"),
    [
        ((500,), 0, "KNOWN"),
        ((501,), 0, "ABOVE"),
        ((200, 200, 100), 0, "KNOWN"),
        ((200, 200, 101), 0, "ABOVE"),
        ((100,), 400, "KNOWN"),
        ((101,), 400, "ABOVE"),
        ((1,) * 110, 391, "ABOVE"),
    ],
)
def test_small_pieces_count_as_the_whole(amounts, before, finding):
    vendor = replace(LIMITED, passed={OTHER: before})
    pieces = [claim("Gupta Traders", OTHER, n, f"I{i}") for i, n in enumerate(amounts)]
    results = check([*pieces, claim("Gupta Traders", GUPTA, 10**9)], [vendor])
    assert [r.finding for r in results] == [finding] * len(amounts) + ["KNOWN"]
    first = results[0]
    assert (first.here, first.count) == (sum(amounts), len(amounts))
    assert first.due == sum(amounts) + before


def test_pieces_for_several_unknown_accounts_are_weighed_together():
    strange = [Account("WXYZ0009999", f"99999999{n}") for n in range(3)]
    results = check(
        [
            claim("Gupta Traders", strange[0], 100, "1"),
            claim("Gupta Traders", strange[0], 100, "2"),
            claim("Gupta Traders", strange[0], 100, "2"),  # twice, and not counted
            claim("Newcomer", strange[1], 7),
            claim("Gupta Traders", OTHER, 501),
            claim("Gupta Traders", GUPTA, 10**9),  # known for any amount
            claim("Verma Steel", Account(GUPTA.ifsc, "001234567"), 3),
            claim("Somebody", strange[2], None),
        ],
        [LIMITED, Vendor("V-2", "Verma Steel", (Account(GUPTA.ifsc, "1234567"),))],
    )
    assert [r.finding.value for r in results] == [
        *("CHANGED", "CHANGED", "TWICE", "NEW", "ABOVE", "KNOWN", "CHANGED", "NEW")
    ]
    assert results[0].here == results[1].here == 200
    assert {(r.file_due, r.file_accounts) for r in results if r.file_due} == {(708, 3)}
    # A broken number is for the file, and not for a person.
    assert [r.asks for r in results] == [True, True, False, True, True] + [
        False,
        False,
        True,
    ]


def test_two_vendors_of_one_name_are_not_mixed_up():
    third = Vendor("V-3", "GUPTA TRADERS", (Account("AAAA0000000", "999999999"),))
    twins = [*VENDORS, third]
    (result,) = check([claim("Gupta Traders", Account("ICIC0000001", "1" * 9))], twins)
    assert (result.finding, result.hint) == (Finding.NEW, Hint.SAME_NAMES)


# ------------------------------------------------------------------------ Tally


def ledger(name: str, *accounts: tuple[str, str]) -> str:
    details = "".join(
        f"<PAYMENTDETAILS.LIST><IFSCODE>{ifsc}</IFSCODE><ACCOUNTNUMBER>{number}"
        "</ACCOUNTNUMBER></PAYMENTDETAILS.LIST>"
        for ifsc, number in accounts
    )
    return f'<LEDGER NAME="{name}" RESERVEDNAME="">{details}</LEDGER>'


def tally_answer(*ledgers: str) -> bytes:
    body = "".join(ledgers)
    return (
        "<ENVELOPE><HEADER><VERSION>1</VERSION><STATUS>1</STATUS></HEADER><BODY><DATA>"
        f"<COLLECTION>{body}</COLLECTION></DATA></BODY></ENVELOPE>"
    ).encode()


def test_tallys_vendors_are_read():
    answer = tally_answer(
        ledger("Gupta Traders", (GUPTA.ifsc, f" {GUPTA.number} ")),
        ledger("Cash &amp; Carry", ("", "")),
        ledger("Verma&#4; Steel", ("wxyz0004321", OTHER.number)),
        ledger("Broken", ("WXYZ0004321", "4.05E+08")),
    )
    found = ledgers(answer)
    assert found.vendors == 4
    assert [(c.name, c.account) for c in found.claims] == [
        ("Gupta Traders", GUPTA),
        ("Verma Steel", OTHER),
    ]
    (problem,) = found.problems
    assert "Broken" in problem and "Excel" in problem
    sixteen = '<?xml version="1.0" encoding="UTF-16"?>' + answer.decode()
    assert ledgers(sixteen.encode("utf-16")) == found


@pytest.mark.parametrize(
    ("answer", "complaint"),
    [
        (tally_answer(), "sent no vendor"),
        (b"<RESPONSE>Could not find Company 'X'!</RESPONSE>", "Could not find Company"),
        (tally_answer(ledger("Gupta Traders")), "no bank account that can be read"),
        (b"<ENVELOPE><LEDGER", "damaged"),
        (b"", "damaged"),
        (b'<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>', "entities"),
    ],
)
def test_an_answer_without_accounts_is_never_nothing_changed(answer, complaint):
    with pytest.raises(PaymentDataError, match=complaint):
        ledgers(answer)


def test_the_fields_are_told_without_their_values():
    counts = fields(tally_answer(ledger("Gupta Traders", (GUPTA.ifsc, GUPTA.number))))
    assert counts["ENVELOPE/BODY/DATA/COLLECTION/LEDGER"] == 1
    assert GUPTA.number not in json.dumps(counts) and "Gupta" not in json.dumps(counts)


def test_tally_is_only_asked_and_never_told():
    asked: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            asked.append(self.rfile.read(int(self.headers["Content-Length"])))
            answer = tally_answer(ledger("Gupta Traders", (GUPTA.ifsc, GUPTA.number)))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *_: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}"
    try:
        company = "Sharma & Sons</SVCURRENTCOMPANY>"
        assert ledgers(Tally(address, company).export()).vendors == 1
    finally:
        server.shutdown()
        server.server_close()
    (question,) = asked
    assert b"<TALLYREQUEST>Export</TALLYREQUEST>" in question
    assert b"Import" not in question
    assert b"Sharma &amp; Sons&lt;/SVCURRENTCOMPANY&gt;" in question
    with pytest.raises(PaymentDataError, match="does not answer"):
        Tally(address, company, timeout_seconds=1).export()


@pytest.mark.parametrize(
    "address",
    ["http://203.0.113.9:9000", "http://tally.example:9000", "https://localhost:9000"]
    + [
        "http://localhost:9000/import",
        "http://169.254.169.254:80",
        "http://[::1]:9000",
    ],
)
def test_tally_is_asked_in_the_office_only(address):
    with pytest.raises(ValueError):
        Tally(address, "Sharma Steel")


# ------------------------------------------------------------------- the company

COMPANY = json.loads((ROOT / "deploy/company.example.json").read_text("utf-8"))


def test_one_file_makes_the_rules_of_privatevault(tmp_path):
    company = Company.read({k: v for k, v in COMPANY.items() if k != "memory"})
    files = company.files()
    names = [entry["capability"] for entry in files["grants.json"]]
    assert len(names) == len(set(names)) == 4 * (3 + 2) + 1
    for name in ("operations.json", "policy.json"):
        (listed,) = [v for v in files[name].values() if isinstance(v, list)]
        assert [entry["capability"] for entry in listed] == names
    assert list(files["routes.json"]) == names
    schema = files["operations.json"]["operations"][0]["parameters_schema"]
    *asked, restart = files["operations.json"]["operations"]
    names = {"bank account": ["account"], "IFSC": ["ifsc"]}
    accounts, bills = asked[:15], asked[15:]
    assert all((one["moves"], one["names"]) == (False, names) for one in accounts)
    for one in (*bills, restart):
        assert one["moves"] is False and "names" not in one
    of_a_bill = bills[0]["parameters_schema"]["properties"]
    assert of_a_bill["to_pay_paise"]["maximum"] == 5_00_000_00
    assert of_a_bill["firm"] == {"type": "string", "const": "steel"}
    assert schema["properties"]["firm"] == {"type": "string", "const": "steel"}
    assert schema["properties"]["up_to_paise"]["maximum"] == 5_00_000_00
    assert schema["additionalProperties"] is False
    (large,) = [
        rule
        for rule in files["approval-policy.json"]["rules"]
        if rule["capability"] == "payments.accept_account.steel.step3"
    ]
    assert large["min_approvals"] == 2
    assert large["roles"] == ["steel/cfo", "steel/promoter"]
    assert large["require"] == {"steel/promoter": 1}
    ending = files["approval-policy.json"]["rules"][-1]
    assert (ending["capability"], ending["min_approvals"]) == ("guards.clear", 1)
    assert ending["roles"] == ["*/cfo", "*/promoter"]

    # Without it nobody can: PrivateVault refuses what no rule covers.
    older = {k: v for k, v in COMPANY.items() if k != "end_warnings"}
    rules = Company.read(older).files()["approval-policy.json"]["rules"]
    assert "guards.clear" not in [rule["capability"] for rule in rules]


def test_who_signs_for_what_an_agent_remembers():
    without = Company.read({k: v for k, v in COMPANY.items() if k != "memory"}).files()
    files = Company.read(COMPANY).files()
    assert files["policy.json"] == without["policy.json"]
    assert files["routes.json"] == without["routes.json"]  # no sidecar carries it
    grants = [one for one in files["grants.json"] if one not in without["grants.json"]]
    assert {(one["agent_id"], one["capability"]) for one in grants} == {
        ("payment-rakshak", "channel.write"),
        ("payment-rakshak", "channel.read"),
    }
    (rule,) = [
        one
        for one in files["approval-policy.json"]["rules"]
        if one["capability"] == "channel.write"
    ]
    assert (rule["min_approvals"], rule["roles"]) == (1, ["*/promoter"])
    operation = files["operations.json"]["operations"][-1]
    schema = operation["parameters_schema"]
    assert (operation["capability"], operation["moves"]) == ("channel.write", False)
    assert schema["properties"]["channel"]["const"] == "store.memory"


def test_a_step_can_want_two_of_a_kind():
    raw = json.loads(json.dumps(COMPANY))
    raw["steps"][2]["require"] = {"promoter": 2}
    with pytest.raises(ConfigurationError, match="with 2 promoter"):
        Company.read(raw)
    raw["people"]["son@company.example"] = {"name": "S", "roles": {"*": ["promoter"]}}
    rules = Company.read(raw).files()["approval-policy.json"]["rules"]
    assert rules[2]["require"] == {"steel/promoter": 2}


@pytest.mark.parametrize(
    ("change", "complaint"),
    [
        (
            lambda c: (c["people"].pop("owner@company.example"), c.pop("memory")),
            "only 1 of your people",
        ),
        (lambda c: c["people"].pop("cfo@company.example"), "only 1 of your people"),
        (lambda c: c["steps"].reverse(), "each step goes higher"),
        (lambda c: c["steps"][0].update(up_to_rupees=0.5), "whole number"),
        (lambda c: c["steps"][0].update(approvals=0), "1 or more"),
        (lambda c: c["steps"][0].update(roles=["nobody"]), "no listed approver"),
        (lambda c: c["steps"][0].update(roles=[]), "roles"),
        (lambda c: c["steps"][2].update(require={"owner": 1}), "do not fit"),
        (lambda c: c["steps"][0].update(note="x"), "unknown note"),
        (lambda c: c.update(steps=[]), "at least one step"),
        (lambda c: c["firms"].update({"Bad Key": {"name": "x"}}), "not a good key"),
        (lambda c: c["people"].update(ravi={"name": "x", "roles": {}}), "good key"),
        (
            lambda c: c["people"]["cfo@company.example"]["roles"].update(mill=["cfo"]),
            "no firm 'mill'",
        ),
        (lambda c: c.update(vendor_book_peer_identity="x"), "peer_identity"),
        (lambda c: c.pop("restart"), "restart"),
        (
            lambda c: c.update(restart={"approvals": 1, "roles": ["accounts-head"]}),
            "no listed approver",
        ),
        (lambda c: c["restart"].update(approvals=3), "only 2 of your people"),
        (lambda c: c["restart"].update(approvals=0), "1 or more"),
        (
            lambda c: c.update(
                end_warnings={"approvals": 1, "roles": ["accounts-head"]}
            ),
            "'guards.clear': no listed approver",
        ),
        (lambda c: c.update(end_warnings=["cfo"]), "end_warnings"),
        (lambda c: c["memory"].update(roles=["accounts-head"]), "'channel.write': no"),
        (lambda c: c["memory"].update(approvals=2), "only 1 of your people"),
        (lambda c: c["memory"].update(agents=[]), "agents"),
        (lambda c: c["memory"].pop("channel"), "channel"),
        # A stop is for all firms. A CFO of one of them does not end it.
        (
            lambda c: c["people"]["cfo@company.example"].update(
                roles={"steel": ["cfo"], "exports": ["promoter"]}
            ),
            "at every firm",
        ),
    ],
)
def test_a_company_that_does_not_fit_together(change, complaint):
    raw = json.loads(json.dumps(COMPANY))
    change(raw)
    with pytest.raises(ConfigurationError, match=complaint):
        Company.read(raw)


# ---------------------------------------------------------------- the vendor book


@pytest.fixture()
def book(tmp_path):
    book = Book(tmp_path / "book.db")
    claims = [claim("Gupta Traders", GUPTA), claim("Old Gupta", GUPTA)]
    assert book.learn("steel", claims) == 1
    return book


def test_the_book_learns_once(book):
    with pytest.raises(PaymentDataError, match="vendors of steel already"):
        book.learn("steel", [claim("Thief", OTHER)])
    (vendor,) = book.vendors("steel")
    assert vendor == Vendor(vendor_id_for("Gupta Traders"), "Gupta Traders", (GUPTA,))


def test_an_empty_list_teaches_nothing(tmp_path):
    with pytest.raises(PaymentDataError, match="no account to learn"):
        Book(tmp_path / "empty.db").learn("steel", [])


def test_an_account_stays_with_its_vendor_and_its_firm(book):
    vendor_id = vendor_id_for("Gupta Traders")
    assert book.accept("steel", vendor_id, "Gupta Traders", OTHER, 500) is True
    assert book.accept("steel", vendor_id, "Gupta Traders", OTHER, 400) is False
    with pytest.raises(PaymentDataError, match="another vendor"):
        book.accept("steel", "V-9", "Thief", OTHER, 500)
    (vendor,) = book.vendors("steel")
    assert vendor.accounts == (GUPTA, OTHER) and vendor.limits == {OTHER: 500}
    assert book.accept("steel", vendor_id, "Gupta Traders", OTHER, 900) is True
    # What was learned at the start holds for any amount, and stays so.
    assert book.accept("steel", vendor_id, "Gupta Traders", GUPTA, 900) is False
    assert book.vendors("steel")[0].limits == {OTHER: 900}
    assert book.vendors("exports") == []


class Clock:
    now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def limited(tmp_path):
    """OTHER may have 500 in 30 days, and GUPTA any amount."""
    book = Book(tmp_path / "limited.db", clock=Clock())
    book.learn("steel", [claim("Gupta Traders", GUPTA)])
    vendor_id = vendor_id_for("Gupta Traders")
    book.accept("steel", vendor_id, "Gupta Traders", OTHER, 500)
    return book


def went(book: Book, file: str = "") -> int:
    return book.vendors("steel", file)[0].passed.get(OTHER, 0)


def test_the_book_counts_each_file_once(limited):
    limited.let_pass("steel", "a", {OTHER: 300, GUPTA: 10**9}, observe=False)
    limited.let_pass("steel", "a", {OTHER: 300, GUPTA: 10**9}, observe=False)
    # The unlimited account is not reported: nothing depends on it.
    assert limited.vendors("steel")[0].passed == {OTHER: 300}
    assert went(limited, "a") == 0  # a file does not stand in its own way
    with pytest.raises(PaymentDataError, match="used up meanwhile"):
        limited.let_pass("steel", "b", {OTHER: 201}, observe=False)
    assert went(limited) == 300
    limited.let_pass("steel", "b", {OTHER: 200}, observe=False)
    assert went(limited) == 500 and went(limited, "a") == 200


def test_the_book_lets_no_unknown_account_pass(limited):
    stranger = Account("WXYZ0009999", "999999999")
    with pytest.raises(PaymentDataError, match="not in the book"):
        limited.let_pass("steel", "a", {OTHER: 1, stranger: 1}, observe=False)
    with pytest.raises(PaymentDataError, match="not in the book"):
        limited.let_pass("exports", "a", {OTHER: 1}, observe=False)
    assert went(limited) == 0
    # Observing, the money goes whatever the book thinks. So it is counted.
    limited.let_pass("steel", "a", {OTHER: 9999, stranger: 1}, observe=True)
    assert went(limited) == 9999


def test_a_limit_is_for_thirty_days_whichever_they_are(limited):
    day = 86400
    limited.let_pass("steel", "a", {OTHER: 300}, observe=False)
    limited._clock.now += 20 * day
    limited.let_pass("steel", "b", {OTHER: 200}, observe=False)
    limited._clock.now += 10 * day - 1
    assert went(limited) == 500
    limited._clock.now += 1
    assert went(limited) == 200
    # The first file once more, a month later: it counts from now.
    limited.let_pass("steel", "a", {OTHER: 300}, observe=False)
    limited._clock.now += 29 * day
    assert went(limited) == 300


def test_many_files_at_once_do_not_get_past_the_limit(limited):
    refused = []

    def one(number: int) -> None:
        try:
            limited.let_pass("steel", f"file {number}", {OTHER: 33}, observe=False)
        except PaymentDataError:
            refused.append(number)

    with ThreadPoolExecutor(16) as pool:
        list(pool.map(one, range(110)))
    assert went(limited) == 15 * 33 and len(refused) == 95


FIRST, SECOND = "1" * 64, "2" * 64


def test_a_stop_holds_for_every_firm_until_its_own_end(limited):
    vendor_id = vendor_id_for("Gupta Traders")
    limited.learn("exports", [claim("Gupta Traders", GUPTA)])
    limited.stop(FIRST, "Mr Sharma")
    for firm in ("steel", "exports"):
        with pytest.raises(PaymentDataError, match="stopped, by Mr Sharma"):
            limited.let_pass(firm, "a", {GUPTA: 1}, observe=False)
        with pytest.raises(PaymentDataError, match="stopped, by Mr Sharma"):
            limited.accept(firm, vendor_id, "Gupta Traders", OTHER, 10**6)
    # Observing, the money goes all the same. So it is counted.
    limited.let_pass("steel", "a", {OTHER: 1}, observe=True)
    assert went(limited) == 1

    limited.stop(SECOND, "Ravi Iyer")
    with pytest.raises(PaymentDataError, match="not the stop that holds"):
        limited.restart(FIRST)  # signed before the second one
    assert limited.stopped() == Stop(SECOND, "Ravi Iyer", limited._clock.now)
    limited.restart(SECOND)
    assert limited.stopped() is None
    limited.let_pass("steel", "a", {GUPTA: 1}, observe=False)
    # The desk may tell a stop twice. That does not bring it back.
    limited.stop(FIRST, "Mr Sharma")
    assert limited.stopped() is None
    for ended in (FIRST, SECOND, "3" * 64):
        with pytest.raises(PaymentDataError):
            limited.restart(ended)


def test_a_wrong_account_is_taken_out(limited):
    limited.forget("steel", OTHER)
    with pytest.raises(PaymentDataError, match="not in the book"):
        limited.let_pass("steel", "a", {OTHER: 1}, observe=False)
    for firm, account in (("steel", OTHER), ("exports", GUPTA)):
        with pytest.raises(PaymentDataError, match="not in the book of"):
            limited.forget(firm, account)
    assert limited.vendors("steel")[0].accounts == (GUPTA,)


def test_the_token_that_stops_can_do_nothing_else(limited):
    testclient = pytest.importorskip("starlette.testclient")
    read, write, stop = "r" * 32, "w" * 32, "s" * 32
    app = create_app(limited, read_token=read, write_token=write, stop_token=stop)
    http = testclient.TestClient(app)

    def call(method: str, path: str, token: str, body: Any = None) -> int:
        headers = {"Authorization": f"Bearer {token}"}
        code: int = http.request(method, path, headers=headers, json=body).status_code
        return code

    order = {"id": FIRST, "by": "Mr Sharma"}
    for token in ("", read, write):
        assert call("POST", "/v1/stop", token, order) == 401
    for token in ("", read, stop):
        assert call("POST", "/v1/restart", token, {"stop": FIRST}) == 401
        assert call("POST", "/v1/accounts", token, {}) == 401
    for path in ("/v1/vendors?firm=steel", "/v1/passed"):
        assert call("GET" if "?" in path else "POST", path, stop, {}) == 401
    assert [call("GET", "/v1/stop", t) for t in ("", write, read, stop)] == [
        *(401, 401, 200, 200)
    ]
    for wrong in (
        {},
        [],
        None,
        order | {"id": "1"},
        order | {"by": ""},
        order | {"by": 5},
        order | {"by": "\u202e"},
    ):
        assert call("POST", "/v1/stop", stop, wrong) == 422, wrong
    assert limited.stopped() is None
    assert call("POST", "/v1/stop", stop, order) == 200
    for wrong in ({}, None, {"stop": SECOND}, {"stop": FIRST, "more": 1}, {"stop": 1}):
        assert call("POST", "/v1/restart", write, wrong) == 422, wrong
    assert call("POST", "/v1/restart", write, {"stop": FIRST}) == 200
    assert limited.stopped() is None

    without = testclient.TestClient(
        create_app(limited, read_token=read, write_token=write)
    )
    for token in ("", "None", read, write):
        headers = {"Authorization": f"Bearer {token}"}
        answer = without.post("/v1/stop", headers=headers, json=order)
        assert answer.status_code == 401
    for same in (read, write, "short"):
        with pytest.raises(ValueError, match="must differ"):
            create_app(limited, read_token=read, write_token=write, stop_token=same)


def test_the_office_can_stop_and_take_out_without_a_phone(tmp_path, capsys):
    raw = json.loads((ROOT / "deploy/vendor-book.example.json").read_text("utf-8"))
    config = tmp_path / "book.json"
    config.write_text(json.dumps(raw | {"database": str(tmp_path / "book.db")}))
    book = Book(tmp_path / "book.db")
    book.learn("steel", [claim("Gupta Traders", GUPTA), claim("Verma", OTHER)])
    assert book_command(["stop", str(config), "Meena Shah"]) == 0
    assert "cbrain-payments restart" in capsys.readouterr().out
    assert book.stopped().by == "Meena Shah"
    out = ["forget", str(config), "steel", OTHER.ifsc, OTHER.number]
    assert book_command(out) == 0 and book_command(out) == 2
    assert [v.name for v in book.vendors("steel")] == ["Gupta Traders"]


def test_a_known_account_has_its_limit():
    vendor = Vendor("V-1", "Gupta Traders", (GUPTA, OTHER), {OTHER: 500})
    found = [
        check([claim("Gupta Traders", account, paise)], [vendor])[0].finding
        for account, paise in (
            (OTHER, 500),
            (OTHER, 501),
            (OTHER, None),
            (GUPTA, 10**9),
        )
    ]
    assert found == ["KNOWN", "ABOVE", "KNOWN", "KNOWN"]


def test_the_two_tokens_open_two_doors(book):
    testclient = pytest.importorskip("starlette.testclient")
    read_token, write_token = "r" * 32, "w" * 32
    app = create_app(book, read_token=read_token, write_token=write_token)
    http = testclient.TestClient(app)
    body = {
        "firm": "steel",
        "up_to_paise": 500,
        "vendor_id": "V-9",
        "vendor_name": "Verma Steel",
        "ifsc": OTHER.ifsc,
        "account": OTHER.number,
    }

    def call(method: str, path: str, token: str, **more: Any) -> Any:
        headers = {"Authorization": f"Bearer {token}"}
        return http.request(method, path, headers=headers, **more)

    for token in ("", write_token, read_token + "x"):
        assert call("GET", "/v1/vendors?firm=steel", token).status_code == 401
    for token in ("", read_token):
        assert call("POST", "/v1/accounts", token, json=body).status_code == 401
    assert len(call("GET", "/v1/vendors?firm=steel", read_token).json()["vendors"]) == 1

    for wrong in (
        {},
        [],
        body | {"extra": "x"},
        body | {"account": 405060708},
        body | {"account": "4.05E+08"},
        body | {"ifsc": "x"},
        body | {"firm": ""},
        body | {"up_to_paise": "500"},
        body | {"up_to_paise": 0},
        body | {"up_to_paise": True},
        body | {"vendor_name": "\u202e"},
    ):
        answer = call("POST", "/v1/accounts", write_token, json=wrong)
        assert answer.status_code == 422, wrong
    file = {
        "firm": "steel",
        "file": "a" * 64,
        "observe": False,
        "sums": [{"ifsc": GUPTA.ifsc, "account": GUPTA.number, "paise": 7}],
    }
    for token in ("", write_token):
        assert call("POST", "/v1/passed", token, json=file).status_code == 401
    assert call("POST", "/v1/passed", read_token, json=file).json() == {"passed": True}
    (row,) = file["sums"]
    for wrong in (
        {},
        [],
        file | {"extra": 1},
        file | {"file": "today.csv"},
        file | {"firm": ""},
        file | {"observe": 1},
        file | {"sums": []},
        file | {"sums": [row, row]},
        file | {"sums": [row | {"paise": -7}]},
        file | {"sums": [row | {"paise": 7.0}]},
        file | {"sums": [row | {"paise": True}]},
        file | {"sums": [row | {"account": "4.05E+08"}]},
        file | {"sums": [{"paise": 1}]},
        file | {"sums": 5},
    ):
        answer = call("POST", "/v1/passed", read_token, json=wrong)
        assert answer.status_code == 422, wrong
    unknown = file | {"sums": [row | {"account": "999999999"}]}
    assert call("POST", "/v1/passed", read_token, json=unknown).status_code == 409

    big = "x" * 9000
    assert call("POST", "/v1/accounts", write_token, content=big).status_code == 413
    assert call("POST", "/v1/accounts", write_token, json=body).json() == {
        "added": True
    }
    assert len(book.vendors("steel")) == 2
    for pair in ((read_token, read_token), ("short", write_token)):
        with pytest.raises(ValueError):
            create_app(book, read_token=pair[0], write_token=pair[1])


# ----------------------------------------------------- payments that come in no file


def test_an_api_payment_and_a_file_share_one_limit(limited):
    limited.let_pass("steel", "a", {OTHER: 300}, observe=False)
    assert limited.ask("steel", FIRST, OTHER, 200, count=True) == []
    assert went(limited) == 500
    assert limited.ask("steel", SECOND, OTHER, 1, count=True) == ["LIMIT_PASSED"]
    with pytest.raises(PaymentDataError, match="used up meanwhile"):
        limited.let_pass("steel", "b", {OTHER: 1}, observe=False)
    # Asked again before the permit, it does not stand in its own way.
    limited.take_back("steel", SECOND)
    assert limited.ask("steel", SECOND, OTHER, 1, count=False) == ["LIMIT_PASSED"]
    assert went(limited) == 500
    assert limited.ask("steel", FIRST, OTHER, 200, count=False) == []
    assert went(limited) == 500
    # Not allowed after all: the room is free again.
    limited.take_back("steel", FIRST)
    assert went(limited) == 300


def test_the_book_knows_an_account_by_number_and_ifsc(limited):
    elsewhere = Account("SBIN0004321", GUPTA.number)
    for stranger in (elsewhere, None):
        said = limited.ask("steel", FIRST, stranger, 5, count=True)
        assert said == ["ACCOUNT_NOT_KNOWN"]
    assert limited.ask("steel", FIRST, GUPTA, 10**12, count=True) == []  # no limit
    assert limited.ask("steel", FIRST, OTHER, None, count=True) == []  # no payment
    assert went(limited) == 0
    with pytest.raises(LookupError, match="no vendors of exports"):
        limited.ask("exports", FIRST, GUPTA, 5, count=True)


def test_the_button_stops_payments_by_an_api(limited):
    limited.stop(FIRST, "Mr Sharma")
    assert limited.ask("steel", SECOND, GUPTA, 5, count=False) == ["EVERYTHING_STOPPED"]
    limited.restart(FIRST)
    assert limited.ask("steel", SECOND, GUPTA, 5, count=False) == []


def test_many_api_payments_at_once_do_not_get_past_the_limit(limited):
    def one(number: int) -> list[str]:
        return limited.ask("steel", f"{number:064x}", OTHER, 33, count=True)

    with ThreadPoolExecutor(16) as pool:
        said = list(pool.map(one, range(110)))
    assert said.count([]) == 15 and said.count(["LIMIT_PASSED"]) == 95


def test_the_token_that_asks_can_do_nothing_else(limited):
    testclient = pytest.importorskip("starlette.testclient")
    read, write, stop, ask = "r" * 32, "w" * 32, "s" * 32, "a" * 32
    http = testclient.TestClient(
        create_app(
            limited, read_token=read, write_token=write, stop_token=stop, ask_token=ask
        )
    )

    def call(method: str, path: str, token: str, body: Any = None) -> Any:
        headers = {"Authorization": f"Bearer {token}"}
        return http.request(method, path, headers=headers, json=body)

    payments = "/v1/firms/steel/payments"
    question = {
        "spec": "pv-guard-question/0.1",
        "question": FIRST,
        "count": True,
        "operations": ["bank-transfer"],
        "about": {"bank account": [OTHER.number], "IFSC": [OTHER.ifsc.lower()]},
        "money": {"minor_units": 400, "currency": "INR"},
    }
    for token in ("", read, write, stop):
        assert call("POST", payments, token, question).status_code == 401
        assert call("DELETE", f"{payments}/{FIRST}", token).status_code == 401
    for method, path in (
        ("GET", "/v1/vendors?firm=steel"),
        ("GET", "/v1/stop"),
        ("POST", "/v1/stop"),
        ("POST", "/v1/restart"),
        ("POST", "/v1/accounts"),
        ("POST", "/v1/passed"),
    ):
        assert call(method, path, ask, {}).status_code == 401, path

    answer = {"spec": "pv-guard-answer/0.1", "question": FIRST, "codes": []}
    assert call("POST", payments, ask, question).json() == answer
    assert went(limited) == 400
    # It cannot take a file out of the count, though it may know its name.
    limited.let_pass("steel", SECOND, {OTHER: 100}, observe=False)
    call("DELETE", f"{payments}/{SECOND}", ask)
    assert went(limited) == 500
    call("DELETE", f"{payments}/{FIRST}", ask)
    assert went(limited) == 100
    odd = question | {"about": question["about"] | {"bank account": ["0004-0506"]}}
    assert call("POST", payments, ask, odd).json()["codes"] == ["ACCOUNT_NOT_KNOWN"]

    about = question["about"]
    for wrong in (
        {},
        [],
        question | {"spec": "pv-guard-question/9"},
        question | {"question": "today"},
        question | {"count": 1},
        question | {"about": {"bank account": [OTHER.number]}},
        question | {"about": about | {"IFSC": [OTHER.ifsc, OTHER.ifsc]}},
        question | {"money": {"minor_units": 400, "currency": "USD"}},
        question | {"money": {"minor_units": 0, "currency": "INR"}},
        question | {"money": {"minor_units": True, "currency": "INR"}},
        question | {"money": {"minor_units": "400", "currency": "INR"}},
    ):
        assert call("POST", payments, ask, wrong).status_code == 422, wrong
    unknown = "/v1/firms/exports/payments"
    assert call("POST", unknown, ask, question).status_code == 404

    without = testclient.TestClient(
        create_app(limited, read_token=read, write_token=write)
    )
    for token in ("", "None", read):
        headers = {"Authorization": f"Bearer {token}"}
        answer = without.post(payments, headers=headers, json=question)
        assert answer.status_code == 401


def test_the_list_that_a_person_looks_through():
    text = write_list([claim("Gupta, Traders", GUPTA), claim("Verma Steel", OTHER)])
    assert text.splitlines()[0] == "vendor,ifsc,account"
    assert [c.name for c in read_list(text.encode())] == [
        "Gupta, Traders",
        "Verma Steel",
    ]
    for bad in (
        b"name,ifsc,account\n",
        b"vendor,ifsc,account\nGupta,HDFC0001234\n",
        b"vendor,ifsc,account\nGupta,HDFC0001234,5.01E+13\n",
        b"\xff",
    ):
        with pytest.raises(PaymentDataError):
            read_list(bad)
