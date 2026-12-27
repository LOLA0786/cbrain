"""What the mail guard reads out of a mail, and whom it takes for the vendor."""

from __future__ import annotations

import random
import time
import zlib
from email.message import EmailMessage

import pytest

from cbrain.deploy.config import ConfigurationError
from cbrain.guards import pdf
from cbrain.guards.codes import CAME, SENDER
from cbrain.guards.mail import accounts_in, read
from cbrain.guards.mail_cli import MailGuard
from cbrain.guards.senders import Senders

N = "912010055556666"


# --------------------------------------------------------------- numbers in a text


@pytest.mark.parametrize(
    "text",
    [
        f"Our new a/c no {N}",
        f"A/C: {N}, IFSC WXYZ0004321",
        f"Pay to {N} (wxyz0004321)",
        f"Pay to {N} WXYZO004321",  # the letter O, as people type it
        "a/c 9120 1005 5556 666",
        "a/c 9120-1005-5556-666",
        "a/c 9120\u00a01005\u00a05556\u00a0666",
        "a/c 9120 - 1005 - 5556 - 666",
        "a/c 9120\u20131005\u20135556\u2013666",
        f"a/c {N[:5]}\u200b{N[5:]}",  # a character that nobody sees
        "a/c \uff19\uff11\uff12\uff10\uff11\uff10\uff10\uff15\uff15\uff15\uff15"
        "\uff16\uff16\uff16\uff16",  # wide digits
        "a/c \u096f\u0967\u0968\u0966\u0967\u0966\u0966\u096b\u096b\u096b\u096b"
        "\u096c\u096c\u096c\u096c",  # digits of another alphabet
        f"Beneficiary: Gupta Traders\nBranch: Rajkot\n\n{N}",
        f"{N}\nis the number\nof the new\nbank account",
        f"Account number {N} Rs 5000",
        f"bank\t{N}\t1000",
        f"Invoice 77: account {N}",
        f"Our reference {N} is the a/c number",
    ],
)
def test_an_account_is_found_however_it_is_written(text):
    assert accounts_in(text) == {N}


@pytest.mark.parametrize(
    "text",
    [
        f"Parcel {N} has left",
        "Thank you, this information is responsible for 123456789012",
        "a/c details follow\nPhone: 9876543210",
        "a/c details follow\nMobile no. +91 98765 43210",
        "a/c details follow\nCall us on +919876543210",
        f"Bank holiday\nInvoice no {N}\nPO: {N}",
        "IFSC WXYZ0004321 only",
        "a/c 12345678",
        "a/c 1234567890123456789",
        "Account closed on 27/12/2026",
    ],
)
def test_other_numbers_are_left_alone(text):
    """Too many findings are a finding too: PrivateVault would hold everything."""
    assert accounts_in(text) == set()


def message(*, sender: str = "a@b.example") -> EmailMessage:
    mail = EmailMessage()
    mail["From"] = sender
    return mail


def test_a_number_in_html():
    mail = message()
    mail.set_content("see below")
    mail.add_alternative(
        "<style>a/c 111111111111</style><table><tr><td>A/c</td><td>"
        f"<b>{N[:4]}</b>{N[4:]}</td><td>5000</td></tr></table>"
        "<p>IFSC</p><p>WXYZ&#48;004321</p>",
        subtype="html",
    )
    assert read(mail.as_bytes()).numbers == {N}


def test_html_that_says_it_is_plain_text():
    mail = message()
    mail.set_content(f"<html><body>a/c {N[:4]}<b>{N[4:]}</b></body></html>")
    assert read(mail.as_bytes()).numbers == {N}


def test_only_what_a_person_sees_of_a_page():
    page = (
        f"<!-- a/c {N[:-1]}1 --> a/c <b title='>'>{N[:-1]}2</b> 5 < 6 <br/>"
        f"<STYLE>a/c {N[:-1]}3</STYLE >a/c {N[:-1]}4 <script>a/c {N[:-1]}5"
    )
    mail = message()
    mail.set_content(page, subtype="html")
    assert read(mail.as_bytes()).numbers == {f"{N[:-1]}2", f"{N[:-1]}4"}


@pytest.mark.parametrize(
    "text",
    [
        b"a/c " + b"912010055556666 " * 120_000,
        b"a/c " + b"9 " * 900_000,
        b"phone " + b"- " * 900_000 + b"1",
        "a/c \u0967".encode() * 300_000,
        b"a/c\n" * 480_000,
        b"<" * 1_900_000,
        b"<!--" * 480_000,
        b"<a b='" * 300_000,
        b"<![CDATA[" * 200_000,
        b"<script>" * 230_000,
        b"<style></" * 200_000,
        b"&" * 1_900_000,
    ],
    ids=lambda text: ascii(text[:9]),
)
def test_no_mail_keeps_it_busy(text):
    begun = time.monotonic()
    for kind in (b"plain", b"html"):
        read(b"Content-Type: text/%s; charset=utf-8\n\n%s" % (kind, text))
    assert time.monotonic() - begun < 20


def test_a_mail_with_more_numbers_than_any_vendor_has():
    text = "a/c " + " ".join(str(10**14 + n) for n in range(1500))
    seen = read(f"From: a@b.example\n\n{text}\n\n".encode())
    # All of them count: PrivateVault holds everything when too many are open.
    assert len(seen.numbers) == 1500 and seen.unread


def test_a_mail_inside_a_mail():
    inner, outer = message(), message()
    inner.set_content(f"a/c {N}", cte="base64")
    outer.set_content("Please see")
    outer.add_attachment(inner)
    assert read(outer.as_bytes()).numbers == {N}


# --------------------------------------------------------------------------- PDFs


def pdf_of(text: str, *, content: bytes | None = None) -> bytes:
    """One page. `content` in place of the commands that write the text."""
    lines = b"".join(b"(%s) Tj T*\n" % line.encode() for line in text.split("\n"))
    content = content or b"BT /F1 12 Tf 14 TL 50 700 Td\n" + lines + b"ET"
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/Contents 4 0 R/MediaBox[0 0 600 800]"
        b"/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d/Filter/FlateDecode>>stream\n%s\nendstream"
        % (len(packed := zlib.compress(content)), packed),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, places = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % place for place in places)
    return (
        out
        + b"xref\n0 6\n0000000000 65535 f \n"
        + table
        + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out)
    )


def with_attachment(content: bytes, kind: str, name: str = "bank.pdf") -> bytes:
    mail = message()
    mail.set_content("Our new bank details are attached.")
    main, _, sub = kind.partition("/")
    mail.add_attachment(content, maintype=main, subtype=sub, filename=name)
    return mail.as_bytes()


@pytest.mark.parametrize("kind", ["application/pdf", "application/octet-stream"])
def test_a_number_in_a_pdf(kind):
    pytest.importorskip("pypdf")
    content = pdf_of(f"Gupta Traders\nA/c no: {N}\nIFSC: WXYZ0004321")
    seen = read(with_attachment(content, kind))
    assert (seen.numbers, seen.unread) == ({N}, ())


@pytest.mark.parametrize(
    "content",
    [
        pdf_of("", content=b"q 100 0 0 100 0 0 cm Q"),  # a picture has no text
        b"%PDF-1.4\nbroken",
        b"%PDF-",
    ],
)
def test_a_pdf_without_text_is_named(content):
    pytest.importorskip("pypdf")
    seen = read(with_attachment(content, "application/pdf"))
    assert (seen.numbers, seen.unread) == (frozenset(), ("application/pdf",))


def test_a_pdf_that_takes_for_ever_is_given_up(monkeypatch):
    pytest.importorskip("pypdf")
    monkeypatch.setattr(pdf, "SECONDS", 0.01)
    assert pdf.text_of(pdf_of(f"a/c {N}")) is None


def test_the_reader_of_a_pdf_gets_no_secret(monkeypatch):
    seen = {}

    def run(command, **more):
        seen.update(more)
        raise pdf.subprocess.TimeoutExpired(command, 1)

    monkeypatch.setenv("MAIL_GUARD_PASSWORD", "x")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/python/lib")
    monkeypatch.setattr(pdf.subprocess, "run", run)
    assert pdf.text_of(b"") is None
    assert seen["env"] == {"LD_LIBRARY_PATH": "/python/lib"}
    assert seen["timeout"] == pdf.SECONDS


def test_what_nobody_has_read_is_named():
    seen = read(with_attachment(b"\x89PNG", "image/png", "bank.png"))
    assert seen.unread == ("image/png",)


# --------------------------------------------------------------- who has sent it


VENDORS = {
    "M/s Gupta Traders": ["gupta-traders.example"],
    "Verma Steel": ["vermasteel@freemail.example", "verma.co.in"],
}
SENDERS = Senders(VENDORS, "mx.company.example")


def judged(raw: str) -> bool:
    return SENDERS.not_the_vendor(read(raw.encode()).message)


@pytest.mark.parametrize(
    "sender",
    [
        "Gupta Traders <accounts@gupta-traders.example>",
        "ACCOUNTS@GUPTA-TRADERS.EXAMPLE",
        "Verma Steel <vermasteel@freemail.example>",
        "ravi@verma.co.in",
        "A stranger <somebody@else.example>",
        "Gupta <gupta@else.example>",
        "Traders of Gupta <x@else.example>",
        "",
    ],
)
def test_a_sender_that_gives_no_reason(sender):
    assert judged(f"From: {sender}\n\nx") is False


@pytest.mark.parametrize(
    "sender",
    [
        # The vendor's name, and another address.
        "Gupta Traders <gupta.traders@freemail.example>",
        "GUPTA  TRADERS <x@else.example>",
        '"Accounts, Gupta Traders" <x@else.example>',
        "=?utf-8?b?R3VwdGEgVHJhZGVycw==?= <x@else.example>",
        '"ravi@verma.co.in" <x@else.example>',
        # An address that looks like the vendor's.
        "a@gupta-traders.example.pay.example",
        "a@guptatraders.example",
        "a@gupta-trader.example",
        "a@gupta-tradres.example",
        "a@gupta-traders-pay.example",
        "a@gupta-traders.co.in",
        # Five letters of another alphabet, which look the same.
        "a@xn--"
        + "gupt\u0430-tr\u0430d\u0435r\u0455".encode("punycode").decode()
        + ".example",
        "a@verma.com",
        "a@verrna.co.in",
        "vermastee1@freemail.example",
        "verma.steel@freemail.example",
        "vermasteel@freernail.example",
        "vermasteel@freemai1.example",
        # Two senders in one mail.
        "accounts@gupta-traders.example, x@else.example",
        "x@else.example\nFrom: accounts@gupta-traders.example",
        # Not an address as it should be written.
        "Gupta <<a@guptatraders.example",
    ],
)
def test_a_sender_that_pretends(sender):
    assert judged(f"From: {sender}\n\nx") is True


@pytest.mark.parametrize("letters", ["(", ",", '"', "<", "a@b.c,", "\\", "=?"])
def test_no_sender_keeps_it_busy(letters):
    begun = time.monotonic()
    for header in ("From", "Reply-To", "Authentication-Results"):
        raw = f"{header}: {letters * 200_000}\nFrom: a@gupta-traders.example\n\nx"
        guard().findings(raw.encode(), frozenset(), "mail 1")
    assert time.monotonic() - begun < 10


def test_the_answer_goes_to_somebody_who_pretends():
    raw = "From: a@gupta-traders.example\nReply-To: a@gupta-traders-in.example\n\nx"
    assert judged(raw) is True
    # Another address for answers is not a reason by itself.
    assert judged(raw.replace("gupta-traders-in", "helpdesk")) is False


@pytest.mark.parametrize(
    ("checks", "expected"),
    [
        (["mx.company.example; dmarc=fail header.from=x"], True),
        (["MX.company.example 1;\n spf=pass a=b; dmarc = fail (p=reject)"], True),
        (["mx.company.example; spf=fail smtp.mailfrom=x"], True),
        (["mx.company.example; spf=fail x; dkim=pass header.d=y"], False),
        (["mx.company.example; dmarc=pass; spf=fail"], False),
        (["mx.company.example; spf=softfail"], False),
        (["mx.company.example; none"], False),
        (["mx.company.example; dmarc=pass (was dmarc=fail once)"], False),
        # Somebody else's check, or one that the sender has put below the real one.
        (["mx.else.example; dmarc=fail"], False),
        (["mx.company.example; dmarc=fail", "mx.company.example; dmarc=pass"], True),
        (["mx.company.example; dmarc=pass", "mx.company.example; dmarc=fail"], False),
        (["dmarc=fail"], False),
        ([], False),
    ],
)
def test_the_check_of_the_companys_own_mail_server(checks, expected):
    lines = "".join(f"Authentication-Results: {check}\n" for check in checks)
    assert judged(f"{lines}From: a@gupta-traders.example\n\nx") is expected
    # Of somebody who is no vendor it says nothing that matters here.
    assert judged(f"{lines}From: a@else.example\n\nx") is False


@pytest.mark.parametrize("address", ["gupta", "a b@c.example", "@c.example", "c.e."])
def test_the_list_of_vendors_is_read_strictly(address):
    with pytest.raises(ConfigurationError):
        Senders({"Gupta Traders": [address]})


# --------------------------------------------------------------------- all of it


def guard() -> MailGuard:
    return MailGuard(None, SENDERS, (), None, 60)  # type: ignore[arg-type]


def test_what_is_reported(capsys):
    text = f"a/c {N} and a/c 00050100011112222"
    honest = f"From: a@gupta-traders.example\n\n{text}".encode()
    forged = honest.replace(b"traders", b"trader")
    known = frozenset({"50100011112222"})
    assert guard().findings(honest, known, "mail 1") == [(CAME, N)]
    assert guard().findings(forged, known, "mail 2") == [(CAME, N), (SENDER, N)]
    out = capsys.readouterr().out
    assert N not in out and "...6666" in out


def test_no_mail_can_break_it(capsys):
    """Its own faults are answered with "not read", and the next mail is looked at."""
    whole = with_attachment(b"PK\x03\x04", "application/zip")
    whole = whole.replace(b"a@b.example", b"=?utf-8?q?=FF?= <a@gupta-traders.example>")
    whole = f"Authentication-Results: mx.company.example; a/c {N}\n".encode() + whole
    dice = random.Random(7)
    for _ in range(2000):
        broken = bytearray(whole)
        for _ in range(dice.randrange(1, 12)):
            at = dice.randrange(len(broken))
            broken[at : at + dice.randrange(6)] = dice.randbytes(dice.randrange(6))
        guard().findings(bytes(broken), frozenset(), "mail 1")
    assert "NOT READ" not in capsys.readouterr().out
    deep = b"Content-Type: multipart/mixed; boundary=a\n\n--a\n" * 3000
    guard().findings(deep, frozenset(), "mail 2")
