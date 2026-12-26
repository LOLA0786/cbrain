"""The payment files of the banks. Each layout is written down by the operator, column
by column, from the bank's own template. A file that fits none of them is refused:
a guess about a column is a guess about where the money goes.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.payments.accounts import Account, Claim, PaymentDataError, clean_name

MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 50_000
_DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|", "tilde": "~"}
_ENCODINGS = {"utf-8", "windows-1252"}
_AMOUNT = re.compile(r"([0-9]{1,13})(?:\.([0-9]{1,2}))?")
_FIELDS = ("name", "account", "ifsc", "amount")
_BINARY = {
    b"PK\x03\x04": "an Excel file",
    b"\xd0\xcf\x11\xe0": "an old Excel file",
    b"%PDF": "a PDF",
}


@dataclass(frozen=True, slots=True)
class Layout:
    name: str
    delimiter: str
    encoding: str
    columns: tuple[str, ...]
    has_header: bool
    fields: Mapping[str, str]
    date_format: str
    fixed: Mapping[str, str]
    unused: frozenset[str]
    quotes: bool

    @classmethod
    def read(cls, name: str, raw: object) -> Layout:
        value = strict.object_of(
            raw,
            name,
            needed=("delimiter", "encoding", "columns", "has_header", "fields"),
            optional=("date_format", "fixed", "unused", "quotes"),
        )
        columns = value["columns"]
        if (
            not isinstance(columns, list)
            or not columns
            or not all(isinstance(c, str) and c.strip() == c and c for c in columns)
            or len(set(columns)) != len(columns)
        ):
            raise ConfigurationError(f"{name}: columns must be different names")
        if value["delimiter"] not in _DELIMITERS:
            raise ConfigurationError(
                f"{name}: delimiter must be one of {', '.join(_DELIMITERS)}"
            )
        if value["encoding"] not in _ENCODINGS:
            raise ConfigurationError(f"{name}: encoding must be utf-8 or windows-1252")
        for flag in ("has_header", "quotes"):
            if not isinstance(value.get(flag, False), bool):
                raise ConfigurationError(f"{name}: {flag} must be true or false")
        fields = strict.object_of(
            value["fields"],
            f"{name}.fields",
            needed=_FIELDS,
            optional=("reference", "date"),
        )
        fixed = value.get("fixed", {})
        unused = value.get("unused", [])
        if not isinstance(fixed, dict) or not isinstance(unused, list):
            raise ConfigurationError(f"{name}: fixed is an object, unused a list")
        # Every column is explained once: one that nobody thought of may be the one
        # that decides where the money goes.
        explained = [*fields.values(), *fixed, *unused]
        if sorted(map(str, explained)) != sorted(columns):
            wrong = set(map(str, explained)) ^ set(columns)
            twice = {c for c in explained if explained.count(c) > 1}
            raise ConfigurationError(
                f"{name}: each column stands once in fields, fixed or unused. "
                f"Look at: {', '.join(sorted(wrong | set(map(str, twice))))}"
            )
        if ("date" in fields) != ("date_format" in value):
            raise ConfigurationError(f"{name}: date and date_format go together")
        return cls(
            name=name,
            delimiter=_DELIMITERS[value["delimiter"]],
            encoding=value["encoding"],
            columns=tuple(columns),
            has_header=value["has_header"],
            fields=dict(fields),
            date_format=strict.text(value, "date_format") if "date" in fields else "",
            fixed={key: strict.text(fixed, key) for key in fixed},
            unused=frozenset(unused),
            quotes=value.get("quotes", False),
        )

    def rows(self, content: bytes) -> list[list[str]]:
        try:
            text = content.removeprefix(b"\xef\xbb\xbf").decode(self.encoding)
        except UnicodeDecodeError as exc:
            raise PaymentDataError(f"the file is not {self.encoding}") from exc
        if "\x00" in text:
            raise PaymentDataError("the file is not text")
        if '"' in text and not self.quotes:
            # Two programs can read a quoted line as different columns. The bank's
            # program is the one that counts, and nobody has said that it reads quotes.
            raise PaymentDataError(f"the file has quotes, and {self.name} has none")
        try:
            rows = list(
                csv.reader(
                    io.StringIO(text, newline=""), delimiter=self.delimiter, strict=True
                )
            )
        except csv.Error as exc:
            raise PaymentDataError(f"the file is damaged: {exc}") from exc
        while rows and not rows[-1]:
            rows.pop()
        return rows

    def fits(self, content: bytes) -> bool:
        if not self.has_header:
            return False
        try:
            rows = self.rows(content)
        except PaymentDataError:
            return False
        return bool(rows) and tuple(rows[0]) == self.columns

    def claims(self, content: bytes) -> list[Claim]:
        rows = self.rows(content)
        first = 1
        if self.has_header:
            if not rows or tuple(rows[0]) != self.columns:
                raise PaymentDataError(f"the header is not that of {self.name}")
            rows, first = rows[1:], 2
        if not rows:
            raise PaymentDataError("the file has no payment in it")
        if len(rows) > MAX_ROWS:
            raise PaymentDataError(f"more than {MAX_ROWS} payments")
        problems: list[str] = []
        claims = []
        for line, row in enumerate(rows, first):
            try:
                claims.append(self._claim(f"line {line}", row))
            except PaymentDataError as exc:
                problems.append(f"line {line}: {exc}")
        if problems:
            more = f"\nand {len(problems) - 20} more" if len(problems) > 20 else ""
            raise PaymentDataError("\n".join(problems[:20]) + more)
        return claims

    def _claim(self, where: str, row: Sequence[str]) -> Claim:
        if len(row) != len(self.columns):
            raise PaymentDataError(
                f"{len(row)} columns, and {self.name} has {len(self.columns)}"
            )
        cells = dict(zip(self.columns, row, strict=True))
        if any("\n" in cell or "\r" in cell for cell in row):
            raise PaymentDataError("a cell goes over more than one line")
        for column, wanted in self.fixed.items():
            if cells[column].strip() != wanted:
                raise PaymentDataError(
                    f"{column} is {cells[column]!r}, and only {wanted!r} is known here"
                )
        value = {field: cells[column] for field, column in self.fields.items()}
        if "date" in value:
            try:
                datetime.strptime(value["date"].strip(), self.date_format)
            except ValueError as exc:
                raise PaymentDataError(
                    f"the date {value['date']!r} is not {self.date_format}"
                ) from exc
        return Claim(
            where=where,
            name=clean_name(value["name"]),
            account=Account.read(value["ifsc"], value["account"]),
            paise=_paise(value["amount"]),
            reference=value.get("reference", "").strip(),
        )


class Layouts:
    def __init__(self, raw: object) -> None:
        if not isinstance(raw, dict) or not raw:
            raise ConfigurationError("no bank layout is written down")
        self.all = {name: Layout.read(name, value) for name, value in raw.items()}
        seen: dict[tuple[str, tuple[str, ...]], str] = {}
        for layout in self.all.values():
            if not layout.has_header:
                continue
            key = (layout.delimiter, layout.columns)
            if key in seen:
                raise ConfigurationError(
                    f"{layout.name} and {seen[key]} have the same header"
                )
            seen[key] = layout.name

    def read(self, content: bytes, name: str | None = None) -> tuple[str, list[Claim]]:
        """The payments of this file, by the layout that it fits, or the one named."""
        if len(content) > MAX_BYTES:
            raise PaymentDataError("the file is too big")
        for start, kind in _BINARY.items():
            if content.startswith(start):
                raise PaymentDataError(f"this is {kind}. Only text files are read here")
        if name is not None:
            if name not in self.all:
                raise PaymentDataError(f"no layout has the name {name!r}")
            return name, self.all[name].claims(content)
        fitting = [layout for layout in self.all.values() if layout.fits(content)]
        if len(fitting) != 1:
            raise PaymentDataError(
                "no layout knows this file, so nothing in it was checked. Known: "
                + ", ".join(self.all)
            )
        return fitting[0].name, fitting[0].claims(content)


def describe(path: Path) -> dict[str, Any]:
    """A start for a new layout: the columns as they stand in the bank's template.
    What each one means is for a person to fill in, from the bank's own guide."""
    content = path.read_bytes()[:MAX_BYTES]
    for start, kind in _BINARY.items():
        if content.startswith(start):
            raise PaymentDataError(f"this is {kind}. Only text files are read here")
    text = content.removeprefix(b"\xef\xbb\xbf").decode("utf-8", errors="strict")
    line = text.splitlines()[0] if text.strip() else ""
    name = max(_DELIMITERS, key=lambda key: line.count(_DELIMITERS[key]))
    if _DELIMITERS[name] not in line:
        raise PaymentDataError("the first line has no columns")
    columns = next(csv.reader([line], delimiter=_DELIMITERS[name]))
    return {
        "delimiter": name,
        "encoding": "utf-8",
        "has_header": True,
        "columns": columns,
        "fields": {field: "" for field in (*_FIELDS, "reference", "date")},
        "date_format": "",
        "fixed": {},
        "unused": [],
        "quotes": False,
    }


def _paise(text: str) -> int:
    found = _AMOUNT.fullmatch(text.strip())
    if found is None:
        raise PaymentDataError(f"the amount {text!r} is not like 125000.50")
    rupees, paise = found.groups()
    amount = int(rupees) * 100 + int((paise or "0").ljust(2, "0"))
    if amount == 0:
        raise PaymentDataError("the amount is zero")
    return amount


__all__ = ["Layout", "Layouts", "describe"]
