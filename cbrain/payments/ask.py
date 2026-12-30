"""Ask the people who may say so about an account that the book does not know."""

from __future__ import annotations

import getpass
from collections.abc import Mapping
from typing import Any

from cbrain.contracts import ActionIntent, ExecutionStatus
from cbrain.deploy.gateway import Gateway
from cbrain.desk.wording import rupees
from cbrain.execution.approval import ApprovalError, QuestionState
from cbrain.payments.accounts import Payment
from cbrain.payments.bills import Waiting, when
from cbrain.payments.book import Stop
from cbrain.payments.check import Finding, Result, vendor_id_for
from cbrain.payments.company import (
    ACCOUNT,
    LIMIT,
    NOT_PAID,
    RESTART,
    TWO_BILLS,
    VENDOR,
    Firm,
    by_file_of,
    capability,
)

_KINDS = {Finding.CHANGED: ACCOUNT, Finding.NEW: VENDOR, Finding.ABOVE: LIMIT}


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
    # Who is asked goes by all that needs a yes in this file, and how much they allow by
    # this account. By the single payment, small pieces would each find a small step.
    step, most = firm.step_for(result.file_due), firm.step_for(result.due)
    if step is None or most is None:
        total = rupees(result.file_due, "")
        raise NotAsked(f"nobody at {firm.name} may approve {total}")
    # A vendor in the book is asked for by the book's name, not by the file's.
    known = result.vendor if result.finding is not Finding.NEW else None
    name = known.name if known else claim.name
    number = known.vendor_id if known else vendor_id_for(claim.name)
    # Whoever has the question keeps it, and a no from above is not taken to somebody
    # below. Neither changes when the file gets smaller.
    for higher in reversed(firm.steps):
        action = capability(kind, firm.key, higher)
        what = f"{action} {number} {claim.account}"
        if higher is step or _question(gateway, what, again=False)[1] is not None:
            break
    request_id, state = _question(gateway, what, again=again)
    if state is not None:
        return request_id, state

    evidence = {
        "firm_name": firm.name,
        "found_in": ", ".join(filter(None, (source, claim.where)))
        + (f", {result.count} payments" if result.count > 1 else ""),
        "checked_by": user(),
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
    if result.here is not None:
        # Not "amount": to PrivateVault that is a number with a meaning.
        evidence["to_be_paid"] = rupees(result.here, "")
    if result.before:
        evidence["went_before"] = rupees(result.before, "")
    if result.file_accounts > 1:
        evidence["file_total"] = (
            f"{rupees(result.file_due, '')} / {result.file_accounts}"
        )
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
            "up_to_paise": most.up_to_paise,
        },
        evidence=evidence,
    )
    return request_id, _put(gateway, intent)


def ask_two_bills(
    gateway: Gateway, firm: Firm, bill: Waiting, *, again: bool
) -> QuestionState:
    """Whether this bill is another one than those it looks like. What is asked and
    signed are the book's own words, and it takes the yes for exactly these."""
    paise = bill.signed["to_pay_paise"]
    if (step := firm.step_for(paise)) is None:
        raise NotAsked(f"nobody at {firm.name} may approve {rupees(paise, '')}")
    action = capability(TWO_BILLS, firm.key, step)
    what = f"{action} {bill.signed['this_bill']} {bill.signed['looks_like']}"
    request_id, state = _question(gateway, what, again=again)
    if state is not None:
        return state
    intent = gateway.intent(
        action,
        request_id,
        arguments={"firm": firm.key, **bill.signed},
        evidence={
            "firm_name": firm.name,
            "entered_by": bill.by,
            "entered_at": when(bill.at),
            "checked_by": user(),
        },
    )
    return _put(gateway, intent)


def take_by_file(
    gateway: Gateway, firm: Firm, payment: Payment, number: str, *, again: bool
) -> tuple[str, bool]:
    """Take this payment's bill at PrivateVault: it goes by file. An empty text when it
    is done, and whether somebody is asked. `number` is the book's, for this try."""
    action = by_file_of(firm)
    request_id, state = gateway.approvals.number_for(
        "bill", f"{action} {payment.bill} {number}", again=again
    )
    if state is None:
        intent = gateway.intent(
            action,
            request_id,
            arguments={"firm": firm.key, **payment.as_json()},
            evidence={"firm_name": firm.name, "checked_by": user()},
        )
        done = gateway.runtime.execute(intent, _nothing_here)
        if done.status is ExecutionStatus.EXECUTED:
            return "", False
        if done.reason == "privatevault_block:bill":
            return "no permit for this bill. Another payment has it, most likely", False
        if done.status is not ExecutionStatus.REVIEW_REQUIRED:
            return f"PrivateVault: {done.status.value}, {done.reason}", False
        state = gateway.approvals.question(request_id).state
    if state is QuestionState.REFUSED:
        return "the approver said NO. To ask once more: --ask-again", False
    return "PrivateVault holds it, and the approver is asked", True


def ask_not_paid(
    gateway: Gateway, firm: Firm, signed: Mapping[str, Any], *, again: bool
) -> str:
    """Whether it is certain that this was not paid: the question's number."""
    paise = signed["to_pay_paise"]
    if (step := firm.step_for(paise)) is None:
        raise NotAsked(f"nobody at {firm.name} may approve {rupees(paise, '')}")
    action = capability(NOT_PAID, firm.key, step)
    request_id, state = _question(
        gateway, f"{action} {signed['of']} {signed['what']}", again=again
    )
    if state is not None:
        return request_id
    intent = gateway.intent(
        action,
        request_id,
        arguments={"firm": firm.key, **signed},
        evidence={"firm_name": firm.name, "checked_by": user()},
    )
    _put(gateway, intent)
    return request_id


def ask_restart(gateway: Gateway, stop: Stop, *, again: bool) -> QuestionState:
    """Whether to go on. A yes is for this stop only."""
    request_id, state = _question(gateway, f"{RESTART} {stop.id}", again=again)
    if state is not None:
        return state
    intent = gateway.intent(
        RESTART,
        request_id,
        arguments={"stop": stop.id},
        evidence={
            "stopped_by": stop.by,
            "stopped_at": when(stop.at),
            "checked_by": user(),
        },
    )
    return _put(gateway, intent)


def _put(gateway: Gateway, intent: ActionIntent) -> QuestionState:
    done = gateway.runtime.execute(intent, _nothing_here)
    try:
        return gateway.approvals.question(intent.request_id).state
    except ApprovalError as exc:
        if done.reason == "privatevault_block:guard":
            raise NotAsked(
                "a guard has stopped it. cbrain-guards show says why"
            ) from exc
        raise NotAsked(f"{done.status.value}, {done.reason}") from exc


def _question(
    gateway: Gateway, what: str, *, again: bool
) -> tuple[str, QuestionState | None]:
    # The book was read just now and does not allow it. To accept twice does no harm.
    return gateway.approvals.number_for("accept", what, again=again)


def user() -> str:
    """The login that ran the check, for the record."""
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "unknown"


def _nothing_here(_: object) -> None:
    raise ApprovalError("the vendor book is behind the sidecar only")


__all__ = [
    "NotAsked",
    "ask",
    "ask_not_paid",
    "ask_restart",
    "ask_two_bills",
    "take_by_file",
    "user",
]
