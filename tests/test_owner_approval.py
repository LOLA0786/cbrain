"""A person approves one action, and it runs once.

PrivateVault is the real pinned server, and the approvals are signed by the code
behind its own `pv approve`. Only the dispatch is in-process here.
"""

from __future__ import annotations

import stat
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from pinned_privatevault_server import pinned_privatevault_server
from test_execution_gateway_conformance import MemoryConsumptionStore
from test_privatevault_http_contract import (
    ARGUMENTS,
    BANK_CHANGE,
    BUYER,
    PO_AMEND,
    Harness,
    intent,
)

from cbrain import ExecutionStatus, GovernedRuntime
from cbrain.adapters.privatevault import DecisionBinding, PrivateVaultVerdict
from cbrain.execution.approval import (
    ApprovalError,
    QuestionState,
    SqliteApprovals,
    resume,
)

signer = pytest.importorskip("agent_dna.quickstart.approvals")
action_v01 = pytest.importorskip("agent_dna.action_v01")
approval_v01 = pytest.importorskip("agent_dna.approval_v01")


def sign(home, question, **changed) -> dict[str, Any]:
    """What `pv approve` signs once the person has said yes."""
    action = dict(question.execution_action) | changed
    pending = {
        "id": question.intent.request_id,
        "execution_action": action,
        "action_digest": action_v01.execution_action_digest(action),
    }
    return signer.sign_approval(home, pending)


class World:
    def __init__(self, server, home, path) -> None:
        self.harness, self.home, self.path = Harness(server), home, path
        self.now = 1_000.0
        self.approvals = self.open()
        self.ran: list[Any] = []
        self.handler_fails = False
        self.runtime = self.start()

    def open(self) -> SqliteApprovals:
        return SqliteApprovals(self.path, ttl_seconds=600, clock=lambda: self.now)

    def start(self) -> GovernedRuntime:
        gateway = self.harness.gateway(
            MemoryConsumptionStore(), self.ran, self.approvals
        )
        return GovernedRuntime(gateway)

    def tool(self, arguments) -> dict[str, str]:
        self.ran.append(arguments)
        if self.handler_fails:
            raise TimeoutError("no answer from the target")
        return {"po_id": "PO-1"}

    def run(self, action=None):
        return self.runtime.execute(action or intent(PO_AMEND), self.tool)

    def ask(self, request_id="req-po-001"):
        assert self.run(intent(PO_AMEND, request_id=request_id)).status is (
            ExecutionStatus.REVIEW_REQUIRED
        )
        return self.approvals.question(request_id)

    def state(self, request_id="req-po-001") -> QuestionState:
        return self.approvals.question(request_id).state


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(signer, "ORGANISATION", "steel.example")
    bundle = signer.init_approvers(tmp_path / "owner", "mr-sharma@steel.example")
    with pinned_privatevault_server(
        tmp_path,
        monkeypatch,
        organisation_id="steel.example",
        grants={BUYER: ()},
        blocked_capabilities=(BANK_CHANGE,),
        approvers=bundle,
    ) as server:
        yield World(server, tmp_path / "owner", tmp_path / "approvals.db")


def test_an_approved_action_runs_once_and_its_permit_names_the_approval(world):
    question = world.ask()
    assert world.approvals.questions(QuestionState.WAITING) == [question]
    assert question.execution_action["parameters"] == ARGUMENTS
    assert question.reason
    assert world.run().status is ExecutionStatus.REVIEW_REQUIRED
    assert world.ran == []

    signed = sign(world.home, question)
    assert world.approvals.answer("req-po-001", signed) is QuestionState.APPROVED
    result = world.run()

    assert result.status is ExecutionStatus.EXECUTED, result.reason
    assert world.state() is QuestionState.DONE
    path, asked = world.harness.transport.calls[-1]
    assert path == "/v1/authorize"
    assert asked["approval_artifact_digest"] == (
        approval_v01.approval_artifact_digest(signed["artifact"])
    )
    assert world.run().status is ExecutionStatus.CONTROL_FAILURE
    with pytest.raises(ApprovalError, match="DONE"):
        world.approvals.answer("req-po-001", signed)
    assert world.ran == [ARGUMENTS]


def test_the_same_approval_does_not_serve_a_second_request(world):
    first = world.ask()
    signed = sign(world.home, first)
    world.approvals.answer("req-po-001", signed)
    assert world.run().status is ExecutionStatus.EXECUTED

    second = world.ask("req-po-002")
    with pytest.raises(ApprovalError, match="another action"):
        world.approvals.answer("req-po-002", signed)
    # Even past that check, PrivateVault has it down as used.
    signed["request"]["request_id"] = "req-po-002"
    world.approvals.answer("req-po-002", signed)
    assert world.run(second.intent).status is ExecutionStatus.REVIEW_REQUIRED
    assert len(world.ran) == 1


def test_a_yes_that_is_not_the_owners_changes_nothing(world, tmp_path):
    question = world.ask()
    signer.init_approvers(tmp_path / "thief", "mr-sharma@steel.example")
    world.approvals.answer("req-po-001", sign(tmp_path / "thief", question))

    assert world.run().status is ExecutionStatus.REVIEW_REQUIRED
    asked_again = world.approvals.question("req-po-001")
    assert asked_again.state is QuestionState.WAITING
    assert "approval refused" in asked_again.reason

    world.approvals.answer("req-po-001", sign(world.home, question))
    assert world.run().status is ExecutionStatus.EXECUTED
    assert len(world.ran) == 1


def test_a_yes_signed_too_long_ago_is_asked_again(world, monkeypatch):
    question = world.ask()
    monkeypatch.setattr(signer, "APPROVAL_TTL_S", 0)
    world.approvals.answer("req-po-001", sign(world.home, question))

    assert world.run().status is ExecutionStatus.REVIEW_REQUIRED
    assert (world.state(), world.ran) == (QuestionState.WAITING, [])


def test_a_yes_to_other_arguments_is_not_taken(world):
    question = world.ask()
    more = {"parameters": ARGUMENTS | {"quantity_tonnes": 4000}}
    with pytest.raises(ApprovalError, match="another action"):
        world.approvals.answer("req-po-001", sign(world.home, question, **more))
    assert (world.state(), world.ran) == (QuestionState.WAITING, [])


def test_other_arguments_cannot_use_the_approval(world):
    world.approvals.answer("req-po-001", sign(world.home, world.ask()))
    arguments = ARGUMENTS | {"quantity_tonnes": 4000}
    sent = len(world.harness.transport.calls)
    result = world.run(intent(PO_AMEND, arguments=arguments))

    assert result.reason == "approval_unavailable:ApprovalError"
    assert len(world.harness.transport.calls) == sent
    assert (world.state(), world.ran) == (QuestionState.APPROVED, [])


def test_after_a_no_the_action_cannot_run(world):
    signed = sign(world.home, world.ask())
    signed["artifact"]["decision"] = "DENY"
    assert world.approvals.answer("req-po-001", signed) is QuestionState.REFUSED
    assert world.run().status is ExecutionStatus.CONTROL_FAILURE
    assert world.ran == []


@pytest.mark.parametrize("bad", [{}, {"artifact": None}, "yes", {"approvals": []}])
def test_what_is_not_an_approval_is_not_taken(world, bad):
    world.ask()
    with pytest.raises(ApprovalError, match="not a signed approval"):
        world.approvals.answer("req-po-001", bad)


def test_a_question_does_not_wait_for_ever(world):
    question = world.ask()
    world.now += 600
    assert world.approvals.questions(QuestionState.WAITING) == []
    with pytest.raises(ApprovalError, match="EXPIRED"):
        world.approvals.answer("req-po-001", sign(world.home, question))
    assert world.run().status is ExecutionStatus.CONTROL_FAILURE
    assert world.ran == []


def test_the_answer_outlives_a_restart_and_runs_what_was_asked(world):
    world.approvals.answer("req-po-001", sign(world.home, world.ask()))
    assert stat.S_IMODE(world.path.stat().st_mode) == 0o600
    world.approvals = world.open()

    # `resume` never runs a tool in this process. The harness has no sidecar, so
    # the action stops at the dispatch, with the approval used up by then.
    result = resume(world.start(), world.approvals, "req-po-001")
    assert result.status is ExecutionStatus.INDETERMINATE
    assert world.state() is QuestionState.UNKNOWN
    assert world.ran == []


def test_an_action_that_may_have_run_is_not_run_again(world):
    world.approvals.answer("req-po-001", sign(world.home, world.ask()))
    world.handler_fails = True
    assert world.run().status is ExecutionStatus.INDETERMINATE
    assert world.state() is QuestionState.UNKNOWN

    world.handler_fails = False
    assert world.run().status is ExecutionStatus.CONTROL_FAILURE
    assert len(world.ran) == 1


def test_a_process_that_died_half_way_does_not_run_it_again(world):
    question = world.ask()
    world.approvals.answer("req-po-001", sign(world.home, question))
    planned = world.harness.planner.plan(question.intent)
    binding = DecisionBinding.capture(
        question.intent,
        execution_action=planned.action,
        dispatch=planned.prepared.dispatch,
    )
    assert world.approvals.take(question.intent, binding)  # and dies here

    assert world.run().status is ExecutionStatus.CONTROL_FAILURE
    assert (world.state(), world.ran) == (QuestionState.RUNNING, [])


def test_a_failure_before_the_dispatch_leaves_the_approval_usable(world, monkeypatch):
    world.approvals.answer("req-po-001", sign(world.home, world.ask()))
    with monkeypatch.context() as broken:
        broken.setattr(world.harness.decisions, "decide", lambda *_, **__: 1 / 0)
        assert world.run().status is ExecutionStatus.CONTROL_FAILURE
    assert world.state() is QuestionState.APPROVED
    assert world.run().status is ExecutionStatus.EXECUTED
    assert len(world.ran) == 1


def test_only_one_of_many_at_once_runs_it(world):
    world.approvals.answer("req-po-001", sign(world.home, world.ask()))
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: world.run(), range(8)))
    assert [r.status for r in results].count(ExecutionStatus.EXECUTED) == 1
    assert len(world.ran) == 1


def test_a_yes_does_not_open_what_policy_blocks(world):
    question = world.ask()
    harness, action = world.harness, intent(BANK_CHANGE, request_id="req-bank-1")
    planned = harness.planner.plan(action)
    binding = DecisionBinding.capture(
        action, execution_action=planned.action, dispatch=planned.prepared.dispatch
    )
    signed = sign(world.home, question, **planned.action)
    decision = harness.decisions.decide(action, binding=binding, approval=signed)
    assert decision.verdict is PrivateVaultVerdict.BLOCK


def test_without_a_place_to_ask_nothing_runs(world, monkeypatch):
    monkeypatch.setattr(world.approvals, "ask", lambda *_: 1 / 0)
    result = world.run()
    assert result.status is ExecutionStatus.CONTROL_FAILURE
    assert result.reason == "approval_not_asked:ZeroDivisionError"
    assert world.ran == []


def test_which_question_counts_when_it_was_asked_more_than_once(world):
    """The last one that somebody answered, or that is open."""
    answers = world.approvals

    def number(again=False):
        return answers.number_for("req", "x", again=again)

    def answer(request_id, decision) -> None:
        question = world.ask(request_id)
        signed = sign(world.home, question)
        if decision == "DENY":
            signed["artifact"]["decision"] = "DENY"
        answers.answer(request_id, signed)

    first, nobody = number()
    assert nobody is None
    answer(first, "DENY")
    assert number() == (first, QuestionState.REFUSED)
    second, nobody = number(again=True)
    assert second != first and nobody is None
    world.ask(second)
    assert number() == number(again=True) == (second, QuestionState.WAITING)
    # Nobody answers it. The no still stands, and has to be asked about on purpose.
    world.now += 601
    assert answers.questions(QuestionState.WAITING) == []
    assert number() == (first, QuestionState.REFUSED)
    third, nobody = number(again=True)
    assert third not in (first, second) and nobody is None
    answer(third, "APPROVE")
    assert number() == number(again=True) == (third, QuestionState.APPROVED)
    assert world.run(intent(PO_AMEND, request_id=third)).tool_executed
    # Done, and wanted once more: a new question, and the old no is over.
    fourth, nobody = number()
    assert fourth not in (first, second, third) and nobody is None
