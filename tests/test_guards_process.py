"""A guard's finding, from its report to the owner's signature that ends it. The guard,
PrivateVault, the vendor book and the sidecar are real; the phone is a key."""

from __future__ import annotations

import csv
import json
import sqlite3
import time

import pytest

pytest.importorskip("agent_dna.guards.gate")
from payments_world import (  # noqa: E402
    ACCOUNTS,
    CFO,
    OWNER,
    STRANGE,
    PaymentsWorld,
    company,
    payment_file,
)

from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport  # noqa: E402
from cbrain.desk import register  # noqa: E402
from cbrain.desk.people import DeskError  # noqa: E402
from cbrain.execution.approval import ApprovalError, QuestionState  # noqa: E402
from cbrain.guards import cli  # noqa: E402
from cbrain.guards.clearing import Clearing  # noqa: E402
from cbrain.payments.company import Company  # noqa: E402

SAYS = "This account number came by mail."
CONFIG = "cbrain-guards.json"


class Guarded(PaymentsWorld):
    guards = (
        {
            "id": "mail-guard",
            "mode": "enforce",
            "covers": [
                operation["operation_id"]
                for operation in Company.read(
                    company("tls-spki-sha256:" + "0" * 64)
                ).files()["operations.json"]["operations"]
                if "names" in operation
            ],
            "silent_after_seconds": 3600,
            "most_open": 50,
            "codes": {
                "ACCOUNT_CAME_BY_MAIL": {
                    "about": "bank account",
                    "then": "hold",
                    "says": SAYS,
                }
            },
        },
    )

    def report(self, *accounts: str) -> None:
        code = "ACCOUNT_CAME_BY_MAIL"
        findings = [{"code": code, "about": [number]} for number in accounts]
        key = self.settings.api_keys["mail-guard"]
        answer = PrivateVaultHttpTransport(
            base_url=f"http://127.0.0.1:{self.ports['privatevault']}",
            headers_provider=lambda: {"X-API-Key": key},
            allow_insecure_localhost=True,
        ).post_json("/v1/guards/findings", {"findings": findings})
        assert answer.status_code == 202, answer

    def guards_command(self, *arguments: str) -> int:
        name, *rest = arguments
        return cli.main([name, str(self.folder / CONFIG), *rest])


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        world = Guarded(tmp_path_factory.mktemp("guarded"))
        world.write(
            CONFIG,
            {
                "organisation_id": world.desk_here.people.organisation_id,
                "privatevault": {
                    "address": f"http://127.0.0.1:{world.ports['privatevault']}",
                    "key_name": "guards",
                    "key_environment_variable": "PV_GUARDS_KEY",
                },
                "approvals": str(world.folder / "approvals.db"),
                "question_minutes": 60,
            },
        )
        patch.setenv("PV_GUARDS_KEY", world.settings.api_keys["guards"])
        for name, value in world.environment.items():
            patch.setenv(name, value)
        with world.privatevault(), world.book(), world.sidecar():
            yield world
        world.tally.shutdown()


@pytest.fixture()
def world(running):
    with sqlite3.connect(running.folder / "approvals.db") as db:
        db.execute("DELETE FROM approval_questions")
    with sqlite3.connect(running.folder / "privatevault.db") as db:
        db.execute("DELETE FROM guard_findings")
    with sqlite3.connect(running.folder / "desk/desk.db") as db:
        db.execute("DELETE FROM signatures")
    running.report()
    return running


def waiting(world):
    return world.approvals.questions(QuestionState.WAITING)


def clearing_of(world) -> Clearing:
    return cli.load(json.loads((world.folder / CONFIG).read_text("utf-8")))


def finding(world) -> str:
    (one,) = clearing_of(world).overview()["findings"]
    number: str = one["finding_id"]
    return number


def test_the_owner_reads_the_warning_and_the_yes_counts(world):
    world.report(STRANGE.number)
    file = world.folder / "today.csv"
    file.write_text(payment_file(("Gupta Traders", STRANGE, "1000", "INV 1")))
    assert world.command("check", str(file)) == 1
    (question,) = waiting(world)
    assert [warning.says for warning in question.warnings] == [SAYS]
    assert world.answer(OWNER, question.intent.request_id) == "APPROVED"
    (result,) = world.carry_out()
    assert result.status.value == "EXECUTED", result.reason
    assert world.command("check", str(file)) == 0


def test_a_finding_ends_by_a_signature_at_the_desk(world, capsys):
    world.report(STRANGE.number)
    number = finding(world)
    assert world.guards_command("show") == 0
    out = capsys.readouterr().out
    assert f"...{STRANGE.number[-4:]}: {SAYS}" in out and STRANGE.number not in out

    assert world.guards_command("clear", number, "--because", "wrong") == 1
    assert world.guards_command("clear", number, "--because", "wrong") == 1
    (question,) = waiting(world)  # one question, however often
    shown = world.desk_here.wording.presentation(question, "hinglish")
    assert shown["ask"] == "End this warning?"
    assert [text for _, _, text in shown["signed"]] == [
        "wrong",
        f"bank account ...{STRANGE.number[-4:]}: {SAYS}",
    ]
    with pytest.raises(DeskError, match="somebody else"):
        world.answer(ACCOUNTS, question.intent.request_id)
    assert world.answer(CFO, question.intent.request_id) == "APPROVED"
    assert world.carry_out() == []  # this is not for the sidecar
    out = world.folder / "out"
    desk = world.desk_here
    register.export(desk.people, world.approvals, out, since=0, until=time.time() + 1)
    assert register.verify(out)[0] == 1
    with open(out / "register.csv", encoding="utf-8-sig", newline="") as table:
        (row,) = csv.DictReader(table)
    assert (row["question"], row["warnings"]) == (
        "End this warning?",
        f"bank account ...{STRANGE.number[-4:]}: {SAYS}",
    )
    capsys.readouterr()
    assert world.guards_command("clear", number, "--because", "wrong") == 0
    assert capsys.readouterr().out == "ended\n"
    assert world.guards_command("show") == 0
    out = capsys.readouterr().out
    assert "Nothing is open." in out and "ended as wrong" in out
    # Asked once more, there is nothing to ask.
    assert world.guards_command("clear", number, "--because", "wrong") == 2
    assert "is not open" in capsys.readouterr().err


def test_a_no_keeps_the_finding(world, capsys):
    world.report(STRANGE.number)
    number = finding(world)
    world.guards_command("clear", number, "--because", "settled")
    (question,) = waiting(world)
    world.answer(OWNER, question.intent.request_id, "DENY")
    assert world.guards_command("clear", number, "--because", "settled") == 1
    out = capsys.readouterr().out
    assert "not ended: the answer was no. To ask once more: --ask-again" in out
    assert finding(world) == number
    again = ("clear", number, "--because", "settled", "--ask-again")
    assert world.guards_command(*again) == 1
    assert len(waiting(world)) == 1


def test_another_sentence_on_the_phone_ends_nothing(world):
    """The computer that asks was taken over."""
    world.report(STRANGE.number)
    number = finding(world)
    world.guards_command("clear", number, "--because", "wrong")
    (question,) = waiting(world)
    with sqlite3.connect(world.folder / "approvals.db") as db:
        for column in ("intent", "execution_action"):
            db.execute(
                f"UPDATE approval_questions SET {column}=replace({column}, ?, ?)",
                (SAYS, "An old test."),
            )
        db.execute("UPDATE approval_questions SET digest='x'")
    lied = world.approvals.question(question.intent.request_id)
    assert "An old test." in str(lied.execution_action)
    world.answer(OWNER, lied.intent.request_id)
    clearing = clearing_of(world)
    with sqlite3.connect(world.folder / "approvals.db") as db:
        (approval,) = db.execute("SELECT approval FROM approval_questions").fetchone()
    answer = clearing.privatevault.post_json(
        "/v1/guards/clear",
        {
            "guard": "mail-guard",
            "findings": [number],
            "because": "wrong",
            "approval": json.loads(approval)[0],
        },
    )
    assert answer.status_code == 403
    assert "APPROVAL_ACTION_MISMATCH" in answer.body["detail"]
    with pytest.raises(ApprovalError, match="another action"):
        clearing.hand_in(lied.intent.request_id)
    assert finding(world) == number


def test_a_yes_that_is_refused_is_asked_again(world):
    """Here because the sentence in the file has another one by now."""
    world.report(STRANGE.number)
    number = finding(world)
    clearing = clearing_of(world)
    request_id, _ = clearing.ask([number], "wrong")
    world.answer(OWNER, request_id)
    real = clearing.privatevault
    sent = []

    class Changed:
        get_json = real.get_json

        def post_json(self, path, payload):
            sent.append(payload)
            return real.post_json(path, {**payload, "because": "settled"})

    clearing.privatevault = Changed()
    assert clearing.hand_in(request_id) is QuestionState.WAITING
    question = world.approvals.question(request_id)
    assert "approval refused: APPROVAL_ACTION_MISMATCH" in question.reason
    assert question.signed_by == () and len(sent) == 1
    # And with PrivateVault as it is, the next yes ends it.
    clearing.privatevault = real
    world.answer(OWNER, request_id)
    assert clearing.hand_in(request_id) is QuestionState.DONE


def test_no_answer_from_privatevault_uses_up_no_yes(world):
    world.report(STRANGE.number)
    number = finding(world)
    clearing = clearing_of(world)
    request_id, _ = clearing.ask([number], "wrong")
    world.answer(OWNER, request_id)
    away = json.loads((world.folder / CONFIG).read_text("utf-8"))
    away["privatevault"]["address"] = "http://127.0.0.1:1"
    assert cli.load(away).hand_in(request_id) is QuestionState.APPROVED
    assert clearing.hand_in(request_id) is QuestionState.DONE


def test_two_who_end_the_same_one(world):
    world.report(STRANGE.number)
    number = finding(world)
    clearing = clearing_of(world)
    first, _ = clearing.ask([number], "wrong")
    second, _ = clearing.ask([number], "settled")
    assert first != second
    world.answer(OWNER, first)
    world.answer(CFO, second)
    assert clearing.hand_in(first) is QuestionState.DONE
    assert clearing.hand_in(second) is QuestionState.REFUSED


def test_only_findings_of_one_guard_that_are_open(world):
    clearing = clearing_of(world)
    with pytest.raises(ApprovalError, match="is not open"):
        clearing.ask(["gf-0"], "wrong")
    with pytest.raises(ApprovalError, match="name findings"):
        clearing.ask([], "wrong")
    assert waiting(world) == []


def test_one_signature_is_for_one_guard(world):
    """PrivateVault ends them guard by guard, and the paper names one."""
    world.report(STRANGE.number, "50200011112222")
    clearing = clearing_of(world)
    seen = clearing.overview()
    seen["findings"][0]["guard"] = "another-guard"
    clearing.overview = lambda: seen
    with pytest.raises(ApprovalError, match="one guard at a time"):
        clearing.ask([one["finding_id"] for one in seen["findings"]], "wrong")
    assert waiting(world) == []


def test_a_key_that_may_not_read_is_told_so(world, monkeypatch, capsys):
    monkeypatch.setenv("PV_GUARDS_KEY", world.settings.api_keys["mail-guard"])
    assert world.guards_command("show") == 2
    assert "scope" in capsys.readouterr().err
