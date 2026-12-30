"""Bills that go by a file for net banking, in the book alone. With everything running
they are in tests/test_files_with_bills.py.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_bills import (
    GUPTA,
    READ,
    ROOT,
    VERMA,
    WRITE,
    Clock,
    bill,
    bills,
    why_not,
    write,
)
from test_payments import COMPANY

from cbrain.deploy.config import ConfigurationError
from cbrain.payments.accounts import Payment, PaymentDataError
from cbrain.payments.book import Book, BookClient, create_app
from cbrain.payments.by_file import TAKEN, ByFile
from cbrain.payments.company import Company
from cbrain.payments.layouts import Layouts

__all__ = ["bills"]
FIRST, SECOND = "1" * 64, "2" * 64
ONE, TWO = Payment("BILL-1", GUPTA, 100), Payment("BILL-2", VERMA, 200)


@pytest.fixture()
def book(bills, tmp_path):
    write(
        bills,
        bill("BILL-1", "INV-1", paise=100),
        bill("BILL-2", "V-2", vendor="Verma", to=VERMA, paise=200),
    )
    return Book(tmp_path / "book.db")


@pytest.fixture()
def by_file(bills):
    return ByFile(bills.path)


def let_pass(book: Book, file: str, *payments: Payment, observe: bool = False) -> None:
    sums: dict[Any, int] = {}
    for one in payments:
        sums[one.account] = sums.get(one.account, 0) + one.paise
    named = f"{file[0]}.csv", payments
    book.let_pass("steel", file, sums, observe=observe, bills=named)


def test_a_file_passes_with_the_bills_that_were_taken(book, by_file, bills):
    with pytest.raises(PaymentDataError, match="BILL-1: it was not taken"):
        let_pass(book, FIRST, ONE, TWO)
    by_file.take("steel", ONE)
    assert why_not(bills, "BILL-1") == "it is on its way into a file for net banking"
    with pytest.raises(PaymentDataError, match="BILL-2: it was not taken"):
        let_pass(book, FIRST, ONE, TWO)
    # Nothing of it has passed, so BILL-1 may go with another file.
    let_pass(book, SECOND, ONE)
    assert (why_not(bills, "BILL-1") or "").startswith("it is in 2.csv, let through on")
    by_file.take("steel", TWO)
    with pytest.raises(PaymentDataError, match="BILL-1: it is in 2.csv"):
        let_pass(book, FIRST, ONE, TWO)
    let_pass(book, SECOND, ONE)
    assert by_file.look("steel", SECOND, [ONE, TWO]) == [TAKEN, TAKEN]
    assert by_file.look("steel", FIRST, [TWO]) == [TAKEN]


def test_the_same_file_again_went_when_it_went(book, by_file):
    """The words that somebody signs do not change with every check."""
    by_file.take("steel", ONE)
    at = Clock()
    let_pass(Book(book._path, clock=at), FIRST, ONE)
    signed = by_file.signed_for("steel", f"file:{FIRST}")
    at.now += 86400
    let_pass(Book(book._path, clock=at), FIRST, ONE)
    assert by_file.signed_for("steel", f"file:{FIRST}") == signed


def test_one_line_for_each_bill(book, by_file):
    by_file.take("steel", ONE)
    with pytest.raises(PaymentDataError, match="a bill is in the file twice"):
        let_pass(book, FIRST, ONE, ONE)


def test_a_bill_is_taken_once_and_as_it_is(book, by_file):
    for wrong, says in (
        (Payment("BILL-1", GUPTA, 99), "another amount"),
        (Payment("BILL-1", VERMA, 99), "another account and amount"),
        (Payment("BILL-9", GUPTA, 100), "no bill of this name"),
    ):
        with pytest.raises(PaymentDataError, match=says):
            by_file.take("steel", wrong)
    with pytest.raises(PaymentDataError, match="no bill of this name"):
        by_file.take("exports", ONE)
    by_file.take("steel", ONE)
    with pytest.raises(PaymentDataError, match="BILL-1: TAKEN"):
        by_file.take("steel", ONE)


def test_after_a_signature_it_is_another_try(book, by_file, bills):
    (first,) = by_file.look("steel", FIRST, [ONE])
    by_file.take("steel", ONE)
    let_pass(book, FIRST, ONE)
    signed = by_file.signed_for("steel", f"file:{FIRST}")
    assert (signed["bills"], signed["to_pay_paise"]) == (["BILL-1"], 100)
    for wrong in ("what", "bills", "to_pay_paise"):
        with pytest.raises(PaymentDataError, match="not as it was signed"):
            by_file.not_paid("steel", signed | {wrong: "BILL-2"})
    book.stop(FIRST, "Mr Sharma")
    with pytest.raises(PaymentDataError, match="stopped, by Mr Sharma"):
        by_file.not_paid("steel", signed)
    book.restart(FIRST)
    by_file.not_paid("steel", signed)
    assert why_not(bills, "BILL-1") is None
    (second,) = by_file.look("steel", FIRST, [ONE])
    # Another number: the question is another one, and the old answer is not used.
    assert first != second and first[:4] == second[:4] == "TAKE"
    for of in (f"file:{FIRST}", "bill:BILL-2", "today.csv", ""):
        with pytest.raises(PaymentDataError):
            by_file.signed_for("steel", of)


def test_a_file_that_was_not_paid_does_not_count_for_the_limit(book, by_file):
    from cbrain.payments.check import vendor_id_for

    book.forget("steel", GUPTA)
    vendor = vendor_id_for("Gupta Traders")
    book.accept("steel", vendor, "Gupta Traders", GUPTA, 150)
    by_file.take("steel", ONE)
    let_pass(book, FIRST, ONE)
    with pytest.raises(PaymentDataError, match="used up meanwhile"):
        book.let_pass("steel", SECOND, {GUPTA: 100}, observe=False)
    by_file.not_paid("steel", by_file.signed_for("steel", f"file:{FIRST}"))
    book.let_pass("steel", SECOND, {GUPTA: 100}, observe=False)


def test_observing_writes_down_what_it_can(book, by_file, bills):
    by_file.take("steel", ONE)
    let_pass(book, FIRST, ONE, TWO, observe=True)
    assert (why_not(bills, "BILL-1") or "").startswith("it is in 1.csv")
    assert why_not(bills, "BILL-2") is None


def test_who_may_say_what_about_a_file(book, bills):
    testclient = pytest.importorskip("starlette.testclient")
    others = {"stop_token": "s" * 32, "ask_token": "a" * 32}
    others |= {"bills_token": "b" * 32, "ask_bills_token": "q" * 32}
    app = create_app(book, bills=bills, read_token=READ, write_token=WRITE, **others)
    http = testclient.TestClient(app)

    def call(method: str, path: str, token: str, body: Any = None) -> Any:
        headers = {"Authorization": f"Bearer {token}"}
        return http.request(method, path, headers=headers, json=body)

    look = f"/v1/firms/steel/files/{FIRST}/bills"
    line = ONE.as_json()
    take = {"firm": "steel", **line}
    everybody = ["", READ, WRITE, *others.values()]
    for method, path, its_own in (
        ("POST", look, READ),
        ("GET", "/v1/firms/steel/not-paid?of=bill:BILL-1", READ),
        ("POST", "/v1/by-file", WRITE),
        ("POST", "/v1/not-paid", WRITE),
    ):
        for token in everybody:
            refused = call(method, path, token, None).status_code == 401
            assert refused is (token != its_own), (path, token)

    assert call("POST", look, READ, {"payments": [line]}).json() == {
        "said": ["TAKE 1-1"]
    }
    for wrong in ({}, None, {"payments": [{}]}, {"payments": [line | {"paise": "1"}]}):
        assert call("POST", look, READ, wrong).status_code == 422, wrong
    for wrong in ({}, None, "x", line, take | {"more": 1}, take | {"paise": 0}):
        assert call("POST", "/v1/by-file", WRITE, wrong).status_code == 422, wrong
    assert call("POST", "/v1/by-file", WRITE, take).status_code == 202
    assert call("POST", "/v1/by-file", WRITE, take).status_code == 409

    file = {
        "firm": "steel",
        "file": FIRST,
        "observe": False,
        "sums": [{k: line[k] for k in ("ifsc", "account", "paise")}],
    }
    named = {"name": "today.csv", "payments": [line]}
    for wrong in (
        file | {"bills": {}},
        file | {"bills": named | {"name": ""}},
        file | {"bills": named | {"payments": []}},
        file | {"bills": named | {"payments": [line, TWO.as_json()]}},
        file | {"sums": [file["sums"][0] | {"paise": 99}], "bills": named},
    ):
        assert call("POST", "/v1/passed", READ, wrong).status_code == 422, wrong
    assert call("POST", "/v1/passed", READ, file | {"bills": named}).status_code == 200

    of = f"/v1/firms/steel/not-paid?of=file:{FIRST}"
    signed = {"firm": "steel", **call("GET", of, READ).json()}
    assert call("GET", of.replace(FIRST, SECOND), READ).status_code == 409
    for wrong in ({}, None, signed | {"more": 1}):
        assert call("POST", "/v1/not-paid", WRITE, wrong).status_code == 422, wrong
    assert call("POST", "/v1/not-paid", WRITE, signed).json() == {"not_paid": True}
    assert call("POST", "/v1/not-paid", WRITE, signed).status_code == 409


@pytest.mark.parametrize(
    "answer", [None, {}, {"said": []}, {"said": [1]}, OSError("away"), ValueError()]
)
def test_an_answer_that_is_none_lets_nothing_through(monkeypatch, answer):
    def call(*_: Any, **__: Any) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    office = BookClient("https://book.example", firm="steel", token=READ)
    monkeypatch.setattr(BookClient, "_call", call)
    with pytest.raises(PaymentDataError):
        office.look(FIRST, [ONE])
    with pytest.raises(PaymentDataError, match="does not answer"):
        office.signed_for("bill:BILL-1")


# ------------------------------------------------------- the files that say it all


def test_the_company_says_whether_its_files_pay_bills():
    without = Company.read(COMPANY).files()
    assert not [name for name in without["routes.json"] if "by_file" in name]
    files = Company.read(COMPANY | {"files_pay_bills": True}).files()
    (operation,) = [
        one
        for one in files["operations.json"]["operations"]
        if one["operation_id"] == "payments.by_file.steel"
    ]
    assert operation["bill"] == "bill" and operation["moves"]["amount"] == "paise"
    assert operation["parameters_schema"]["properties"]["firm"]["const"] == "steel"
    # Nobody is asked, but when PrivateVault holds one the highest step can answer.
    asked = [one["capability"] for one in files["policy.json"]["policies"]]
    assert "payments.by_file.steel" not in asked
    rules = files["approval-policy.json"]["rules"]
    (rule,) = [r for r in rules if r["capability"] == "payments.by_file.steel"]
    assert (rule["min_approvals"], rule["require"]) == (2, {"steel/promoter": 1})
    with pytest.raises(ConfigurationError, match="true or false"):
        Company.read(COMPANY | {"files_pay_bills": "yes"})


def test_a_layout_says_where_the_bill_stands():
    raw = json.loads((ROOT / "deploy/bank-layouts.example.json").read_text("utf-8"))
    fields = raw["example-no-real-bank"]["fields"]
    fields["bill"] = fields.pop("reference")
    header = ",".join(raw["example-no-real-bank"]["columns"])
    line = f"NEFT,Gupta,{GUPTA.number},{GUPTA.ifsc},5,26/12/2026, AP-1 ,x@y"
    _, (claim,) = Layouts(raw).read(f"{header}\n{line}\n".encode())
    assert (claim.bill, claim.reference) == ("AP-1", "")
    with pytest.raises(PaymentDataError, match="line 2: '' is no bill ID"):
        Layouts(raw).read(f"{header}\n{line.replace(' AP-1 ', '')}\n".encode())
