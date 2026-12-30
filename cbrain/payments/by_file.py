"""Bills that are paid with a file for net banking (PrivateVault's ADR 0082, step 4).

A payment in a file takes its bill at PrivateVault like a payment by an API, and so they
can never both pay it. The permit goes to the book here, through the sidecar: this bill
goes by file. The book lets a file pass only when each of its bills has that, and a bill
goes with one file.

Nobody here sees whether the bank has paid. If a file was never uploaded, or the bank
sent a payment back, somebody signs that. Then the bill can be paid once more.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from cbrain.desk.wording import rupees
from cbrain.payments.accounts import Payment, PaymentDataError
from cbrain.payments.bills import (
    BILL,
    bill_of,
    in_words,
    way_of,
    when,
    why_not_payable,
)
from cbrain.payments.book import MAX_FILE, body_of, locked, stop_that_holds

TAKE, TAKEN = "TAKE", "TAKEN"
NOT_PAID = ("of", "bills", "to_pay_paise", "what")


class NotNow(PaymentDataError):
    """It was asked in the right words, and the book does not do it."""


class ByFile:
    """In the same file as the bills, which has the table too."""

    def __init__(
        self, path: str | Path, *, clock: Callable[[], float] = time.time
    ) -> None:
        self._path, self._clock = Path(path), clock

    def look(self, firm: str, file: str, payments: Sequence[Payment]) -> list[str]:
        """For each: TAKEN, TAKE and a number for this try, or what is against it."""
        with locked(self._path) as db:
            return [_look(db, firm, file, payment) for payment in payments]

    def take(self, firm: str, payment: Payment) -> None:
        """PrivateVault has given its permit: this bill goes by file."""
        with locked(self._path) as db:
            said = _look(db, firm, "", payment)
            if not said.startswith(TAKE + " "):
                raise NotNow(f"{payment.bill}: {said}")
            seq, _ = _version(db, firm, payment.bill)
            db.execute(
                "INSERT INTO by_file (firm, bill, seq, at) VALUES (?,?,?,?)",
                (firm, payment.bill, seq, self._clock()),
            )

    def signed_for(self, firm: str, of: str) -> dict[str, Any]:
        """What somebody has to sign when a file, or one bill, was not paid."""
        with locked(self._path) as db:
            return _signed_for(db, firm, of)

    def not_paid(self, firm: str, signed: Mapping[str, Any]) -> None:
        with locked(self._path) as db:
            if (stop := stop_that_holds(db)) is not None:
                raise NotNow(f"everything is stopped, by {stop.by}")
            if _signed_for(db, firm, str(signed["of"])) != signed:
                raise NotNow("this is not as it was signed")
            db.executemany(
                "UPDATE by_file SET not_paid_at=?"
                " WHERE firm=? AND bill=? AND not_paid_at IS NULL",
                [(self._clock(), firm, bill) for bill in signed["bills"]],
            )
            kind, _, file = str(signed["of"]).partition(":")
            if kind == "file":  # it does not count for the limits any more
                db.execute("DELETE FROM passed WHERE firm=? AND file=?", (firm, file))


def let_pass(
    db: sqlite3.Connection,
    firm: str,
    file: str,
    name: str,
    payments: Sequence[Payment],
    *,
    at: float,
    observe: bool,
) -> None:
    """In one step with the limits. Observing, it writes down what it can."""
    problems = []
    if len({payment.bill for payment in payments}) != len(payments):
        problems.append("a bill is in the file twice")
    for payment in payments:
        said = _look(db, firm, file, payment)
        if said != TAKEN:
            said = "it was not taken" if said.startswith(TAKE + " ") else said
            problems.append(f"{payment.bill}: {said}")
            continue
        db.execute(
            "UPDATE by_file SET file=?, name=?, passed_at=coalesce(passed_at, ?)"
            " WHERE firm=? AND bill=? AND not_paid_at IS NULL",
            (file, name, at, firm, payment.bill),
        )
    if problems and not observe:
        raise NotNow("\n".join(problems[:20]))


def _look(db: sqlite3.Connection, firm: str, file: str, payment: Payment) -> str:
    seq, bill = _version(db, firm, payment.bill)
    if bill is None:
        return "the bill book has no bill of this name"
    different = [
        what
        for what, here, there in (
            ("account", payment.account, bill.account),
            ("amount", payment.paise, bill.paise),
        )
        if here != there
    ]
    if different:
        return f"another {' and '.join(different)} than in the bill book"
    if (why := why_not_payable(db, firm, bill)) is not None:
        return why
    way = way_of(db, firm, payment.bill)
    if way is None:
        tries = db.execute(
            "SELECT count(*) FROM by_file WHERE firm=? AND bill=?", (firm, payment.bill)
        ).fetchone()[0]
        return f"{TAKE} {seq}-{tries + 1}"
    if way.seq != seq:
        return f"it was corrected, and as it was before it is {way.in_words()}"
    if way.file not in (None, file):
        return f"it is {way.in_words()}"
    return TAKEN


def _version(db: sqlite3.Connection, firm: str, bill: str) -> tuple[int, Any]:
    row = db.execute(
        f"SELECT seq, {BILL} FROM bills WHERE firm=? AND bill=? AND latest",
        (firm, bill),
    ).fetchone()
    return (0, None) if row is None else (row[0], bill_of(row[1:]))


def _signed_for(db: sqlite3.Connection, firm: str, of: str) -> dict[str, Any]:
    kind, _, key = of.partition(":")
    if kind == "file":
        rows = db.execute(
            "SELECT f.bill, b.paise, f.name, f.passed_at FROM by_file f"
            " JOIN bills b USING (seq)"
            " WHERE f.firm=? AND f.file=? AND f.not_paid_at IS NULL ORDER BY f.id",
            (firm, key),
        ).fetchall()
        if not rows:
            raise NotNow("no bill has gone with this file")
        total = sum(row[1] for row in rows)
        _, _, name, passed_at = rows[0]
        what = (
            f"all {len(rows)} payments of {name}, let through on {when(passed_at)}:"
            f" {rupees(total, '')}"
        )
        return _signed(of, [row[0] for row in rows], total, what)
    if kind != "bill":
        raise NotNow("this is neither a file nor a bill")
    way = way_of(db, firm, key)
    row = db.execute(
        f"SELECT {BILL} FROM bills WHERE firm=? AND bill=?"
        + (" AND seq=?" if way else " AND told_at IS NOT NULL")
        + " ORDER BY seq DESC",
        (firm, key, *([way.seq] if way else [])),
    ).fetchone()
    if row is None:
        raise NotNow(f"nobody has asked for {key}, so nothing was paid")
    bill = bill_of(row)
    how = way.in_words() if way else "not in a file: an agent has asked for it"
    return _signed(of, [key], bill.paise, f"{in_words(bill)}, {how}")


def _signed(of: str, bills: list[str], paise: int, what: str) -> dict[str, Any]:
    return dict(zip(NOT_PAID, (of, bills, paise, what), strict=True))


# ----------------------------------------------------------------------- the server


def routes(
    by_file: ByFile,
    allowed: Callable[[Any, str | None], bool],
    *,
    read_token: str,
    write_token: str,
) -> list[Any]:
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    def answer(
        token: str, status: int, work: Callable[[Request, dict[str, Any]], Any]
    ) -> Callable[[Request], Any]:
        async def route(request: Request) -> Response:
            if not allowed(request, token):
                return JSONResponse({"error": "token"}, status_code=401)
            if (raw := await body_of(request, MAX_FILE)) is None:
                return JSONResponse({"error": "too much"}, status_code=413)
            try:
                body = json.loads(raw) if raw else {}
                if not isinstance(body, dict):
                    raise ValueError("this is not an object")
                said = work(request, body)
            except NotNow as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
            except (ValueError, KeyError, TypeError) as exc:
                return JSONResponse({"error": str(exc)}, status_code=422)
            return JSONResponse(said, status_code=status)

        return route

    def look(request: Request, body: dict[str, Any]) -> Any:
        where = request.path_params
        payments = [Payment.read(raw) for raw in body["payments"]]
        return {"said": by_file.look(where["firm"], where["file"], payments)}

    def take(_: Request, body: dict[str, Any]) -> Any:
        by_file.take(str(body.pop("firm")), Payment.read(body))
        return {"by_file": True}

    def signed_for(request: Request, _: dict[str, Any]) -> Any:
        of = request.query_params.get("of", "")
        return by_file.signed_for(request.path_params["firm"], of)

    def not_paid(_: Request, body: dict[str, Any]) -> Any:
        if set(body) != {"firm", *NOT_PAID}:
            raise ValueError("these are not the fields of what was not paid")
        by_file.not_paid(str(body.pop("firm")), body)
        return {"not_paid": True}

    return [
        Route(
            "/v1/firms/{firm}/files/{file}/bills",
            answer(read_token, 200, look),
            methods=["POST"],
        ),
        Route(
            "/v1/firms/{firm}/not-paid",
            answer(read_token, 200, signed_for),
            methods=["GET"],
        ),
        # Taken in, and nobody knows yet whether the bank will pay it.
        Route("/v1/by-file", answer(write_token, 202, take), methods=["POST"]),
        Route("/v1/not-paid", answer(write_token, 200, not_paid), methods=["POST"]),
    ]


__all__ = [
    "NOT_PAID",
    "NotNow",
    "TAKE",
    "TAKEN",
    "ByFile",
    "let_pass",
    "routes",
]
