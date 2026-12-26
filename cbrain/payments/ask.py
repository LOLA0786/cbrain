"""Ask the owner about an account that the book does not know."""

from __future__ import annotations

import hashlib

from cbrain.deploy.gateway import Gateway
from cbrain.desk.wording import rupees
from cbrain.execution.approval import ApprovalError, QuestionState
from cbrain.payments.check import Finding, Result, vendor_id_for

ACCEPT_ACCOUNT = "payments.vendor.accept_account"
ACCEPT_VENDOR = "payments.vendor.accept_vendor"
_ENDED = {QuestionState.EXPIRED, QuestionState.DONE, QuestionState.UNKNOWN}


class NotAsked(ApprovalError):
    """The question did not reach the owner. The reason is for the office."""


def ask(
    gateway: Gateway, result: Result, source: str, *, again: bool = False
) -> QuestionState:
    """Where the question stands after this. The same account is asked for once,
    however often the file is checked."""
    if result.finding not in (Finding.CHANGED, Finding.NEW):
        raise ValueError("there is nothing to ask")
    claim, vendor = result.claim, result.vendor
    known = result.finding is Finding.CHANGED and vendor is not None
    # A vendor in the book is asked for by the book's name, not by the file's.
    name = vendor.name if known and vendor else claim.name
    number = vendor.vendor_id if known and vendor else vendor_id_for(claim.name)
    request_id, state = _question(gateway, number, str(claim.account), again=again)
    if state is not None:
        return state
    evidence = {"found_in": ", ".join(filter(None, (source, claim.where)))}
    if known and vendor:
        evidence["old_account"] = ", ".join(map(str, vendor.accounts))
        evidence["name_there"] = claim.name
    elif vendor is not None:
        evidence["looks_like"] = vendor.name
    if claim.paise is not None:
        # Not "amount": to PrivateVault that is a number with a meaning.
        evidence["to_be_paid"] = rupees(claim.paise, "")
    if result.hint is not None:
        evidence["hint"] = result.hint.value
    intent = gateway.intent(
        ACCEPT_ACCOUNT if known else ACCEPT_VENDOR,
        request_id,
        arguments={
            "vendor_id": number,
            "vendor_name": name,
            "ifsc": claim.account.ifsc,
            "account": claim.account.number,
        },
        evidence=evidence,
    )
    done = gateway.runtime.execute(intent, _nothing_here)
    try:
        return gateway.approvals.question(request_id).state
    except ApprovalError as exc:
        raise NotAsked(f"{done.status.value}, {done.reason}") from exc


def _question(
    gateway: Gateway, vendor_id: str, account: str, *, again: bool
) -> tuple[str, QuestionState | None]:
    """The number for a new question, or the one that is open or was answered no."""
    digest = hashlib.sha256(f"{vendor_id} {account}".encode()).hexdigest()[:16]
    for count in range(1, 1000):
        request_id = f"accept-{digest}-{count}"
        try:
            state = gateway.approvals.question(request_id).state
        except ApprovalError:
            return request_id, None
        # The book was read just now and does not have the account. So one that was
        # done or may have been is asked for anew: to accept twice does no harm.
        if state in _ENDED or (again and state is QuestionState.REFUSED):
            continue
        return request_id, state
    raise ApprovalError("this account was asked for too often")


def _nothing_here(_: object) -> None:
    raise ApprovalError("the vendor book is behind the sidecar only")


__all__ = ["ACCEPT_ACCOUNT", "ACCEPT_VENDOR", "NotAsked", "ask"]
