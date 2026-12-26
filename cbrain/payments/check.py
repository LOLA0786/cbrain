"""Compare what is about to be paid with the accounts that the owner knows.

Banks credit by account number and do not look at the name. So a known account passes,
whatever name stands beside it, and every other account stops the payment.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import StrEnum

from cbrain.payments.accounts import Account, Claim, same_name


@dataclass(frozen=True, slots=True)
class Vendor:
    vendor_id: str
    name: str
    accounts: tuple[Account, ...]
    # The most that one payment may be, in paise. Not here: any amount.
    limits: Mapping[Account, int] = field(default_factory=dict)


class Finding(StrEnum):
    KNOWN = "KNOWN"
    CHANGED = "CHANGED"  # we know the vendor, not this account
    NEW = "NEW"  # nobody of this name was ever paid
    ABOVE = "ABOVE"  # the account is known, for smaller payments
    TWICE = "TWICE"  # the same payment stands in the file twice


class Hint(StrEnum):
    OTHER_NAME = "OTHER_NAME"  # this account belongs to another vendor we know
    IFSC_ONLY = "IFSC_ONLY"  # the number is the known one: a bank merged, or moved
    ZEROS_LOST = "ZEROS_LOST"  # Excel drops the zeros at the start
    LOOKS_LIKE = "LOOKS_LIKE"  # a name one letter away from a known one
    SAME_NAMES = "SAME_NAMES"  # several vendors have this name


@dataclass(frozen=True, slots=True)
class Result:
    claim: Claim
    finding: Finding
    vendor: Vendor | None = None
    hint: Hint | None = None
    where: str = ""  # TWICE: the line that has it too

    @property
    def stops(self) -> bool:
        return self.finding is not Finding.KNOWN


def check(claims: Iterable[Claim], vendors: Sequence[Vendor]) -> list[Result]:
    owner = {account: vendor for vendor in vendors for account in vendor.accounts}
    named: dict[str, list[Vendor]] = {}
    for vendor in vendors:
        named.setdefault(same_name(vendor.name), []).append(vendor)
    seen: dict[tuple[Account, int | None, str], str] = {}
    results = []
    for claim in claims:
        payment = (claim.account, claim.paise, claim.reference)
        if claim.paise is not None and payment in seen:
            payee = owner.get(claim.account)
            results.append(Result(claim, Finding.TWICE, payee, where=seen[payment]))
            continue
        seen[payment] = claim.where
        results.append(_look(claim, owner, named, vendors))
    return results


def _look(
    claim: Claim,
    owner: dict[Account, Vendor],
    named: dict[str, list[Vendor]],
    vendors: Sequence[Vendor],
) -> Result:
    known = owner.get(claim.account)
    if known is not None:
        limit = known.limits.get(claim.account)
        if limit is not None and claim.paise is not None and claim.paise > limit:
            return Result(claim, Finding.ABOVE, known)
        other = same_name(known.name) != same_name(claim.name)
        return Result(claim, Finding.KNOWN, known, Hint.OTHER_NAME if other else None)
    same = named.get(same_name(claim.name), [])
    if len(same) == 1:
        return Result(claim, Finding.CHANGED, same[0], _difference(claim, same[0]))
    if same:
        return Result(claim, Finding.NEW, hint=Hint.SAME_NAMES)
    near = _near(claim, vendors)
    return Result(claim, Finding.NEW, near, Hint.LOOKS_LIKE if near else None)


def _difference(claim: Claim, vendor: Vendor) -> Hint | None:
    for known in vendor.accounts:
        if known.number == claim.account.number:
            return Hint.IFSC_ONLY
        if known.number.lstrip("0") == claim.account.number.lstrip("0"):
            return Hint.ZEROS_LOST
    return None


def _near(claim: Claim, vendors: Sequence[Vendor]) -> Vendor | None:
    name = same_name(claim.name)
    best, score = None, 0.0
    for vendor in vendors:
        ratio = SequenceMatcher(None, name, same_name(vendor.name)).ratio()
        if ratio > score:
            best, score = vendor, ratio
    return best if score >= 0.85 else None


def vendor_id_for(name: str) -> str:
    """The same name gets the same number, on every machine."""
    return f"V-{hashlib.sha256(same_name(name).encode()).hexdigest()[:10]}"


__all__ = ["Finding", "Hint", "Result", "Vendor", "check", "vendor_id_for"]
