"""Bank accounts, read strictly. What looks almost right is refused, not repaired."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

_IFSC = re.compile(r"[A-Z]{4}0[A-Z0-9]{6}")
_ACCOUNT = re.compile(r"[0-9]{9,18}")
_AMOUNT = re.compile(r"([0-9]{1,13})(?:\.([0-9]{1,2}))?")
_BILL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_POWER = re.compile(r"[0-9][0-9.]*E[+-]?[0-9]+", re.IGNORECASE)


class PaymentDataError(ValueError):
    """This cannot be read safely. The message is for the person at the desk."""


@dataclass(frozen=True, slots=True, order=True)
class Account:
    ifsc: str
    number: str

    def __str__(self) -> str:
        return f"{self.ifsc} / {self.number}"

    @classmethod
    def read(cls, ifsc: str, number: str) -> Account:
        code = ifsc.strip().upper()
        if _IFSC.fullmatch(code) is None:
            raise PaymentDataError(f"{ifsc!r} is not an IFSC")
        digits = number.strip()
        if _POWER.fullmatch(digits):
            raise PaymentDataError(
                f"account {number!r}: Excel has rounded this number. Its last digits"
                " are lost. Make the column text and type it again"
            )
        if _ACCOUNT.fullmatch(digits) is None:
            raise PaymentDataError(f"{number!r} is not an account number")
        return cls(code, digits)


@dataclass(frozen=True, slots=True)
class Claim:
    """Somebody says that this vendor is paid on this account: a line of a payment
    file, or an entry in the accounts."""

    where: str
    name: str
    account: Account
    paise: int | None = None
    reference: str = ""
    bill: str = ""  # its ID in the bill book, if the file names one


@dataclass(frozen=True, slots=True)
class Payment:
    """One line of a file that names the bill it pays."""

    bill: str
    account: Account
    paise: int

    def as_json(self) -> dict[str, Any]:
        return {
            "bill": self.bill,
            "ifsc": self.account.ifsc,
            "account": self.account.number,
            "paise": self.paise,
        }

    @classmethod
    def read(cls, raw: Any) -> Payment:
        if set(raw) != {"bill", "ifsc", "account", "paise"}:
            raise PaymentDataError("these are not the fields of a payment")
        if type(raw["paise"]) is not int or raw["paise"] < 1:
            raise PaymentDataError("paise is a whole number")
        account = Account.read(raw["ifsc"], raw["account"])
        return cls(read_bill_id(raw["bill"]), account, raw["paise"])


def read_paise(text: str) -> int:
    found = _AMOUNT.fullmatch(text.strip())
    if found is None:
        raise PaymentDataError(f"the amount {text!r} is not like 125000.50")
    rupees, paise = found.groups()
    amount = int(rupees) * 100 + int((paise or "0").ljust(2, "0"))
    if amount == 0:
        raise PaymentDataError("the amount is zero")
    return amount


def read_bill_id(text: str) -> str:
    if _BILL_ID.fullmatch(text) is None:
        raise PaymentDataError(
            f"{text!a} is no bill ID: letters, digits and . _ : / - only"
        )
    return text


def every_line[T](
    rows: Iterable[Sequence[str]],
    first: int,
    read: Callable[[str, Sequence[str]], T],
) -> list[T]:
    """All lines, or all that is wrong with them at once."""
    problems: list[str] = []
    found = []
    for line, row in enumerate(rows, first):
        try:
            found.append(read(f"line {line}", row))
        except PaymentDataError as exc:
            problems.append(f"line {line}: {exc}")
    if problems:
        more = f"\nand {len(problems) - 20} more" if len(problems) > 20 else ""
        raise PaymentDataError("\n".join(problems[:20]) + more)
    return found


def clean_name(name: str) -> str:
    text = " ".join(name.split())
    if not text:
        raise PaymentDataError("the name is empty")
    if text[0] in "=+-@":
        raise PaymentDataError(f"the name {text!a} would be a formula in Excel")
    if len(text) > 200:
        raise PaymentDataError("the name is too long")
    for char in text:
        if unicodedata.category(char)[0] == "C" and char not in "\u200c\u200d":
            raise PaymentDataError(
                f"the name {text!a} has a hidden character, U+{ord(char):04X}"
            )
    return text


def same_name(name: str) -> str:
    """For comparing only: "M/s. Gupta  Traders" and "GUPTA TRADERS" are one."""
    text = unicodedata.normalize("NFKC", name).casefold()
    text = re.sub(r"\bm/s\b", " ", text)
    return " ".join(re.sub(r"[^\w\u0900-\u097f]+", " ", text).split())


__all__ = [
    "Account",
    "Claim",
    "Payment",
    "PaymentDataError",
    "clean_name",
    "every_line",
    "read_bill_id",
    "read_paise",
    "same_name",
]
