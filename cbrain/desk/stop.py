"""Stop everything, with one finger.

One person is enough to stop, and has to be: the thief does not wait. The desk writes
the signed paper down, ends every open question, and tells the vendor book, which lets
nothing pass from then on. If the book does not answer, the desk goes on telling it,
and the phone says that it is not certain yet.

To start again is a question like any other. PrivateVault says who has to sign it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from cbrain.desk.people import People, Person
from cbrain.execution.approval import SqliteApprovals
from cbrain.payments.accounts import PaymentDataError
from cbrain.payments.book import Stop, StopLine

log = logging.getLogger("cbrain.desk")


@dataclass(frozen=True, slots=True)
class Stopped:
    by: str
    at: float
    sure: bool  # the vendor book has said so


class Switch:
    def __init__(
        self, people: People, approvals: SqliteApprovals, line: StopLine
    ) -> None:
        self._people, self._approvals, self._line = people, approvals, line
        self._seen: Stop | None = None
        self._one = threading.Lock()

    def stop(self, person: Person, paper: Mapping[str, Any]) -> None:
        # In this order: once it is written down, the desk says yes to nothing, and
        # tells the book whatever happens to this process.
        self._people.keep_stop(person, paper)
        ended = self._approvals.stop_all()
        log.warning("%s stopped everything; %d questions ended", person.name, ended)

    def tell(self) -> None:
        """Tell the book what it does not know, and see how it stands."""
        with self._one:
            try:
                for stop_id, name, _ in self._people.stops_to_tell():
                    self._line.stop(stop_id, name)
                    self._people.stop_told(stop_id)
                self._seen = self._line.stopped()
            except PaymentDataError as exc:
                # While it is away it lets nothing pass either.
                log.warning("%s", exc)

    def now(self) -> Stopped | None:
        for _, name, at in self._people.stops_to_tell():
            return Stopped(name, at, sure=False)
        return Stopped(self._seen.by, self._seen.at, sure=True) if self._seen else None


__all__ = ["Stopped", "Switch"]
