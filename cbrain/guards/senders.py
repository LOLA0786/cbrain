"""Did a vendor send this mail? Two things can say no: the check that the company's own
mail server has written into it, and an address that only looks like the vendor's.

Nothing here says yes. A mail from the vendor's own mailbox, taken over by somebody,
passes all of it. That is why every unknown account is reported, whoever sent it.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from contextlib import suppress
from email.errors import MessageError
from email.header import decode_header, make_header
from email.message import Message
from email.utils import getaddresses

from cbrain.deploy.config import ConfigurationError
from cbrain.payments.accounts import same_name

MOST = 4000  # letters of one header
# What stands between a name and its country: gupta-traders.co.in
_SECOND = {"co", "com", "net", "org", "gov", "ac", "edu", "gen", "firm", "ind"}
# Letters of other alphabets, and digits, that look like a Latin letter.
_LOOKS = str.maketrans(
    "\u0430\u0435\u043e\u0440\u0441\u0445\u0443\u0456\u0455\u0501\u03bf\u03b1\u03bd01i",
    "aeopcxylsdoavoll",
)
_RESULT = re.compile(r"(?<![\w-])(dmarc|spf|dkim)\s*=\s*([a-z]+)")
_ADDRESS = re.compile(r"[^\s<>\"'(),;:\[\]]+@[^\s<>\"'(),;:\[\]]+")
_COMMENT = re.compile(r'\([^()]*\)|"[^"]*"')


class Senders:
    """The vendors' addresses, by name: whole ones, or a domain that is only theirs.
    `own_server` is the name that the company's mail server signs its checks with."""

    def __init__(
        self, vendors: Mapping[str, Sequence[str]], own_server: str | None = None
    ) -> None:
        self._own = own_server.casefold() if own_server else None
        self._vendors: dict[str, frozenset[str]] = {}
        for name, addresses in vendors.items():
            known = frozenset(address.strip().casefold() for address in addresses)
            for address in known:
                if re.fullmatch(r"([^@\s]+@)?[^@\s]+\.[^@\s.]+", address) is None:
                    raise ConfigurationError(f"{name}: {address!r} is no address")
            self._vendors[same_name(name)] = known

    def not_the_vendor(self, mail: Message) -> bool:
        senders = _addresses(mail, "From")
        answers = _addresses(mail, "Reply-To")
        if any(self._pretends(name, address) for name, address in senders + answers):
            return True
        vendors = [address for _, address in senders if self._listed(address)]
        # Two senders in one mail: programs show one of them, and check the other.
        twice = len(senders) != 1 or len(mail.get_all("From", [])) != 1
        return bool(vendors) and (twice or self._failed(mail))

    def _listed(self, address: str) -> bool:
        return any(_is(address, known) for known in self._vendors.values())

    def _pretends(self, name: str, address: str) -> bool:
        if self._listed(address):
            return False
        if any(self._listed(one.casefold()) for one in _ADDRESS.findall(name)):
            return True  # "accounts@vendor.example" <somebody@else.example>
        shown = same_name(name)
        for vendor, known in self._vendors.items():
            if known and (shown == vendor or _speaks_of(shown, vendor)):
                return True
            if any(_looks_like(address, entry) for entry in known):
                return True
        return False

    def _failed(self, mail: Message) -> bool:
        """Only the check at the top counts. A sender can write others below it."""
        checks = mail.get_all("Authentication-Results", [])
        if self._own is None or not checks:
            return False
        text = _COMMENT.sub(" ", str(checks[0])[:MOST].casefold())
        server, _, results = text.partition(";")
        if server.split()[:1] != [self._own]:
            return False
        found = _RESULT.findall(results)
        if ("dmarc", "fail") in found:
            return True
        passed = {("dmarc", "pass"), ("dkim", "pass")} & set(found)
        return ("spf", "fail") in found and not passed


def _addresses(mail: Message, header: str) -> list[tuple[str, str]]:
    lines = [str(value)[:MOST] for value in mail.get_all(header, [])[:10]]
    found = [one for one in getaddresses(lines) if "@" in one[1]]
    if not found:  # not written as it should be: take what is there
        found = [("", one) for one in _ADDRESS.findall(" ".join(lines))]
    return [(_decoded(name), address.casefold()) for name, address in found]


def _decoded(name: str) -> str:
    try:
        return str(make_header(decode_header(name)))
    except (MessageError, LookupError, ValueError):
        return name


def _is(address: str, known: frozenset[str]) -> bool:
    return address in known or address.rpartition("@")[2] in known


def _speaks_of(shown: str, vendor: str) -> bool:
    """ "Accounts, Gupta Traders" speaks of Gupta Traders. A short name could be in
    anything."""
    return len(vendor) >= 8 and f" {vendor} " in f" {shown} "


def _looks_like(address: str, entry: str) -> bool:
    local, _, domain = address.rpartition("@")
    known, _, home = entry.rpartition("@")
    if known:
        if domain == home:
            return _near(_plain(local), _plain(known))
        return _plain(local) == _plain(known) and _near(_plain(domain), _plain(home))
    name = _plain(_main(home))
    return _near(_plain(_main(domain)), name) or (
        len(name) >= 6 and name in _plain(domain)
    )


def _main(domain: str) -> str:
    """The part that somebody has registered, without its ending."""
    parts = domain.split(".")[:-1]
    if len(parts) > 1 and parts[-1] in _SECOND:
        parts = parts[:-1]
    return parts[-1] if parts else domain


def _plain(text: str) -> str:
    """As an eye reads it."""
    labels = []
    for label in text.split("."):
        if label.startswith("xn--"):
            with suppress(UnicodeError):
                label = label[4:].encode("ascii").decode("punycode")
        labels.append(label)
    text = unicodedata.normalize("NFKD", ".".join(labels)).casefold()
    text = "".join(c for c in text if not unicodedata.combining(c)).translate(_LOOKS)
    return re.sub(r"[^\w]|_", "", text.replace("rn", "m").replace("vv", "w"))


def _near(one: str, other: str) -> bool:
    most = 2 if len(other) >= 10 else 1 if len(other) >= 5 else 0
    return _distance(one, other, most) <= most


def _distance(one: str, other: str, most: int) -> int:
    """Letters added, lost, changed, or swapped with their neighbour."""
    if abs(len(one) - len(other)) > most:
        return most + 1
    before: list[int] = []
    row = list(range(len(other) + 1))
    for i, a in enumerate(one, 1):
        two_before, before, row = before, row, [i]
        for j, b in enumerate(other, 1):
            cost = min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (a != b))
            if i > 1 and j > 1 and a == other[j - 2] and one[i - 2] == b:
                cost = min(cost, two_before[j - 2] + 1)
            row.append(cost)
    return row[-1]


__all__ = ["Senders"]
