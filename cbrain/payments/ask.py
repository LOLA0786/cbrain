"""Ask the people who may say so about an account that the book does not know."""

from __future__ import annotations

import getpass
import hashlib

from cbrain.deploy.gateway import Gateway
from cbrain.desk.wording import rupees
from cbrain.execution.approval import ApprovalError, QuestionState
from cbrain.payments.check import Finding, Result, vendor_id_for
from cbrain.payments.company import ACCOUNT, LIMIT, VENDOR, Firm, capability

_KINDS = {Finding.CHANGED: ACCOUNT, Finding.NEW: VENDOR, Finding.ABOVE: LIMIT}
_ENDED = {QuestionState.EXPIRED, QuestionState.DONE, QuestionState.UNKNOWN}


class NotAsked(ApprovalError):
    """The question did not reach anybody. The reason is for the office."""


def ask(
    gateway: Gateway,
    firm: Firm,
    result: Result,
    source: str,
    *,
    plant: str = "",
    again: bool = False,
) -> tuple[str, QuestionState]:
    """The question's number, and where it stands. The same account is asked for once,
    however often the file is checked."""
    kind = _KINDS.get(result.finding)
    if kind is None:
        raise ValueError("there is nothing to ask")
    claim = result.claim
    step = firm.step_for(claim.paise)
    if step is None:
        raise NotAsked(f"nobody at {firm.name} may approve {rupees(claim.paise, '')}")
    # A vendor in the book is asked for by the book's name, not by the file's.
    known = result.vendor if result.finding is not Finding.NEW else None
    name = known.name if known else claim.name
    number = known.vendor_id if known else vendor_id_for(claim.name)
    action = capability(kind, firm.key, step)
    request_id, state = _question(
        gateway, f"{action} {number} {claim.account}", again=again
    )
    if state is not None:
        return request_id, state

    evidence = {
        "firm_name": firm.name,
        "found_in": ", ".join(filter(None, (source, claim.where))),
        "checked_by": _user(),
    }
    if plant:
        evidence["plant"] = plant
    if known:
        if result.finding is Finding.ABOVE:
            evidence["until_now"] = rupees(known.limits[claim.account], "")
        else:
            evidence["old_account"] = ", ".join(map(str, known.accounts))
        if claim.name != known.name:
            evidence["name_there"] = claim.name
    elif result.vendor is not None:
        evidence["looks_like"] = result.vendor.name
    if claim.paise is not None:
        # Not "amount": to PrivateVault that is a number with a meaning.
        evidence["to_be_paid"] = rupees(claim.paise, "")
    if result.hint is not None:
        evidence["hint"] = result.hint.value
    intent = gateway.intent(
        action,
        request_id,
        arguments={
            "firm": firm.key,
            "vendor_id": number,
            "vendor_name": name,
            "ifsc": claim.account.ifsc,
            "account": claim.account.number,
            "up_to_paise": step.up_to_paise,
        },
        evidence=evidence,
    )
    done = gateway.runtime.execute(intent, _nothing_here)
    try:
        return request_id, gateway.approvals.question(request_id).state
    except ApprovalError as exc:
        raise NotAsked(f"{done.status.value}, {done.reason}") from exc


def _question(
    gateway: Gateway, what: str, *, again: bool
) -> tuple[str, QuestionState | None]:
    """The number for a new question, or the one that is open or was answered no."""
    digest = hashlib.sha256(what.encode()).hexdigest()[:16]
    for count in range(1, 1000):
        request_id = f"accept-{digest}-{count}"
        try:
            state = gateway.approvals.question(request_id).state
        except ApprovalError:
            return request_id, None
        # The book was read just now and does not allow it. So one that was done or may
        # have been is asked for anew: to accept twice does no harm.
        if state in _ENDED or (again and state is QuestionState.REFUSED):
            continue
        return request_id, state
    raise ApprovalError("this account was asked for too often")


def _user() -> str:
    """The login that ran the check, for the record."""
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "unknown"


def _nothing_here(_: object) -> None:
    raise ApprovalError("the vendor book is behind the sidecar only")


__all__ = ["NotAsked", "ask"]
