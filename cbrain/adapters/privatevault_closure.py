"""Sign the closure record: how the dispatch of one permit ended."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from importlib import import_module
from typing import Any

from cbrain.adapters.privatevault_execution import PrivateVaultAgentDNAUnavailable


class PrivateVaultClosureWriter:
    """`ClosureWriter` in Agent DNA's own format, with the closer's key."""

    def __init__(
        self,
        *,
        signing_key: Any,
        signer_key_id: str,
        component_id: str,
        clock: Callable[[], str],
    ) -> None:
        try:
            self._authority = import_module("agent_dna.authority_v01")
            self._execution = import_module("agent_dna.execution_v01")
            self._dispatch = import_module("agent_dna.dispatch_v01")
            self._closure = import_module("agent_dna.closure_v01")
        except ImportError as exc:
            raise PrivateVaultAgentDNAUnavailable(
                "pinned PrivateVault Agent DNA is unavailable"
            ) from exc
        self._signing_key = signing_key
        self._signer_key_id = signer_key_id
        self._component_id = component_id
        self._clock = clock

    def seal(
        self,
        *,
        authorization: Mapping[str, Any],
        witness: Mapping[str, Any],
        trust_bundle: Mapping[str, Any],
        dispatch_outcome: str,
        response_status: str,
        response_bytes: bytes,
        effect_state: str,
        idempotency_key_digest: str,
    ) -> Mapping[str, Any]:
        answer = self._execution.sha256_bytes_digest(response_bytes)
        permit_id = authorization["execution_authorization_id"]
        record = {
            "spec": self._closure.CLOSURE_RECORD_SPEC,
            "canonicalization": self._authority.CANONICALIZATION,
            "closure_id": f"closure-{uuid.uuid4().hex}",
            "organisation_id": authorization["organisation_id"],
            "request_id": authorization["request_id"],
            "execution_authorization_id": permit_id,
            "execution_authorization_digest": (
                self._execution.execution_authorization_digest(authorization)
            ),
            "dispatch_witness_id": witness["dispatch_witness_id"],
            "dispatch_witness_digest": self._dispatch.dispatch_witness_digest(witness),
            "closed_at": self._clock(),
            "closure_component_id": self._component_id,
            "dispatch_outcome": dispatch_outcome,
            "response_status": response_status,
            "response_bytes_digest": answer,
            "response_bytes_length": len(response_bytes),
            "effect_state": effect_state,
            # The target's own answer is the only evidence there is here.
            "effect_evidence_digest": answer,
            "idempotency_key_digest": idempotency_key_digest,
            "authorization_use_count": 1,
            "trust_bundle_digest": self._authority.sha256_digest(trust_bundle),
            "signer_key_id": self._signer_key_id,
        }
        signed: Mapping[str, Any] = self._closure.sign_closure_record(
            record, self._signing_key
        )
        return signed


__all__ = ["PrivateVaultClosureWriter"]
