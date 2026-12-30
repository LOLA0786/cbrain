"""The sidecar as the receiver of the permits that it uses (PrivateVault's ADR 0082).

PrivateVault's own gate does the work, with one ledger for all targets. A bill gets
through once, whichever target its permit is for. Whoever has a permit can ask what
became of it, and gets a signed word when that is final. That word is what frees a bill
at PrivateVault.

A target that answers 202 has taken something in, and nobody knows yet how it ends. So
the bill stays taken until a person signs that it was not paid.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import import_module
from typing import Any

NO_APPROVAL = "sha256:" + "0" * 64


class ReceiverRefused(RuntimeError):
    """Nothing was sent. The text is the gate's code for why."""


@dataclass(frozen=True, slots=True)
class PayingTarget:
    """What the sidecar's configuration says about bills at one target."""

    audience: str
    destination: str
    pays_bills: frozenset[str] = frozenset()
    # With this one a person says that bills were not paid: `bills` in its parameters.
    not_paid: str | None = None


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
        self._transactions = import_module("agent_dna.receiver.transactions")
        self._header = import_module("agent_dna.receiver.permit_header")
        self._digest = import_module("agent_dna.bills.book").bill_digest
        # Every gate looks for bills, also that of a target that pays none: a permit
        # that names one does not get through twice because it came by another way.
        self._ledger = import_module("agent_dna.receiver.ledger").ReceiverLedger(ledger)
        self._organisation: str = trust_bundle["organisation_id"]
        pays = frozenset[str]().union(*(target.pays_bills for target in targets))
        if not pays:
            raise ValueError("no target has pays_bills")
        self._not_paid = {
            (t.destination, t.not_paid) for t in targets if t.not_paid is not None
        }
        self._gates = {
            audience: gate.ReceiverGate(
                receiver_id=audience,
                destinations=frozenset(
                    t.destination for t in targets if t.audience == audience
                ),
                trust_bundle=trust_bundle,
                ledger=self._ledger,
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
        settles: list[str] = []
        if (dispatch["destination"], dispatch["operation"]) in self._not_paid:
            settles = self._to_settle(authorization, wire_bytes)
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
        approval = authorization["approval_artifact_digest"]
        return Admission(self, gate, decision, settles, str(approval))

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

    def _to_settle(
        self, authorization: Mapping[str, Any], wire_bytes: bytes
    ) -> list[str]:
        """The bills that a person has signed for as not paid. Each has to be one that
        this sidecar let through and does not know the end of."""
        if authorization["approval_artifact_digest"] in (None, NO_APPROVAL):
            raise ReceiverRefused("NOBODY_HAS_SIGNED")
        bills = json.loads(wire_bytes).get("bills")
        if not isinstance(bills, list) or not bills:
            raise ReceiverRefused("NO_BILLS_NAMED")
        digests = [self._digest(self._organisation, bill) for bill in bills]
        open_now = {
            row["transaction_key"]
            for row in self._ledger.transactions(open_only=True)
            if (row["organisation_id"], row["operation"])
            == (self._organisation, self._transactions.BILL)
        }
        if not set(digests) <= open_now:
            raise ReceiverRefused("BILL_NOT_OPEN")
        return digests

    def settle(self, digests: Sequence[str], approval: str) -> None:
        for digest in digests:
            self._ledger.resolve_transaction(
                self._organisation,
                self._transactions.BILL,
                digest,
                resolution=self._transactions.NOT_EXECUTED,
                actor=f"approval {approval}",
                note="a person has signed that it was not paid",
                at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            )


@dataclass(frozen=True, slots=True)
class Admission:
    """One request that was let through. `ended` is called once, whatever happened."""

    receiver: SidecarReceiver
    gate: Any
    decision: Any
    settles: Sequence[str]
    approval: str

    def ended(self, status: int | None) -> None:
        """What the target answered; None when it did not."""
        self.gate.record_outcome(self.decision, None if status == 202 else status)
        if self.settles and status is not None and 200 <= status < 300:
            self.receiver.settle(self.settles, self.approval)


__all__ = ["Admission", "PayingTarget", "ReceiverRefused", "SidecarReceiver"]
