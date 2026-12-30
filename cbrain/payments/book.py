"""The vendor book: which accounts the owner knows. A server of its own.

Whoever can write here decides where money may go. So there are two tokens. The other is
with the sidecar alone, which writes what the owner has signed and nothing else. The
check has the first: with it, it reads, and reports each file before it lets it through.

The count of what went to an account is kept here and not with the check. Two plants of
a firm have a check each, and one limit.

Here is also the switch that stops everything. The desk may have a third token, which
can do that and nothing else. Starting again takes the sidecar's token, and so the
signatures that PrivateVault wants to see.

Payments that an agent sends to an API come in no file. PrivateVault asks here about
each of them, as its payment guard (docs/GUARDS.md there). Its token asks and does
nothing else: it cannot list the vendors.

The same server keeps the bills (`bills.py`), with two more tokens.
"""

from __future__ import annotations

import csv
import hmac
import io
import json
import re
import sqlite3
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from cbrain.payments.accounts import (
    Account,
    Claim,
    Payment,
    PaymentDataError,
    clean_name,
)
from cbrain.payments.check import DAYS, Vendor, vendor_id_for

if TYPE_CHECKING:
    from cbrain.payments.bills import Bills

MAX_BODY = 8 * 1024
MAX_FILE = 16 * 1024 * 1024
MAX_ANSWER = 64 * 1024 * 1024
HEADER = ["vendor", "ifsc", "account"]
_TEXTS = {"firm", "vendor_id", "vendor_name", "ifsc", "account"}
_DIGEST = re.compile(r"[0-9a-f]{64}")
QUESTION = "pv-guard-question/0.1"
ANSWER = "pv-guard-answer/0.1"
NOT_KNOWN = "ACCOUNT_NOT_KNOWN"
LIMIT_PASSED = "LIMIT_PASSED"
STOPPED = "EVERYTHING_STOPPED"

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS vendors (
        firm TEXT NOT NULL,
        vendor_id TEXT NOT NULL,
        name TEXT NOT NULL,
        PRIMARY KEY (firm, vendor_id)
    )""",
    """CREATE TABLE IF NOT EXISTS accounts (
        firm TEXT NOT NULL,
        ifsc TEXT NOT NULL,
        number TEXT NOT NULL,
        vendor_id TEXT NOT NULL,
        up_to_paise INTEGER,
        added_at REAL NOT NULL,
        how TEXT NOT NULL,
        PRIMARY KEY (firm, ifsc, number),
        FOREIGN KEY (firm, vendor_id) REFERENCES vendors
    )""",
    """CREATE TABLE IF NOT EXISTS passed (
        firm TEXT NOT NULL,
        file TEXT NOT NULL,
        ifsc TEXT NOT NULL,
        number TEXT NOT NULL,
        paise INTEGER NOT NULL,
        at REAL NOT NULL,
        PRIMARY KEY (firm, file, ifsc, number)
    )""",
    """CREATE TABLE IF NOT EXISTS stops (
        id TEXT PRIMARY KEY,
        by TEXT NOT NULL,
        at REAL NOT NULL,
        ended_at REAL
    )""",
)


@dataclass(frozen=True, slots=True)
class Stop:
    """Everything is stopped, for all firms."""

    id: str
    by: str
    at: float


class Book:
    def __init__(
        self, path: str | Path, *, clock: Callable[[], float] = time.time
    ) -> None:
        self._path, self._clock = Path(path), clock
        self._path.touch(mode=0o600)
        with self._change() as db:
            for statement in _SCHEMA:
                db.execute(statement)

    def vendors(self, firm: str, file: str = "") -> list[Vendor]:
        """With what went to each limited account, but in this same file."""
        with self._change() as db:
            went = self._passed(db, firm, file)
            rows = db.execute(
                "SELECT vendor_id, name, ifsc, number, up_to_paise FROM vendors"
                " JOIN accounts USING (firm, vendor_id) WHERE firm=?"
                " ORDER BY vendor_id, added_at",
                (firm,),
            ).fetchall()
        found: dict[str, tuple[str, dict[Account, int | None]]] = {}
        for vendor_id, name, ifsc, number, up_to in rows:
            found.setdefault(vendor_id, (name, {}))[1][Account(ifsc, number)] = up_to
        return [_vendor(key, *entry, went) for key, entry in found.items()]

    def let_pass(
        self,
        firm: str,
        file: str,
        sums: Mapping[Account, int],
        *,
        observe: bool,
        bills: tuple[str, Sequence[Payment]] | None = None,
    ) -> None:
        """Count a file, once however often it comes, before it may go to the bank. The
        limits are looked at again under one lock: another file may have used them up
        since the check has asked. Observing, it only counts. `bills` are the file's
        name and its payments, if it says which bills they pay."""
        with self._change() as db:
            if not observe:
                self._require_running(db)
            went = self._passed(db, firm, file)
            rows = db.execute(
                "SELECT ifsc, number, up_to_paise FROM accounts WHERE firm=?", (firm,)
            )
            limits = {Account(ifsc, number): up_to for ifsc, number, up_to in rows}
            for account, paise in () if observe else sums.items():
                if account not in limits:
                    raise PaymentDataError(f"{account} is not in the book")
                limit = limits[account]
                if limit is not None and went.get(account, 0) + paise > limit:
                    raise PaymentDataError(
                        f"{account}: its limit was used up meanwhile. Check again"
                    )
            if bills is not None:
                from cbrain.payments.by_file import let_pass

                name, payments = bills
                at = self._clock()
                let_pass(db, firm, file, name, payments, at=at, observe=observe)
            db.execute(
                "DELETE FROM passed WHERE firm=? AND (file=? OR at<=?)",
                (firm, file, self._clock() - DAYS * 86400),
            )
            db.executemany(
                "INSERT INTO passed VALUES (?,?,?,?,?,?)",
                [
                    (firm, file, account.ifsc, account.number, paise, self._clock())
                    for account, paise in sums.items()
                ],
            )

    def ask(
        self,
        firm: str,
        question: str,
        account: Account | None,
        paise: int | None,
        *,
        count: bool,
    ) -> list[str]:
        """What stands against one payment by an API; nothing, if the list is empty.
        `account` is None for one that cannot be read. With `count` it is counted at
        once, whatever the answer: of two at a time, one sees the other. The same
        question without `count` leaves out what it counted."""
        with self._change() as db:
            if not db.execute("SELECT 1 FROM vendors WHERE firm=?", (firm,)).fetchone():
                raise LookupError(f"the book has no vendors of {firm}")
            said = [STOPPED] if stop_that_holds(db) is not None else []
            if account is None:
                return [*said, NOT_KNOWN]
            place = (firm, account.ifsc, account.number)
            row = db.execute(
                "SELECT up_to_paise FROM accounts WHERE firm=? AND ifsc=? AND number=?",
                place,
            ).fetchone()
            asked = _asked(question)
            if row is None:
                said.append(NOT_KNOWN)
            elif row[0] is not None and paise is not None:
                went = self._passed(db, firm, asked).get(account, 0)
                if went + paise > row[0]:
                    said.append(LIMIT_PASSED)
            if count and paise is not None:
                db.execute(
                    "INSERT INTO passed VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                    (firm, asked, *place[1:], paise, self._clock()),
                )
        return said

    def take_back(self, firm: str, question: str) -> None:
        """PrivateVault did not allow this payment after all."""
        with self._change() as db:
            db.execute(
                "DELETE FROM passed WHERE firm=? AND file=?", (firm, _asked(question))
            )

    def _passed(
        self, db: sqlite3.Connection, firm: str, file: str
    ) -> dict[Account, int]:
        rows = db.execute(
            "SELECT ifsc, number, SUM(paise) FROM passed"
            " WHERE firm=? AND file!=? AND at>? GROUP BY ifsc, number",
            (firm, file, self._clock() - DAYS * 86400),
        )
        return {Account(ifsc, number): paise for ifsc, number, paise in rows}

    def learn(self, firm: str, claims: Iterable[Claim]) -> int:
        """The first entries of a firm, that a person has looked through. Only once:
        from then on the owner signs for each account. They hold for any amount."""
        with self._change() as db:
            if db.execute("SELECT 1 FROM vendors WHERE firm=?", (firm,)).fetchone():
                raise PaymentDataError(f"the book has vendors of {firm} already")
            # Two names on one account is common. The first one keeps it.
            first = {claim.account: claim for claim in reversed(list(claims))}
            for account, claim in first.items():
                vendor_id = vendor_id_for(claim.name)
                self._add(db, firm, vendor_id, claim.name, account, None, "LEARNED")
            if not first:
                raise PaymentDataError("there is no account to learn")
        return len(first)

    def accept(
        self, firm: str, vendor_id: str, name: str, account: Account, up_to: int
    ) -> bool:
        """What the owner has signed: this account, up to this much in DAYS. False if
        the book allows it already."""
        with self._change() as db:
            self._require_running(db)
            return self._add(db, firm, vendor_id, name, account, up_to, "APPROVED")

    def forget(self, firm: str, account: Account) -> None:
        """This account is not known any more. Whoever wants to pay it has to ask."""
        with self._change() as db:
            gone = db.execute(
                "DELETE FROM accounts WHERE firm=? AND ifsc=? AND number=?",
                (firm, account.ifsc, account.number),
            ).rowcount
        if not gone:
            raise PaymentDataError(f"{account} is not in the book of {firm}")

    def stop(self, stop_id: str, by: str) -> None:
        """From now on no file passes and no account is added. The same stop told twice
        is one: it does not come back after it has ended."""
        with self._change() as db:
            db.execute(
                "INSERT INTO stops VALUES (?,?,?,NULL) ON CONFLICT DO NOTHING",
                (stop_id, by, self._clock()),
            )

    def stopped(self) -> Stop | None:
        with self._change() as db:
            return stop_that_holds(db)

    def restart(self, stop_id: str) -> None:
        """What was signed is the end of this stop. If somebody has stopped everything
        once more since, that one stays."""
        with self._change() as db:
            now = stop_that_holds(db)
            if now is None or now.id != stop_id:
                raise PaymentDataError("this is not the stop that holds")
            db.execute(
                "UPDATE stops SET ended_at=? WHERE ended_at IS NULL", (self._clock(),)
            )

    def _require_running(self, db: sqlite3.Connection) -> None:
        if (stop := stop_that_holds(db)) is not None:
            raise PaymentDataError(f"everything is stopped, by {stop.by}")

    def _add(
        self,
        db: sqlite3.Connection,
        firm: str,
        vendor_id: str,
        name: str,
        account: Account,
        up_to: int | None,
        how: str,
    ) -> bool:
        place = (firm, account.ifsc, account.number)
        row = db.execute(
            "SELECT vendor_id, up_to_paise FROM accounts"
            " WHERE firm=? AND ifsc=? AND number=?",
            place,
        ).fetchone()
        if row is not None:
            if row[0] != vendor_id:
                raise PaymentDataError(f"{account} is the account of another vendor")
            if row[1] is None or (up_to is not None and up_to <= row[1]):
                return False  # it never gets smaller by asking
            db.execute(
                "UPDATE accounts SET up_to_paise=?, added_at=?, how=?"
                " WHERE firm=? AND ifsc=? AND number=?",
                (up_to, self._clock(), how, *place),
            )
            return True
        db.execute(
            "INSERT INTO vendors VALUES (?,?,?) ON CONFLICT DO NOTHING",
            (firm, vendor_id, name),
        )
        db.execute(
            "INSERT INTO accounts VALUES (?,?,?,?,?,?,?)",
            (*place, vendor_id, up_to, self._clock(), how),
        )
        return True

    def _change(self) -> AbstractContextManager[sqlite3.Connection]:
        return locked(self._path)


@contextmanager
def locked(path: Path) -> Iterator[sqlite3.Connection]:
    """All of it or nothing, and nobody else in between."""
    with closing(sqlite3.connect(path, isolation_level=None, timeout=5.0)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")


def stop_that_holds(db: sqlite3.Connection) -> Stop | None:
    row = db.execute(
        "SELECT id, by, at FROM stops WHERE ended_at IS NULL"
        " ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    return None if row is None else Stop(*row)


def _asked(question: str) -> str:
    """Its place in the count. No file is called so: who asks cannot take one out."""
    return f"asked:{question}"


def create_app(
    book: Book,
    *,
    read_token: str,
    write_token: str,
    stop_token: str | None = None,
    ask_token: str | None = None,
    bills: Bills | None = None,
    bills_token: str | None = None,
    ask_bills_token: str | None = None,
) -> Any:
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    readers = (read_token, stop_token, ask_token, ask_bills_token)
    tokens = [token for token in (*readers, write_token, bills_token) if token]
    if min(map(len, tokens)) < 32 or len(set(tokens)) != len(tokens):
        raise ValueError("the tokens must differ, and have 32 characters or more")

    def allowed(request: Request, token: str | None) -> bool:
        if not token:
            return False
        given = request.headers.get("authorization", "").encode("utf-8", "replace")
        return hmac.compare_digest(given, f"Bearer {token}".encode())

    async def vendors(request: Request) -> Response:
        if not allowed(request, read_token):
            return JSONResponse({"error": "token"}, status_code=401)
        asked = request.query_params
        found = book.vendors(asked.get("firm", ""), asked.get("file", ""))
        return JSONResponse({"vendors": [as_json(v) for v in found]})

    async def let_pass(request: Request) -> Response:
        if not allowed(request, read_token):
            return JSONResponse({"error": "token"}, status_code=401)
        if (raw := await body_of(request, MAX_FILE)) is None:
            return JSONResponse({"error": "too much"}, status_code=413)
        try:
            firm, file, sums, observe, named = _file_from(json.loads(raw))
        except (ValueError, KeyError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        try:
            book.let_pass(firm, file, sums, observe=observe, bills=named)
        except PaymentDataError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse({"passed": True})

    async def accept(request: Request) -> Response:
        if not allowed(request, write_token):
            return JSONResponse({"error": "token"}, status_code=401)
        if (raw := await body_of(request, MAX_BODY)) is None:
            return JSONResponse({"error": "too much"}, status_code=413)
        try:
            body = json.loads(raw)
            if not isinstance(body, dict) or set(body) != {*_TEXTS, "up_to_paise"}:
                raise PaymentDataError("these are not the fields of an account")
            if not all(isinstance(body[name], str) and body[name] for name in _TEXTS):
                raise PaymentDataError("the names and numbers are text")
            up_to = body["up_to_paise"]
            if type(up_to) is not int or up_to < 1:
                raise PaymentDataError("up_to_paise is a whole number")
            added = book.accept(
                body["firm"],
                body["vendor_id"],
                clean_name(body["vendor_name"]),
                Account.read(body["ifsc"], body["account"]),
                up_to,
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        return JSONResponse({"added": added})

    async def stopped(request: Request) -> Response:
        if not (allowed(request, read_token) or allowed(request, stop_token)):
            return JSONResponse({"error": "token"}, status_code=401)
        stop = book.stopped()
        return JSONResponse({"stopped": asdict(stop) if stop else None})

    async def stop(request: Request) -> Response:
        if not allowed(request, stop_token):
            return JSONResponse({"error": "token"}, status_code=401)
        try:
            body = json.loads(await body_of(request, MAX_BODY) or b"")
            stop_id = _stop_id(body["id"])
            book.stop(stop_id, clean_name(body["by"]))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        return JSONResponse({"stopped": True})

    async def restart(request: Request) -> Response:
        if not allowed(request, write_token):
            return JSONResponse({"error": "token"}, status_code=401)
        try:
            body = json.loads(await body_of(request, MAX_BODY) or b"")
            if set(body) != {"stop"}:
                raise PaymentDataError("this is not the end of a stop")
            book.restart(_stop_id(body["stop"]))
        except (ValueError, KeyError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        return JSONResponse({"restarted": True})

    async def ask(request: Request) -> Response:
        if not allowed(request, ask_token):
            return JSONResponse({"error": "token"}, status_code=401)
        try:
            question, account, paise, count = _question_from(
                json.loads(await body_of(request, MAX_BODY) or b"")
            )
        except (ValueError, KeyError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        try:
            firm = request.path_params["firm"]
            codes = book.ask(firm, question, account, paise, count=count)
        except LookupError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        return JSONResponse({"spec": ANSWER, "question": question, "codes": codes})

    async def take_back(request: Request) -> Response:
        if not allowed(request, ask_token):
            return JSONResponse({"error": "token"}, status_code=401)
        book.take_back(request.path_params["firm"], request.path_params["question"])
        return JSONResponse({"taken_back": True})

    more = []
    if bills is not None:
        from cbrain.payments import bills as of_bills
        from cbrain.payments import by_file as of_files

        more = of_bills.routes(
            bills,
            allowed,
            write_token=write_token,
            bills_token=bills_token,
            ask_bills_token=ask_bills_token,
        ) + of_files.routes(
            of_files.ByFile(bills.path),
            allowed,
            read_token=read_token,
            write_token=write_token,
        )
    return Starlette(
        routes=[
            Route("/v1/vendors", vendors, methods=["GET"]),
            Route("/v1/accounts", accept, methods=["POST"]),
            Route("/v1/passed", let_pass, methods=["POST"]),
            Route("/v1/stop", stopped, methods=["GET"]),
            Route("/v1/stop", stop, methods=["POST"]),
            Route("/v1/restart", restart, methods=["POST"]),
            Route("/v1/firms/{firm}/payments", ask, methods=["POST"]),
            Route(
                "/v1/firms/{firm}/payments/{question}", take_back, methods=["DELETE"]
            ),
            *more,
        ]
    )


async def body_of(request: Any, most: int) -> bytes | None:
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > most:
            return None
    return bytes(raw)


def _file_from(
    body: Any,
) -> tuple[str, str, dict[Account, int], bool, tuple[str, list[Payment]] | None]:
    needed = {"firm", "file", "observe", "sums"}
    if not isinstance(body, dict) or not needed <= set(body) <= {*needed, "bills"}:
        raise PaymentDataError("these are not the fields of a file")
    firm, file, observe = body["firm"], body["file"], body["observe"]
    if not isinstance(firm, str) or not firm or type(observe) is not bool:
        raise PaymentDataError("firm is a text, and observe is true or false")
    if not isinstance(file, str) or _DIGEST.fullmatch(file) is None:
        raise PaymentDataError("file is the sha256 of the file")
    sums: dict[Account, int] = {}
    for item in body["sums"]:
        account, paise = Account.read(item["ifsc"], item["account"]), item["paise"]
        if type(paise) is not int or paise < 1 or account in sums:
            raise PaymentDataError("each account once, with a whole number of paise")
        sums[account] = paise
    if not sums:
        raise PaymentDataError("a file without payments")
    if "bills" not in body:
        return firm, file, sums, observe, None
    named = body["bills"]
    payments = [Payment.read(raw) for raw in named["payments"]]
    together: dict[Account, int] = {}
    for payment in payments:
        together[payment.account] = together.get(payment.account, 0) + payment.paise
    if together != sums:
        raise PaymentDataError("the bills do not come to the sums")
    return firm, file, sums, observe, (clean_name(named["name"]), payments)


def _question_from(body: Any) -> tuple[str, Account | None, int | None, bool]:
    """PrivateVault's question. An account that is not written like one is none that the
    owner knows; a question without one is a mistake in the settings."""
    if not isinstance(body, dict) or body["spec"] != QUESTION:
        raise PaymentDataError(f"this is no {QUESTION}")
    question, count, money = body["question"], body["count"], body["money"]
    if not isinstance(question, str) or _DIGEST.fullmatch(question) is None:
        raise PaymentDataError("question has 64 letters and digits")
    if type(count) is not bool:
        raise PaymentDataError("count is true or false")
    named = body["about"]
    if "bank account" not in named or "IFSC" not in named:
        raise PaymentDataError(
            'the operation has to name a "bank account" and an "IFSC"'
        )
    (number,), (ifsc,) = named["bank account"], named["IFSC"]
    paise = None
    if money is not None:
        paise = money["minor_units"]
        if money["currency"] != "INR" or type(paise) is not int or paise < 1:
            raise PaymentDataError("the book counts whole paise")
    try:
        account = Account.read(ifsc, number)
    except PaymentDataError:
        account = None
    return question, account, paise, count


def _stop_id(value: object) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise PaymentDataError("a stop has 64 letters and digits")
    return value


class Line:
    """A connection to the book. What it can do goes by its token."""

    def __init__(self, address: str, *, token: str, ca_file: str | None = None) -> None:
        if not address.startswith("https://"):
            raise ValueError("the book's address must be https")
        self._token = token
        self._address = address.rstrip("/")
        self._tls = ssl.create_default_context(cafile=ca_file)

    def _call(self, path: str, body: object = None, method: str | None = None) -> Any:
        request = urllib.request.Request(
            f"{self._address}{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self._token}"},
            method=method,
        )
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=self._tls),
        )
        with opener.open(request, timeout=10) as response:
            return json.loads(response.read(MAX_ANSWER + 1))


class StopLine(Line):
    """The desk's side: it can stop everything, and see how it stands."""

    def stop(self, stop_id: str, by: str) -> None:
        try:
            answer = self._call("/v1/stop", {"id": stop_id, "by": by})
        except (OSError, ValueError) as exc:
            raise silent(exc) from exc
        if answer != {"stopped": True}:
            raise PaymentDataError("the vendor book did not stop")

    def stopped(self) -> Stop | None:
        try:
            found = self._call("/v1/stop")["stopped"]
            return None if found is None else Stop(**found)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise silent(exc) from exc


def silent(exc: Exception) -> PaymentDataError:
    return PaymentDataError(f"the vendor book does not answer: {type(exc).__name__}")


class BookClient(StopLine):
    """The check's side of it. With its token it cannot stop, and cannot restart."""

    def __init__(
        self, address: str, *, firm: str, token: str, ca_file: str | None = None
    ) -> None:
        super().__init__(address, token=token, ca_file=ca_file)
        self._firm = firm

    def let_pass(
        self,
        file: str,
        sums: Mapping[Account, int],
        observe: bool,
        bills: tuple[str, Sequence[Payment]] | None = None,
    ) -> None:
        """Nothing goes to the bank that the book has not counted."""
        body: dict[str, Any] = {
            "firm": self._firm,
            "file": file,
            "observe": observe,
            "sums": [
                {"ifsc": account.ifsc, "account": account.number, "paise": paise}
                for account, paise in sums.items()
            ],
        }
        if bills is not None:
            name, payments = bills
            body["bills"] = {"name": name, "payments": [p.as_json() for p in payments]}
        try:
            answer = self._call("/v1/passed", body)
        except urllib.error.HTTPError as exc:
            with exc:
                said = exc.read(MAX_BODY).decode("utf-8", "replace")
            if exc.code == 409:
                raise PaymentDataError(json.loads(said)["error"]) from exc
            raise PaymentDataError(
                f"the vendor book did not count this file: {exc.code}"
            ) from exc
        except (OSError, ValueError) as exc:
            raise silent(exc) from exc
        if answer != {"passed": True}:
            raise PaymentDataError("the vendor book did not count this file")

    def look(self, file: str, payments: Sequence[Payment]) -> list[str]:
        """What the book says about each payment's bill (`by_file.py`)."""
        path = f"/v1/firms/{quote(self._firm, safe='')}/files/{file}/bills"
        try:
            said = self._call(path, {"payments": [p.as_json() for p in payments]})[
                "said"
            ]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise silent(exc) from exc
        if len(said) != len(payments) or not all(isinstance(one, str) for one in said):
            raise PaymentDataError("the vendor book did not look at each bill")
        return list(said)

    def signed_for(self, of: str) -> dict[str, Any]:
        """What somebody has to sign when this was not paid."""
        path = f"/v1/firms/{quote(self._firm, safe='')}/not-paid?of={quote(of)}"
        from cbrain.payments.by_file import NOT_PAID

        try:
            said = self._call(path)
            return {name: said[name] for name in NOT_PAID}
        except urllib.error.HTTPError as exc:
            with exc:
                why = exc.read(MAX_BODY).decode("utf-8", "replace")
            if exc.code == 409:
                raise PaymentDataError(json.loads(why)["error"]) from exc
            raise silent(exc) from exc
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise silent(exc) from exc

    def vendors(self, file: str = "") -> list[Vendor]:
        path = f"/v1/vendors?firm={quote(self._firm, safe='')}&file={quote(file)}"
        try:
            found = [from_json(value) for value in self._call(path)["vendors"]]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise silent(exc) from exc
        if not found:
            raise PaymentDataError(
                f"the vendor book is empty for {self._firm}. Let it learn first"
            )
        return found


def as_json(vendor: Vendor) -> dict[str, Any]:
    return {
        "vendor_id": vendor.vendor_id,
        "vendor_name": vendor.name,
        "accounts": [
            {
                "ifsc": a.ifsc,
                "account": a.number,
                "up_to_paise": vendor.limits.get(a),
                "passed_paise": vendor.passed.get(a, 0),
            }
            for a in vendor.accounts
        ],
    }


def from_json(value: Mapping[str, Any]) -> Vendor:
    known: dict[Account, int | None] = {}
    went: dict[Account, int] = {}
    for item in value["accounts"]:
        account = Account.read(item["ifsc"], item["account"])
        up_to, passed = item["up_to_paise"], item["passed_paise"]
        if up_to is not None and (type(up_to) is not int or up_to < 1):
            raise PaymentDataError("up_to_paise is not a whole number")
        if type(passed) is not int or passed < 0:
            raise PaymentDataError("passed_paise is not a whole number")
        known[account], went[account] = up_to, passed
    return _vendor(value["vendor_id"], clean_name(value["vendor_name"]), known, went)


def _vendor(
    vendor_id: str,
    name: str,
    known: Mapping[Account, int | None],
    went: Mapping[Account, int],
) -> Vendor:
    limits = {account: limit for account, limit in known.items() if limit is not None}
    passed = {account: went[account] for account in limits if went.get(account)}
    return Vendor(vendor_id, name, tuple(known), limits, passed)


def write_list(claims: Iterable[Claim]) -> str:
    """The list for a person to look through before the book learns it."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    for claim in claims:
        writer.writerow([claim.name, claim.account.ifsc, claim.account.number])
    return out.getvalue()


def read_list(content: bytes) -> list[Claim]:
    try:
        text = content.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise PaymentDataError("the list is not a CSV file in utf-8") from exc
    if not rows or rows[0] != HEADER:
        raise PaymentDataError(f"the first line must be {','.join(HEADER)}")
    claims = []
    for line, row in enumerate(rows[1:], 2):
        if not row:
            continue
        try:
            name, ifsc, number = row
            claims.append(
                Claim(f"line {line}", clean_name(name), Account.read(ifsc, number))
            )
        except ValueError as exc:
            raise PaymentDataError(f"line {line}: {exc}") from exc
    return claims


__all__ = [
    "Book",
    "BookClient",
    "Stop",
    "StopLine",
    "create_app",
    "read_list",
    "write_list",
]
