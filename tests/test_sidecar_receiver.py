"""The sidecar as a receiver: each bill once over all its targets, and a signed word on
what became of a permit (PrivateVault's ADR 0082).

PrivateVault, the bill book and the sidecar are processes of their own, and so is every
answer of the stand-in bank.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

import pytest

pytest.importorskip("agent_dna.bills.gate")
from agent_dna.authority_v01 import (  # noqa: E402
    encode_public_key,
    sha256_digest,
    sign_document,
    verify_document_signature,
)
from agent_dna.receiver.permit_header import (  # noqa: E402
    PERMIT_HEADER,
    encode_permit_header,
)
from bills_world import PAY, BillsWorld, row  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding  # noqa: E402
from nacl.signing import SigningKey  # noqa: E402

from cbrain.deploy.sidecar import main  # noqa: E402
from cbrain.execution.receiver import (  # noqa: E402
    PayingTarget,
    ReceiverRefused,
    SidecarReceiver,
)

ASK = "/.well-known/privatevault/permit-outcome"


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        world = BillsWorld(tmp_path_factory.mktemp("receiver"))
        for name, value in world.environment.items():
            patch.setenv(name, value)
        with world.privatevault(), world.book(), world.sidecar():
            yield world
        world.tally.shutdown()
        world.bank.shutdown()


@pytest.fixture()
def world(running):
    running.forget()
    assert running.bills(row("BILL-1", "INV-1"), row("BILL-2", "INV-2")) == 0
    return running


def permits(world) -> dict[str, Any]:
    """PrivateVault's own list of the bills that a permit has."""
    with sqlite3.connect(world.folder / "privatevault.db") as db:
        found = db.execute(
            "SELECT a.bill_id, m.authorization_json FROM bill_attempts a"
            " JOIN execution_authorization_mint m"
            " ON m.execution_authorization_id = a.permit_id"
        ).fetchall()
    return {bill: json.loads(permit) for bill, permit in found}


def receipts(world) -> list[dict[str, Any]]:
    with sqlite3.connect(world.folder / "receiver.db") as db:
        found = db.execute(
            "SELECT receipt_json FROM receiver_receipts ORDER BY sequence"
        ).fetchall()
    return [json.loads(one) for (one,) in found]


def ask(world, permit: Any, *, certificate: str = "payment-rakshak") -> Any:
    connection = http.client.HTTPSConnection(
        "localhost",
        world.ports["sidecar"],
        timeout=10,
        context=world.certificates.client(certificate),
    )
    header = {} if permit is None else {PERMIT_HEADER: encode_permit_header(permit)}
    try:
        connection.request("POST", ASK, headers=header)
        answer = connection.getresponse()
        return answer.status, json.loads(answer.read() or b"null")
    finally:
        connection.close()


def test_what_the_bank_refused_can_be_paid_again(world, capsys):
    world.bank.status = 422
    assert world.pay("BILL-1").reason == "target_answered:422"
    assert world.pay("BILL-1").status.value == "BLOCKED"
    assert world.ask_the_sidecar() == 0
    assert "BILL-1: free (RECEIVER_NOT_EXECUTED)" in capsys.readouterr().out
    world.bank.status = 200
    assert world.pay("BILL-1").status.value == "EXECUTED"
    assert len(world.bank.held) == 2


@pytest.mark.parametrize("status", [500, 202, 0], ids=["500", "202", "hung up"])
def test_when_nobody_knows_the_bill_stays_taken(world, capsys, status):
    world.bank.status = status
    world.pay("BILL-1")
    world.bank.status = 200
    assert world.ask_the_sidecar() == 1
    out = capsys.readouterr().out
    assert "BILL-1: taken. The receiver says INDETERMINATE" in out
    assert world.pay("BILL-1").status.value == "BLOCKED"
    assert len(world.bank.held) == 1


def test_what_was_paid_stays_paid(world, capsys):
    assert world.pay("BILL-1").status.value == "EXECUTED"
    assert world.ask_the_sidecar() == 0
    assert "taken. The receiver says that it was done" in capsys.readouterr().out
    assert world.pay("BILL-1").status.value == "BLOCKED"


def test_a_privatevault_from_yesterdays_backup_pays_no_bill_twice(world):
    assert world.pay("BILL-1").status.value == "EXECUTED"
    with sqlite3.connect(world.folder / "privatevault.db") as db:
        db.execute("DELETE FROM bill_attempts")
    again = world.pay("BILL-1")
    assert (again.status.value, again.tool_executed) == ("CONTROL_FAILURE", False)
    assert receipts(world)[-1]["reason_code"] == "RECEIVER_BILL_TAKEN"
    assert world.pay("BILL-2").status.value == "EXECUTED"
    assert [one["bill"] for one in world.bank.held] == ["BILL-1", "BILL-2"]


def test_a_permit_that_was_never_brought_gets_no_word_before_its_end(world):
    gateway = world.gateway()
    gateway.runtime._gateway._transport._rpc.call = lambda payload: {}
    intent = gateway.intent(PAY, "lost-1", arguments=world.arguments("BILL-1"))
    gateway.runtime.execute(intent, pytest.fail)
    nothing = {"word": None, "state": "NOT_ADMITTED_YET", "receipt": None}
    assert ask(world, permits(world)["BILL-1"]) == (200, nothing)


def test_who_may_ask(world):
    world.pay("BILL-1")
    permit = permits(world)["BILL-1"]
    assert ask(world, permit, certificate="stranger") == (403, None)
    status, answer = ask(world, permit)
    assert (status, answer["state"]) == (200, "EXECUTED")
    assert ask(world, None)[1]["reason_code"] == "RECEIVER_PERMIT_MISSING"
    changed = permit | {"request_id": "another"}
    assert ask(world, changed)[1]["reason_code"] == "RECEIVER_PERMIT_SIGNATURE_INVALID"
    elsewhere = permit | {
        "dispatch": permit["dispatch"] | {"credential_audience": "another"}
    }
    assert ask(world, elsewhere)[0] == 403


def test_every_use_is_in_one_signed_chain(world):
    world.pay("BILL-1")
    world.bank.status = 422
    world.pay("BILL-2")
    world.ask_the_sidecar()
    key = SigningKey((world.folder / "receipts.key").read_bytes())
    chain = receipts(world)
    previous = "sha256:" + "0" * 64
    for receipt in chain:
        assert receipt["previous_receipt_digest"] == previous
        verify_document_signature(
            receipt, signature_field="signature", public_key=encode_public_key(key)
        )
        previous = sha256_digest(receipt)
    assert [one["reason_code"] for one in chain[-3:]] == [
        None,
        None,
        "RECEIVER_NOT_EXECUTED",
    ]


# ------------------------------------------------------ the rules, one permit at a time


@pytest.fixture()
def receiver(world, tmp_path):
    """The sidecar's part in this process, with a ledger of its own and permits that
    are signed here."""
    world.pay("BILL-1", 1000)  # refused by the amount
    world.pay("BILL-1")
    real = permits(world)["BILL-1"]
    certificate = world.certificates.certificate(f"{world.agent}.pem").public_bytes(
        Encoding.DER
    )
    trust = json.loads((world.folder / "trust-bundle.json").read_text("utf-8"))
    count = iter(range(100))

    class Receiver:
        def __init__(self, **more: Any) -> None:
            self.part = SidecarReceiver(
                ledger=str(tmp_path / f"{next(count)}.db"),
                key=SigningKey.generate(),
                key_id="sidecar-1",
                trust_bundle=trust,
                targets=[
                    PayingTarget("bank", "bank", frozenset({"POST /v1/transfers"})),
                    PayingTarget("other", "other"),
                    PayingTarget("book", "book", not_paid="POST /v1/not-paid"),
                ],
                **more,
            )

        def permit(self, where: str = "bank", **changes: Any) -> tuple[Any, bytes]:
            body = changes.pop("body", None)
            operation = changes.pop("operation", "POST /v1/transfers")
            bill = changes.pop("bill", real["dispatch"]["idempotency_key_digest"])
            dispatch = real["dispatch"] | {
                "destination": where,
                "credential_audience": where,
                "operation": operation,
                "idempotency_key_digest": bill,
            }
            action = real["action"] | ({} if body is None else {"parameters": body})
            wire = json.dumps(
                action["parameters"], sort_keys=True, separators=(",", ":")
            ).encode()
            number = next(count)
            unsigned = {k: v for k, v in real.items() if k != "signature"} | {
                "execution_authorization_id": f"eauth-{number}",
                "decision_receipt_digest": f"sha256:{number:064x}",
                "dispatch": dispatch,
                "action": action,
                "action_digest": sha256_digest(action),
                "expected_wire_bytes_digest": "sha256:"
                + hashlib.sha256(wire).hexdigest(),
                "expected_wire_bytes_length": len(wire),
                **changes,
            }
            key = world.settings.keyring.execution
            return sign_document(unsigned, key, signature_field="signature"), wire

        def admit(self, permit: tuple[Any, bytes]) -> Any:
            document, wire = permit
            return self.part.admit(
                document,
                wire_bytes=wire,
                content_type="application/json",
                certificate=certificate,
            )

        def word(self, permit: tuple[Any, bytes]) -> Any:
            _, answer = self.part.outcome(encode_permit_header(permit[0]))
            return answer["word"] or answer["state"]

    return Receiver


def test_a_bill_does_not_come_by_a_target_that_pays_none(receiver):
    here = receiver()
    here.admit(here.permit())
    with pytest.raises(ReceiverRefused, match="RECEIVER_BILL_TAKEN"):
        here.admit(here.permit("other", operation="POST /v1/anything"))
    other = receiver()
    other.admit(other.permit("other", operation="POST /v1/anything"))
    with pytest.raises(ReceiverRefused, match="RECEIVER_BILL_TAKEN"):
        other.admit(other.permit())


def test_a_ledger_from_a_backup_does_not_say_never(receiver):
    past = {"issued_at": "2026-12-01T10:00:00Z", "not_before": "2026-12-01T10:00:00Z"}
    past |= {"expires_at": "2026-12-01T10:01:00Z"}
    here = receiver()
    assert here.word(here.permit(**past)) == "RECEIVER_NEVER_ADMITTED"
    here = receiver(restored_at=datetime(2026, 12, 2, tzinfo=UTC))
    assert here.word(here.permit(**past)) == "LEDGER_RESTORED"


NOBODY = {"approval_artifact_digest": None}
SIGNED = {"approval_artifact_digest": "sha256:" + "a" * 64}
NO_BILL = "sha256:" + "0" * 64


def not_paid(here: Any, bills: Any, **more: Any) -> Any:
    return here.permit(
        "book",
        operation="POST /v1/not-paid",
        body={"bills": bills},
        bill=NO_BILL,
        **more,
    )


def test_not_paid_is_what_a_person_has_signed_about_an_open_bill(receiver):
    here = receiver()
    paid = here.permit()
    with pytest.raises(ReceiverRefused, match="BILL_NOT_OPEN"):
        here.admit(not_paid(here, ["BILL-1"], **SIGNED))
    here.admit(paid).ended(None)
    for wrong, says in (
        (not_paid(here, ["BILL-1"], **NOBODY), "NOBODY_HAS_SIGNED"),
        (not_paid(here, ["BILL-1"], approval_artifact_digest=NO_BILL), "NOBODY_HAS"),
        (not_paid(here, [], **SIGNED), "NO_BILLS_NAMED"),
        (not_paid(here, "BILL-1", **SIGNED), "NO_BILLS_NAMED"),
        (not_paid(here, ["BILL-1", "BILL-2"], **SIGNED), "BILL_NOT_OPEN"),
    ):
        with pytest.raises(ReceiverRefused, match=says):
            here.admit(wrong)
    here.admit(not_paid(here, ["BILL-1"], **SIGNED)).ended(409)
    assert here.word(paid) == "INDETERMINATE"
    signed = {"approval_artifact_digest": "sha256:" + "b" * 64}
    here.admit(not_paid(here, ["BILL-1"], **signed)).ended(200)
    assert here.word(paid) == "RECEIVER_NOT_EXECUTED"
    here.admit(here.permit()).ended(200)
    # The bank has said yes to this one.
    with pytest.raises(ReceiverRefused, match="BILL_NOT_OPEN"):
        here.admit(
            not_paid(here, ["BILL-1"], approval_artifact_digest=NO_BILL[:-1] + "c")
        )


# ----------------------------------------------------------------- the configuration


@pytest.fixture()
def checked(world, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("VENDOR_BOOK_WRITE_TOKEN", "w" * 32)
    monkeypatch.setenv("BANK_TOKEN", "b" * 32)
    path = tmp_path / "sidecar.json"

    def check(change) -> tuple[int, str]:
        config = json.loads(json.dumps(world.config))
        config["receiver"]["ledger"] = str(tmp_path / "receiver.db")
        change(config)
        path.write_text(json.dumps(config), encoding="utf-8")
        code = main([str(path), "--check"])
        said = capsys.readouterr()
        return code, said.out + said.err

    return check


def test_the_check_says_which_key_privatevault_needs(world, checked):
    code, said = checked(lambda config: None)
    key = SigningKey((world.folder / "receipts.key").read_bytes())
    assert code == 0 and f"receipt key sidecar-1: {encode_public_key(key)}" in said
    restored = {"restored_at": "2026-12-30T10:00:00Z"}
    assert checked(lambda config: config["receiver"].update(restored))[0] == 0


@pytest.mark.parametrize(
    ("change", "complaint"),
    [
        (lambda c: c.pop("receiver"), "pays_bills or not_paid needs receiver"),
        (
            lambda c: [target.pop("pays_bills") for target in c["targets"]],
            "no target has pays_bills",
        ),
        (
            lambda c: c["targets"][0].update(not_paid="POST /v1/other"),
            "not_paid has another operation",
        ),
        (
            lambda c: c["targets"][1].update(pays_bills=["POST /v1/other"]),
            "pays_bills or not_paid has another operation",
        ),
        (lambda c: c["receiver"].update(key=c["witness"]["key"]), "independent key"),
        (lambda c: c["receiver"].update(restored_at="yesterday"), "is like 2026-12-30"),
        (
            lambda c: c["receiver"].update(restored_at="2026-12-30T10:00:00"),
            "needs its zone",
        ),
        (lambda c: c["receiver"].update(more=1), "unknown more"),
    ],
)
def test_a_receiver_that_does_not_fit_ends_the_program(checked, change, complaint):
    code, said = checked(change)
    assert code == 2 and complaint in said
