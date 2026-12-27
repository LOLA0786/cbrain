"""New mails of one folder, over IMAP and read-only.

The folder is opened with EXAMINE and mails are fetched with BODY.PEEK: nothing is
changed, not even "read". How far it came is kept in a small file, after the report.
"""

from __future__ import annotations

import imaplib
import json
import os
import re
import ssl
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MOST_BYTES = 25 * 1024 * 1024  # of one mail; what comes after is not looked at
_MONTHS = "JanFebMarAprMayJunJulAugSepOctNovDec"


class MailboxError(RuntimeError):
    """The mailbox could not be read. So nobody can say that it was looked at."""


@dataclass(frozen=True, slots=True)
class Raw:
    uid: int
    validity: int  # the mailbox numbers its mails anew when this changes
    content: bytes
    whole: bool


class Mailbox:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        user: str,
        password: str,
        folder: str,
        state: Path,
        days: int,
        ca_file: str | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._address, self._login = (host, port), (user, password)
        self._folder, self._state, self._days = folder, state, days
        self._tls = ssl.create_default_context(cafile=ca_file)
        self._clock = clock

    def new(self) -> Iterator[Raw]:
        """The mails since the last `done`. The first time, those of `days`."""
        with self._open() as (connection, validity):
            kept = self._kept()
            last = kept["last"] if kept.get("validity") == validity else None
            for uid in self._numbers(connection, last):
                yield self._fetch(connection, uid, validity)

    def recent(self) -> Iterator[Raw]:
        """The mails of `days`, whether they were looked at or not."""
        with self._open() as (connection, validity):
            for uid in self._numbers(connection, None):
                yield self._fetch(connection, uid, validity)

    def done(self, mail: Raw) -> None:
        """This one and all before it are reported."""
        new = self._state.with_suffix(".new")
        new.write_text(json.dumps({"validity": mail.validity, "last": mail.uid}))
        os.replace(new, self._state)

    # -------------------------------------------------------------------- parts

    @contextmanager
    def _open(self) -> Iterator[tuple[imaplib.IMAP4, int]]:
        try:
            connection = imaplib.IMAP4_SSL(
                *self._address, ssl_context=self._tls, timeout=30
            )
            try:
                connection.login(*self._login)
                quoted = self._folder.replace("\\", "\\\\").replace('"', '\\"')
                _ok(connection.select(f'"{quoted}"', readonly=True))
                _, found = connection.response("UIDVALIDITY")
                if not found or found[0] is None:
                    raise MailboxError("the mail server keeps no numbers")
                yield connection, int(found[0])
            finally:
                with suppress(OSError, imaplib.IMAP4.error):
                    connection.logout()
        except (OSError, imaplib.IMAP4.error, ValueError) as exc:
            # Not its words: a server may repeat what it was sent.
            raise MailboxError(f"the mailbox: {type(exc).__name__}") from exc

    def _numbers(self, connection: imaplib.IMAP4, last: int | None) -> list[int]:
        if last is None:
            day = time.gmtime(self._clock() - self._days * 86400)
            month = _MONTHS[3 * day.tm_mon - 3 : 3 * day.tm_mon]
            since = f"{day.tm_mday:02d}-{month}-{day.tm_year}"
            answer = _ok(connection.uid("SEARCH", "SINCE", since))
        else:
            answer = _ok(connection.uid("SEARCH", "UID", f"{last + 1}:*"))
        numbers = [int(uid) for line in answer if line for uid in line.split()]
        # "5:*" also names the newest one when it is below 5.
        return sorted(uid for uid in numbers if last is None or uid > last)

    def _fetch(self, connection: imaplib.IMAP4, uid: int, validity: int) -> Raw:
        wanted = f"(RFC822.SIZE BODY.PEEK[]<0.{MOST_BYTES}>)"
        answer = _ok(connection.uid("FETCH", str(uid), wanted))
        parts = [part for part in answer if isinstance(part, tuple)]
        if len(parts) != 1:  # deleted in this moment, or an answer nobody expects
            return Raw(uid, validity, b"", False)
        head, content = parts[0]
        rest = b" ".join(part for part in answer if isinstance(part, bytes))
        size = re.search(rb"RFC822\.SIZE (\d+)", head + b" " + rest)
        whole = size is not None and int(size[1]) == len(content)
        return Raw(uid, validity, content, whole)

    def _kept(self) -> dict[str, int]:
        try:
            kept = json.loads(self._state.read_text("ascii"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise MailboxError(f"{self._state} is not readable") from exc
        if not isinstance(kept, dict):
            raise MailboxError(f"{self._state} is not readable")
        return kept


def _ok(answer: tuple[str, list[Any]]) -> list[Any]:
    if answer[0] != "OK":
        raise MailboxError("the mail server refused")
    return answer[1]


__all__ = ["Mailbox", "MailboxError", "Raw"]
