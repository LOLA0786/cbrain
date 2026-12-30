"""The bill book: what a firm owes, as its own books have it.

PrivateVault asks here which bill a payment pays, before it decides and again before the
permit (ADR 0082 there). It pays that bill exactly, and once.

The bills come from the office, with a token that writes bills and nothing else. If one
looks like an earlier one, it cannot be paid until somebody has signed that they are
two. Only the sidecar can bring that signature.

The book does not see what was paid. So what PrivateVault was told it may pay counts
from then on as it was told, whatever the office corrects later.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import time
import unicodedata
import urllib.error
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from cbrain.desk.wording import rupees
from cbrain.payments.accounts import (
    Account,
    PaymentDataError,
    clean_name,
    every_line,
    read_paise,
)
from cbrain.payments.book import (
    MAX_BODY,
    MAX_FILE,
    Line,
    body_of,
    locked,
    silent,
    stop_that_holds,
)
from cbrain.payments.check import vendor_id_for
from cbrain.payments.layouts import MAX_ROWS, require_text

COLUMNS = ["bill", "vendor", "invoice", "date", "ifsc", "account"] + [
    "to_pay",
    "whole",
    "closed",
]
QUESTION, ANSWER = "pv-bill-question/0.1", "pv-bill-answer/0.1"
# What is signed for two bills that look the same. The texts are the book's own, and it
# takes the signature for exactly these.
SIGNED = ("bill", "vendor_name", "to_pay_paise", "this_bill", "looks_like")
SAME_SUM_DAYS = 30
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_DAY = re.compile(r"[0-9]{2}-[0-9]{2}-[0-9]{4}")
_ASKED = re.compile(r"[0-9a-f]{64}")

_SCHEMA = (
    # Every version of every bill. `parts` and `joined` are the invoice number for
    # comparing. `told_at` is when PrivateVault first heard that it may be paid.
    """CREATE TABLE IF NOT EXISTS bills (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        firm TEXT NOT NULL,
        bill TEXT NOT NULL,
        version INTEGER NOT NULL,
        latest INTEGER NOT NULL,
        vendor_id TEXT NOT NULL,
        vendor TEXT NOT NULL,
        invoice TEXT NOT NULL,
        parts TEXT NOT NULL,
        joined TEXT NOT NULL,
        day TEXT NOT NULL,
        ifsc TEXT NOT NULL,
        number TEXT NOT NULL,
        paise INTEGER NOT NULL,
        whole INTEGER,
        closed TEXT NOT NULL,
        by TEXT NOT NULL,
        at REAL NOT NULL,
        told_at REAL,
        UNIQUE (firm, bill, version)
    )""",
    "CREATE INDEX IF NOT EXISTS bills_by_parts ON bills (firm, parts)",
    "CREATE INDEX IF NOT EXISTS bills_by_joined ON bills (firm, joined)",
    "CREATE INDEX IF NOT EXISTS bills_by_sum ON bills (firm, paise, number)",
    """CREATE TABLE IF NOT EXISTS two_bills (
        earlier INTEGER NOT NULL REFERENCES bills,
        later INTEGER NOT NULL REFERENCES bills,
        at REAL NOT NULL,
        PRIMARY KEY (earlier, later)
    )""",
)
# `e` may have been paid, or may still be.
_COUNTS = "(e.latest OR e.told_at IS NOT NULL)"
_SAME_NUMBER = "(e.parts=b.parts OR e.joined=b.joined)"
# The parts of one invoice. What they come to together is looked at instead.
_PARTS_OF_ONE = (
    "(e.vendor_id=b.vendor_id AND e.whole IS NOT NULL AND b.whole IS NOT NULL)"
)
# Of two bills that look the same, the one that was written later waits.
_LOOKS_LIKE = f"""
    e.firm=b.firm AND e.bill!=b.bill AND e.seq<b.seq AND {_COUNTS} AND {_SAME_NUMBER}
    AND (e.vendor_id=b.vendor_id OR ltrim(e.number,'0')=ltrim(b.number,'0'))
    AND NOT {_PARTS_OF_ONE}
    AND NOT EXISTS (SELECT 1 FROM two_bills WHERE earlier=e.seq AND later=b.seq)"""


@dataclass(frozen=True, slots=True)
class Bill:
    bill: str
    vendor: str
    invoice: str
    day: str  # 2026-12-30
    account: Account
    paise: int  # to be paid, after TDS
    whole: int | None = None  # an instalment: what all of the invoice comes to
    closed: str = ""  # why it is not to be paid any more

    @classmethod
    def read(
        cls,
        *,
        bill: str,
        vendor: str,
        invoice: str,
        date: str,
        ifsc: str,
        account: str,
        paise: int,
        whole: int | None,
        closed: str,
    ) -> Bill:
        if _ID.fullmatch(bill) is None:
            raise PaymentDataError(
                f"{bill!a} is no bill ID: letters, digits and . _ : / - only"
            )
        for amount in (paise,) if whole is None else (paise, whole):
            if type(amount) is not int or amount < 1:
                raise PaymentDataError("an amount is a whole number of paise")
        if whole is not None and paise > whole:
            raise PaymentDataError("an instalment is not more than the whole invoice")
        number = clean_name(invoice)
        _comparable(number)
        return cls(
            bill=bill,
            vendor=clean_name(vendor),
            invoice=number,
            day=_day(date),
            account=Account.read(ifsc, account),
            paise=paise,
            whole=whole,
            closed=clean_name(closed) if closed else "",
        )


@dataclass(frozen=True, slots=True)
class Written:
    """What a list of bills changed. The rest is for the office to look at."""

    new: int
    corrected: int
    as_before: int
    same_sum: list[str]
    unknown_accounts: list[str]


@dataclass(frozen=True, slots=True)
class Waiting:
    """A bill that looks like an earlier one, and who wrote it."""

    signed: dict[str, Any]
    by: str
    at: float


class Bills:
    """In the same file as the vendor book, which knows the accounts and the stop."""

    def __init__(
        self, path: str | Path, *, clock: Callable[[], float] = time.time
    ) -> None:
        self._path, self._clock = Path(path), clock
        with locked(self._path) as db:
            for statement in _SCHEMA:
                db.execute(statement)

    def write(self, firm: str, bills: Sequence[Bill], *, by: str) -> Written:
        """All of them or none. An ID that is here already is a correction."""
        if len({bill.bill for bill in bills}) != len(bills):
            raise PaymentDataError("a bill ID is there twice")
        with locked(self._path) as db:
            if not db.execute("SELECT 1 FROM vendors WHERE firm=?", (firm,)).fetchone():
                raise PaymentDataError(f"the book has no vendors of {firm}")
            changed = [
                (self._put(db, firm, bill, by), bill)
                for bill in bills
                if _latest(db, firm, bill.bill) != bill
            ]
            _require_wholes(db, [seq for (seq, _), _ in changed])
            return Written(
                new=sum(version == 1 for (_, version), _ in changed),
                corrected=sum(version > 1 for (_, version), _ in changed),
                as_before=len(bills) - len(changed),
                same_sum=[
                    f"{bill.bill}: the same amount to the same account as {other}"
                    for (seq, _), bill in changed
                    for other in _same_sum(db, seq)
                ],
                unknown_accounts=[
                    f"{bill.bill}: {bill.account}"
                    for _, bill in changed
                    if not db.execute(
                        "SELECT 1 FROM accounts WHERE firm=? AND ifsc=? AND number=?",
                        (firm, bill.account.ifsc, bill.account.number),
                    ).fetchone()
                ],
            )

    def waiting(self, firm: str) -> list[Waiting]:
        """Each bill that looks like an earlier one, and nobody has signed about it."""
        with locked(self._path) as db:
            return _waiting(db, "b.firm=?", (firm,))

    def two_bills(self, firm: str, signed: dict[str, Any]) -> None:
        """Somebody has signed that these are two bills, or more."""
        with locked(self._path) as db:
            if (stop := stop_that_holds(db)) is not None:
                raise PaymentDataError(f"everything is stopped, by {stop.by}")
            open_now = _waiting(db, "b.firm=? AND b.bill=?", (firm, signed["bill"]))
            if [one.signed for one in open_now] != [signed]:
                raise PaymentDataError("the bills are not as they were signed")
            db.execute(
                "INSERT INTO two_bills SELECT e.seq, b.seq, ? FROM bills b, bills e"
                f" WHERE b.firm=? AND b.bill=? AND b.latest AND {_LOOKS_LIKE}",
                (self._clock(), firm, signed["bill"]),
            )

    def ask(self, firm: str, bill_id: str) -> dict[str, Any] | None:
        """PrivateVault's question. None: there is no bill of exactly this name."""
        with locked(self._path) as db:
            row = db.execute(
                "SELECT seq, version, paise, ifsc, number, closed FROM bills"
                " WHERE firm=? AND bill=? AND latest",
                (firm, bill_id),
            ).fetchone()
            if row is None:
                if db.execute("SELECT 1 FROM bills WHERE firm=?", (firm,)).fetchone():
                    return None
                raise LookupError(f"the book has no bills of {firm}")
            seq, version, paise, ifsc, number, closed = row
            why = self._why_not(db, firm, bill_id, closed)
            if why is None:
                db.execute(
                    "UPDATE bills SET told_at=? WHERE seq=? AND told_at IS NULL",
                    (self._clock(), seq),
                )
        return {
            "id": bill_id,
            "version": version,
            "payable": why is None,
            "minor_units": paise,
            "currency": "INR",
            "to": {"bank account": [number], "IFSC": [ifsc]},
        } | ({} if why is None else {"why": why})

    def _why_not(
        self, db: sqlite3.Connection, firm: str, bill_id: str, closed: str
    ) -> str | None:
        if (stop := stop_that_holds(db)) is not None:
            return f"everything is stopped, by {stop.by}"
        if closed:
            said = "".join(char for char in closed if char.isprintable())
            return f"the office has closed it: {said}"
        if _waiting(db, "b.firm=? AND b.bill=?", (firm, bill_id)):
            return (
                "it looks like an earlier one, and nobody has signed that they are two"
            )
        return None

    def _put(
        self, db: sqlite3.Connection, firm: str, bill: Bill, by: str
    ) -> tuple[int, int]:
        before = db.execute(
            "UPDATE bills SET latest=0 WHERE firm=? AND bill=?", (firm, bill.bill)
        ).rowcount
        version = before + 1
        parts, joined = _comparable(bill.invoice)
        seq = db.execute(
            "INSERT INTO bills (firm, bill, version, latest, vendor_id, vendor,"
            " invoice, parts, joined, day, ifsc, number, paise, whole, closed, by, at)"
            " VALUES (?,?,?,1,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                *(firm, bill.bill, version, vendor_id_for(bill.vendor), bill.vendor),
                *(bill.invoice, parts, joined, bill.day),
                *(bill.account.ifsc, bill.account.number, bill.paise, bill.whole),
                *(bill.closed, by, self._clock()),
            ),
        ).lastrowid
        assert seq is not None
        return seq, version


_BILL = "bill, vendor, invoice, day, ifsc, number, paise, whole, closed"


def _bill(row: Sequence[Any]) -> Bill:
    bill, vendor, invoice, day, ifsc, number, paise, whole, closed = row
    account = Account(ifsc, number)
    return Bill(bill, vendor, invoice, day, account, paise, whole, closed)


def _latest(db: sqlite3.Connection, firm: str, bill_id: str) -> Bill | None:
    row = db.execute(
        f"SELECT {_BILL} FROM bills WHERE firm=? AND bill=? AND latest", (firm, bill_id)
    ).fetchone()
    return None if row is None else _bill(row)


def _waiting(
    db: sqlite3.Connection, where: str, values: Sequence[Any]
) -> list[Waiting]:
    mine = ", ".join(f"b.{name}" for name in _BILL.split(", "))
    others = ", ".join(f"e.{name}" for name in _BILL.split(", "))
    rows = db.execute(
        f"SELECT b.by, b.at, e.latest, {mine}, {others} FROM bills b JOIN bills e"
        f" ON {_LOOKS_LIKE} WHERE {where} AND b.latest AND b.closed=''"
        " ORDER BY b.seq, e.seq",
        values,
    )
    found: dict[str, Waiting] = {}
    for by, at, latest, *rest in rows:
        bill, earlier = _bill(rest[:9]), in_words(_bill(rest[9:]))
        if not latest:
            earlier += ", before it was corrected"
        if bill.bill in found:
            found[bill.bill].signed["looks_like"] += f"; {earlier}"
            continue
        signed = (bill.bill, bill.vendor, bill.paise, in_words(bill), earlier)
        found[bill.bill] = Waiting(dict(zip(SIGNED, signed, strict=True)), by, at)
    return list(found.values())


def _require_wholes(db: sqlite3.Connection, changed: Iterable[int]) -> None:
    """All instalments of an invoice are never more than the invoice, and what may have
    been paid counts with the most that it was."""
    problems = []
    for seq in changed:
        rows = db.execute(
            "SELECT e.bill, max(e.paise), max(CASE WHEN e.latest THEN e.whole END),"
            " b.bill, b.invoice, b.whole FROM bills b JOIN bills e ON e.firm=b.firm"
            f" AND {_SAME_NUMBER} AND {_PARTS_OF_ONE} AND {_COUNTS}"
            " WHERE b.seq=? GROUP BY e.bill ORDER BY min(e.seq)",
            (seq,),
        ).fetchall()
        for other, _, whole, bill, invoice, mine in rows:
            if whole is not None and whole != mine:
                problems.append(
                    f"{bill}: {invoice} comes to {_money(mine)} here, and to"
                    f" {_money(whole)} at {other}"
                )
                break
        else:
            if rows and (total := sum(row[1] for row in rows)) > rows[0][5]:
                *_, bill, invoice, mine = rows[0]
                problems.append(
                    f"{bill}: the instalments of {invoice} come to {_money(total)},"
                    f" and the invoice to {_money(mine)}:"
                    f" {', '.join(row[0] for row in rows)}"
                )
    if problems:
        raise PaymentDataError("\n".join(problems[:20]))


def _same_sum(db: sqlite3.Connection, seq: int) -> list[str]:
    """Another number, and all the rest as if it was the same bill."""
    rows = db.execute(
        "SELECT DISTINCT e.bill FROM bills b JOIN bills e ON e.firm=b.firm"
        " AND e.paise=b.paise AND e.number=b.number AND e.bill!=b.bill"
        f" AND {_COUNTS} AND NOT {_SAME_NUMBER}"
        " AND abs(julianday(e.day)-julianday(b.day))<=? WHERE b.seq=? ORDER BY e.seq",
        (SAME_SUM_DAYS, seq),
    )
    return [str(row[0]) for row in rows]


def _comparable(invoice: str) -> tuple[str, str]:
    """An invoice number without capitals, spaces, signs and zeros at the start of a
    number. In two ways: "26-27/0012" is "26-27/12", and it is also "26270012"."""
    text = unicodedata.normalize("NFKC", invoice).casefold()
    if any(char.isalnum() and not char.isascii() for char in text):
        raise PaymentDataError(
            f"the invoice number {invoice!a} needs English letters and digits"
        )
    signs = re.sub(r"[^a-z0-9]+", " ", text).split()
    if not signs:
        raise PaymentDataError(f"the invoice number {invoice!a} has only signs")
    return _without_zeros(" ".join(signs)), _without_zeros("".join(signs))


def _without_zeros(text: str) -> str:
    runs = re.findall(r"[a-z]+|[0-9]+", text)
    return "".join(run.lstrip("0") or "0" if run.isdigit() else run for run in runs)


def _day(text: str) -> str:
    try:
        if _DAY.fullmatch(text) is None:
            raise ValueError
        return datetime.strptime(text, "%d-%m-%Y").date().isoformat()
    except ValueError as exc:
        raise PaymentDataError(f"the date {text!r} is not like 31-12-2026") from exc


def _money(paise: int) -> str:
    return rupees(paise, "")


def in_words(bill: Bill) -> str:
    when = date.fromisoformat(bill.day).strftime("%d-%m-%Y")
    return (
        f"{bill.bill}: {bill.vendor}, {bill.invoice} of {when},"
        f" {_money(bill.paise)} to {bill.account}"
        + (f", a part of {_money(bill.whole)}" if bill.whole is not None else "")
        + (f", closed: {bill.closed}" if bill.closed else "")
    )


# ------------------------------------------------------------------------ the file


def read_bills(content: bytes) -> list[Bill]:
    require_text(content)
    try:
        text = content.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise PaymentDataError("the bills are not a CSV file in utf-8") from exc
    if not rows or rows[0] != COLUMNS:
        raise PaymentDataError(f"the first line must be {','.join(COLUMNS)}")
    while not rows[-1]:
        rows.pop()
    if len(rows) == 1:
        raise PaymentDataError("there is no bill in the file")
    if len(rows) > MAX_ROWS + 1:
        raise PaymentDataError(f"more than {MAX_ROWS} bills")
    seen: dict[str, str] = {}

    def line(where: str, row: Sequence[str]) -> Bill:
        if len(row) != len(COLUMNS):
            raise PaymentDataError(f"{len(row)} columns, and not {len(COLUMNS)}")
        cell = dict(zip(COLUMNS, (value.strip() for value in row), strict=True))
        bill = Bill.read(
            bill=cell["bill"],
            vendor=cell["vendor"],
            invoice=cell["invoice"],
            date=cell["date"],
            ifsc=cell["ifsc"],
            account=cell["account"],
            paise=read_paise(cell["to_pay"]),
            whole=read_paise(cell["whole"]) if cell["whole"] else None,
            closed=cell["closed"],
        )
        if bill.bill in seen:
            raise PaymentDataError(f"{bill.bill} is on {seen[bill.bill]} already")
        seen[bill.bill] = where
        return bill

    return every_line(rows[1:], 2, line)


# ----------------------------------------------------------------------- the server


def routes(
    bills: Bills,
    allowed: Callable[[Any, str | None], bool],
    *,
    write_token: str,
    bills_token: str | None,
    ask_bills_token: str | None,
) -> list[Any]:
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    def refused() -> Response:
        return JSONResponse({"error": "token"}, status_code=401)

    async def ask(request: Request) -> Response:
        if not allowed(request, ask_bills_token):
            return refused()
        try:
            asked = json.loads(await body_of(request, MAX_BODY) or b"")
            question, bill_id = asked["question"], asked["bill"]
            if (
                set(asked) != {"spec", "question", "bill"}
                or asked["spec"] != QUESTION
                or not isinstance(bill_id, str)
                or _ASKED.fullmatch(question) is None
            ):
                raise PaymentDataError(f"this is no {QUESTION}")
        except (ValueError, KeyError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        try:
            bill = bills.ask(request.path_params["firm"], bill_id)
        except LookupError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        return JSONResponse({"spec": ANSWER, "question": question, "bill": bill})

    async def write(request: Request) -> Response:
        if not allowed(request, bills_token):
            return refused()
        if (raw := await body_of(request, MAX_FILE)) is None:
            return JSONResponse({"error": "too much"}, status_code=413)
        try:
            body = json.loads(raw)
            if set(body) != {"by", "bills"}:
                raise PaymentDataError("these are not the fields of a list of bills")
            by, found = clean_name(body["by"]), [Bill.read(**b) for b in body["bills"]]
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        try:
            said = bills.write(request.path_params["firm"], found, by=by)
        except PaymentDataError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse(asdict(said))

    async def waiting(request: Request) -> Response:
        if not allowed(request, bills_token):
            return refused()
        found = bills.waiting(request.path_params["firm"])
        return JSONResponse({"waiting": [asdict(one) for one in found]})

    async def two_bills(request: Request) -> Response:
        if not allowed(request, write_token):
            return refused()
        if (raw := await body_of(request, MAX_FILE)) is None:
            return JSONResponse({"error": "too much"}, status_code=413)
        try:
            body = json.loads(raw)
            if set(body) != {"firm", *SIGNED} or not isinstance(body["bill"], str):
                raise PaymentDataError("these are not the fields of two bills")
            firm = str(body.pop("firm"))
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        try:
            bills.two_bills(firm, body)
        except PaymentDataError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse({"two_bills": True})

    here = "/v1/firms/{firm}/bills"
    return [
        Route(here, ask, methods=["POST"]),
        Route(here, write, methods=["PUT"]),
        Route(here, waiting, methods=["GET"]),
        Route("/v1/two-bills", two_bills, methods=["POST"]),
    ]


class BillsClient(Line):
    """The office's side. With its token it writes bills, and sees which ones wait."""

    def __init__(
        self, address: str, *, firm: str, token: str, ca_file: str | None = None
    ) -> None:
        super().__init__(address, token=token, ca_file=ca_file)
        self._path = f"/v1/firms/{quote(firm, safe='')}/bills"

    def write(self, bills: Iterable[Bill], *, by: str) -> Written:
        body = {
            "by": by,
            "bills": [
                {
                    "bill": bill.bill,
                    "vendor": bill.vendor,
                    "invoice": bill.invoice,
                    "date": date.fromisoformat(bill.day).strftime("%d-%m-%Y"),
                    "ifsc": bill.account.ifsc,
                    "account": bill.account.number,
                    "paise": bill.paise,
                    "whole": bill.whole,
                    "closed": bill.closed,
                }
                for bill in bills
            ],
        }
        try:
            return Written(**self._call(self._path, body, method="PUT"))
        except urllib.error.HTTPError as exc:
            with exc:
                said = exc.read(MAX_BODY).decode("utf-8", "replace")
            if exc.code == 409:
                raise PaymentDataError(json.loads(said)["error"]) from exc
            raise PaymentDataError(f"the book took no bill: {exc.code}") from exc
        except (OSError, ValueError, TypeError) as exc:
            raise silent(exc) from exc

    def waiting(self) -> list[Waiting]:
        try:
            return [Waiting(**one) for one in self._call(self._path)["waiting"]]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise silent(exc) from exc


__all__ = [
    "COLUMNS",
    "SIGNED",
    "Bill",
    "Bills",
    "BillsClient",
    "Waiting",
    "Written",
    "in_words",
    "read_bills",
    "routes",
]
