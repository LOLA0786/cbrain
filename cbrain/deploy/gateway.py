"""Put the gateway together from one file: PrivateVault, the sidecar, the questions.

This is the agent's side. It holds its own key for PrivateVault and its own TLS key, and
no credential of any target.
"""

from __future__ import annotations

import hashlib
import os
import ssl
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cbrain.adapters.privatevault import PrivateVaultDecisionClient
from cbrain.adapters.privatevault_execution import (
    AgentDNAVerifiers,
    PrivateVaultAgentDNAVerifier,
)
from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport
from cbrain.contracts import ActionIntent
from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.execution.approval import SqliteApprovals
from cbrain.execution.authorize_client import PrivateVaultAuthorizationClient
from cbrain.execution.gateway import PrivateVaultExecutionGateway
from cbrain.execution.planner import HttpDispatchPlanner, ToolRoute
from cbrain.execution.security_events import SealedDecisionInvokeEvidence
from cbrain.execution.sidecar import HTTPSidecarRPC, SidecarDispatchTransport
from cbrain.execution.tls import subject_public_key_info_der
from cbrain.execution.transport import WitnessIdentity
from cbrain.runtime import GovernedRuntime


@dataclass(frozen=True, slots=True)
class Gateway:
    agent_id: str
    runtime: GovernedRuntime
    approvals: SqliteApprovals

    def intent(self, capability: str, request_id: str, **more: Any) -> ActionIntent:
        return ActionIntent.capture(
            request_id=request_id,
            idempotency_key=request_id,
            agent_id=self.agent_id,
            framework="cbrain",
            tool_name=capability,
            capability=capability,
            context={"execution_id": request_id},
            **more,
        )


def load(raw: object) -> Gateway:
    config = strict.object_of(
        raw,
        "gateway",
        needed=("organisation_id", "agent_id", "privatevault", "sidecar")
        + ("approvals", "question_minutes", "routes"),
    )
    agent_id = strict.text(config, "agent_id")
    organisation_id = strict.text(config, "organisation_id")
    minutes = config["question_minutes"]
    if type(minutes) is not int or not 1 <= minutes <= 7 * 24 * 60:
        raise ConfigurationError("question_minutes must be from 1 to 10080")

    vault = strict.object_of(
        config["privatevault"],
        "privatevault",
        needed=("address", "key_environment_variable"),
        optional=("ca",),
    )
    name = strict.text(vault, "key_environment_variable")
    if not os.environ.get(name):
        raise ConfigurationError(f"{name} is not set")
    privatevault = PrivateVaultHttpTransport(
        base_url=strict.text(vault, "address"),
        headers_provider=lambda: {"X-API-Key": os.environ[name]},
        allow_insecure_localhost=True,
        ca_file=strict.path(vault, "ca") if "ca" in vault else None,
    )

    sidecar = strict.object_of(
        config["sidecar"],
        "sidecar",
        needed=("address", "ca", "certificate", "key")
        + ("witness_component_id", "witness_key_id"),
        optional=("timeout_seconds",),
    )
    certificate = strict.path(sidecar, "certificate")
    tls = ssl.create_default_context(cafile=strict.path(sidecar, "ca"))
    tls.load_cert_chain(certificate, strict.path(sidecar, "key"))
    timeout = sidecar.get("timeout_seconds", 30)
    if type(timeout) not in (int, float) or not 0 < timeout <= 600:
        raise ConfigurationError("sidecar.timeout_seconds must be from 0 to 600")

    approvals = SqliteApprovals(
        strict.path(config, "approvals"), ttl_seconds=minutes * 60
    )
    gateway = PrivateVaultExecutionGateway(
        decision_client=PrivateVaultDecisionClient(privatevault),
        planner=HttpDispatchPlanner(
            _routes(config["routes"]),
            subject_principal=f"{agent_id}@{organisation_id}",
            subject_key_id=agent_id,
        ),
        issuer=PrivateVaultAuthorizationClient(
            privatevault,
            organisation_id=organisation_id,
            presenter_identity_digest=_presenter(certificate),
            security_event_provider=SealedDecisionInvokeEvidence(clock=_now),
        ),
        claim_coordinator=None,  # the sidecar uses the permit up
        verifier=PrivateVaultAgentDNAVerifier(AgentDNAVerifiers.load()),
        transport=SidecarDispatchTransport(
            rpc=HTTPSidecarRPC(
                endpoint=f"{strict.text(sidecar, 'address').rstrip('/')}/v1/dispatch",
                ssl_context=tls,
                timeout_seconds=float(timeout),
            ),
            identity=WitnessIdentity(
                witness_component_id=strict.text(sidecar, "witness_component_id"),
                signer_key_id=strict.text(sidecar, "witness_key_id"),
                independent=True,
            ),
        ),
        clock=_now,
        witness_id_factory=lambda _: f"witness-{uuid.uuid4().hex}",
        approvals=approvals,
    )
    return Gateway(agent_id, GovernedRuntime(gateway), approvals)


def _routes(raw: object) -> dict[str, ToolRoute]:
    """An object, or the path of the file that holds it."""
    if isinstance(raw, str):
        raw = strict.json_file(strict.path({"routes": raw}, "routes"))
    if not isinstance(raw, dict) or not raw:
        raise ConfigurationError("routes must name at least one action")
    routes = {}
    for capability, item in raw.items():
        route = strict.object_of(
            item,
            capability,
            needed=("destination", "operation", "credential_audience")
            + ("peer_identity", "parameters"),
        )
        parameters = tuple(sorted(strict.texts(route, "parameters")))
        routes[capability] = ToolRoute(
            tool_id=capability,
            capability=capability,
            destination=strict.text(route, "destination"),
            operation=strict.text(route, "operation"),
            credential_audience=strict.text(route, "credential_audience"),
            peer_identity=strict.text(route, "peer_identity"),
            allowed_parameters=parameters,
            required_parameters=parameters,
        )
    return routes


def _presenter(certificate: str) -> str:
    """This agent's TLS key, as PrivateVault's presenter bundle writes it."""
    pem = Path(certificate).read_text(encoding="ascii")
    end = "-----END CERTIFICATE-----"
    der = ssl.PEM_cert_to_DER_cert(pem[: pem.index(end) + len(end)].strip())
    spki = subject_public_key_info_der(der)
    return f"sha256:{hashlib.sha256(spki).hexdigest()}"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


__all__ = ["Gateway", "load"]
