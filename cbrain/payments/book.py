"""The vendor book: which accounts the owner knows. A server of its own.

Whoever can write here decides where money may go. So there are two tokens: the check
reads with one, and the other is with the sidecar alone, which writes what the owner has
signed and nothing else.
"""

from __future__ import annotations

import csv
import hmac
import io
import json
import sqlite3
import ssl
import time
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from cbrain.payments.accounts import Account, Claim, PaymentDataError, clean_name
from cbrain.payments.check import Vendor, vendor_id_for

MAX_BODY = 8 * 1024
MAX_ANSWER = 64 * 1024 * 1024
HEADER = ["vendor", "ifsc", "account"]
_ACCEPT = {"vendor_id", "vendor_name", "ifsc", "account"}

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS vendors (
        vendor_id TEXT PRIMARY KEY,
        name TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS accounts (
        ifsc TEXT NOT NULL,
        number TEXT NOT NULL,
        vendor_id TEXT NOT NULL REFERENCES vendors,
        added_at REAL NOT NULL,
        how TEXT NOT NULL,
        PRIMARY KEY (ifsc, number)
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

    def vendors(self) -> list[Vendor]:
        with self._change() as db:
            rows = db.execute(
                "SELECT vendor_id, name, ifsc, number FROM vendors"
                " JOIN accounts USING (vendor_id) ORDER BY vendor_id, added_at"
            ).fetchall()
        found: dict[str, tuple[str, list[Account]]] = {}
        for vendor_id, name, ifsc, number in rows:
            found.setdefault(vendor_id, (name, []))[1].append(Account(ifsc, number))
        return [Vendor(k, name, tuple(a)) for k, (name, a) in found.items()]

    def learn(self, claims: Iterable[Claim]) -> int:
        """The first entries, that a person has looked through. Only into an empty
        book: from then on the owner signs for each account."""
        with self._change() as db:
            if db.execute("SELECT 1 FROM vendors").fetchone():
                raise PaymentDataError("the book has vendors already")
            # Two names on one account is common. The first one keeps it.
            first = {claim.account: claim for claim in reversed(list(claims))}
            for account, claim in first.items():
                vendor_id = vendor_id_for(claim.name)
                self._add(db, vendor_id, claim.name, account, "LEARNED")
            if not first:
                raise PaymentDataError("there is no account to learn")
        return len(first)

    def accept(self, vendor_id: str, name: str, account: Account) -> bool:
        """What the owner has signed. False if it stands here already."""
        with self._change() as db:
            return self._add(db, vendor_id, name, account, "APPROVED")

    def _add(
        self,
        db: sqlite3.Connection,
        vendor_id: str,
        name: str,
        account: Account,
        how: str,
    ) -> bool:
        place = (account.ifsc, account.number)
        row = db.execute(
            "SELECT vendor_id FROM accounts WHERE ifsc=? AND number=?", place
        ).fetchone()
        if row is not None:
            if row[0] != vendor_id:
                raise PaymentDataError(f"{account} is the account of another vendor")
            return False
        db.execute(
            "INSERT INTO vendors VALUES (?,?) ON CONFLICT DO NOTHING", (vendor_id, name)
        )
        db.execute(
            "INSERT INTO accounts VALUES (?,?,?,?,?)",
            (*place, vendor_id, self._clock(), how),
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
        return JSONResponse({"vendors": [as_json(v) for v in book.vendors()]})

    async def accept(request: Request) -> Response:
        if not allowed(request, write_token):
            return JSONResponse({"error": "token"}, status_code=401)
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_BODY:
                return JSONResponse({"error": "too much"}, status_code=413)
        try:
            body = json.loads(raw)
            if not isinstance(body, dict) or set(body) != _ACCEPT:
                raise PaymentDataError(f"it needs exactly {', '.join(sorted(_ACCEPT))}")
            if not all(isinstance(value, str) for value in body.values()):
                raise PaymentDataError("every value is text")
            added = book.accept(
                body["vendor_id"],
                clean_name(body["vendor_name"]),
                Account.read(body["ifsc"], body["account"]),
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        return JSONResponse({"added": added})

    return Starlette(
        routes=[
            Route("/v1/vendors", vendors, methods=["GET"]),
            Route("/v1/accounts", accept, methods=["POST"]),
        ]
    )


class BookReader:
    """The check's side of it."""

    def __init__(self, address: str, *, token: str, ca_file: str | None = None) -> None:
        if not address.startswith("https://"):
            raise ValueError("the book's address must be https")
        self._url, self._token = f"{address.rstrip('/')}/v1/vendors", token
        self._tls = ssl.create_default_context(cafile=ca_file)

    def vendors(self) -> list[Vendor]:
        request = urllib.request.Request(
            self._url, headers={"Authorization": f"Bearer {self._token}"}
        )
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=self._tls),
        )
        try:
            with opener.open(request, timeout=10) as response:
                raw = response.read(MAX_ANSWER + 1)
            found = [from_json(value) for value in json.loads(raw)["vendors"]]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise PaymentDataError(
                f"the vendor book does not answer: {type(exc).__name__}"
            ) from exc
        if not found:
            raise PaymentDataError("the vendor book is empty. Let it learn first")
        return found


def as_json(vendor: Vendor) -> dict[str, Any]:
    accounts = [{"ifsc": a.ifsc, "account": a.number} for a in vendor.accounts]
    return {
        "vendor_id": vendor.vendor_id,
        "vendor_name": vendor.name,
        "accounts": accounts,
    }


def from_json(value: Mapping[str, Any]) -> Vendor:
    accounts = tuple(Account.read(a["ifsc"], a["account"]) for a in value["accounts"])
    return Vendor(value["vendor_id"], clean_name(value["vendor_name"]), accounts)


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


__all__ = ["Book", "BookReader", "create_app", "read_list", "write_list"]
