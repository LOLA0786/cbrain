"""Who may approve, and the papers that go with an approval.

The key of a person never comes here: their phone makes it from a fingerprint, and
only its public half is written down. What the desk itself can sign is the receipt
that says this person has the authority to approve. That receipt is worth nothing
without the person's own signature.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from typing import Any

INVITE_SECONDS = 15 * 60
CONFIRM_SECONDS = 24 * 60 * 60
GRANT_DAYS = 365
APPROVAL_SECONDS = 5 * 60
ROOT, DESK = "owner-root", "approval-desk"
STOP_SPEC = "cbrain-desk-stop/0.1"
_NOT_STATED = "sha256:" + "0" * 64  # a field of the format that says nothing here

_SCHEMA = """
CREATE TABLE IF NOT EXISTS invites (
    code_digest TEXT PRIMARY KEY,
    principal TEXT NOT NULL,
    name TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS phones (
    key_id TEXT PRIMARY KEY,
    public_key TEXT NOT NULL,
    principal TEXT NOT NULL,
    name TEXT NOT NULL,
    seen_at REAL NOT NULL,
    confirmed INTEGER NOT NULL,
    device TEXT NOT NULL,
    removed_at REAL
);
CREATE TABLE IF NOT EXISTS signatures (
    request_id TEXT NOT NULL,
    key_id TEXT NOT NULL,
    answered_at REAL NOT NULL,
    presentation TEXT NOT NULL,
    approval TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stops (
    id TEXT PRIMARY KEY,
    key_id TEXT NOT NULL,
    at REAL NOT NULL,
    paper TEXT NOT NULL,
    told INTEGER NOT NULL
);
"""


class DeskError(RuntimeError):
    """No secrets in it: the person may read it. The phone knows some codes, and
    says them in the person's language."""

    def __init__(self, reason: str, code: str = "") -> None:
        super().__init__(reason)
        self.code = code


@dataclass(frozen=True, slots=True)
class Person:
    key_id: str
    public_key: str
    principal: str
    name: str
    device: str = ""


@dataclass(frozen=True, slots=True)
class Signature:
    """One answer of one person, as it was kept."""

    request_id: str
    person: Person
    answered_at: float
    presentation: Mapping[str, Any]
    approval: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Draft:
    """An approval that lacks the person's signature."""

    request: Mapping[str, Any]
    receipt: Mapping[str, Any]
    artifact: Mapping[str, Any]


class People:
    def __init__(
        self, folder: str | Path, *, clock: Callable[[], float] = time.time
    ) -> None:
        self.folder, self.clock = Path(folder), clock
        self._authority = import_module("agent_dna.authority_v01")
        self._approval = import_module("agent_dna.approval_v01")
        self.bundle_path = self.folder / "approvers.json"
        if not self.bundle_path.is_file():
            raise DeskError(f"{self.folder} is no desk yet: run cbrain-desk init")
        self.organisation_id: str = self.bundle()["organisation_id"]
        database = self.folder / "desk.db"
        database.touch(mode=0o600)
        with self._change() as db:
            for statement in _SCHEMA.split(";"):
                db.execute(statement)

    @classmethod
    def begin(cls, folder: str | Path, organisation_id: str) -> People:
        """A new desk, with nobody at it."""
        place = Path(folder)
        if (place / "approvers.json").exists():
            raise DeskError(f"{place} is a desk already")
        if not organisation_id.strip():
            raise DeskError("the organisation needs a name")
        authority = import_module("agent_dna.authority_v01")
        signing = import_module("nacl.signing")
        place.mkdir(mode=0o700, parents=True, exist_ok=True)
        place.chmod(0o700)
        keys = []
        for key_id, usages, file in (
            (ROOT, ["root_authority", "grant_issuer"], "root.key"),
            (DESK, ["receipt_signer"], "desk.key"),
        ):
            key = signing.SigningKey.generate()
            _write(place / file, bytes(key))
            keys.append(
                {
                    "key_id": key_id,
                    "principal": f"{key_id}@{organisation_id}",
                    "algorithm": "ed25519",
                    "public_key": authority.encode_public_key(key),
                    "usages": usages,
                }
            )
        _write_json(place / "grants.json", {})
        _write_json(
            place / "approvers.json",
            {
                "spec": authority.TRUST_SPEC,
                "canonicalization": authority.CANONICALIZATION,
                "organisation_id": organisation_id,
                "bundle_version": 1,
                "pinned_at": _stamp(datetime.now(UTC)),
                "keys": keys,
            },
        )
        return cls(place)

    def bundle(self) -> dict[str, Any]:
        """What PrivateVault reads as PV_APPROVER_TRUST_BUNDLE."""
        bundle: dict[str, Any] = json.loads(self.bundle_path.read_text("utf-8"))
        return bundle

    # -------------------------------------------------------------- a new phone

    def invite(self, principal: str, name: str) -> str:
        """A code for one phone, for a quarter of an hour."""
        if "@" not in principal or principal.strip() != principal:
            raise DeskError("the principal must look like you@company.example")
        if principal in {entry["principal"] for entry in self.bundle()["keys"][:2]}:
            raise DeskError("this principal is the desk's own")
        if not name.strip():
            raise DeskError("the person needs a name")
        code = secrets.token_urlsafe(24)
        with self._change() as db:
            db.execute("DELETE FROM invites WHERE principal=?", (principal,))
            db.execute(
                "INSERT INTO invites VALUES (?,?,?,?)",
                (_sha256(code), principal, name, self.clock() + INVITE_SECONDS),
            )
        return code

    def enrol(self, code: str, public_key: str, device: str = "") -> str:
        """The phone brings its public key. It counts for nothing until the office
        has confirmed the number that this returns and the phone shows. `device` is
        what the phone says it is."""
        key_id = key_id_of(public_key)
        with self._change() as db:
            db.execute("DELETE FROM invites WHERE expires_at<=?", (self.clock(),))
            row = db.execute(
                "DELETE FROM invites WHERE code_digest=? RETURNING principal, name",
                (_sha256(code),),
            ).fetchone()
            if row is None:
                raise DeskError("this link was used already, or is too old", "old_link")
            if db.execute(
                "SELECT 1 FROM phones WHERE key_id=? AND confirmed=1", (key_id,)
            ).fetchone():
                raise DeskError("this key was added before")
            db.execute(
                "INSERT OR REPLACE INTO phones VALUES (?,?,?,?,?,0,?,NULL)",
                (
                    key_id,
                    public_key,
                    row["principal"],
                    row["name"],
                    self.clock(),
                    "".join(filter(str.isprintable, device))[:80],
                ),
            )
        return number_of(public_key)

    def confirm(self, principal: str, number: str, root_key: str | Path) -> Person:
        """The office has compared the number. Now the owner's root key signs that
        this phone may approve."""
        wanted = "".join(filter(str.isdigit, number))
        with self._change() as db:
            rows = db.execute(
                "SELECT * FROM phones WHERE principal=? AND confirmed=0 AND seen_at>?",
                (principal, self.clock() - CONFIRM_SECONDS),
            ).fetchall()
            match = [
                row
                for row in rows
                if number_of(row["public_key"]).replace(" ", "") == wanted
            ]
            if len(match) != 1:
                raise DeskError("no new phone of this person shows this number")
            person = _person(match[0])
            self._admit(person, Path(root_key))
            db.execute("UPDATE phones SET confirmed=1 WHERE key_id=?", (person.key_id,))
        return person

    def remove(self, principal: str) -> int:
        """None of this person's phones may approve any more."""
        bundle = self.bundle()
        gone = {
            entry["key_id"]
            for entry in bundle["keys"]
            if entry["principal"] == principal and "approval_signer" in entry["usages"]
        }
        with self._change() as db:
            db.execute("DELETE FROM invites WHERE principal=?", (principal,))
            db.execute(
                "DELETE FROM phones WHERE principal=? AND confirmed=0", (principal,)
            )
            # Kept: what this phone signed before has to stay provable.
            db.execute(
                "UPDATE phones SET removed_at=?"
                " WHERE principal=? AND removed_at IS NULL",
                (self.clock(), principal),
            )
        bundle["keys"] = [k for k in bundle["keys"] if k["key_id"] not in gone]
        self._write_bundle(bundle)
        kept = {k: g for k, g in self._grants().items() if k not in gone}
        _write_json(self.folder / "grants.json", kept)
        return len(gone)

    def person(self, public_key: str) -> Person | None:
        """Who holds this key, if they may approve today."""
        allowed = {
            entry["key_id"]
            for entry in self.bundle()["keys"]
            if entry["public_key"] == public_key
            and "approval_signer" in entry["usages"]
        }
        with self._change() as db:
            row = db.execute(
                "SELECT * FROM phones WHERE public_key=?",
                (public_key,),
            ).fetchone()
        if row is None or row["key_id"] not in allowed:
            return None
        return _person(row)

    def people(self) -> list[tuple[Person, bool]]:
        with self._change() as db:
            rows = db.execute(
                "SELECT * FROM phones WHERE removed_at IS NULL ORDER BY seen_at"
            ).fetchall()
        return [(_person(row), bool(row["confirmed"])) for row in rows]

    def name_of(self, principal: str) -> str:
        with self._change() as db:
            row = db.execute(
                "SELECT name FROM phones WHERE principal=? ORDER BY seen_at DESC",
                (principal,),
            ).fetchone()
        return principal if row is None else str(row["name"])

    # -------------------------------------------------------------- an approval

    def draft(
        self,
        person: Person,
        *,
        request_id: str,
        execution_action: Mapping[str, Any],
        presentation: Mapping[str, Any],
        evidence: Mapping[str, Any],
        decision: str,
        good_until: float | None = None,
    ) -> Draft:
        """Everything of the approval but the signature. The person's phone checks it
        against what it showed, and signs. It is good for five minutes, or until
        `good_until` where another person has to sign too."""
        grant = self._grants().get(person.key_id)
        if grant is None:
            raise DeskError("this phone may not approve", "not_allowed")
        authority, approval = self._authority, self._approval
        now = datetime.fromtimestamp(self.clock(), UTC).replace(microsecond=0)
        end = max(self.clock() + APPROVAL_SECONDS, good_until or 0.0)
        until = _stamp(datetime.fromtimestamp(end, UTC))
        common = {
            "canonicalization": authority.CANONICALIZATION,
            "organisation_id": self.organisation_id,
        }
        request = common | {
            "spec": approval.APPROVAL_REQUEST_SPEC,
            "approval_request_id": f"apr-{uuid.uuid4()}",
            "request_id": request_id,
            "created_at": _stamp(now - timedelta(seconds=2)),
            "expires_at": until,
            "nonce": uuid.uuid4().hex,
            "decision_input_digest": warnings_digest(presentation),
            "action": dict(execution_action),
            "action_digest": authority.sha256_digest(dict(execution_action)),
            "evidence_manifest_digest": digest_of(evidence),
            "presentation_digest": authority.sha256_digest(dict(presentation)),
            "approval_requirement_digest": _NOT_STATED,
        }
        request_digest = approval.approval_request_digest(request)
        receipt = authority.sign_receipt(
            common
            | {
                "spec": authority.RECEIPT_SPEC,
                "receipt_id": f"r-{uuid.uuid4()}",
                "previous_receipt_hash": None,
                "request_id": request["approval_request_id"],
                "decision_timestamp": _stamp(now - timedelta(seconds=1)),
                "decision_input_digest": request_digest,
                "grant_chain": [grant],
                "requested": {
                    "subject_principal": person.principal,
                    "subject_key_id": person.key_id,
                    "action": approval.APPROVAL_AUTHORITY_ACTION,
                    "resource": f"approval_request:{request['approval_request_id']}",
                    "facts": {},
                },
                "authority_result": {
                    "verdict": "ALLOW",
                    "reason_code": "AUTHORITY_GRANTED",
                },
                "policy_result": {
                    "verdict": "ALLOW",
                    "policy_id": "APPROVAL-DESK",
                    "policy_version": "1.0",
                    "policy_digest": _NOT_STATED,
                },
                "composition_profile": authority.COMPOSITION_PROFILE,
                "final_verdict": "ALLOW",
                "signer_key_id": DESK,
            },
            _signing_key(self.folder / "desk.key"),
        )
        same = (
            "approval_request_id",
            "request_id",
            "decision_input_digest",
            "action_digest",
            "evidence_manifest_digest",
            "presentation_digest",
            "approval_requirement_digest",
        )
        artifact = common | {
            "spec": approval.APPROVAL_ARTIFACT_SPEC,
            "approval_id": f"approval-{uuid.uuid4()}",
            "approval_request_digest": request_digest,
            **{name: request[name] for name in same},
            "approver_principal": person.principal,
            "approver_key_id": person.key_id,
            "approver_authority_digest": authority.receipt_digest(receipt),
            "decision": decision,
            "decided_at": _stamp(now - timedelta(seconds=1)),
            "expires_at": until,
        }
        return Draft(request, receipt, artifact)

    def signed(self, draft: Draft, signature: str) -> dict[str, Any]:
        """The whole approval, if this is the person's signature under this draft.
        PrivateVault checks all of it again, and more."""
        artifact = dict(draft.artifact) | {"signature": signature}
        keys = {k["key_id"]: k["public_key"] for k in self.bundle()["keys"]}
        try:
            self._approval.validate_approval_artifact(artifact)
            self._authority.verify_document_signature(
                artifact,
                signature_field="signature",
                public_key=keys[artifact["approver_key_id"]],
            )
        except Exception as exc:
            raise DeskError("the signature is not good") from exc
        return {
            "request": dict(draft.request),
            "artifact": artifact,
            "approver_authority_receipt": dict(draft.receipt),
        }

    def keep(
        self,
        request_id: str,
        person: Person,
        presentation: Mapping[str, Any],
        approval: Mapping[str, Any],
    ) -> None:
        """What the person saw and what they signed, for whoever asks later. The
        approval holds the digest of the first."""
        with self._change() as db:
            db.execute(
                "INSERT INTO signatures VALUES (?,?,?,?,?)",
                (
                    request_id,
                    person.key_id,
                    self.clock(),
                    json.dumps(presentation, ensure_ascii=False),
                    json.dumps(approval),
                ),
            )

    def answered(self, person: Person, since: float) -> list[tuple[str, Any]]:
        with self._change() as db:
            rows = db.execute(
                "SELECT request_id, presentation FROM signatures WHERE key_id=?"
                " AND answered_at>? ORDER BY answered_at DESC LIMIT 20",
                (person.key_id, since),
            ).fetchall()
        return [(row["request_id"], json.loads(row["presentation"])) for row in rows]

    def everyone(self) -> dict[str, Any]:
        """The bundle, with the phones that were removed as well: what they signed
        before has to stay provable."""
        bundle = self.bundle()
        here = {key["key_id"] for key in bundle["keys"]}
        with self._change() as db:
            rows = db.execute(
                "SELECT * FROM phones WHERE confirmed=1 ORDER BY seen_at"
            ).fetchall()
        bundle["keys"] += [
            _entry(_person(row)) for row in rows if row["key_id"] not in here
        ]
        return bundle

    def signatures(self, since: float, until: float) -> list[Signature]:
        with self._change() as db:
            rows = db.execute(
                "SELECT * FROM signatures JOIN phones USING (key_id)"
                " WHERE answered_at>=? AND answered_at<? ORDER BY answered_at",
                (since, until),
            ).fetchall()
        return [
            Signature(
                request_id=row["request_id"],
                person=_person(row),
                answered_at=row["answered_at"],
                presentation=json.loads(row["presentation"]),
                approval=json.loads(row["approval"]),
            )
            for row in rows
        ]

    # ----------------------------------------------------------- stop everything

    def keep_stop(self, person: Person, paper: Mapping[str, Any]) -> str:
        """The signed paper that stops everything. Its digest is its name."""
        stop_id = digest_of(paper).removeprefix("sha256:")
        with self._change() as db:
            db.execute(
                "INSERT INTO stops VALUES (?,?,?,?,0)",
                (stop_id, person.key_id, self.clock(), json.dumps(paper)),
            )
        return stop_id

    def stops_to_tell(self) -> list[tuple[str, str, float]]:
        """Which stops the vendor book has not confirmed: number, who, when."""
        with self._change() as db:
            rows = db.execute(
                "SELECT id, name, at FROM stops JOIN phones USING (key_id)"
                " WHERE told=0 ORDER BY at"
            ).fetchall()
        return [(row["id"], row["name"], row["at"]) for row in rows]

    def stop_told(self, stop_id: str) -> None:
        with self._change() as db:
            db.execute("UPDATE stops SET told=1 WHERE id=?", (stop_id,))

    def stops(self, since: float, until: float) -> list[tuple[Person, float, Any]]:
        with self._change() as db:
            rows = db.execute(
                "SELECT * FROM stops JOIN phones USING (key_id)"
                " WHERE at>=? AND at<? ORDER BY at",
                (since, until),
            ).fetchall()
        return [(_person(row), row["at"], json.loads(row["paper"])) for row in rows]

    # ---------------------------------------------------------------- the files

    def _admit(self, person: Person, root_key: Path) -> None:
        authority = self._authority
        root = _signing_key(root_key)
        bundle = self.bundle()
        if bundle["keys"][0]["public_key"] != authority.encode_public_key(root):
            raise DeskError("this is not the root key of this desk")
        now = datetime.fromtimestamp(self.clock(), UTC)
        grant = authority.sign_grant(
            {
                "spec": authority.GRANT_SPEC,
                "canonicalization": authority.CANONICALIZATION,
                "grant_id": f"g-{uuid.uuid4()}",
                "organisation_id": self.organisation_id,
                "issuer_principal": bundle["keys"][0]["principal"],
                "issuer_key_id": ROOT,
                "subject_principal": person.principal,
                "subject_key_id": person.key_id,
                "parent_grant_digest": None,
                "capabilities": [
                    {
                        "action": self._approval.APPROVAL_AUTHORITY_ACTION,
                        "resource": "approval_request:*",
                        "constraints": [],
                        "obligations": [],
                    }
                ],
                "can_delegate": False,
                "remaining_depth": 1,
                "valid_from": _stamp(now - timedelta(minutes=5)),
                "expires_at": _stamp(now + timedelta(days=GRANT_DAYS)),
            },
            root,
        )
        _write_json(
            self.folder / "grants.json", self._grants() | {person.key_id: grant}
        )
        bundle["keys"].append(_entry(person))
        self._write_bundle(bundle)

    def _write_bundle(self, bundle: dict[str, Any]) -> None:
        bundle["bundle_version"] += 1
        self._authority.validate_trust_bundle(bundle)
        _write_json(self.bundle_path, bundle, mode=0o644)

    def _grants(self) -> dict[str, Any]:
        grants: dict[str, Any] = json.loads(
            (self.folder / "grants.json").read_text("utf-8")
        )
        return grants

    @contextmanager
    def _change(self) -> Iterator[sqlite3.Connection]:
        with closing(
            sqlite3.connect(self.folder / "desk.db", isolation_level=None, timeout=5.0)
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")


def number_of(public_key: str) -> str:
    """Eight digits to compare by eye or by telephone."""
    digest = hashlib.sha256(_public_bytes(public_key)).hexdigest()
    digits = f"{int(digest[:15], 16) % 10**8:08d}"
    return f"{digits[:4]} {digits[4:]}"


def digest_of(value: Mapping[str, Any]) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return f"sha256:{hashlib.sha256(text.encode()).hexdigest()}"


def warnings_digest(presentation: Mapping[str, Any]) -> str:
    """Of the guards' warnings on the screen. PrivateVault takes an approval only for
    exactly the ones that it holds the action for."""
    warnings = presentation.get("warnings")
    if not warnings:
        return _NOT_STATED
    digest: str = import_module("agent_dna.guards.gate").findings_digest(warnings)
    return digest


def _public_bytes(public_key: str) -> bytes:
    try:
        raw = base64.b64decode(public_key, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise DeskError("this is not a public key") from exc
    if len(raw) != 32 or base64.b64encode(raw).decode() != public_key:
        raise DeskError("this is not a public key")
    return raw


def fingerprint(public_key: str) -> str:
    """Long enough that nobody can make another key with the same one."""
    digest = hashlib.sha256(_public_bytes(public_key)).hexdigest()[:40]
    return " ".join(digest[i : i + 4] for i in range(0, 40, 4))


def key_id_of(public_key: str) -> str:
    digest = hashlib.sha256(_public_bytes(public_key)).hexdigest()
    return f"phone-{digest[:32]}"


def _entry(person: Person) -> dict[str, Any]:
    return {
        "key_id": person.key_id,
        "principal": person.principal,
        "algorithm": "ed25519",
        "public_key": person.public_key,
        "usages": ["approval_signer", "subject"],
    }


def _person(row: sqlite3.Row) -> Person:
    return Person(
        row["key_id"], row["public_key"], row["principal"], row["name"], row["device"]
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _signing_key(path: Path) -> Any:
    try:
        return import_module("nacl.signing").SigningKey(path.read_bytes())
    except (OSError, ValueError, TypeError) as exc:
        raise DeskError(f"{path} is not a 32-byte key") from exc


def _write_json(path: Path, value: Any, mode: int = 0o600) -> None:
    _write(path, (json.dumps(value, indent=2) + "\n").encode(), mode)


def _write(path: Path, content: bytes, mode: int = 0o600) -> None:
    """The whole file or none of it, whenever the power goes."""
    handle, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(name, mode)
        os.replace(name, path)
    except BaseException:
        os.unlink(name)
        raise


__all__ = [
    "STOP_SPEC",
    "DeskError",
    "Draft",
    "People",
    "Person",
    "Signature",
    "digest_of",
    "fingerprint",
    "key_id_of",
    "number_of",
    "warnings_digest",
]
