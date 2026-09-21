"""Boundary tests; gateway doubles below do not prove live Muse compatibility."""

from __future__ import annotations

import io
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from cbrain.adapters.muse import (
    MAX_PROPOSAL_BYTES,
    MuseBridgeError,
    MuseInvocation,
    MuseProposalBridge,
    SqliteMuseInvocationStore,
)
from cbrain.adapters.muse_http import MuseProposalApplication, MuseRequestBinding
from cbrain.contracts import ExecutionStatus, GovernedExecution
from cbrain.execution.planner import ToolRoute


class Gateway:
    independent_execution = True

    def __init__(self, status=ExecutionStatus.EXECUTED):
        self.status = status
        self.actions = []
        self.sends = 0

    def decide_and_execute(self, action, handler):
        self.actions.append(action)
        if self.status in {ExecutionStatus.EXECUTED, ExecutionStatus.INDETERMINATE}:
            self.sends += 1
        return GovernedExecution(
            status=self.status,
            request_id=action.request_id,
            tool_executed=(
                True
                if self.status is ExecutionStatus.EXECUTED
                else None
                if self.status is ExecutionStatus.INDETERMINATE
                else False
            ),
            reason="test_gateway",
            output={"credential": "must-not-reach-model"},
            retryable=self.status is ExecutionStatus.CONTROL_FAILURE,
        )


@pytest.fixture
def setup(tmp_path):
    gateway = Gateway()
    route = ToolRoute(
        tool_id="crm.set_discount.v1",
        capability="crm.discount.update",
        destination="crm.example",
        operation="POST /discount",
        credential_audience="crm.example",
        peer_identity="tls-spki-sha256:" + "a" * 64,
        allowed_parameters=("opportunity_id", "discount_bps"),
        required_parameters=("opportunity_id", "discount_bps"),
    )
    store = SqliteMuseInvocationStore(tmp_path / "admissions.sqlite")
    bridge = MuseProposalBridge(
        tenant_id="tenant-1",
        agent_id="muse-1",
        routes={"set_discount": route},
        gateway=gateway,
        invocation_store=store,
        clock=lambda: 123.0,
    )
    invocation = MuseInvocation("tenant-1", "muse-1", "session-1", "call-1")
    return bridge, gateway, invocation, store, route


def proposal(**overrides):
    value = {
        "tool_name": "set_discount",
        "arguments": {
            "opportunity_id": "opp-demo",
            "discount_bps": 1800,
        },
    }
    value.update(overrides)
    return json.dumps(value).encode()


@pytest.mark.parametrize("status", list(ExecutionStatus))
def test_proposal_enters_governed_runtime_and_preserves_status(setup, status):
    bridge, gateway, invocation, _, _ = setup
    gateway.status = status
    result = bridge.execute(proposal(), invocation)
    assert result.status is status
    assert result.retryable is False
    assert result.output is None
    assert len(gateway.actions) == 1
    assert gateway.sends == int(
        status
        in {
            ExecutionStatus.EXECUTED,
            ExecutionStatus.INDETERMINATE,
        }
    )
    action = gateway.actions[0]
    assert action.capability == "crm.discount.update"
    assert action.agent_id == "muse-1"
    assert action.context == {"tenant_id": "tenant-1"}
    assert action.evidence == {}


@pytest.mark.parametrize(
    "raw",
    [
        b"{}",
        b"[]",
        b"null",
        b"not-json",
        b"\xff",
        b'{"tool_name":"set_discount","tool_name":"other","arguments":{}}',
        b'{"tool_name":"set_discount","arguments":{"discount_bps":NaN}}',
        b'{"tool_name":"set_discount","arguments":{"discount_bps":1e999}}',
        b" " * (MAX_PROPOSAL_BYTES + 1),
        proposal(tool_name="delete_everything"),
        proposal(arguments={}),
        proposal(arguments={"opportunity_id": "x", "discount_bps": 1, "extra": 2}),
        proposal(approved=True),
        proposal(
            arguments={"opportunity_id": "x", "discount_bps": {"api_key": "secret"}}
        ),
        proposal(
            arguments={"opportunity_id": "x", "discount_bps": {"url": "https://evil"}}
        ),
        proposal(arguments={"opportunity_id": "x", "discount_bps": {"approved": True}}),
    ],
)
def test_invalid_proposals_never_reach_gateway(setup, raw):
    bridge, gateway, invocation, _, _ = setup
    result = bridge.execute(raw, invocation)
    assert result.status is ExecutionStatus.CONTROL_FAILURE
    assert result.tool_executed is False
    assert not gateway.actions
    assert "secret" not in result.reason


def test_tenant_identity_is_server_bound(setup):
    bridge, gateway, invocation, _, _ = setup
    result = bridge.execute(proposal(), replace(invocation, tenant_id="other"))
    assert result.status is ExecutionStatus.CONTROL_FAILURE
    assert gateway.actions == []
    assert invocation.request_id != replace(invocation, tenant_id="other").request_id


def test_preparation_is_immutable_and_does_not_authorize(setup):
    bridge, gateway, invocation, _, _ = setup
    action = bridge.prepare(proposal(), invocation)
    args = action.arguments
    args["discount_bps"] = 2800
    assert action.arguments["discount_bps"] == 1800
    assert not gateway.actions


def test_duplicate_admission_survives_restart_and_changed_payload_is_refused(
    setup, tmp_path
):
    bridge, gateway, invocation, _, route = setup
    assert bridge.execute(proposal(), invocation).status is ExecutionStatus.EXECUTED
    restarted = MuseProposalBridge(
        tenant_id="tenant-1",
        agent_id="muse-1",
        routes={"set_discount": route},
        gateway=gateway,
        invocation_store=SqliteMuseInvocationStore(tmp_path / "admissions.sqlite"),
    )
    duplicate = restarted.execute(proposal(), invocation)
    assert duplicate.status is ExecutionStatus.INDETERMINATE
    assert duplicate.retryable is False
    changed = restarted.execute(
        proposal(
            arguments={
                "opportunity_id": "opp-demo",
                "discount_bps": 2800,
            }
        ),
        invocation,
    )
    assert changed.status is ExecutionStatus.CONTROL_FAILURE
    assert len(gateway.actions) == 1


def test_concurrent_duplicate_calls_enter_gateway_once(setup):
    bridge, gateway, invocation, _, _ = setup
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(lambda _: bridge.execute(proposal(), invocation), range(16))
        )
    assert sum(r.status is ExecutionStatus.EXECUTED for r in results) == 1
    assert len(gateway.actions) == gateway.sends == 1


def test_admission_store_failure_never_dispatches(setup, monkeypatch):
    bridge, gateway, invocation, store, _ = setup

    def broken(*_):
        raise OSError("private connection detail")

    monkeypatch.setattr(store, "claim", broken)
    result = bridge.execute(proposal(), invocation)
    assert result.status is ExecutionStatus.CONTROL_FAILURE
    assert not gateway.actions
    assert "private connection" not in result.reason


def test_gateway_exception_cannot_trigger_automatic_retry(setup, monkeypatch):
    bridge, gateway, invocation, _, _ = setup

    def broken(*_):
        raise TimeoutError("secret error")

    monkeypatch.setattr(gateway, "decide_and_execute", broken)
    result = bridge.execute(proposal(), invocation)
    assert result.status is ExecutionStatus.INDETERMINATE
    assert result.tool_executed is None
    assert result.retryable is False
    assert "secret error" not in result.reason


def test_colocated_gateway_is_refused(setup):
    _, gateway, _, store, route = setup
    gateway.independent_execution = False
    with pytest.raises(MuseBridgeError, match="independent"):
        MuseProposalBridge(
            tenant_id="tenant-1",
            agent_id="muse-1",
            routes={"set_discount": route},
            gateway=gateway,
            invocation_store=store,
        )


def call_app(app, body=None, **changes):
    raw = proposal() if body is None else body
    env = {
        "PATH_INFO": "/v1/muse/actions",
        "REQUEST_METHOD": "POST",
        "CONTENT_TYPE": "application/json",
        "CONTENT_LENGTH": str(len(raw)),
        "wsgi.input": io.BytesIO(raw),
    }
    env.update(changes)
    response = []
    data = app(env, lambda status, headers: response.append((status, headers)))
    return response[0][0], json.loads(b"".join(data))


def test_http_requires_authentication_before_body_or_gateway(setup):
    _, gateway, _, _, _ = setup

    def deny(_):
        raise ValueError("missing service authentication")

    app = MuseProposalApplication(bind_request=deny)
    status, body = call_app(app)
    assert status == "401 Unauthorized"
    assert body == {"error": "authentication_required"}
    assert not gateway.actions


def test_http_maps_result_and_removes_target_output(setup):
    bridge, gateway, invocation, _, _ = setup
    gateway.status = ExecutionStatus.REVIEW_REQUIRED
    app = MuseProposalApplication(
        bind_request=lambda _: MuseRequestBinding(bridge, invocation)
    )
    status, body = call_app(app)
    assert status == "202 Accepted"
    assert body["status"] == "REVIEW_REQUIRED"
    assert body["tool_executed"] is False
    assert body["retryable"] is False
    assert "must-not-reach-model" not in json.dumps(body)


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({"PATH_INFO": "/other"}, "404"),
        ({"REQUEST_METHOD": "GET"}, "405"),
        ({"CONTENT_TYPE": "text/plain"}, "415"),
        ({"CONTENT_LENGTH": ""}, "400"),
        ({"CONTENT_LENGTH": "999999"}, "400"),
        ({"CONTENT_LENGTH": "1000"}, "400"),
    ],
)
def test_http_invalid_requests_never_dispatch(setup, changes, expected):
    bridge, gateway, invocation, _, _ = setup
    app = MuseProposalApplication(
        bind_request=lambda _: MuseRequestBinding(bridge, invocation)
    )
    status, _ = call_app(app, **changes)
    assert status.startswith(expected)
    assert not gateway.actions
