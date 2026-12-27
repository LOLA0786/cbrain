"""The bank accounts that a mail speaks of. No model: a number counts when it stands
near a word such as "a/c" or near an IFSC.

A number that was no account costs nothing, because nobody is asked to pay to it. One
that was missed is what the payment check is for.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from email import policy
from email.message import Message
from email.parser import BytesParser

from cbrain.guards import pdf

NEAR = 3  # lines
# A mail beyond these is somebody's attempt to keep this busy.
MOST_PARTS, MOST_TEXT, MOST_NUMBERS = 200, 2_000_000, 1000
_IFSC = r"(?<![a-z0-9])[a-z]{4}(?:0[a-z0-9]{6}|o(?=[a-z]*[0-9])[a-z0-9]{6})(?![a-z0-9])"
_HINT = re.compile(
    rf"{_IFSC}|(?<![a-z])(?:a\s?[/\\]\s?c|acc?t?\.?\s?(?:no|num)|acc?t|account|bank"
    r"|beneficiary|ifsc|neft|rtgs|imps)(?![a-z])",
    re.IGNORECASE,
)
# Such a number is something else, unless the line speaks of an account too.
_OTHER = re.compile(
    r"(?:\+|(?:ph(?:one)?|mob(?:ile)?|cell|tel|whats\s?app|fax|call|invoice|inv|bill|order|p\.?o|challan"
    r"|ref|reference|utr|rrn|gst(?:in)?|pan|tan|cin|udyam|pin|hsn|e-?way)"
    r"[\s.:#/-]*(?:no|number|num|id)?[\s.:#/+-]*)$",
    re.IGNORECASE,
)
# Not a tab, which is the next column.
_SPACE = r"(?:[ \u00a0]{1,2}|[ \u00a0]?[._/\u00b7-][ \u00a0]?)"
_RUN = re.compile(rf"[0-9]+(?:{_SPACE}[0-9]+)*")
_WHITE = re.compile(r"\s+")
_TAG = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)")
_HIDDEN_ENDS = re.compile(r"</(?:script|style)", re.IGNORECASE)
_BREAKS = {"br", "p", "div", "tr", "li", "table", "h1", "h2", "h3", "h4", "hr"}


@dataclass(frozen=True, slots=True)
class Read:
    """`unread` are the kinds of what was attached and nobody has looked into."""

    message: Message
    numbers: frozenset[str]
    unread: tuple[str, ...]


def read(raw: bytes) -> Read:
    message = BytesParser(policy=policy.compat32).parsebytes(raw)
    numbers: set[str] = set()
    unread: list[str] = []
    for count, part in enumerate(message.walk()):
        if part.is_multipart():
            continue
        kind = part.get_content_type()
        if count >= MOST_PARTS:
            unread.append("too many parts")
            break
        content = part.get_payload(decode=True)
        if not isinstance(content, bytes) or not content:
            continue
        if _is_pdf(part, content):
            text = pdf.text_of(content)
            if text is None or not text.strip():
                unread.append("application/pdf")
                continue
        elif part.get_content_maintype() == "text":
            text = _decoded(content, part.get_content_charset())
            if kind == "text/html" or "<html" in text[:2000].casefold():
                text = _without_tags(text)
        else:
            unread.append(kind)
            continue
        if len(text) > MOST_TEXT:
            unread.append("text beyond its first part")
        numbers |= accounts_in(text[:MOST_TEXT])
        if len(numbers) > MOST_NUMBERS:
            # All are reported, and PrivateVault holds what it covers: too many open.
            unread.append("more numbers than a mail has")
            break
    return Read(message, frozenset(numbers), tuple(unread))


def accounts_in(text: str) -> set[str]:
    lines = [_as_seen(line) for line in text.splitlines()]
    lines = [line for line in lines if line.strip()]
    hints = [number for number, line in enumerate(lines) if _HINT.search(line)]
    near = {n for hint in hints for n in range(hint - NEAR, hint + NEAR + 1)}
    found: set[str] = set()
    for number in sorted(near & set(range(len(lines)))):
        line = lines[number]
        about_account = bool(_HINT.search(line))
        for run in _RUN.finditer(line):
            before = line[max(0, run.start() - 40) : run.start()]
            if about_account or not _OTHER.search(before):
                found |= _numbers(run.group())
    return found


def _numbers(run: str) -> set[str]:
    """ "5010 0011 1122 22" is one number, "50100011112222 1000" one and an amount."""
    groups = re.split(_SPACE, run)
    whole = "".join(groups)
    long = {group for group in groups if 9 <= len(group) <= 18}
    return long or ({whole} if 9 <= len(whole) <= 18 else set())


def _as_seen(line: str) -> str:
    """Digits of any alphabet become 0 to 9, and what nobody sees goes away."""
    if line.isascii():
        return line
    seen = []
    for char in unicodedata.normalize("NFKC", line):
        if unicodedata.category(char) in ("Cf", "Mn"):
            continue
        digit = unicodedata.decimal(char, None)
        dash = unicodedata.category(char) == "Pd"
        seen.append(str(digit) if digit is not None else "-" if dash else char)
    return "".join(seen)


def _is_pdf(part: Message, content: bytes) -> bool:
    """By what it is. The sender chooses what it is called."""
    return b"%PDF-" in content[:1024] or part.get_content_type() == "application/pdf"


def _decoded(content: bytes, charset: str | None) -> str:
    try:
        return content.decode(charset or "utf-8", "replace")
    except LookupError:
        return content.decode("utf-8", "replace")


def _without_tags(page: str) -> str:
    """Python's own parser needs hours for some pages that a sender can write. This
    one looks at each place once. What it takes for text by mistake does no harm."""
    text: list[str] = []
    at, comments = 0, True
    while (start := page.find("<", at)) >= 0:
        text.append(_WHITE.sub(" ", page[at:start]))
        if comments and page.startswith("<!--", start):
            end = page.find("-->", start)
            comments, at = end >= 0, max(start + 4, end + 3)
            continue
        tag = _TAG.match(page, start)
        if tag is None:
            text.append("<")
            at = start + 1
            continue
        if (end := page.find(">", start)) < 0:
            at = start
            break
        at, name = end + 1, tag[1].casefold()
        if name in _BREAKS:
            text.append("\n")
        elif name in ("td", "th"):
            text.append("\t")
        elif name in ("script", "style") and page[start + 1] != "/":
            closing = _HIDDEN_ENDS.search(page, at)
            at = closing.start() if closing else len(page)
    text.append(_WHITE.sub(" ", page[at:]))
    return html.unescape("".join(text))


__all__ = ["Read", "accounts_in", "read"]
