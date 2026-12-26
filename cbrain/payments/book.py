"""The vendor book: which accounts the owner knows. A server of its own.

Whoever can write here decides where money may go. So there are two tokens. The other is
with the sidecar alone, which writes what the owner has signed and nothing else. The
check has the first: with it, it reads, and reports each file before it lets it through.

The count of what went to an account is kept here and not with the check. Two plants of
a firm have a check each, and one limit.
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
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from cbrain.payments.accounts import Account, Claim, PaymentDataError, clean_name
from cbrain.payments.check import DAYS, Vendor, vendor_id_for

MAX_BODY = 8 * 1024
MAX_FILE = 16 * 1024 * 1024
MAX_ANSWER = 64 * 1024 * 1024
HEADER = ["vendor", "ifsc", "account"]
_TEXTS = {"firm", "vendor_id", "vendor_name", "ifsc", "account"}
_DIGEST = re.compile(r"[0-9a-f]{64}")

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
)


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
        self, firm: str, file: str, sums: Mapping[Account, int], *, observe: bool
    ) -> None:
        """Count a file, once however often it comes, before it may go to the bank. The
        limits are looked at again under one lock: another file may have used them up
        since the check has asked. Observing, it only counts."""
        with self._change() as db:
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
            return self._add(db, firm, vendor_id, name, account, up_to, "APPROVED")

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

    @contextmanager
    def _change(self) -> Iterator[sqlite3.Connection]:
        with closing(
            sqlite3.connect(self._path, isolation_level=None, timeout=5.0)
        ) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")


def create_app(book: Book, *, read_token: str, write_token: str) -> Any:
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    if min(len(read_token), len(write_token)) < 32 or read_token == write_token:
        raise ValueError("the two tokens must differ, and have 32 characters or more")

    def allowed(request: Request, token: str) -> bool:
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
        if (raw := await _body(request, MAX_FILE)) is None:
            return JSONResponse({"error": "too much"}, status_code=413)
        try:
            firm, file, sums, observe = _file_from(json.loads(raw))
        except (ValueError, KeyError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        try:
            book.let_pass(firm, file, sums, observe=observe)
        except PaymentDataError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse({"passed": True})

    async def accept(request: Request) -> Response:
        if not allowed(request, write_token):
            return JSONResponse({"error": "token"}, status_code=401)
        if (raw := await _body(request, MAX_BODY)) is None:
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

    return Starlette(
        routes=[
            Route("/v1/vendors", vendors, methods=["GET"]),
            Route("/v1/accounts", accept, methods=["POST"]),
            Route("/v1/passed", let_pass, methods=["POST"]),
        ]
    )


async def _body(request: Any, most: int) -> bytes | None:
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > most:
            return None
    return bytes(raw)


def _file_from(body: Any) -> tuple[str, str, dict[Account, int], bool]:
    if not isinstance(body, dict) or set(body) != {"firm", "file", "observe", "sums"}:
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
    return firm, file, sums, observe


class BookClient:
    """The check's side of it."""

    def __init__(
        self, address: str, *, firm: str, token: str, ca_file: str | None = None
    ) -> None:
        if not address.startswith("https://"):
            raise ValueError("the book's address must be https")
        self._firm, self._token = firm, token
        self._address = address.rstrip("/")
        self._tls = ssl.create_default_context(cafile=ca_file)

    def _call(self, path: str, body: object = None) -> Any:
        request = urllib.request.Request(
            f"{self._address}{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self._token}"},
        )
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=self._tls),
        )
        with opener.open(request, timeout=10) as response:
            return json.loads(response.read(MAX_ANSWER + 1))

    def let_pass(self, file: str, sums: Mapping[Account, int], observe: bool) -> None:
        """Nothing goes to the bank that the book has not counted."""
        body = {
            "firm": self._firm,
            "file": file,
            "observe": observe,
            "sums": [
                {"ifsc": account.ifsc, "account": account.number, "paise": paise}
                for account, paise in sums.items()
            ],
        }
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
            raise PaymentDataError(
                f"the vendor book does not answer: {type(exc).__name__}"
            ) from exc
        if answer != {"passed": True}:
            raise PaymentDataError("the vendor book did not count this file")

    def vendors(self, file: str = "") -> list[Vendor]:
        path = f"/v1/vendors?firm={quote(self._firm, safe='')}&file={quote(file)}"
        try:
            found = [from_json(value) for value in self._call(path)["vendors"]]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise PaymentDataError(
                f"the vendor book does not answer: {type(exc).__name__}"
            ) from exc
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


__all__ = ["Book", "BookClient", "create_app", "read_list", "write_list"]
