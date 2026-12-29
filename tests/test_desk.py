"""The desk without a browser: a key in the test stands for the phone's."""

from __future__ import annotations

import csv
import json
import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from cbrain import ActionIntent
from cbrain.adapters.privatevault import (
    DecisionBinding,
    GuardWarning,
    PrivateVaultDecision,
    PrivateVaultVerdict,
)
from cbrain.deploy.config import ConfigurationError
from cbrain.desk import people, register
from cbrain.desk.cli import load, main
from cbrain.desk.notify import Notifier, post_to
from cbrain.desk.people import STOP_SPEC, DeskError, People, number_of
from cbrain.desk.rules import Rules
from cbrain.desk.stop import Switch
from cbrain.desk.wording import Wording, duration, fill, memory_change, rupees, visible
from cbrain.execution.approval import (
    MEMORY_WRITE,
    ApprovalError,
    QuestionState,
    SqliteApprovals,
)
from cbrain.payments.accounts import PaymentDataError
from cbrain.payments.book import Stop

testclient = pytest.importorskip("starlette.testclient")
authority = pytest.importorskip("agent_dna.authority_v01")
approval_v01 = pytest.importorskip("agent_dna.approval_v01")
SigningKey = pytest.importorskip("nacl.signing").SigningKey

from cbrain.desk.app import (  # noqa: E402
    COOKIE,
    ENROL_SPEC,
    LOGIN_SPEC,
    MAX_BODY,
    Desk,
    create_app,
)

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://desk.company.example"
OWNER = "owner@company.example"
HOLD = "payments.vendor.hold"
ARGUMENTS = {"vendor_id": "V-17", "vendor_name": "Gupta Traders", "minutes": 1440}
WORDING = json.loads((ROOT / "deploy/wording.example.json").read_text("utf-8"))


class Phone:
    def __init__(self, office: Office) -> None:
        self.office, self.key = office, SigningKey.generate()
        self.public_key = authority.encode_public_key(self.key)
        self.http = testclient.TestClient(office.app, base_url=ORIGIN)

    def post(self, path: str, body: Any = None, **headers: str) -> Any:
        return self.http.post(
            f"/api/{path}",
            content=json.dumps(body or {}),
            headers={"Origin": ORIGIN, "Content-Type": "application/json"} | headers,
        )

    def sign(self, document: dict[str, Any]) -> str:
        signed = authority.sign_document(
            document, self.key, signature_field="signature"
        )
        text: str = signed["signature"]
        return text

    def enrol(self, code: str) -> Any:
        document = {"spec": ENROL_SPEC, "origin": ORIGIN, "code": code}
        return self.post(
            "enrol",
            {
                "code": code,
                "public_key": self.public_key,
                "signature": self.sign(document),
            },
        )

    def login(self, **changed: str) -> Any:
        nonce = self.post("nonce").json()["nonce"]
        document = {"spec": LOGIN_SPEC, "origin": ORIGIN, "nonce": nonce} | changed
        return self.post(
            "login",
            {
                "nonce": nonce,
                "public_key": self.public_key,
                "signature": self.sign(document),
            },
        )

    def draft(self, request_id: str = "r-1", decision: str = "APPROVE") -> Any:
        return self.post(
            "draft",
            {"request_id": request_id, "decision": decision, "language": "hinglish"},
        )

    def answer(self, draft: dict[str, Any]) -> Any:
        signature = self.sign(draft["artifact"])
        return self.post("answer", {"draft": draft["draft"], "signature": signature})


DISPATCH = {
    "adapter": "cbrain",
    "transport": "https",
    "operation": "POST /v1/vendors/hold",
    "destination": "accounts",
    "wire_content_type": "application/json",
    "serialization": "pv-json-parameters/0.1",
}


class Office:
    def __init__(self, folder: Path) -> None:
        self.now = datetime(2026, 12, 26, 9, 0, tzinfo=UTC).timestamp()
        People.begin(folder / "desk", "company.example")
        self.people = People(folder / "desk", clock=lambda: self.now)
        self.approvals = SqliteApprovals(
            folder / "approvals.db", ttl_seconds=3600, clock=lambda: self.now
        )
        self.desk = Desk(
            origin=ORIGIN,
            people=self.people,
            approvals=self.approvals,
            wording=Wording(WORDING),
            clock=lambda: self.now,
        )
        self.app = create_app(self.desk)
        self.root = folder / "desk/root.key"

    def phone(self, principal: str = OWNER) -> Phone:
        """Added, confirmed and logged in."""
        phone = Phone(self)
        answer = phone.enrol(self.people.invite(principal, "Mr Sharma"))
        self.people.confirm(principal, answer.json()["number"], self.root)
        assert phone.login().json() == {"name": "Mr Sharma"}
        return phone

    def ask(
        self,
        request_id: str = "r-1",
        warnings: tuple[GuardWarning, ...] = (),
        **arguments: Any,
    ) -> ActionIntent:
        values = ARGUMENTS | arguments
        intent = ActionIntent.capture(
            request_id=request_id,
            agent_id="payment-rakshak",
            framework="test",
            tool_name=HOLD,
            capability=HOLD,
            arguments=values,
            evidence={"sender": "a@b.example"},
        )
        binding = DecisionBinding.capture(
            intent,
            execution_action={
                "subject_principal": "payment-rakshak@company.example",
                "subject_key_id": "payment-rakshak",
                "action": HOLD,
                "resource": "accounts",
                "parameters": values,
            },
            dispatch=DISPATCH,
        )
        decision = PrivateVaultDecision(
            PrivateVaultVerdict.REQUIRE_APPROVAL,
            "policy",
            "by policy",
            request_id,
            b"{}",
            warnings,
        )
        self.approvals.ask(intent, binding, decision)
        return intent

    def state(self, request_id: str = "r-1") -> QuestionState:
        return self.approvals.question(request_id).state


@pytest.fixture()
def office(tmp_path):
    return Office(tmp_path)


# ------------------------------------------------------------------- the approval


def test_what_the_phone_signs_is_what_privatevault_wants(office):
    office.ask()
    phone = office.phone()
    (question,) = phone.post("questions", {"language": "hinglish"}).json()["waiting"]
    draft = phone.draft().json()
    assert draft["request"]["action"] == question["action"]
    assert draft["request"]["presentation_digest"] == authority.sha256_digest(
        question["presentation"]
    )
    assert phone.answer(draft).json() == {"state": "APPROVED"}

    with office.people._change() as db:
        ((seen, signed),) = db.execute("SELECT presentation, approval FROM signatures")
    kept = json.loads(signed)
    report = approval_v01.verify_approval_for_execution(
        kept["request"],
        kept["artifact"],
        office.people.bundle(),
        kept["approver_authority_receipt"],
        at_time="2026-12-26T09:00:05Z",
    )
    assert report.ok, report.failures
    assert kept["artifact"]["approver_principal"] == OWNER
    assert json.loads(seen) == question["presentation"]


MAILED = GuardWarning(
    "f-1", "mail-guard", "ACCOUNT_CAME_BY_MAIL", "It came by mail.", None
)
OTHER = GuardWarning(
    "f-2", "mail-guard", "SENDER", "=Not the vendor", "2026-12-26T09:00:00Z"
)


def test_the_signature_names_the_warnings_that_were_shown(office):
    office.ask(warnings=(MAILED, OTHER))
    phone = office.phone()
    (question,) = phone.post("questions", {"language": "en"}).json()["waiting"]
    shown = question["presentation"]["warnings"]
    assert [warning["says"] for warning in shown] == [MAILED.says, OTHER.says]
    draft = phone.draft().json()
    # PrivateVault's own function: it compares with this.
    wanted = pytest.importorskip("agent_dna.guards.gate").findings_digest(shown)
    assert draft["request"]["decision_input_digest"] == wanted
    assert draft["artifact"]["decision_input_digest"] == wanted
    assert phone.answer(draft).json() == {"state": "APPROVED"}


def test_who_signed_before_the_warning_is_asked_again(bank, office):
    owner, second, _ = bank
    first = office.approvals.question("r-1")
    assert owner.answer(owner.draft().json()).json() == {"state": "WAITING"}
    late = second.draft().json()

    office.now += 60
    office.ask()  # the agent tries again, and nothing is new
    assert office.approvals.question("r-1").signed_by == (OWNER,)
    assert office.approvals.question("r-1").expires_at == first.expires_at

    office.ask(warnings=(MAILED,))
    question = office.approvals.question("r-1")
    assert (question.signed_by, question.warnings) == ((), (MAILED,))
    # What was on a screen before that is not what they would sign for now.
    refused = second.answer(late)
    assert (refused.status_code, refused.json()["code"]) == (409, "new_warning")
    assert office.approvals.question("r-1").signed_by == ()

    for phone, state in ((second, "WAITING"), (owner, "APPROVED")):
        assert phone.answer(phone.draft().json()).json() == {"state": state}


def test_a_no_counts_whatever_has_come_since(office):
    office.ask()
    phone = office.phone()
    late = phone.draft(decision="DENY").json()
    office.ask(warnings=(MAILED,))
    assert phone.answer(late).json() == {"state": "REFUSED"}


def test_a_warning_does_not_open_what_was_answered(office):
    office.ask()
    phone = office.phone()
    phone.answer(phone.draft(decision="DENY").json())
    with pytest.raises(ApprovalError, match="REFUSED"):
        office.ask(warnings=(MAILED,))
    assert office.approvals.question("r-1").warnings == ()


def test_the_auditor_reads_the_warnings_too(office, tmp_path):
    office.ask(warnings=(MAILED, OTHER))
    phone = office.phone()
    phone.answer(phone.draft().json())
    folder = tmp_path / "out"
    register.export(
        office.people, office.approvals, folder, since=0, until=office.now + 1
    )
    with open(folder / "register.csv", encoding="utf-8-sig", newline="") as file:
        (row,) = csv.DictReader(file)
    assert row["warnings"] == "It came by mail.; =Not the vendor"
    assert register.verify(folder)[0] == 1

    # As if this folder came from before there were warnings, to hide them.
    papers = folder / "papers.json"
    document = json.loads(papers.read_text("utf-8"))
    document["spec"] = "cbrain-approval-register/0.1"
    papers.write_text(json.dumps(document), "utf-8")
    with pytest.raises(DeskError, match="does not show"):
        register.verify(folder)


def test_a_desk_that_hid_from_the_phone_what_it_signs_for_is_found_out(
    office, tmp_path, monkeypatch
):
    office.ask(warnings=(MAILED,))
    phone = office.phone()
    with monkeypatch.context() as patch:
        patch.setattr(people, "warnings_digest", lambda _: "sha256:" + "0" * 64)
        phone.answer(phone.draft().json())
    folder = tmp_path / "out"
    register.export(
        office.people, office.approvals, folder, since=0, until=office.now + 1
    )
    with pytest.raises(DeskError, match="other warnings"):
        register.verify(folder)


def test_a_folder_from_before_the_warnings_is_still_good(office, tmp_path):
    folder = tmp_path / "out"
    register.export(office.people, office.approvals, folder, since=0, until=office.now)
    papers, table = folder / "papers.json", folder / "register.csv"
    document = json.loads(papers.read_text("utf-8"))
    document["spec"] = "cbrain-approval-register/0.1"
    papers.write_text(json.dumps(document), "utf-8")
    table.write_text(table.read_text("utf-8").replace("warnings,", ""), "utf-8")
    assert register.verify(folder)[0] == 0


def test_a_no_is_signed_too_and_ends_the_question(office):
    office.ask()
    phone = office.phone()
    draft = phone.draft(decision="DENY").json()
    assert phone.answer(draft).json() == {"state": "REFUSED"}
    assert office.state() is QuestionState.REFUSED
    (past,) = phone.post("questions", {"language": "en"}).json()["recent"]
    assert past["state"] == "REFUSED"


def test_a_signature_of_somebody_else_is_not_taken(office):
    office.ask()
    phone, other = office.phone(), office.phone("second@company.example")
    draft = phone.draft().json()
    forged = {"draft": draft["draft"], "signature": other.sign(draft["artifact"])}
    assert phone.post("answer", forged).status_code == 409
    # The draft is gone with the first try.
    assert phone.answer(draft).json()["code"] == "late"
    # Nor can another person use a draft that is not theirs.
    assert other.answer(phone.draft().json()).json()["code"] == "late"
    assert office.state() is QuestionState.WAITING


def test_what_was_signed_cannot_be_swapped(office):
    office.ask()
    phone = office.phone()
    draft = phone.draft(decision="DENY").json()
    draft["artifact"]["decision"] = "APPROVE"
    assert phone.answer(draft).status_code == 409
    assert office.state() is QuestionState.WAITING


def test_a_draft_does_not_wait(office):
    office.ask()
    phone = office.phone()
    draft = phone.draft().json()
    office.now += 121
    assert phone.answer(draft).json()["code"] == "late"


def test_only_the_first_of_two_answers_counts(office):
    office.ask()
    phone, other = office.phone(), office.phone("second@company.example")
    first, second = phone.draft().json(), other.draft(decision="DENY").json()
    assert phone.answer(first).status_code == 200
    assert other.answer(second).json()["code"] == "answered"
    assert other.draft().json()["code"] == "answered"
    assert office.state() is QuestionState.APPROVED


@pytest.mark.parametrize("decision", ["", "approve", "MAYBE"])
def test_there_is_only_yes_and_no(office, decision):
    office.ask()
    assert office.phone().draft(decision=decision).status_code == 400


def test_a_question_from_before_there_were_two_signatures_is_still_read(office):
    office.ask()
    phone = office.phone()
    phone.answer(phone.draft().json())
    path = office.approvals._path
    with sqlite3.connect(path) as db:
        # As the first version wrote it: one approval and no decision.
        db.execute("ALTER TABLE approval_questions DROP COLUMN decision_id")
        db.execute("ALTER TABLE approval_questions DROP COLUMN warnings")
        db.execute(
            "UPDATE approval_questions SET approval=json_extract(approval,'$[0]')"
        )
    again = SqliteApprovals(path, ttl_seconds=60, clock=lambda: office.now)
    question = again.question("r-1")
    assert (question.signed_by, question.decision_id) == ((OWNER,), None)
    assert question.warnings == ()


# ------------------------------------------------------------- who may see what


@pytest.fixture()
def bank(office, tmp_path):
    """Two of three people, one of them the owner."""
    second, third = "cfo@company.example", "clerk@company.example"
    policy = tmp_path / "policy.json"
    policy.write_text(
        json.dumps(
            {
                "spec": "pv-approval-policy/0.1",
                "approvers": {
                    OWNER: {"roles": ["owner"]},
                    second: {"roles": ["cfo"]},
                    third: {"roles": ["clerk"]},
                },
                "rules": [
                    {
                        "capability": HOLD,
                        "min_approvals": 2,
                        "roles": ["owner", "cfo"],
                        "require": {"owner": 1},
                    },
                    {"capability": "x", "min_approvals": 1, "roles": ["clerk"]},
                ],
            }
        )
    )
    office.desk.rules = Rules(str(policy))
    office.ask()
    return [office.phone(who) for who in (OWNER, second, third)]


def seen_by(phone) -> list[Any]:
    waiting: list[Any] = phone.post("questions", {"language": "en"}).json()["waiting"]
    return waiting


def test_two_have_to_sign_and_the_third_is_not_asked(office, bank):
    owner, cfo, clerk = bank
    assert seen_by(clerk) == []
    assert clerk.draft().json()["code"] == "not_yours"
    assert seen_by(owner)[0]["needed"] == 2

    assert cfo.answer(cfo.draft().json()).json() == {"state": "WAITING"}
    (question,) = seen_by(cfo)
    assert question["yours"] is True and question["signed_by"] == ["Mr Sharma"]
    assert seen_by(owner)[0]["yours"] is False
    # Once more by the same person is not a second person.
    assert cfo.answer(cfo.draft().json()).json()["code"] == "answered"
    assert office.state() is QuestionState.WAITING

    draft = owner.draft().json()
    # The first signature has to be good as long as the last one may take.
    assert draft["artifact"]["expires_at"] == "2026-12-26T10:00:00Z"
    assert owner.answer(draft).json() == {"state": "APPROVED"}


def test_two_of_the_wrong_kind_are_not_enough(office, bank, tmp_path):
    owner, cfo, _ = bank
    other = "cfo2@company.example"
    policy = json.loads((tmp_path / "policy.json").read_text())
    policy["approvers"][other] = {"roles": ["cfo"]}
    (tmp_path / "policy.json").write_text(json.dumps(policy))
    office.desk.rules = Rules(str(tmp_path / "policy.json"))
    for phone in (cfo, office.phone(other)):
        assert phone.answer(phone.draft().json()).json() == {"state": "WAITING"}
    assert owner.answer(owner.draft().json()).json() == {"state": "APPROVED"}


def test_a_no_after_a_yes_ends_it(office, bank):
    owner, cfo, _ = bank
    cfo.answer(cfo.draft().json())
    assert owner.answer(owner.draft(decision="DENY").json()).json() == {
        "state": "REFUSED"
    }
    (past,) = cfo.post("questions", {"language": "en"}).json()["recent"]
    assert past["state"] == "REFUSED"


def test_the_phone_says_what_it_is(office):
    phone = Phone(office)
    code = office.people.invite(OWNER, "Mr Sharma")
    document = {"spec": ENROL_SPEC, "origin": ORIGIN, "code": code}
    body = {
        "code": code,
        "public_key": phone.public_key,
        "signature": phone.sign(document),
        "device": "iPhone\x00, Safari" + "x" * 200,
    }
    assert phone.post("enrol", body | {"device": 7}).status_code == 400
    assert phone.post("enrol", body).status_code == 200
    ((person, _),) = office.people.people()
    assert person.device.startswith("iPhone, Safari") and len(person.device) == 80


# --------------------------------------------------------------------- the phones


def test_a_phone_counts_only_once_the_office_has_compared_the_number(office):
    phone = Phone(office)
    answer = phone.enrol(office.people.invite(OWNER, "Mr Sharma"))
    number = answer.json()["number"]
    assert number == number_of(phone.public_key)
    assert phone.login().json()["code"] == "not_allowed"
    with pytest.raises(DeskError, match="this number"):
        office.people.confirm(OWNER, "0000 0000", office.root)
    with pytest.raises(DeskError, match="this number"):
        office.people.confirm("else@company.example", number, office.root)
    assert phone.login().status_code == 403
    office.people.confirm(OWNER, number.replace(" ", "-"), office.root)
    assert phone.login().status_code == 200


def test_an_invitation_works_once_and_not_for_long(office):
    code = office.people.invite(OWNER, "Mr Sharma")
    assert Phone(office).enrol("x" * 32).json()["code"] == "old_link"
    assert Phone(office).enrol(code).status_code == 200
    assert Phone(office).enrol(code).json()["code"] == "old_link"
    late = office.people.invite(OWNER, "Mr Sharma")
    office.now += 15 * 60
    assert Phone(office).enrol(late).json()["code"] == "old_link"


def test_a_new_invitation_ends_the_one_before(office):
    first = office.people.invite(OWNER, "Mr Sharma")
    office.people.invite(OWNER, "Mr Sharma")
    assert Phone(office).enrol(first).json()["code"] == "old_link"


def test_a_public_key_without_its_private_half_is_not_added(office):
    phone, other = Phone(office), Phone(office)
    phone.public_key = other.public_key
    code = office.people.invite(OWNER, "Mr Sharma")
    assert phone.enrol(code).status_code == 401
    assert Phone(office).enrol(code).status_code == 200


def test_only_the_root_key_admits(office, tmp_path):
    number = Phone(office).enrol(office.people.invite(OWNER, "S")).json()["number"]
    wrong = tmp_path / "wrong.key"
    wrong.write_bytes(bytes(SigningKey.generate()))
    with pytest.raises(DeskError, match="not the root key"):
        office.people.confirm(OWNER, number, wrong)
    with pytest.raises(DeskError, match="not a 32-byte key"):
        office.people.confirm(OWNER, number, tmp_path / "nowhere.key")
    # The desk serves without it.
    office.people.confirm(OWNER, number, office.root)
    office.root.unlink()
    office.ask()
    assert office.people.people()[0][1] is True


def test_who_is_removed_is_out_at_once(office):
    office.ask()
    phone, other = office.phone(), office.phone("second@company.example")
    draft = phone.draft().json()
    assert office.people.remove(OWNER) == 1
    for answer in (
        phone.answer(draft),
        phone.draft(),
        phone.post("questions", {"language": "en"}),
        phone.login(),
    ):
        assert answer.json()["code"] == "not_allowed"
    assert other.draft().status_code == 200
    keys = [key["key_id"] for key in office.people.bundle()["keys"]]
    assert len(keys) == 3 and office.people.bundle()["bundle_version"] == 4


@pytest.mark.parametrize("principal", ["nobody", " a@b", "owner-root@company.example"])
def test_a_principal_that_cannot_be(office, principal):
    with pytest.raises(DeskError):
        office.people.invite(principal, "Mr Sharma")


def test_the_files_are_for_the_desk_alone(office):
    folder = office.people.folder
    assert folder.stat().st_mode & 0o777 == 0o700
    for name in ("root.key", "desk.key", "grants.json", "desk.db"):
        assert (folder / name).stat().st_mode & 0o777 == 0o600
    with pytest.raises(DeskError, match="already"):
        People.begin(folder, "company.example")


# ---------------------------------------------------------------------- the login


def test_without_a_login_there_is_nothing_to_see(office):
    office.ask()
    phone = Phone(office)
    for path in ("questions", "draft", "answer"):
        assert phone.post(path, {"language": "en"}).status_code == 401
    phone.http.cookies.set(COOKIE, "guess", domain="desk.company.example")
    assert phone.post("questions", {"language": "en"}).status_code == 401


def test_a_login_ends(office):
    phone = office.phone()
    office.now += 10 * 60
    assert phone.post("questions", {"language": "en"}).status_code == 401
    assert phone.login().status_code == 200
    token = phone.http.cookies[COOKIE]
    phone.post("leave")
    phone.http.cookies.set(COOKIE, token, domain="desk.company.example")
    assert phone.post("questions", {"language": "en"}).status_code == 401


def test_a_login_cannot_be_played_again_or_made_elsewhere(office):
    phone = office.phone()
    nonce = phone.post("nonce").json()["nonce"]
    document = {"spec": LOGIN_SPEC, "origin": ORIGIN, "nonce": nonce}
    body = {
        "nonce": nonce,
        "public_key": phone.public_key,
        "signature": phone.sign(document),
    }
    assert phone.post("login", body).status_code == 200
    assert phone.post("login", body).json()["code"] == "late"
    assert phone.login(origin="https://desk.evil.example").status_code == 401
    assert phone.login(spec=ENROL_SPEC).status_code == 401


def test_the_cookie_stays_with_the_browser(office):
    header = office.phone().login().headers["set-cookie"].lower()
    for part in ("httponly", "secure", "samesite=strict", "path=/", "__host-"):
        assert part in header


# ----------------------------------------------------------------------- the web


def test_requests_from_other_pages_and_names_are_refused(office):
    phone = office.phone()
    body = {"language": "en"}
    evil = "https://evil.example"
    assert phone.post("questions", body, Origin=evil).status_code == 403
    assert phone.post("questions", body, Host="evil.example").status_code == 421
    form = "application/x-www-form-urlencoded"
    assert phone.post("questions", body, **{"Content-Type": form}).status_code == 415
    assert phone.http.get("/api/questions").status_code == 405
    big = {"language": "e" * MAX_BODY}
    assert phone.post("questions", big).status_code == 413
    for raw in ("", "[]", "{", "null"):
        answer = phone.http.post(
            "/api/nonce",
            content=raw,
            headers={"Origin": ORIGIN, "Content-Type": "application/json"},
        )
        assert answer.status_code == 400


def test_every_answer_has_the_headers(office):
    http = testclient.TestClient(office.app, base_url=ORIGIN)
    for path in ("/", "/app.js", "/app.css", "/icon.svg", "/nothing", "/health"):
        headers = http.get(path).headers
        assert "default-src 'none'" in headers["content-security-policy"]
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["cache-control"] == "no-store"
        assert "server" not in headers
    assert http.get("/", headers={"Host": "evil"}).headers["referrer-policy"]


def test_the_open_door_cannot_be_filled_up(office):
    phone = Phone(office)
    codes = {phone.post("nonce").status_code for _ in range(1001)}
    assert codes == {200, 503}
    office.now += 121
    assert phone.post("nonce").status_code == 200


# --------------------------------------------------------------------- the words


def test_everything_that_is_signed_is_shown(office):
    office.ask(vendor_name="Gupta \u202eTraders", extra={"a": [1]})
    phone = office.phone()
    (question,) = phone.post("questions", {"language": "hi"}).json()["waiting"]
    shown = question["presentation"]
    assert "Gupta [U+202E]Traders" in shown["ask"]
    assert "24 घंटे" in shown["ask"]
    assert shown["signed"] == [
        ["vendor_name", "वेंडर", "Gupta [U+202E]Traders"],
        ["vendor_id", "वेंडर नंबर", "V-17"],
        ["minutes", "कितने मिनट", "1440"],
        ["extra", "extra", '{"a": [1]}'],
    ]
    assert shown["said"] == [["sender", "मेल कहाँ से आया", "a@b.example"]]


def test_codes_are_put_in_words_but_never_in_what_is_signed(office):
    words = {"ask": "?", "yes": "y", "no": "n"}
    wording = Wording(
        {
            HOLD: {
                "en": words,
                "values": {"V-17": {"en": "x"}, "a@b.example": {"en": "x"}},
            }
        }
    )
    office.ask()
    shown = wording.presentation(office.approvals.question("r-1"), "en")
    assert shown["said"] == [["sender", "sender", "x"]]
    assert ["vendor_id", "vendor_id", "V-17"] in shown["signed"]


def remembering(office, body, **changes: Any) -> Any:
    """The question about something that an agent wants to remember."""
    arguments = {"channel": "store.memory", "body": body}
    action = ActionIntent.capture(
        request_id="m-1",
        agent_id="planner",
        framework="test",
        tool_name=MEMORY_WRITE,
        capability=MEMORY_WRITE,
        arguments=arguments,
    )
    binding = DecisionBinding.capture(
        action,
        execution_action={
            "subject_principal": "planner@company.example",
            "subject_key_id": "planner",
            "action": MEMORY_WRITE,
            "resource": "store.memory/company/limits",
            "parameters": arguments,
        },
        dispatch=DISPATCH,
    )
    office.approvals.put(action, binding, reason="a person has to approve")
    return office.approvals.question("m-1")


@pytest.mark.parametrize(
    ("text", "was", "ask"),
    [
        ("50,000", None, "Let planner remember this as company/limits?"),
        ("50,000", "40,000", "Change what planner remembers as company/limits?"),
        (None, "40,000", "Delete what planner remembers as company/limits?"),
    ],
)
def test_what_an_agent_wants_to_remember_is_asked_in_words(office, text, was, ask):
    body = {"entry": "company/limits", "text": text, "was": was}
    question = remembering(office, body)
    shown = Wording({}).presentation(question, "hinglish")
    assert shown["ask"] == ask and shown["note"].startswith("The agent acts on this")
    assert dict((name, said) for name, _, said in shown["signed"]) == {
        "body": json.dumps(body, sort_keys=True),
        "channel": "store.memory",
    }
    words = {"ask": "{agent}: {entry}?", "yes": "Yes", "no": "No"}
    own = Wording({MEMORY_WRITE: {"en": words}}).presentation(question, "en")
    assert (own["ask"], own["yes"]) == ("planner: company/limits?", "Yes")


@pytest.mark.parametrize(
    "body",
    [
        "hello",
        {"entry": "a", "text": "b"},
        {"entry": "a", "text": 7, "was": None},
        {"entry": ["a"], "text": "b", "was": None},
        {"entry": "a", "text": "b", "was": None, "also": "c"},
    ],
)
def test_a_message_to_another_agent_is_not_shown_as_a_memory(office, body):
    shown = Wording({}).presentation(remembering(office, body), "en")
    assert shown["ask"] == "Allow this: channel.write?" and shown["note"] == ""


def test_another_action_with_the_same_body_is_not_a_memory():
    body = {"entry": "a", "text": "b", "was": None}
    action = {"action": MEMORY_WRITE, "parameters": {"body": body}}
    assert memory_change(action) == body
    assert memory_change(action | {"action": "mail.send"}) is None


def test_an_action_without_words_is_still_asked_for(office):
    wording = Wording({})
    office.ask()
    shown = wording.presentation(office.approvals.question("r-1"), "en")
    assert shown["ask"] == f"Allow this: {HOLD}?"
    assert len(shown["signed"]) == 3
    # The words need a value that this action does not have.
    words = {"ask": "Pay {amount:rupees}?", "yes": "Yes", "no": "No"}
    shown = Wording({HOLD: {"en": words}}).presentation(
        office.approvals.question("r-1"), "en"
    )
    assert shown["ask"] == f"Allow this: {HOLD}?"


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {HOLD: {}},
        {HOLD: {"en": {"ask": "?", "yes": "y"}}},
        {HOLD: {"en": {"ask": "{x:money}", "yes": "y", "no": "n"}}},
        {HOLD: {"fr": {"ask": "?", "yes": "y", "no": "n"}}},
        {HOLD: {"en": {"ask": "?", "yes": "y", "no": "n"}, "labels": {"a": {"en": 1}}}},
    ],
)
def test_wrong_words_end_it(raw):
    with pytest.raises(ConfigurationError):
        Wording(raw)


def test_how_a_person_says_numbers():
    assert [rupees(n, "en") for n in (0, 5, 99900, 100000, 125000050, 10**12)] == [
        "₹0",
        "₹0.05",
        "₹999",
        "₹1,000",
        "₹12,50,000.50",
        "₹10,00,00,00,000",
    ]
    assert [duration(n, "hinglish") for n in (1, 90, 1440, 2880, 3000)] == [
        "1 minute",
        "1 ghanta 30 minute",
        "24 ghante",
        "2 din",
        "2 din 2 ghante",
    ]
    assert rupees(True, "en") == "true" and duration("12", "en") == "12"
    assert fill("{a} {b}", {"a": "{b}", "b": 1}, "en") == "{b} 1"
    assert visible("क्\u200dष\u0000") == "क्\u200dष[U+0000]"


# ------------------------------------------------------------------- the messages


def test_a_message_goes_out_once_for_a_question_and_says_nothing_of_it(office):
    sent: list[Any] = []
    notifier = Notifier(
        approvals=office.approvals,
        link=ORIGIN,
        body={"chat_id": 7, "text": "Please look: {link}", "more": ["{link}"]},
        send=lambda body: sent.append(json.loads(body)),
        clock=lambda: office.now,
    )
    assert not notifier.look()
    office.ask()
    assert notifier.look() and not notifier.look()
    assert sent == [{"chat_id": 7, "text": f"Please look: {ORIGIN}", "more": [ORIGIN]}]
    office.ask("r-2")
    assert notifier.look() and len(sent) == 2


def test_a_message_that_fails_is_tried_again_and_its_address_is_not_logged(
    office, caplog
):
    tries: list[float] = []

    def send(_: bytes) -> None:
        tries.append(office.now)
        if len(tries) < 4:
            raise OSError("https://api.example/bot-SECRET/send is away")

    notifier = Notifier(
        approvals=office.approvals,
        link=ORIGIN,
        body={},
        send=send,
        clock=lambda: office.now,
    )
    office.ask()
    start = office.now
    with caplog.at_level(logging.DEBUG):
        while not notifier.look():
            office.now += 1
    assert [moment - start for moment in tries] == [0, 5, 15, 35]
    assert "did not go out" in caplog.text and "SECRET" not in caplog.text
    with pytest.raises(ValueError, match="https"):
        post_to("http://api.example")


# ---------------------------------------------------------------- stop everything


class Line:
    """The vendor book, as far as the desk sees it."""

    def __init__(self) -> None:
        self.away = False
        self.told: list[tuple[str, str]] = []
        self.holds: Stop | None = None

    def stop(self, stop_id: str, by: str) -> None:
        if self.away:
            raise PaymentDataError("the vendor book does not answer")
        self.told.append((stop_id, by))
        self.holds = Stop(stop_id, by, 1.0)

    def stopped(self) -> Stop | None:
        if self.away:
            raise PaymentDataError("the vendor book does not answer")
        return self.holds


@pytest.fixture()
def line(office):
    line = Line()
    office.desk.switch = Switch(office.people, office.approvals, line)
    return line


def press(phone, **changed: str) -> Any:
    nonce = phone.post("nonce").json()["nonce"]
    paper = {"spec": STOP_SPEC, "origin": ORIGIN, "nonce": nonce} | changed
    body = {"nonce": nonce, "public_key": phone.public_key}
    return phone.post("stop", body | {"signature": phone.sign(paper)})


def test_one_finger_stops_everything(office, line):
    phone = office.phone()
    for number in (1, 2, 3):
        office.ask(f"r-{number}")
    phone.answer(phone.draft("r-1").json())
    phone.answer(phone.draft("r-2", "DENY").json())
    late = phone.draft("r-3").json()
    phone.post("leave")  # and nobody has to log in for it
    assert press(phone).json() == {
        "stop": {
            "needed": 1,
            "stopped": True,
            "by": "Mr Sharma",
            "at": 1.0,
            "sure": True,
        }
    }
    assert [name for _, name in line.told] == ["Mr Sharma"]
    # The yes that was not used is gone, and the open question too. The no stays.
    assert [office.state(f"r-{n}").value for n in (1, 2, 3)] == [
        *("STOPPED", "REFUSED", "STOPPED")
    ]
    phone.login()
    assert phone.answer(late).json()["code"] == "answered"
    assert phone.draft("r-3").json()["code"] == "stopped"


def test_while_it_is_stopped_nothing_new_is_approved(office, line):
    phone = office.phone()
    press(phone)
    office.ask()
    seen = phone.post("questions", {"language": "en"}).json()
    assert seen["waiting"] == [] and seen["stop"]["by"] == "Mr Sharma"
    assert phone.draft().json()["code"] == "stopped"
    assert phone.draft(decision="DENY").json()["code"] == "stopped"
    # Strangers learn that it is stopped, and not by whom.
    assert phone.post("hello").json()["stop"] == {
        "needed": 1,
        "stopped": True,
        "sure": True,
    }
    line.holds = None  # two people have started it again
    office.desk.switch.tell()
    assert len(phone.post("questions", {"language": "en"}).json()["waiting"]) == 1
    assert phone.answer(phone.draft().json()).json() == {"state": "APPROVED"}


def test_a_stop_is_told_until_the_book_has_heard_it(office, line):
    phone = office.phone()
    line.away = True
    stop = press(phone).json()["stop"]
    assert (stop["stopped"], stop["sure"], stop["at"]) == (True, False, office.now)
    office.ask()
    assert phone.draft().json()["code"] == "stopped"
    # Even if the desk itself has fallen over in between.
    line.away = False
    again = Switch(office.people, office.approvals, line)
    assert again.now().sure is False
    again.tell()
    again.tell()
    assert len(line.told) == 1 and again.now().sure is True


def test_only_a_confirmed_phone_stops_and_each_signature_once(office, line):
    phone, stranger = office.phone(), Phone(office)
    stranger.enrol(office.people.invite("new@company.example", "New"))
    assert press(stranger).json()["code"] == "not_allowed"
    assert press(phone, spec=LOGIN_SPEC).status_code == 401
    assert press(phone, origin="https://evil.example").status_code == 401
    assert press(phone, nonce="another").status_code == 401

    nonce = phone.post("nonce").json()["nonce"]
    paper = {"spec": STOP_SPEC, "origin": ORIGIN, "nonce": nonce}
    body = {"nonce": nonce, "public_key": phone.public_key}
    body |= {"signature": phone.sign(paper)}
    assert phone.post("login", body).status_code == 401  # it opens no door either
    assert line.told == []
    nonce = phone.post("nonce").json()["nonce"]
    paper["nonce"] = body["nonce"] = nonce
    body["signature"] = phone.sign({k: paper[k] for k in ("spec", "origin", "nonce")})
    assert phone.post("stop", body).status_code == 200
    assert phone.post("stop", body).json()["code"] == "late"
    assert len(line.told) == 1

    office.people.remove(OWNER)
    assert press(phone).json()["code"] == "not_allowed"


def test_a_desk_without_a_switch_has_no_button(office):
    phone = office.phone()
    assert phone.post("hello").json() == {"organisation": "company.example", "stop": {}}
    assert press(phone).status_code == 404


def test_the_auditor_sees_who_has_stopped_it(office, line, tmp_path):
    phone = office.phone()
    office.ask()
    phone.answer(phone.draft().json())
    office.now += 60
    press(phone)
    folder = tmp_path / "out"
    until = office.now + 1
    assert (
        register.export(office.people, office.approvals, folder, since=0, until=until)
        == 2
    )
    with open(folder / "register.csv", encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert [(r["answer"], r["person"], r["login"], r["result"]) for r in rows] == [
        ("YES", "Mr Sharma", OWNER, "not done, everything was stopped"),
        ("STOP", "Mr Sharma", OWNER, "stopped"),
    ]
    assert register.verify(folder)[0] == 2

    papers = folder / "papers.json"
    good = json.loads(papers.read_text("utf-8"))
    # What a phone signs to log in is no order to stop.
    login = {"spec": LOGIN_SPEC, "origin": ORIGIN, "nonce": "n"}
    login |= {"signature": phone.sign(login)}
    for change in (
        lambda d: d["stops"][0]["paper"].update(nonce="another"),
        lambda d: d["stops"][0].update(paper=login),
        lambda d: d["stops"][0].update(key_id="approval-desk"),
        lambda d: d["stops"][0].update(name="Somebody Else"),
        lambda d: d["stops"].clear(),
    ):
        document = json.loads(json.dumps(good))
        change(document)
        papers.write_text(json.dumps(document), "utf-8")
        with pytest.raises(DeskError):
            register.verify(folder)


# --------------------------------------------------------------- the configuration


@pytest.fixture()
def config(tmp_path):
    raw = json.loads((ROOT / "deploy/desk.example.json").read_text("utf-8"))
    return raw | {
        "folder": str(tmp_path / "desk"),
        "approvals": str(tmp_path / "approvals.db"),
        "wording": str(ROOT / "deploy/wording.example.json"),
    }


@pytest.mark.parametrize(
    ("change", "complaint"),
    [
        ({"debug": 1}, "unknown debug"),
        ({"origin": "http://desk.company.example"}, "https"),
        ({"origin": "http://localhost.evil.example"}, "https"),
        ({"origin": "https://desk.company.example/"}, "origin must look like"),
        ({"listen": {"host": "0.0.0.0", "port": 443}}, "without tls"),
        ({"question_minutes": 0}, "question_minutes"),
        ({"question_minutes": True}, "question_minutes"),
        ({"notify": {"body": {}}}, "address_environment_variable"),
        ({"folder": "desk"}, "absolute path"),
        ({"stop": {"address": "https://book"}}, "token_environment_variable"),
    ],
)
def test_a_wrong_setting_ends_it(config, change, complaint):
    load(config)
    with pytest.raises(ConfigurationError, match=complaint):
        load(config | change)


def test_the_office_does_it_with_commands(config, tmp_path, capsys):
    path = tmp_path / "desk.json"
    path.write_text(json.dumps(config))

    def run(*arguments: str) -> tuple[int, str]:
        code = main([arguments[0], str(path), *arguments[1:]])
        said = capsys.readouterr()
        return code, said.out + said.err

    assert run("people")[0] == 2  # no desk yet
    assert run("init")[0] == 0
    assert run("init") == (2, f"cbrain-desk: {tmp_path / 'desk'} is a desk already\n")
    code, link = run("invite", OWNER, "Mr Sharma")
    assert code == 0 and "https://approve.company.example/#enrol=" in link
    people = People(tmp_path / "desk")
    key = authority.encode_public_key(SigningKey.generate())
    number = people.enrol(link.split("#enrol=")[1].split()[0], key)
    assert "waits to be confirmed" in run("people")[1]
    assert "approvers.json" in run("confirm", OWNER, number)[1]
    assert "may approve" in run("people")[1]
    assert run("remove", OWNER)[1].startswith("1 phone(s) removed")
    assert run("people") == (0, "")
