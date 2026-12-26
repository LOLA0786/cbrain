"""A person's approval, from the question to the one action it allows.

PrivateVault answers that a person must approve. The gateway puts the exact action
down here, and nothing happens. The person signs it somewhere else, with a key that
never comes here. When the signed approval is in, the same action is executed again,
and PrivateVault says whether the approval is good. Nothing in this module does.

An action gets one approval and runs at most once with it. When it is not known
whether it ran, it is never asked for, and never run, again.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from cbrain.adapters.privatevault import DecisionBinding, PrivateVaultDecision
from cbrain.contracts import ActionIntent, ExecutionStatus, GovernedExecution
from cbrain.runtime import GovernedRuntime


class ApprovalError(RuntimeError):
    """This approval cannot be asked for, given or used."""


class QuestionState(StrEnum):
    WAITING = "WAITING"  # for the person
    APPROVED = "APPROVED"  # signed, and not used yet
    RUNNING = "RUNNING"  # handed to the gateway; stays so if the process dies
    DONE = "DONE"
    REFUSED = "REFUSED"  # by the person or by PrivateVault
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"  # it may have run


@dataclass(frozen=True, slots=True)
class Question:
    """What the person is asked. `execution_action` is what gets signed. `reason`
    says why it is asked, and later how it went."""

    intent: ActionIntent
    execution_action: Mapping[str, Any]
    reason: str
    state: QuestionState
    asked_at: float
    expires_at: float


class Approvals(Protocol):
    """What the gateway needs."""

    def take(
        self, action: ActionIntent, binding: DecisionBinding
    ) -> Mapping[str, Any] | None:
        """The signed approval for exactly this action, handed out once."""

    def ask(
        self,
        action: ActionIntent,
        binding: DecisionBinding,
        decision: PrivateVaultDecision,
    ) -> None:
        """Put the question to the person."""

    def settle(self, action: ActionIntent, result: GovernedExecution) -> None:
        """Say how the action went that `take` handed out the approval for."""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS approval_questions (
    request_id TEXT PRIMARY KEY,
    digest TEXT NOT NULL,
    intent TEXT NOT NULL,
    execution_action TEXT NOT NULL,
    reason TEXT NOT NULL,
    state TEXT NOT NULL,
    approval TEXT,
    asked_at REAL NOT NULL,
    expires_at REAL NOT NULL
)
"""
_APPROVAL_FIELDS = {"request", "artifact", "approver_authority_receipt"}
_ANSWERS = {"APPROVE": QuestionState.APPROVED, "DENY": QuestionState.REFUSED}
_AFTER = {
    ExecutionStatus.EXECUTED: QuestionState.DONE,
    ExecutionStatus.INDETERMINATE: QuestionState.UNKNOWN,
    ExecutionStatus.BLOCKED: QuestionState.REFUSED,
    # Proven not to have run. The approval may still be good, and PrivateVault
    # knows whether it is.
    ExecutionStatus.CONTROL_FAILURE: QuestionState.APPROVED,
}


class SqliteApprovals:
    """The questions of one organisation, in one file. It holds the arguments of
    the actions, so only its owner can read it."""

    def __init__(
        self,
        path: str | Path,
        *,
        ttl_seconds: float,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._path, self._ttl, self._clock = Path(path), ttl_seconds, clock
        self._path.touch(mode=0o600)
        with self._change() as db:
            db.execute(_SCHEMA)

    # ------------------------------------------------------- for the gateway

    def take(
        self, action: ActionIntent, binding: DecisionBinding
    ) -> Mapping[str, Any] | None:
        with self._change() as db:
            row = self._row(db, action.request_id)
            if row is None:
                return None
            self._require_same(row, binding)
            state = QuestionState(row["state"])
            if state is QuestionState.WAITING:
                return None
            if state is not QuestionState.APPROVED:
                raise ApprovalError(f"the question is {state.value}")
            db.execute(
                "UPDATE approval_questions SET state=? WHERE request_id=?",
                (QuestionState.RUNNING.value, action.request_id),
            )
            approval: Mapping[str, Any] = json.loads(row["approval"])
            return approval

    def ask(
        self,
        action: ActionIntent,
        binding: DecisionBinding,
        decision: PrivateVaultDecision,
    ) -> None:
        now = self._clock()
        with self._change() as db:
            row = self._row(db, action.request_id)
            if row is None:
                db.execute(
                    "INSERT INTO approval_questions VALUES (?,?,?,?,?,?,NULL,?,?)",
                    (
                        action.request_id,
                        _digest(binding),
                        _intent_json(action),
                        json.dumps(binding.execution_action),
                        decision.reason,
                        QuestionState.WAITING.value,
                        now,
                        now + self._ttl,
                    ),
                )
                return
            self._require_same(row, binding)
            if row["state"] == QuestionState.RUNNING:
                # PrivateVault did not take the approval. Its reason says why.
                db.execute(
                    "UPDATE approval_questions SET state=?, reason=?,"
                    " asked_at=?, expires_at=? WHERE request_id=?",
                    (
                        QuestionState.WAITING.value,
                        decision.reason,
                        now,
                        now + self._ttl,
                        action.request_id,
                    ),
                )
            elif row["state"] != QuestionState.WAITING:
                raise ApprovalError(f"the question is {row['state']}")

    def settle(self, action: ActionIntent, result: GovernedExecution) -> None:
        after = _AFTER.get(result.status)
        if after is None:
            return  # REVIEW_REQUIRED: `ask` has put the question again
        with self._change() as db:
            row = self._row(db, action.request_id)
            if row is not None and row["state"] == QuestionState.RUNNING:
                db.execute(
                    "UPDATE approval_questions SET state=?, reason=?"
                    " WHERE request_id=?",
                    (after.value, result.reason, action.request_id),
                )

    # -------------------------------------------------------- for the person

    def questions(self, state: QuestionState) -> list[Question]:
        with self._change() as db:
            self._expire(db)
            rows = db.execute(
                "SELECT * FROM approval_questions WHERE state=? ORDER BY asked_at",
                (state.value,),
            ).fetchall()
        return [_question(row) for row in rows]

    def question(self, request_id: str) -> Question:
        with self._change() as db:
            row = self._row(db, request_id)
        if row is None:
            raise ApprovalError("there is no such question")
        return _question(row)

    def answer(self, request_id: str, approval: Mapping[str, Any]) -> QuestionState:
        """Put in what the person signed. This checks that it answers this question.
        Whether a yes is really theirs is for PrivateVault to say. A no is taken as
        it is: it can only stop the action."""
        try:
            request, artifact = approval["request"], approval["artifact"]
            signed, action = request["request_id"], request["action"]
            state = _ANSWERS[artifact["decision"]]
        except (KeyError, TypeError) as exc:
            raise ApprovalError("this is not a signed approval") from exc
        if set(approval) != _APPROVAL_FIELDS:
            raise ApprovalError("this is not a signed approval")
        with self._change() as db:
            row = self._row(db, request_id)
            if row is None:
                raise ApprovalError("there is no such question")
            if row["state"] != QuestionState.WAITING:
                raise ApprovalError(f"the question is {row['state']}")
            if signed != request_id or action != json.loads(row["execution_action"]):
                raise ApprovalError("this was signed for another action")
            db.execute(
                "UPDATE approval_questions SET state=?, approval=? WHERE request_id=?",
                (state.value, json.dumps(approval), request_id),
            )
        return state

    # --------------------------------------------------------------- the file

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

    def _row(self, db: sqlite3.Connection, request_id: str) -> sqlite3.Row | None:
        self._expire(db)
        row: sqlite3.Row | None = db.execute(
            "SELECT * FROM approval_questions WHERE request_id=?", (request_id,)
        ).fetchone()
        return row

    def _expire(self, db: sqlite3.Connection) -> None:
        db.execute(
            "UPDATE approval_questions SET state=? WHERE state IN (?,?)"
            " AND expires_at<=?",
            (
                QuestionState.EXPIRED.value,
                QuestionState.WAITING.value,
                QuestionState.APPROVED.value,
                self._clock(),
            ),
        )

    @staticmethod
    def _require_same(row: sqlite3.Row, binding: DecisionBinding) -> None:
        if row["digest"] != _digest(binding):
            raise ApprovalError("this request_id was asked for another action")


def resume(
    runtime: GovernedRuntime, approvals: SqliteApprovals, request_id: str
) -> GovernedExecution:
    """Execute the action of an answered question, exactly as it was asked."""

    def no_local_tool(_arguments: Mapping[str, Any]) -> Any:
        raise ApprovalError("an approved action runs in the sidecar only")

    return runtime.execute(approvals.question(request_id).intent, no_local_tool)


def run_approved(
    runtime: GovernedRuntime, approvals: SqliteApprovals
) -> list[GovernedExecution]:
    """Execute every action that has its yes. Call it again and again."""
    return [
        resume(runtime, approvals, question.intent.request_id)
        for question in approvals.questions(QuestionState.APPROVED)
    ]


def _digest(binding: DecisionBinding) -> str:
    both = [binding.execution_action, binding.dispatch_context]
    return hashlib.sha256(json.dumps(both, sort_keys=True).encode()).hexdigest()


_INTENT_FIELDS = (
    "request_id",
    "idempotency_key",
    "agent_id",
    "framework",
    "tool_name",
    "capability",
    "timestamp",
    "arguments",
    "context",
    "evidence",
)


def _intent_json(action: ActionIntent) -> str:
    return json.dumps({name: getattr(action, name) for name in _INTENT_FIELDS})


def _question(row: sqlite3.Row) -> Question:
    return Question(
        intent=ActionIntent.capture(**json.loads(row["intent"])),
        execution_action=json.loads(row["execution_action"]),
        reason=row["reason"],
        state=QuestionState(row["state"]),
        asked_at=row["asked_at"],
        expires_at=row["expires_at"],
    )


__all__ = [
    "ApprovalError",
    "Approvals",
    "Question",
    "QuestionState",
    "SqliteApprovals",
    "resume",
    "run_approved",
]
