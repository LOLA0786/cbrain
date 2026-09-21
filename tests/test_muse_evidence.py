"""Real pinned PrivateVault decisions, permits, signatures, and closure checks.

Muse, RPC networking, and the business target are simulated. This exercises the
actual bridge/gateway/sidecar composition; it does not prove a live Muse install
or operating-system/network isolation.
"""

from __future__ import annotations

import json

import pytest
from test_execution_gateway_conformance import Closer, MemoryConsumptionStore
from test_independent_sidecar import RPC, Channel, Connector, Credentials
from test_privatevault_http_contract import (
    ARGUMENTS,
    BANK_CHANGE,
    BUYER,
    ORG,
    PO_AMEND,
    PO_CREATE,
    Harness,
    now_rfc3339,
    route,
)
from test_privatevault_http_contract import (
    pv as _pv_fixture,
)

from cbrain.adapters.muse import (
    MuseInvocation,
    MuseProposalBridge,
    SqliteMuseInvocationStore,
)
from cbrain.adapters.privatevault_claim import PrivateVaultAuthorizationClaimCoordinator
from cbrain.adapters.privatevault_consumption import PrivateVaultAuthorizationUseFactory
from cbrain.adapters.privatevault_execution import PrivateVaultAgentDNAVerifier
from cbrain.contracts import ExecutionStatus
from cbrain.execution import (
    PrivateVaultExecutionGateway,
    SidecarDispatchService,
    SidecarDispatchTransport,
    WitnessIdentity,
)
from cbrain.execution.planner import HttpDispatchPlanner

closure_v01 = pytest.importorskip("agent_dna.closure_v01")
dispatch_v01 = pytest.importorskip("agent_dna.dispatch_v01")
pv = _pv_fixture


class CurrentTimeCloser(Closer):
    def seal(self, **kwargs):
        document = dict(super().seal(**kwargs))
        document["closed_at"] = now_rfc3339()
        return closure_v01.sign_closure_record(document, self._keys.closure)


def assemble(server, tmp_path, *, fail_after_send=False, wrong_peer=False):
    routes = {
        "create_po": route(PO_CREATE),
        "amend_po": route(PO_AMEND),
        "change_bank": route(BANK_CHANGE),
    }
    harness = Harness(server)
    verifier = PrivateVaultAgentDNAVerifier()
    claimant = PrivateVaultAuthorizationClaimCoordinator(
        verifier=verifier,
        use_factory=PrivateVaultAuthorizationUseFactory(),
        consumption_store=MemoryConsumptionStore(),
    )
    channel = Channel()
    channel.fail_after_send = fail_after_send
    if wrong_peer:
        channel.peer_identity_bytes = b"tls-spki-sha256:" + b"b" * 64
    identity = WitnessIdentity("dispatcher-01", "witness-signer-01", True)
    service = SidecarDispatchService(
        claimant=claimant,
        connector=Connector(channel),
        credential_provider=Credentials(),
        witness_signer=dispatch_v01.create_dispatch_witness,
        witness_signing_key=server.keyring.witness,
        identity=identity,
        closure_writer=CurrentTimeCloser(server.keyring),
        clock=now_rfc3339,
        pinned_trust_bundle=server.keyring.trust_bundle(ORG),
    )
    gateway = PrivateVaultExecutionGateway(
        decision_client=harness.decisions,
        planner=HttpDispatchPlanner(
            routes,
            subject_principal=f"{BUYER}@{ORG}",
            subject_key_id=BUYER,
        ),
        issuer=harness.issuer,
        claim_coordinator=claimant,
        verifier=verifier,
        transport=SidecarDispatchTransport(rpc=RPC(service), identity=identity),
        clock=now_rfc3339,
        witness_id_factory=lambda action: "witness-" + action.request_id,
    )
    bridge = MuseProposalBridge(
        tenant_id=ORG,
        agent_id=BUYER,
        routes=routes,
        gateway=gateway,
        invocation_store=SqliteMuseInvocationStore(tmp_path / "muse.sqlite"),
    )
    return bridge, channel


def invoke(bridge, tool="create_po"):
    return bridge.execute(
        json.dumps({"tool_name": tool, "arguments": ARGUMENTS}).encode(),
        MuseInvocation(ORG, BUYER, "test-session", "test-invocation"),
    )


@pytest.mark.parametrize(
    "tool,status",
    [
        ("create_po", ExecutionStatus.EXECUTED),
        ("amend_po", ExecutionStatus.REVIEW_REQUIRED),
        ("change_bank", ExecutionStatus.BLOCKED),
    ],
)
def test_real_privatevault_controls_the_business_send(pv, tmp_path, tool, status):
    bridge, channel = assemble(pv, tmp_path)
    result = invoke(bridge, tool)
    assert result.status is status, result.reason
    assert result.retryable is False
    assert channel.send_calls == int(status is ExecutionStatus.EXECUTED)
    if status is ExecutionStatus.EXECUTED:
        expected = json.dumps(ARGUMENTS, sort_keys=True, separators=(",", ":")).encode()
        assert channel.sent_bytes == expected
        assert result.decision_id
        assert result.output is None


def test_real_gateway_preserves_post_send_uncertainty_and_prevents_replay(pv, tmp_path):
    bridge, channel = assemble(pv, tmp_path, fail_after_send=True)
    result = invoke(bridge)
    assert result.status is ExecutionStatus.INDETERMINATE, result.reason
    assert result.tool_executed is None
    assert result.retryable is False
    assert invoke(bridge).status is ExecutionStatus.INDETERMINATE
    assert channel.send_calls == 1


def test_real_sidecar_rejects_wrong_target_peer_before_send(pv, tmp_path):
    bridge, channel = assemble(pv, tmp_path, wrong_peer=True)
    result = invoke(bridge)
    assert result.status is ExecutionStatus.CONTROL_FAILURE, result.reason
    assert result.tool_executed is False
    assert channel.send_calls == 0
