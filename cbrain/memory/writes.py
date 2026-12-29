"""Write to an agent's memory, and ask at the desk where PrivateVault wants a person.

PrivateVault keeps the texts, says who owns which, and compares the old text before it
looks at a signature (its ADR 0079). This only carries: the write to PrivateVault, the
question to the desk, and the signed answer back with the same write.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import import_module
from typing import Any

from cbrain.adapters.privatevault import (
    DecisionBinding,
    HttpJsonResponse,
    JsonTransport,
    PrivateVaultAdapterError,
    PrivateVaultDecision,
    PrivateVaultDecisionClient,
    PrivateVaultVerdict,
)
from cbrain.contracts import ActionIntent, ExecutionStatus, GovernedExecution
from cbrain.desk.wording import memory_change
from cbrain.execution.approval import (
    MEMORY_WRITE,
    ApprovalError,
    QuestionState,
    SqliteApprovals,
)

MEMORY_READ = "channel.read"
SAID = "PrivateVault said:"
MOST_OPEN = 10  # questions about memory at once: a person has to read each of them


class MemoryRefusedError(ApprovalError):
    """PrivateVault does not take this, and no signature would change that."""


@dataclass(frozen=True, slots=True)
class Written:
    """`request_id` is None where nobody had to be asked."""

    state: QuestionState
    request_id: str | None = None


class AgentMemory:
    """One agent's memory in one channel."""

    def __init__(
        self,
        privatevault: JsonTransport,
        approvals: SqliteApprovals,
        *,
        organisation_id: str,
        agent_id: str,
        channel: str,
    ) -> None:
        self.privatevault, self.approvals = privatevault, approvals
        self.organisation_id, self.agent_id = organisation_id, agent_id
        self.channel = channel
        self._decisions = PrivateVaultDecisionClient(privatevault)
        # The agent asks while a yes is handed in: that is one process, two threads.
        self._one_by_one = threading.Lock()

    # ------------------------------------------------------------------ reading

    def read(self, entry: str) -> str | None:
        text: str | None = self._read({"entry": entry})["text"]
        return text

    def names(self, prefix: str = "") -> list[str]:
        return [str(one["entry"]) for one in self._read({"list": prefix})["entries"]]

    def _read(self, query: Mapping[str, Any]) -> dict[str, Any]:
        intent = self._intent(
            f"read-{uuid.uuid4().hex}", MEMORY_READ, {"query": dict(query)}
        )
        answer = self.privatevault.post_json(
            "/v1/decide", intent.privatevault_decide_payload()
        )
        memory = answer.body.get("memory")
        if answer.status_code != 200 or not isinstance(memory, Mapping):
            raise MemoryRefusedError(f"{SAID} {_reason(answer)}")
        return dict(memory)

    # ------------------------------------------------------------------ writing

    def write(
        self, entry: str, text: str | None, *, was: str | None, again: bool = False
    ) -> Written:
        """`was` is the text that whoever writes has read, None for nothing. Called
        again with the same, it says where that write stands. After a no it stays a no,
        unless `again`."""
        body = import_module("agent_dna.messages").normalized_body(
            {"entry": entry, "text": text, "was": was}
        )
        with self._one_by_one:
            return self._write(body, again)

    def _write(self, body: Mapping[str, Any], again: bool) -> Written:
        what = json.dumps([self.agent_id, self.channel, body], sort_keys=True)
        request_id, state = self.approvals.number_for("memory", what, again=again)
        # RUNNING: a process ended on the way. PrivateVault knows what is there.
        if state is not None and state is not QuestionState.RUNNING:
            return Written(state, request_id)
        if self.read(body["entry"]) == body["text"]:
            return Written(QuestionState.DONE)
        intent = self._intent(request_id, MEMORY_WRITE, {"body": body})
        binding = self._binding(intent)
        decision = self._decisions.decide(intent, binding=binding)
        if decision.verdict is PrivateVaultVerdict.ALLOW:
            return Written(QuestionState.DONE)
        if decision.verdict is PrivateVaultVerdict.BLOCK:
            raise MemoryRefusedError(f"{SAID} {decision.reason}")
        self._not_too_many(body["entry"])
        self.approvals.ask(intent, binding, decision)
        return Written(QuestionState.WAITING, request_id)

    def _not_too_many(self, entry: str) -> None:
        """Nobody can give good answers to many questions, or to two about one entry."""
        others = [
            question.intent.arguments
            for question in self.approvals.questions(QuestionState.WAITING)
            if memory_change(question.execution_action)  # and not a held message
        ]
        same = [one for one in others if one.get("channel") == self.channel]
        if any(one["body"]["entry"] == entry for one in same):
            raise MemoryRefusedError(
                f"another change of {entry!r} waits for a person already"
            )
        if len(others) >= MOST_OPEN:
            raise MemoryRefusedError(f"{len(others)} changes wait for a person already")

    def hand_in(self, request_id: str) -> QuestionState:
        """After the yes: the same write once more, with the signature."""
        with self._one_by_one:
            return self._hand_in(request_id)

    def _hand_in(self, request_id: str) -> QuestionState:
        intent = self.approvals.question(request_id).intent
        binding = self._binding(intent)
        approval = self.approvals.take(intent, binding)
        if approval is None:
            return QuestionState.WAITING
        try:
            decision = self._decisions.decide(
                intent, binding=binding, approval=approval
            )
            if decision.verdict is PrivateVaultVerdict.REQUIRE_APPROVAL:
                # Not good enough, or a guard has spoken since. The person reads why.
                self.approvals.ask(intent, binding, decision)
            else:
                self._settle(intent, *self._outcome(intent, decision))
        except PrivateVaultAdapterError as exc:
            # The same yes can be handed in once more. PrivateVault writes only over
            # the old text, so it is written once.
            self._settle(intent, ExecutionStatus.CONTROL_FAILURE, str(exc))
        return self.approvals.question(request_id).state

    def _outcome(
        self, intent: ActionIntent, decision: PrivateVaultDecision
    ) -> tuple[ExecutionStatus, str]:
        if decision.verdict is PrivateVaultVerdict.ALLOW:
            return ExecutionStatus.EXECUTED, "written"
        body = intent.arguments["body"]
        try:
            there = self.read(body["entry"]) == body["text"]
        except MemoryRefusedError:
            there = False
        if there:  # the answer to the first try got lost, and the write did not
            return ExecutionStatus.EXECUTED, "it is there already"
        return ExecutionStatus.BLOCKED, f"{SAID} {decision.reason}"

    def hand_in_all(self) -> list[QuestionState]:
        """Every yes for this agent's memory. Call it again and again."""
        states, wrong = [], None
        for question in self.approvals.questions(QuestionState.APPROVED):
            intent = question.intent
            if (intent.capability, intent.agent_id) != (MEMORY_WRITE, self.agent_id):
                continue
            if intent.arguments.get("channel") != self.channel:
                continue
            try:
                states.append(self.hand_in(intent.request_id))
            except ApprovalError as exc:  # the next one does not wait for this one
                wrong = exc
        if wrong is not None:
            raise wrong
        return states

    def _settle(
        self, intent: ActionIntent, status: ExecutionStatus, reason: str
    ) -> None:
        self.approvals.settle(
            intent,
            GovernedExecution(
                status=status,
                request_id=intent.request_id,
                tool_executed=status is ExecutionStatus.EXECUTED,
                reason=reason,
            ),
        )

    # -------------------------------------------------------------------- parts

    def _intent(
        self, request_id: str, capability: str, arguments: Mapping[str, Any]
    ) -> ActionIntent:
        return ActionIntent.capture(
            request_id=request_id,
            idempotency_key=request_id,
            agent_id=self.agent_id,
            framework="cbrain",
            tool_name=capability,
            capability=capability,
            arguments={"channel": self.channel, **arguments},
            context={"execution_id": request_id},
        )

    def _binding(self, intent: ActionIntent) -> DecisionBinding:
        return DecisionBinding.capture(
            intent,
            execution_action={
                "subject_principal": f"{self.agent_id}@{self.organisation_id}",
                "subject_key_id": self.agent_id,
                "action": MEMORY_WRITE,
                "resource": f"{self.channel}/{intent.arguments['body']['entry']}",
                "parameters": intent.arguments,
            },
            dispatch={
                "adapter": "cbrain",
                "transport": "https",
                "operation": "POST /v1/decide",
                "destination": "privatevault",
                "wire_content_type": "application/json",
                "serialization": "pv-json-parameters/0.1",
            },
        )


def _reason(answer: HttpJsonResponse) -> str:
    return str(answer.body.get("reason") or answer.body.get("detail") or "no reason")


__all__ = ["SAID", "AgentMemory", "MemoryRefusedError", "Written"]
