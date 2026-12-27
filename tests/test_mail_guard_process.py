"""The mail guard, from a mail in a real mailbox to what the owner reads. Dovecot,
PrivateVault, the vendor book and the sidecar are processes of their own."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from email.message import EmailMessage

import pytest

pytest.importorskip("agent_dna.guards.gate")
pytest.importorskip("pypdf")
from guards_world import CAME, CAME_SAYS, SENDER, Guarded  # noqa: E402
from mail_world import OPEN_SESAME, USER, MailServer  # noqa: E402
from mail_world import running as serving  # noqa: E402
from payments_world import (  # noqa: E402
    KNOWN,
    OWNER,
    READ,
    STRANGE,
    example,
    payment_file,
)

from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport  # noqa: E402
from cbrain.execution.approval import QuestionState  # noqa: E402
from cbrain.guards import mail_cli  # noqa: E402

CONFIG = "mail-guard.json"
VENDORS = {
    "Gupta Traders": ["gupta-traders.example"],
    "Verma Steel": ["accounts@verma-steel.example"],
}
NUMBER = f"A/c no {STRANGE.number}\nIFSC {STRANGE.ifsc}"
ENDS = f"bank account ...{STRANGE.number[-4:]}"


class Watched(Guarded):
    def __init__(self, folder) -> None:
        super().__init__(folder)
        self.server = MailServer(
            self.certificates.path("accounts.pem"),
            self.certificates.path("accounts.key"),
        )
        self.write("vendor-senders.json", VENDORS)
        ca, self.example = (
            {"ca": self.certificates.path("ca.pem")},
            example("mail-guard.example.json"),
        )
        self.example["mailbox"] |= ca | {
            "host": "localhost",
            "port": self.server.port,
            "user": USER,
            "state": str(folder / "mail-state.json"),
        }
        self.example["book"] |= ca
        self.example["book"]["address"] = f"https://localhost:{self.ports['book']}"
        self.example["privatevault"]["address"] = self.address
        self.example["vendor_senders"] = str(folder / "vendor-senders.json")

    @property
    def environment(self) -> dict[str, str]:
        return super().environment | {
            "MAIL_GUARD_PASSWORD": OPEN_SESAME,
            "PV_MAIL_GUARD_KEY": self.settings.api_keys["mail-guard"],
        }

    def look(self, name: str = "once", *more: str) -> int:
        return mail_cli.main([name, str(self.folder / CONFIG), *more])


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        world = Watched(tmp_path_factory.mktemp("watched"))
        for name, value in world.environment.items():
            patch.setenv(name, value)
        with (
            serving(world.server),
            world.privatevault(),
            world.book(),
            world.sidecar(),
        ):
            yield world
        world.tally.shutdown()


@pytest.fixture()
def world(running):
    running.forget()
    running.server.empty()
    (running.folder / "mail-state.json").unlink(missing_ok=True)
    running.write(CONFIG, running.example)
    return running


def mail(text: str, sender: str = "Ravi <ravi@gupta-traders.example>", **more) -> bytes:
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, USER, "Bank details"
    for name, value in more.items():
        message[name.replace("_", "-")] = value
    message.set_content(text)
    return message.as_bytes()


def reported(world) -> set[tuple[str, str]]:
    return {(one["code"], one["about"]) for one in world.open()}


def waiting(world):
    return world.approvals.questions(QuestionState.WAITING)


def pay(world) -> int:
    file = world.folder / "today.csv"
    file.write_text(payment_file(("Gupta Traders", STRANGE, "1000", "INV 1")))
    return world.command("check", str(file))


def test_a_new_account_by_mail_is_read_on_the_phone(world, capsys):
    world.server.deliver(mail(f"Dear Sir, our bank has changed.\n{NUMBER}"))
    assert world.look() == 0
    out = capsys.readouterr().out
    assert "reported 1" in out and STRANGE.number not in out
    assert reported(world) == {(CAME, ENDS)}

    assert pay(world) == 1
    (question,) = waiting(world)
    assert [warning.says for warning in question.warnings] == [CAME_SAYS]
    # The owner has phoned the vendor, and says yes with the warning on the screen.
    assert world.answer(OWNER, question.intent.request_id) == "APPROVED"
    (result,) = world.carry_out()
    assert result.status.value == "EXECUTED", result.reason
    assert pay(world) == 0


def test_a_mail_that_the_vendor_did_not_send_stops_it(world, capsys):
    """The company's own mail server says that it was not sent from there."""
    check = "mx.company.example; dmarc=fail header.from=gupta-traders.example"
    world.server.deliver(mail(NUMBER, Authentication_Results=check))
    assert world.look() == 0
    assert reported(world) == {(CAME, ENDS), (SENDER, ENDS)}
    capsys.readouterr()
    assert pay(world) == 1
    assert "NOBODY COULD BE ASKED: a guard has stopped it" in capsys.readouterr().out
    assert waiting(world) == []

    # Until a person ends that finding. The other one stays.
    (one,) = (f["finding_id"] for f in world.open() if f["code"] == SENDER)
    assert world.guards_command("clear", one, "--because", "wrong") == 1
    (question,) = waiting(world)
    world.answer(OWNER, question.intent.request_id)
    assert world.guards_command("clear", one, "--because", "wrong") == 0
    assert pay(world) == 1
    (question,) = waiting(world)
    assert [warning.says for warning in question.warnings] == [CAME_SAYS]


def test_the_accounts_that_are_paid_today_are_left_alone(world):
    """Or anybody could stop them with a mail."""
    known = KNOWN["Gupta Traders"]
    text = f"A/c {known.number} or a/c 000{known.number}, IFSC {known.ifsc}"
    world.server.deliver(mail(text, "x@gupta-traders-pay.example"))
    assert world.look() == 0
    assert reported(world) == set()


def test_nothing_in_the_mailbox_changes(world):
    world.server.deliver(mail(NUMBER), mail("Hello"))
    before = world.server.files()
    assert world.look() == 0 and len(before) == 2
    # Dovecot writes "read" and every other mark behind the name, and "seen by a
    # program" is another folder.
    assert world.server.files() == before


def test_each_mail_is_read_once(world, capsys):
    world.server.deliver(mail(NUMBER))
    world.look()
    world.look()
    assert [one["reports"] for one in world.open()] == [1]
    world.server.deliver(mail(f"Again: {NUMBER}"))
    world.look()
    assert [one["reports"] for one in world.open()] == [2]
    capsys.readouterr()

    # Another mailbox under the same name: from the start.
    time.sleep(1.1)  # Dovecot numbers a mailbox by the second it was made
    world.server.empty()
    world.server.deliver(mail(NUMBER))
    world.look()
    assert "reported 1" in capsys.readouterr().out


def last_report(world) -> str:
    said: str = world.clearing.overview()["guards"]["mail-guard"]["last_report"]
    return said


@pytest.mark.parametrize(
    ("part", "change"),
    [
        ("mailbox", {"port": 1}),
        ("mailbox", {"folder": "No such folder"}),
        ("mailbox", {"password_environment_variable": "WRONG_PASSWORD"}),
        ("mailbox", {"ca": "other-ca.pem"}),
        ("book", {"address": "https://localhost:1"}),
        ("book", {"firms": ["a-firm-that-is-not-there"]}),
    ],
)
def test_who_could_not_look_does_not_say_that_he_has(
    world, monkeypatch, capsys, part, change
):
    monkeypatch.setenv("WRONG_PASSWORD", "guess-guess-guess")
    if "ca" in change:
        change = {"ca": world.certificates.path(change["ca"])}
    world.server.deliver(mail(NUMBER))
    world.write(CONFIG, world.example | {part: world.example[part] | change})
    with sqlite3.connect(world.folder / "privatevault.db") as db:
        db.execute("UPDATE guard_reports SET last_report=last_report-3600")
    before = last_report(world)
    assert world.look() == 2
    error = capsys.readouterr().err
    assert "cbrain-mail-guard:" in error
    assert not any(secret in error for secret in (OPEN_SESAME, "guess-guess", READ))
    assert last_report(world) == before and world.open() == []
    # Whoever is asked about a new account now reads that nobody was looking.
    assert pay(world) == 1
    (question,) = waiting(world)
    assert "stopped reporting" in question.warnings[0].says

    # And when it works again, the mail is still there to be read.
    world.write(CONFIG, world.example)
    assert world.look() == 0
    assert reported(world) == {(CAME, ENDS)}


def test_a_report_that_is_refused_is_made_again(world):
    world.server.deliver(mail(NUMBER))
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PV_MAIL_GUARD_KEY", world.settings.api_keys["guards"])
        assert world.look() == 2
    assert world.look() == 0
    assert reported(world) == {(CAME, ENDS)}


def test_more_findings_than_one_report_takes(world):
    numbers = [str(912010055000000 + n) for n in range(250)]
    world.server.deliver(*(mail(f"a/c {number}") for number in numbers))
    assert world.look() == 0
    assert len(world.open()) == 250


def test_it_runs_as_a_service(world):
    world.write(CONFIG, world.example | {"every_seconds": 10})
    program = subprocess.Popen(
        [sys.executable, "-m", "cbrain.guards.mail_cli"]
        + ["run", str(world.folder / CONFIG)],
        env=os.environ | world.environment,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert program.stdout.readline() == "looking\n"
        world.server.deliver(mail(NUMBER))
        until = time.monotonic() + 30
        while not world.open() and time.monotonic() < until:
            time.sleep(0.2)
        assert reported(world) == {(CAME, ENDS)}
    finally:
        program.terminate()
        assert program.wait(20) == 0


def test_a_saved_mail_can_be_tried(world, capsys, tmp_path):
    saved = tmp_path / "one.eml"
    saved.write_bytes(mail(NUMBER, "Gupta Traders <gupta@freemail.example>"))
    assert world.look("try", str(saved)) == 0
    out = capsys.readouterr().out
    assert "NOT SENT BY THE VENDOR" in out and "Nothing was reported." in out
    assert world.open() == []


def test_who_writes_here(world, capsys):
    world.server.deliver(mail("a"), mail("b"), mail("c", "y@x.example"))
    world.server.deliver(b"From: \x1b[2J <x@y.example>\n\nd")
    assert world.look("senders") == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].split() == ["2", "Ravi", "<ravi@gupta-traders.example>"]
    assert "\x1b" not in out and len(out.splitlines()) == 3


def test_its_key_can_only_report(world):
    vault = PrivateVaultHttpTransport(
        base_url=world.address,
        headers_provider=lambda: {"X-API-Key": world.settings.api_keys["mail-guard"]},
        allow_insecure_localhost=True,
    )
    assert vault.get_json("/v1/guards/findings").status_code == 401
    body = {"guard": "mail-guard", "findings": ["x"], "because": "wrong"}
    answer = vault.post_json("/v1/guards/clear", body | {"approval": {}})
    assert answer.status_code == 401
