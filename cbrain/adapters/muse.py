"""Experimental enterprise-side bridge for Muse custom API/CLI proposals.

This is our application contract, not a Meta SDK or a Sentinel hook. Run this
code outside the model's VM, behind authenticated ingress. Only a configured
PrivateVault execution gateway can dispatch; the model never supplies authority.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cbrain.contracts import ActionIntent, ExecutionStatus, GovernedExecution
from cbrain.execution.gateway import PrivateVaultExecutionGateway
from cbrain.execution.planner import ToolRoute
from cbrain.models import ToolCall
from cbrain.runtime import GovernedRuntime

MAX_PROPOSAL_BYTES = 16_384
_RESERVED = frozenset(
    {
        "agent_id",
        "tenant_id",
        "organisation_id",
        "principal",
        "subject_principal",
        "subject_key_id",
        "capability",
        "context",
        "evidence",
        "approval",
        "approved",
        "authorization",
        "url",
        "base_url",
        "endpoint",
        "destination",
        "provider",
        "headers",
        "credential_audience",
        "peer_identity",
        "transport",
        "operation",
        "retry_policy",
        "tool_schema_digest",
        "tool_artifact_digest",
    }
)


class MuseBridgeError(ValueError):
    """Invalid proposal or trusted bridge configuration; contains no input values."""


@dataclass(frozen=True, slots=True)
class MuseInvocation:
    """Identity assigned by authenticated ingress, NEVER deserialized from a model."""

    tenant_id: str
    agent_id: str
    session_id: str
    invocation_id: str

    def __post_init__(self) -> None:
        for value in (
            self.tenant_id,
            self.agent_id,
            self.session_id,
            self.invocation_id,
        ):
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > 256
                or any(ord(c) < 32 for c in value)
            ):
                raise MuseBridgeError("invalid trusted invocation identity")

    @property
    def request_id(self) -> str:
        # JSON framing avoids delimiter ambiguity; tenant is part of the namespace.
        material = json.dumps(
            [
                "muse-custom-cli/v1",
                self.tenant_id,
                self.agent_id,
                self.session_id,
                self.invocation_id,
            ],
            separators=(",", ":"),
        ).encode("utf-8")
        return "muse-" + hashlib.sha256(material).hexdigest()


class SqliteMuseInvocationStore:
    """Durable at-most-once admission on a single host, including process restart.

    Claims are intentionally never released, even after BLOCK or a crash. A
    duplicate is held for reconciliation, not blindly retried. The store holds
    only request IDs and digests. Use persistent storage outside Muse's VM.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = str(Path(path).resolve())
        if str(path) == ":memory:":
            raise MuseBridgeError("invocation store must be persistent")
        with closing(sqlite3.connect(self._path)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS muse_invocations ("
                "request_id TEXT PRIMARY KEY, proposal_digest TEXT NOT NULL)"
            )

    def claim(self, request_id: str, proposal_digest: str) -> bool:
        with closing(sqlite3.connect(self._path)) as connection, connection:
            cursor = connection.execute(
                "INSERT INTO muse_invocations(request_id, proposal_digest) "
                "VALUES (?, ?) ON CONFLICT(request_id) DO NOTHING",
                (request_id, proposal_digest),
            )
            if cursor.rowcount == 1:
                return True
            row = connection.execute(
                "SELECT proposal_digest FROM muse_invocations WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None or row[0] != proposal_digest:
                raise MuseBridgeError("invocation reused with a changed proposal")
            return False


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise MuseBridgeError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    raise MuseBridgeError("non-finite JSON value")


def _check_arguments(value: Any, depth: int = 0) -> None:
    if depth > 16:
        raise MuseBridgeError("proposal nesting limit exceeded")
    if isinstance(value, dict):
        for key, child in value.items():
            if key.casefold().replace("-", "_") in _RESERVED:
                raise MuseBridgeError("authority or transport field is forbidden")
            _check_arguments(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _check_arguments(child, depth + 1)


class MuseProposalBridge:
    """Translate proposals and enter the existing governed execution boundary.

    Construct once per authenticated tenant/agent with the SAME route mapping
    used by HttpDispatchPlanner. Gateway credentials and configuration belong to
    the service operator. No arbitrary tool callbacks are accepted.
    """

    def __init__(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        routes: Mapping[str, ToolRoute],
        gateway: PrivateVaultExecutionGateway,
        invocation_store: SqliteMuseInvocationStore,
        clock: Callable[[], float] = time.time,
    ) -> None:
        MuseInvocation(tenant_id, agent_id, "configuration", "configuration")
        if gateway.independent_execution is not True:
            raise MuseBridgeError("independent PrivateVault sidecar is required")
        if not routes or any(not isinstance(r, ToolRoute) for r in routes.values()):
            raise MuseBridgeError("trusted routes are required")
        self._tenant_id = tenant_id
        self._agent_id = agent_id
        self._routes = dict(routes)
        self._gateway = gateway
        self._runtime = GovernedRuntime(gateway)
        self._store = invocation_store
        self._clock = clock

    def prepare(self, raw: bytes, invocation: MuseInvocation) -> ActionIntent:
        """Parse an untrusted proposal. No policy decision or execution occurs."""
        if (invocation.tenant_id, invocation.agent_id) != (
            self._tenant_id,
            self._agent_id,
        ):
            raise MuseBridgeError("invocation does not match the bound identity")
        if not isinstance(raw, bytes) or len(raw) > MAX_PROPOSAL_BYTES:
            raise MuseBridgeError("invalid proposal size or encoding")
        try:
            proposal = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
            if not isinstance(proposal, dict) or set(proposal) != {
                "tool_name",
                "arguments",
            }:
                raise MuseBridgeError("expected only tool_name and arguments")
            if not isinstance(proposal["arguments"], dict):
                raise MuseBridgeError("arguments must be an object")
            _check_arguments(proposal["arguments"])
            call = ToolCall.capture(
                call_id=invocation.request_id,
                name=proposal["tool_name"],
                arguments=proposal["arguments"],
            )
            route = self._routes.get(call.name)
            if route is None:
                raise MuseBridgeError("tool has no configured route")
            arguments = call.arguments
            if set(arguments) - set(route.allowed_parameters):
                raise MuseBridgeError("unexpected argument")
            if set(route.required_parameters) - set(arguments):
                raise MuseBridgeError("required argument missing")
            return ActionIntent.capture(
                agent_id=self._agent_id,
                framework="muse-custom-cli",
                tool_name=call.name,
                capability=route.capability,
                arguments=arguments,
                context={"tenant_id": self._tenant_id},
                request_id=invocation.request_id,
                idempotency_key=invocation.request_id,
                timestamp=self._clock(),
            )
        except Exception as exc:
            # Do not echo a model-provided secret, raw payload, or parser details.
            raise MuseBridgeError("invalid Muse proposal") from exc

    def execute(self, raw: bytes, invocation: MuseInvocation) -> GovernedExecution:
        """Admit once, then let PrivateVault authorize and the sidecar dispatch."""
        try:
            action = self.prepare(raw, invocation)
            if self._gateway.independent_execution is not True:
                raise MuseBridgeError("independent sidecar is no longer configured")
            digest = hashlib.sha256(
                json.dumps(
                    [action.tool_name, action.capability, action.arguments],
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()
            admitted = self._store.claim(action.request_id, digest)
        except Exception:
            return GovernedExecution(
                status=ExecutionStatus.CONTROL_FAILURE,
                request_id=invocation.request_id,
                tool_executed=False,
                reason="muse_proposal_or_admission_refused",
                retryable=False,
            )
        if not admitted:
            # An earlier request may still be in flight, or may have completed.
            # This attempt does not dispatch. Reconcile the original evidence.
            return GovernedExecution(
                status=ExecutionStatus.INDETERMINATE,
                request_id=action.request_id,
                tool_executed=None,
                reason="muse_duplicate_requires_reconciliation",
                retryable=False,
            )
        result = self._runtime.execute(action, _no_local_execution)
        # Model-facing adapters never invite retry, even on control failure.
        return GovernedExecution(
            status=result.status,
            request_id=result.request_id,
            tool_executed=result.tool_executed,
            reason=result.reason,
            decision_id=result.decision_id,
            retryable=False,
            # Keep arbitrary target output out of the model. The service may
            # expose a separately reviewed, action-specific output projection.
        )


def _no_local_execution(_: Mapping[str, Any]) -> Any:
    raise MuseBridgeError("local tool execution is forbidden")
