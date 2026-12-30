"""The sidecar as the receiver of the permits that it uses (PrivateVault's ADR 0082).

PrivateVault's own gate does the work, with one ledger for all targets. A bill gets
through once, whichever target its permit is for. Whoever has a permit can ask what
became of it, and gets a signed word when that is final. That word is what frees a bill
at PrivateVault.

A target that answers 202 has taken something in, and nobody knows yet how it ends. So
the bill stays taken.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from importlib import import_module
from typing import Any


class ReceiverRefused(RuntimeError):
    """Nothing was sent. The text is the gate's code for why."""


@dataclass(frozen=True, slots=True)
class PayingTarget:
    """What the sidecar's configuration says about bills at one target."""

    audience: str
    destination: str
    pays_bills: frozenset[str] = frozenset()


class SidecarReceiver:
    def __init__(
        self,
        *,
        ledger: str,
        key: Any,
        key_id: str,
        trust_bundle: Mapping[str, Any],
        targets: Sequence[PayingTarget],
        restored_at: datetime | None = None,
    ) -> None:
        gate = import_module("agent_dna.receiver.gate")
        self._header = import_module("agent_dna.receiver.permit_header")
        # Every gate looks for bills, also that of a target that pays none: a permit
        # that names one does not get through twice because it came by another way.
        shared = import_module("agent_dna.receiver.ledger").ReceiverLedger(ledger)
        pays = frozenset[str]().union(*(target.pays_bills for target in targets))
        if not pays:
            raise ValueError("no target has pays_bills")
        self._gates = {
            audience: gate.ReceiverGate(
                receiver_id=audience,
                destinations=frozenset(
                    t.destination for t in targets if t.audience == audience
                ),
                trust_bundle=trust_bundle,
                ledger=shared,
                receipt_signing_key=key,
                receipt_key_id=key_id,
                bill_operations=pays,
                ledger_restored_at=restored_at,
                max_body_bytes=8 * 1024 * 1024,
            )
            for audience in {target.audience for target in targets}
        }

    def admit(
        self,
        authorization: Mapping[str, Any],
        *,
        wire_bytes: bytes,
        content_type: str,
        certificate: bytes | None,
    ) -> Admission:
        """The permit's one use, and that of its bill. ReceiverRefused: do not send."""
        dispatch = authorization["dispatch"]
        method, _, path = dispatch["operation"].partition(" ")
        gate = self._gates.get(dispatch["credential_audience"])
        if gate is None:
            raise ReceiverRefused("RECEIVER_AUDIENCE_MISMATCH")
        decision = gate.check(
            method=method,
            path=path,
            headers=[
                (
                    self._header.PERMIT_HEADER,
                    self._header.encode_permit_header(authorization),
                ),
                ("Content-Type", content_type),
            ],
            body=wire_bytes,
            presenter_certificate=certificate,
        )
        if not decision.admitted:
            raise ReceiverRefused(decision.reason_code)
        return Admission(gate, decision)

    def outcome(self, header: str | None) -> tuple[int, dict[str, Any]]:
        """PrivateVault's question, or anybody's who has the permit."""
        try:
            permit = self._header.decode_permit_header(header)
            gate = self._gates[permit["dispatch"]["credential_audience"]]
        except (ValueError, KeyError, TypeError):
            # Not for a target of this sidecar. Any gate says so in the right words.
            gate = next(iter(self._gates.values()))
        status, answer = gate.permit_outcome(
            headers=[] if header is None else [(self._header.PERMIT_HEADER, header)]
        )
        return status, answer


@dataclass(frozen=True, slots=True)
class Admission:
    """One request that was let through. `ended` is called once, whatever happened."""

    gate: Any
    decision: Any

    def ended(self, status: int | None) -> None:
        """What the target answered; None when it did not."""
        self.gate.record_outcome(self.decision, None if status == 202 else status)


__all__ = ["Admission", "PayingTarget", "ReceiverRefused", "SidecarReceiver"]
