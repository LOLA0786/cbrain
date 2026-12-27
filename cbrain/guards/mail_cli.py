"""`cbrain-mail-guard`: tells PrivateVault which bank accounts came by mail.

    cbrain-mail-guard run     CONFIG            keep running, as a service
    cbrain-mail-guard once    CONFIG            one look
    cbrain-mail-guard try     CONFIG MAIL.eml   what it finds in a saved mail
    cbrain-mail-guard senders CONFIG            who writes here, to pick vendors from

It reads one mailbox and changes nothing in it. An account that is in the vendor book is
not reported. It cannot approve, stop or pay anything: it holds a key that reports.
When it cannot read the mailbox or the book it reports nothing, and PrivateVault holds
the payments after `silent_after_seconds`.

Give it the mailbox for vendors' mail. Never one that receives one-time codes or links
that set a new password.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import signal
import sys
import threading
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from cbrain.adapters.privatevault import PrivateVaultAdapterError
from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport
from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.desk.wording import visible
from cbrain.guards.codes import CAME, SENDER
from cbrain.guards.mail import read
from cbrain.guards.mailbox import Mailbox, MailboxError
from cbrain.guards.senders import Senders
from cbrain.payments.accounts import PaymentDataError
from cbrain.payments.book import BookClient

MOST_AT_ONCE = 100  # findings in one report


@dataclass(frozen=True, slots=True)
class MailGuard:
    mailbox: Mailbox
    senders: Senders
    books: Sequence[BookClient]
    privatevault: PrivateVaultHttpTransport
    every_seconds: int

    def look(self) -> int:
        """Read what is new, and report it. The report also says: I have looked. So it
        goes out only after everything was read, and an error sends none."""
        known = self.known()
        found: dict[tuple[str, str], str] = {}
        last = None
        for mail in self.mailbox.new():
            for code, number in self.findings(mail.content, known, f"mail {mail.uid}"):
                found.setdefault((code, number), _digest(mail.content))
            if not mail.whole:
                print(f"mail {mail.uid}: NOT READ TO ITS END", flush=True)
            last = mail
        listed = [
            {"code": code, "about": [number], "source_digest": digest}
            for (code, number), digest in found.items()
        ]
        for start in range(0, max(1, len(listed)), MOST_AT_ONCE):
            part = {"findings": listed[start : start + MOST_AT_ONCE]}
            answer = self.privatevault.post_json("/v1/guards/findings", part)
            if answer.status_code != 202:
                detail = answer.body.get("detail", answer.status_code)
                raise PaymentDataError(f"PrivateVault refused the report: {detail}")
        if last is not None:
            self.mailbox.done(last)
        return len(listed)

    def known(self) -> frozenset[str]:
        """Of all firms: a finding is about the number, whoever wants to pay to it."""
        return frozenset(
            _same(account.number)
            for book in self.books
            for vendor in book.vendors()
            for account in vendor.accounts
        )

    def findings(
        self, content: bytes, known: frozenset[str], where: str
    ) -> list[tuple[str, str]]:
        try:
            mail = read(content)
            forged = self.senders.not_the_vendor(mail.message)
        except Exception as exc:  # built to break this, or a fault of ours
            print(f"{where}: NOT READ, {type(exc).__name__}", flush=True)
            return []
        for kind in sorted(set(mail.unread)):
            print(f"{where}: not looked into: {visible(kind[:60])}", flush=True)
        numbers = sorted(n for n in mail.numbers if _same(n) not in known)
        if numbers:
            ends = ", ".join(f"...{number[-4:]}" for number in numbers)
            sender = ", NOT SENT BY THE VENDOR" if forged else ""
            print(f"{where}: not in the vendor book: {ends}{sender}", flush=True)
        codes = (CAME, SENDER) if forged else (CAME,)
        return [(code, number) for number in numbers for code in codes]


def load(raw: object) -> MailGuard:
    config = strict.object_of(
        raw,
        "mail guard",
        needed=("mailbox", "vendor_senders", "book", "privatevault"),
        optional=("every_seconds",),
    )
    if find_spec("pypdf") is None:
        raise ConfigurationError("pypdf is missing: uv sync --extra mail")
    box = strict.object_of(
        config["mailbox"],
        "mailbox",
        needed=("host", "port", "user", "password_environment_variable", "folder")
        + ("state", "first_days"),
        optional=("ca", "writes_checks_as"),
    )
    book = strict.object_of(
        config["book"],
        "book",
        needed=("address", "firms", "token_environment_variable"),
        optional=("ca",),
    )
    vault = strict.object_of(
        config["privatevault"],
        "privatevault",
        needed=("address", "key_environment_variable"),
        optional=("ca",),
    )
    days, every = box["first_days"], config.get("every_seconds", 60)
    if type(days) is not int or not 1 <= days <= 366:
        raise ConfigurationError("first_days must be from 1 to 366")
    if type(every) is not int or not 10 <= every <= 3600:
        raise ConfigurationError("every_seconds must be from 10 to 3600")
    key = _secret(vault, "key_environment_variable")
    vendors = strict.json_file(strict.path(config, "vendor_senders"))
    if not isinstance(vendors, dict):
        raise ConfigurationError("vendor_senders names vendors, each with a list")
    addresses = {name: sorted(strict.texts(vendors, name)) for name in vendors}
    own = strict.text(box, "writes_checks_as") if "writes_checks_as" in box else None
    return MailGuard(
        mailbox=Mailbox(
            host=strict.text(box, "host"),
            port=strict.port(box),
            user=strict.text(box, "user"),
            password=_secret(box, "password_environment_variable"),
            folder=strict.text(box, "folder"),
            state=Path(strict.path(box, "state")),
            days=days,
            ca_file=strict.path(box, "ca") if "ca" in box else None,
        ),
        senders=Senders(addresses, own),
        books=[
            BookClient(
                strict.text(book, "address"),
                firm=firm,
                token=_secret(book, "token_environment_variable"),
                ca_file=strict.path(book, "ca") if "ca" in book else None,
            )
            for firm in sorted(strict.texts(book, "firms"))
        ],
        privatevault=PrivateVaultHttpTransport(
            base_url=strict.text(vault, "address"),
            headers_provider=lambda: {"X-API-Key": key},
            allow_insecure_localhost=True,
            ca_file=strict.path(vault, "ca") if "ca" in vault else None,
        ),
        every_seconds=every,
    )


def _secret(raw: Mapping[str, Any], key: str) -> str:
    name = strict.text(raw, key)
    if not (value := os.environ.get(name)):
        raise ConfigurationError(f"{name} is not set")
    return value


def _same(number: str) -> str:
    return number.lstrip("0") or "0"


def _digest(content: bytes) -> str:
    return f"sha256:{hashlib.sha256(content).hexdigest()}"


def run(guard: MailGuard, stop: threading.Event) -> int:
    told = ""
    while True:
        try:
            guard.look()
            said = "looking"
        except (MailboxError, PaymentDataError, PrivateVaultAdapterError) as exc:
            said = f"NOT LOOKING: {exc}"
        if said != told:
            print(said, flush=True)
            told = said
        if stop.wait(guard.every_seconds):
            return 0


def senders(guard: MailGuard) -> int:
    """For `vendor_senders`. Who is a vendor is for a person to say."""
    seen: Counter[str] = Counter()
    for mail in guard.mailbox.recent():
        try:
            message = read(mail.content).message
            seen[" ".join(str(message.get("From", "")).split())[:200]] += 1
        except Exception:
            continue
    for sender, count in seen.most_common():
        print(f"{count:6}  {visible(sender)}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cbrain-mail-guard",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "once", "try", "senders"):
        command = commands.add_parser(name)
        command.add_argument("config")
        if name == "try":
            command.add_argument("mail")
    args = parser.parse_args(argv)
    try:
        guard = load(strict.json_file(args.config))
        if args.command == "senders":
            return senders(guard)
        if args.command == "try":
            content = Path(args.mail).read_bytes()
            found = guard.findings(content, guard.known(), Path(args.mail).name)
            print(f"{len(found)} to report. Nothing was reported.")
            return 0
        if args.command == "once":
            print(f"looked, and reported {guard.look()}")
            return 0
        stop = threading.Event()
        for ending in (signal.SIGTERM, signal.SIGINT):
            signal.signal(ending, lambda *_: stop.set())
        return run(guard, stop)
    except (
        ConfigurationError,
        MailboxError,
        PaymentDataError,
        PrivateVaultAdapterError,
        OSError,
    ) as exc:
        print(f"cbrain-mail-guard: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
