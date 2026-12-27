"""End a guard's finding, by a person's signature on the phone.

PrivateVault ends one only for a signed approval of its own sentence about it. So this
asks at the desk, waits for the signature, and hands it in. It decides nothing.
"""

from __future__ import annotations

import getpass
from collections.abc import Mapping, Sequence
from datetime import datetime
from importlib import import_module
from typing import Any, Protocol

from cbrain.adapters.privatevault import (
    DecisionBinding,
    HttpJsonResponse,
    PrivateVaultAdapterError,
)
from cbrain.contracts import ActionIntent, ExecutionStatus, GovernedExecution
from cbrain.execution.approval import (
    GUARDS_CLEAR,
    ApprovalError,
    QuestionState,
    SqliteApprovals,
)

FINDINGS, CLEAR = "/v1/guards/findings", "/v1/guards/clear"
REASONS = ("wrong", "settled")
ASKED = "asked to end it"


class ClearingError(ApprovalError):
    """This cannot be asked, or PrivateVault did not take it."""


class PrivateVault(Protocol):
    def get_json(self, path: str) -> HttpJsonResponse: ...

    def post_json(self, path: str, payload: Mapping[str, Any]) -> HttpJsonResponse: ...


class Clearing:
    """`reader` is the name of the key that reads the findings, scope `guards:read`."""

    def __init__(
        self,
        privatevault: PrivateVault,
        approvals: SqliteApprovals,
        *,
        organisation_id: str,
        reader: str,
    ) -> None:
        self.privatevault, self.approvals = privatevault, approvals
        self.organisation_id, self.reader = organisation_id, reader

    def overview(self) -> dict[str, Any]:
        answer = self.privatevault.get_json(f"{FINDINGS}?limit=1000")
        if answer.status_code != 200:
            raise ClearingError(f"PrivateVault said: {_detail(answer)}")
        return dict(answer.body)

    def ask(
        self, findings: Sequence[str], because: str, *, again: bool = False
    ) -> tuple[str, QuestionState]:
        """Put the question, unless it is there. The number, and where it stands."""
        wanted = set(findings)
        if because not in REASONS or not wanted:
            raise ClearingError(f"name findings, and one of {', '.join(REASONS)}")
        listed = [
            one for one in self.overview()["findings"] if one["finding_id"] in wanted
        ]
        if missing := wanted - {one["finding_id"] for one in listed}:
            raise ClearingError(f"{sorted(missing)[0]} is not open")
        guards = {one["guard"] for one in listed}
        if len(guards) != 1:
            raise ClearingError("ask for the findings of one guard at a time")
        (guard,) = guards
        what = f"{guard} {because} {' '.join(sorted(wanted))}"
        request_id, state = self.approvals.number_for("clear", what, again=again)
        if state is not None and state is not QuestionState.RUNNING:
            return request_id, state
        action = import_module("agent_dna.guards.gate").clearing(
            guard,
            listed,
            because=because,
            reader=self.reader,
            organisation=self.organisation_id,
        )
        intent = ActionIntent.capture(
            request_id=request_id,
            idempotency_key=request_id,
            agent_id=self.reader,
            framework="cbrain",
            tool_name=GUARDS_CLEAR,
            capability=GUARDS_CLEAR,
            arguments=action["parameters"],
            context={"guard": guard},
            evidence={
                "guard": guard,
                "since": _here(min(one["first_seen"] for one in listed)),
                "held": sum(one["requests"] for one in listed),
                "checked_by": _user(),
            },
        )
        self.approvals.put(intent, self._binding(intent), reason=ASKED)
        return request_id, QuestionState.WAITING

    def hand_in(self, request_id: str) -> QuestionState:
        """After the yes. Where PrivateVault does not take it, the person is asked
        again and reads why."""
        intent = self.approvals.question(request_id).intent
        binding = self._binding(intent)
        approval = self.approvals.take(intent, binding)
        if approval is None:
            return QuestionState.WAITING
        try:
            answer = self.privatevault.post_json(
                CLEAR,
                {
                    "guard": intent.context["guard"],
                    "findings": [n for n in intent.arguments if n != "because"],
                    "because": intent.arguments["because"],
                    "approval": approval,
                },
            )
        except PrivateVaultAdapterError as exc:
            # The same yes can be handed in once more: it ends these findings once.
            return self._settle(intent, ExecutionStatus.CONTROL_FAILURE, str(exc))
        if answer.status_code == 200:
            return self._settle(intent, ExecutionStatus.EXECUTED, "ended")
        if answer.status_code == 409:  # somebody else has ended one of them
            return self._settle(intent, ExecutionStatus.BLOCKED, _detail(answer))
        if answer.status_code >= 500:
            status = ExecutionStatus.CONTROL_FAILURE
            return self._settle(intent, status, _detail(answer))
        reason = f"approval refused: {_detail(answer)}"
        self.approvals.put(intent, binding, reason=reason)
        return QuestionState.WAITING

    def _settle(
        self, intent: ActionIntent, status: ExecutionStatus, reason: str
    ) -> QuestionState:
        self.approvals.settle(
            intent,
            GovernedExecution(
                status=status,
                request_id=intent.request_id,
                tool_executed=status is ExecutionStatus.EXECUTED,
                reason=reason,
            ),
        )
        return self.approvals.question(intent.request_id).state

    def _binding(self, intent: ActionIntent) -> DecisionBinding:
        return DecisionBinding.capture(
            intent,
            execution_action={
                "subject_principal": f"{self.reader}@{self.organisation_id}",
                "subject_key_id": self.reader,
                "action": GUARDS_CLEAR,
                "resource": f"guard:{intent.context['guard']}",
                "parameters": intent.arguments,
            },
            dispatch={
                "adapter": "cbrain",
                "transport": "https",
                "operation": f"POST {CLEAR}",
                "destination": "privatevault",
                "wire_content_type": "application/json",
                "serialization": "pv-json-parameters/0.1",
            },
        )


def _detail(answer: HttpJsonResponse) -> str:
    return f"{answer.body.get('detail', answer.status_code)}"


def _here(moment: str) -> str:
    when = datetime.fromisoformat(moment).astimezone()
    return when.strftime("%d-%m-%Y %H:%M")


def _user() -> str:
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "unknown"


__all__ = ["REASONS", "Clearing", "ClearingError"]
