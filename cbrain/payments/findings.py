"""What the check has seen, and how often it disturbed somebody for nothing.

For the first weeks at a new company: it looks, stops nothing, and this says whether
its alarms are worth stopping for.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from cbrain.execution.approval import ApprovalError, QuestionState, SqliteApprovals
from cbrain.payments.check import Finding, Result

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS runs (
        id INTEGER PRIMARY KEY,
        at REAL NOT NULL,
        firm TEXT NOT NULL,
        plant TEXT NOT NULL,
        source TEXT NOT NULL,
        digest TEXT NOT NULL,
        payments INTEGER NOT NULL,
        paise INTEGER NOT NULL,
        outcome TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS alarms (
        run INTEGER NOT NULL REFERENCES runs,
        finding TEXT NOT NULL,
        account TEXT NOT NULL,
        place TEXT NOT NULL,
        request_id TEXT
    )""",
)
CLEAN, STOP, UNREADABLE = "CLEAN", "STOP", "UNREADABLE"
_YES = {QuestionState.DONE, QuestionState.APPROVED, QuestionState.RUNNING}


@dataclass(frozen=True, slots=True)
class Report:
    files: int
    unreadable: int
    payments: int
    paise: int
    alarms: int  # about an account, each account once
    right: int  # somebody said yes: the alarm was for nothing
    wrong: int  # somebody said no
    open: int
    twice: int


class Findings:
    def __init__(
        self, path: str | Path, *, clock: Callable[[], float] = time.time
    ) -> None:
        self._path, self._clock = Path(path), clock
        self._path.touch(mode=0o600)
        with self._change() as db:
            for statement in _SCHEMA:
                db.execute(statement)

    def keep(
        self,
        *,
        firm: str,
        plant: str,
        source: str,
        digest: str,
        outcome: str,
        results: Sequence[tuple[Result, str | None]] = (),
    ) -> None:
        """One run. `results` has the number of the question for each, if it was put."""
        with self._change() as db:
            paise = sum(result.claim.paise or 0 for result, _ in results)
            run = db.execute(
                "INSERT INTO runs VALUES (NULL,?,?,?,?,?,?,?,?)",
                (
                    self._clock(),
                    firm,
                    plant,
                    source,
                    digest,
                    sum(result.claim.paise is not None for result, _ in results),
                    paise,
                    outcome,
                ),
            ).lastrowid
            db.executemany(
                "INSERT INTO alarms VALUES (?,?,?,?,?)",
                [
                    (
                        run,
                        result.finding.value,
                        str(result.claim.account),
                        result.claim.where,
                        request_id,
                    )
                    for result, request_id in results
                    if result.stops
                ],
            )

    def report(self, firm: str, days: int, approvals: SqliteApprovals) -> Report:
        since = self._clock() - days * 86400
        with self._change() as db:
            # The same file checked again is one file: its last run counts.
            runs = db.execute(
                "SELECT MAX(id) AS id, payments, paise, outcome FROM runs"
                " WHERE firm=? AND at>=? GROUP BY digest",
                (firm, since),
            ).fetchall()
            alarms = db.execute(
                "SELECT finding, account, place, digest, request_id FROM alarms"
                " JOIN runs ON run=id WHERE firm=? AND at>=? ORDER BY id",
                (firm, since),
            ).fetchall()
        twice = {(a["digest"], a["place"]) for a in alarms if a["finding"] == "TWICE"}
        # Each account once, with the last question about it.
        asked = {
            a["account"]: a["request_id"]
            for a in alarms
            if a["finding"] != Finding.TWICE.value
        }
        answers = [_answer(approvals, request_id) for request_id in asked.values()]
        return Report(
            files=len(runs),
            unreadable=sum(run["outcome"] == UNREADABLE for run in runs),
            payments=sum(run["payments"] for run in runs),
            paise=sum(run["paise"] for run in runs),
            alarms=len(asked),
            right=answers.count("right"),
            wrong=answers.count("wrong"),
            open=answers.count("open"),
            twice=len(twice),
        )

    @contextmanager
    def _change(self) -> Iterator[sqlite3.Connection]:
        with closing(
            sqlite3.connect(self._path, isolation_level=None, timeout=5.0)
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")


def _answer(approvals: SqliteApprovals, request_id: str | None) -> str:
    if request_id is None:
        return "open"
    try:
        state = approvals.question(request_id).state
    except ApprovalError:
        return "open"
    if state in _YES:
        return "right"
    return "wrong" if state is QuestionState.REFUSED else "open"


__all__ = ["CLEAN", "STOP", "UNREADABLE", "Findings", "Report"]
