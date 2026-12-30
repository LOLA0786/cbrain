"""For the auditor: who approved what, which account, when, and on which phone.

`export` writes a folder: a register to read, and the signed papers behind it. `verify`
checks the folder on any computer, without the desk and without PrivateVault running:
each signature, that it covers the text the person saw and the account they approved,
and that the register says the same as the papers.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Mapping
from datetime import datetime
from importlib import import_module
from pathlib import Path
from typing import Any

from cbrain.desk.people import (
    STOP_SPEC,
    DeskError,
    People,
    fingerprint,
    key_id_of,
    warnings_digest,
)
from cbrain.execution.approval import GUARDS_CLEAR, ApprovalError, SqliteApprovals

SPEC = "cbrain-approval-register/0.2"
_BEFORE_WARNINGS = "cbrain-approval-register/0.1"
COLUMNS = (
    "time",
    "answer",
    "person",
    "login",
    "phone",
    "phone_key",
    "firm",
    "plant",
    "vendor",
    "new_account",
    "account_until_now",
    "approved_up_to",
    "to_be_paid",
    "paid_in_30_days_before",
    "warnings",
    "question",
    "result",
    "privatevault_decision",
    "request",
)
_RESULTS = {
    "DONE": "done",
    "REFUSED": "not done",
    "WAITING": "waits for another person",
    "APPROVED": "approved, not carried out yet",
    "RUNNING": "approved, being carried out",
    "EXPIRED": "too late, not done",
    "UNKNOWN": "NOT KNOWN whether it was done",
    "STOPPED": "not done, everything was stopped",
}


def export(
    people: People,
    approvals: SqliteApprovals,
    folder: Path,
    *,
    since: float,
    until: float,
) -> int:
    papers = []
    for signature in people.signatures(since, until):
        try:
            question = approvals.question(signature.request_id)
            state, decision = question.state.value, question.decision_id
        except ApprovalError:
            state, decision = "UNKNOWN", None
        papers.append(
            {
                "answered_at": signature.answered_at,
                "device": signature.person.device,
                "name": signature.person.name,
                "presentation": signature.presentation,
                "approval": signature.approval,
                "result": state,
                "decision_id": decision,
            }
        )
    stops = [
        {
            "at": at,
            "device": person.device,
            "name": person.name,
            "key_id": person.key_id,
            "paper": paper,
        }
        for person, at, paper in people.stops(since, until)
    ]
    folder.mkdir(parents=True)
    document = {
        "spec": SPEC,
        "organisation_id": people.organisation_id,
        "from": _time(since),
        "to": _time(until),
        "approvers": people.everyone(),
        "papers": papers,
        "stops": stops,
    }
    (folder / "papers.json").write_text(
        json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    # With the mark at the start, Excel reads Hindi and ₹ as they are.
    (folder / "register.csv").write_text(_register(document), encoding="utf-8-sig")
    return len(papers) + len(stops)


def verify(folder: Path) -> tuple[int, str]:
    """How many signatures hold, and the fingerprint of the root key they lead to. It
    has to be the one that the company wrote down when its desk began."""
    try:
        document = json.loads((folder / "papers.json").read_text(encoding="utf-8"))
        shown = (folder / "register.csv").read_text(encoding="utf-8-sig")
        papers, bundle = document["papers"], document["approvers"]
        for number, paper in enumerate(papers, 1):
            _check(paper, bundle, f"paper {number}")
        for number, stop in enumerate(document["stops"], 1):
            _check_stop(stop, bundle, f"stop {number}")
        if _register(document) != shown:
            raise DeskError("the register does not say what the papers say")
        for key in bundle["keys"]:
            # The root key has signed for this name of the phone's key, and the name
            # is made from the key.
            if "approval_signer" in key["usages"] and key["key_id"] != key_id_of(
                key["public_key"]
            ):
                raise DeskError(f"{key['key_id']} is not the key that it says")
        root = fingerprint(bundle["keys"][0]["public_key"])
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise DeskError(f"the folder is damaged: {type(exc).__name__}: {exc}") from exc
    return len(papers) + len(document["stops"]), root


def _check_stop(stop: Mapping[str, Any], bundle: Mapping[str, Any], where: str) -> None:
    keys = {key["key_id"]: key["public_key"] for key in bundle["keys"]}
    try:
        if stop["paper"]["spec"] != STOP_SPEC:
            raise ValueError("this paper stops nothing")
        import_module("agent_dna.authority_v01").verify_document_signature(
            stop["paper"], signature_field="signature", public_key=keys[stop["key_id"]]
        )
    except Exception as exc:
        raise DeskError(f"{where}: the signature is not good") from exc


def _check(paper: Mapping[str, Any], bundle: Mapping[str, Any], where: str) -> None:
    authority = import_module("agent_dna.authority_v01")
    approval_v01 = import_module("agent_dna.approval_v01")
    signed, artifact = paper["approval"], paper["approval"]["artifact"]
    request, receipt = signed["request"], signed["approver_authority_receipt"]
    seen = authority.sha256_digest(paper["presentation"])
    if seen != artifact["presentation_digest"]:
        raise DeskError(f"{where}: the text is not the one that was signed")
    if artifact["decision_input_digest"] != warnings_digest(paper["presentation"]):
        raise DeskError(f"{where}: signed for other warnings than those on the screen")
    if artifact["decision"] == "APPROVE":
        report = approval_v01.verify_approval_for_execution(
            request, artifact, bundle, receipt, at_time=artifact["decided_at"]
        )
        if not report.ok:
            reason = "; ".join(report.failures) or report.reason_code
            raise DeskError(f"{where}: {reason}")
        return
    keys = {key["key_id"]: key for key in bundle["keys"]}
    key = keys[artifact["approver_key_id"]]
    try:
        approval_v01.validate_approval_request(request)
        authority.verify_document_signature(
            artifact, signature_field="signature", public_key=key["public_key"]
        )
        if not authority.verify_receipt(receipt, bundle).ok:
            raise ValueError("the authority of this person")
    except Exception as exc:
        raise DeskError(f"{where}: the signature is not good") from exc
    if (
        key["principal"] != artifact["approver_principal"]
        or receipt["requested"]["subject_key_id"] != key["key_id"]
        or authority.receipt_digest(receipt) != artifact["approver_authority_digest"]
        or approval_v01.approval_request_digest(request)
        != artifact["approval_request_digest"]
    ):
        raise DeskError(f"{where}: the signature is for something else")


def _register(document: Mapping[str, Any]) -> str:
    keys = {key["key_id"]: key["principal"] for key in document["approvers"]["keys"]}
    rows = [(paper["answered_at"], _row(paper)) for paper in document["papers"]]
    rows += [(stop["at"], _stop_row(stop, keys)) for stop in document["stops"]]
    out = io.StringIO()
    columns = list(COLUMNS)
    if document["spec"] == _BEFORE_WARNINGS:  # a folder from before stays good
        columns.remove("warnings")
        if any(row.pop("warnings", "") for _, row in rows):
            raise DeskError("there are warnings that the register does not show")
    writer = csv.DictWriter(out, columns, lineterminator="\n")
    writer.writeheader()
    for _, row in sorted(rows, key=lambda row: row[0]):
        writer.writerow({k: _cell(v) for k, v in row.items()})
    return out.getvalue()


def _stop_row(stop: Mapping[str, Any], keys: Mapping[str, str]) -> dict[str, str]:
    return {
        "time": _time(stop["at"]),
        "answer": "STOP",
        "person": stop["name"],
        "login": keys[stop["key_id"]],
        "phone": stop["device"],
        "phone_key": stop["key_id"],
        "question": "Stop everything",
        "result": "stopped",
    }


def _row(paper: Mapping[str, Any]) -> dict[str, str]:
    artifact, request = paper["approval"]["artifact"], paper["approval"]["request"]
    values, seen = request["action"]["parameters"], paper["presentation"]
    said = {name: text for name, _, text in seen["said"]}
    signed = {name: text for name, _, text in seen["signed"]}
    account = " / ".join(
        str(values[name]) for name in ("ifsc", "account") if name in values
    )
    return {
        "time": _time(paper["answered_at"]),
        "answer": "YES" if artifact["decision"] == "APPROVE" else "NO",
        "person": paper["name"],
        "login": artifact["approver_principal"],
        "phone": paper["device"],
        "phone_key": artifact["approver_key_id"],
        "firm": said.get("firm_name", signed.get("firm", "")),
        "plant": said.get("plant", ""),
        "vendor": signed.get("vendor_name", ""),
        "new_account": account,
        "account_until_now": said.get("old_account", ""),
        "approved_up_to": signed.get("up_to_paise", ""),
        "to_be_paid": said.get("to_be_paid", signed.get("to_pay_paise", "")),
        "paid_in_30_days_before": said.get("went_before", ""),
        "warnings": "; ".join(_warned(request["action"], seen)),
        "question": seen["ask"],
        "result": _RESULTS[paper["result"]],
        "privatevault_decision": paper["decision_id"] or "",
        "request": request["request_id"],
    }


def _warned(action: Mapping[str, Any], seen: Mapping[str, Any]) -> list[str]:
    """The warnings that were read, or the ones that this person ended."""
    if action["action"] != GUARDS_CLEAR:
        return [one["says"] for one in seen.get("warnings", [])]
    return [v for name, v in action["parameters"].items() if name != "because"]


def _cell(text: str) -> str:
    return f"'{text}" if text[:1] in ("=", "+", "-", "@") else text


def _time(moment: float) -> str:
    return datetime.fromtimestamp(moment).astimezone().isoformat(timespec="seconds")


__all__ = ["COLUMNS", "export", "verify"]
