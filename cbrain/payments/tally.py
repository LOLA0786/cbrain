"""The vendors and their bank accounts, as TallyPrime has them. Read only.

TallyPrime answers XML questions on a port of the computer that it runs on. This asks
one question, an export. There is no message here that would change anything in Tally.

The names of the fields below are from memory of Tally's exports and have not met a
real Tally yet: `cbrain-payments tally-fields` shows which ones yours sends. If no
vendor has an account in the answer, that is an error and never "nothing changed".
"""

from __future__ import annotations

import ipaddress
import re
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from cbrain.payments.accounts import Account, Claim, PaymentDataError, clean_name

MAX_ANSWER = 64 * 1024 * 1024
_OFFICE = [
    ipaddress.ip_network(network)
    for network in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
]
_NAME = "CBrain Vendors"
_QUESTION = f"""<ENVELOPE>
<HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>
<TYPE>Collection</TYPE><ID>{_NAME}</ID></HEADER>
<BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>XML (Data Interchange)</SVEXPORTFORMAT>
<SVCURRENTCOMPANY>{{company}}</SVCURRENTCOMPANY></STATICVARIABLES>
<TDL><TDLMESSAGE><COLLECTION NAME="{_NAME}" ISMODIFY="No"><TYPE>Ledger</TYPE>
<CHILDOF>$$GroupSundryCreditors</CHILDOF><BELONGSTO>Yes</BELONGSTO>
<FETCH>Name, PaymentDetails.*</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY>
</ENVELOPE>"""
# Tally writes control characters as references, which no XML may hold.
_BAD_REFERENCE = re.compile(
    rb"&#(?:x0*(?:[0-8bcef]|1[0-9a-f])|0*(?:[0-8]|1[124-9]|2[0-9]|3[01]));", re.I
)


@dataclass(frozen=True, slots=True)
class TallyLedgers:
    vendors: int
    claims: tuple[Claim, ...]
    problems: tuple[str, ...]


class Tally:
    def __init__(
        self, address: str, company: str, *, timeout_seconds: float = 30.0
    ) -> None:
        parts = urlsplit(address)
        if parts.scheme != "http" or not parts.hostname or parts.path not in ("", "/"):
            raise ValueError("Tally's address must look like http://localhost:9000")
        if not _near_by(parts.hostname):
            # It has neither a password nor encryption.
            raise ValueError("Tally must be on this computer or in the office network")
        if not company.strip():
            raise ValueError("Tally's company needs a name")
        self._address, self._company = address, company
        self._timeout = timeout_seconds

    def export(self) -> bytes:
        body = _QUESTION.format(company=escape(self._company)).encode("utf-8")
        request = urllib.request.Request(
            self._address, data=body, headers={"Content-Type": "text/xml;charset=utf-8"}
        )
        # No proxy: the question stays in the office.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=self._timeout) as response:
                answer: bytes = response.read(MAX_ANSWER + 1)
        except OSError as exc:
            raise PaymentDataError(
                f"Tally does not answer at {self._address}. Is it open, with the"
                " company loaded and its HTTP server on?"
            ) from exc
        if len(answer) > MAX_ANSWER:
            raise PaymentDataError("Tally's answer is too big")
        return answer


def ledgers(answer: bytes) -> TallyLedgers:
    root = _parse(answer)
    found = [node for node in root.iter("LEDGER") if node.get("NAME")]
    if not found:
        said = " ".join(text.strip() for text in root.itertext() if text.strip())
        raise PaymentDataError(f"Tally sent no vendor. It said: {said[:200]!a}")
    claims: list[Claim] = []
    problems: list[str] = []
    for ledger in found:
        raw = ledger.get("NAME", "")
        for detail in ledger.iter("PAYMENTDETAILS.LIST"):
            number = (detail.findtext("ACCOUNTNUMBER") or "").strip()
            ifsc = (detail.findtext("IFSCODE") or "").strip()
            if not number and not ifsc:
                continue  # paid by cheque or cash
            try:
                claims.append(Claim("", clean_name(raw), Account.read(ifsc, number)))
            except PaymentDataError as exc:
                problems.append(f"{raw!a}: {exc}")
    if not claims:
        raise PaymentDataError(
            f"Tally sent {len(found)} vendors and no bank account that can be read."
            " Run cbrain-payments tally-fields, and compare the names of the fields"
        )
    return TallyLedgers(len(found), tuple(claims), tuple(problems))


def fields(answer: bytes) -> dict[str, int]:
    """The names of the fields and how often each came. No value is shown."""
    counts: dict[str, int] = {}

    def walk(node: ElementTree.Element, path: str) -> None:
        here = f"{path}/{node.tag}" if path else node.tag
        counts[here] = counts.get(here, 0) + 1
        for child in node:
            walk(child, here)

    walk(_parse(answer), "")
    return counts


def _parse(answer: bytes) -> ElementTree.Element:
    if answer.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = re.sub(r"^\s*<\?xml[^>]*\?>", "", answer.decode("utf-16"))
        answer = text.encode("utf-8")
    answer = _BAD_REFERENCE.sub(b" ", answer)
    if b"<!DOCTYPE" in answer or b"<!ENTITY" in answer:
        raise PaymentDataError("Tally's answer defines entities. It never does that")
    try:
        return ElementTree.fromstring(answer)
    except ElementTree.ParseError as exc:
        raise PaymentDataError(f"Tally's answer is damaged: {exc}") from exc


def _near_by(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(address in network for network in _OFFICE)


__all__ = ["Tally", "TallyLedgers", "fields", "ledgers"]
