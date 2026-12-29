"""What an agent remembers, from its wish to the owner's signature to the text.
PrivateVault is a process of its own in its secure profile; the phone is a key.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import anyio
import pytest

pytest.importorskip("agent_dna.memory.gate")
from memory_world import CHANNEL, CONFIG, Remembered  # noqa: E402
from payments_world import AGENT, CFO, OWNER  # noqa: E402

from cbrain.adapters.privatevault import PrivateVaultTransportError  # noqa: E402
from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport  # noqa: E402
from cbrain.desk import register  # noqa: E402
from cbrain.desk.people import DeskError  # noqa: E402
from cbrain.execution import approval  # noqa: E402
from cbrain.execution.approval import ApprovalError, QuestionState  # noqa: E402
from cbrain.memory import cli, writes  # noqa: E402
from cbrain.memory.writes import MemoryRefusedError, Written  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DONE, WAITING = QuestionState.DONE, QuestionState.WAITING
READ_DATA = "This agent has read personal data. Read its text before it leaves."


class Watched(Remembered):
    """With the data gate as a guard, as PrivateVault's docs/DATA-GATE.md has it."""

    guards = (
        {
            "id": "data-gate",
            "mode": "enforce",
            "covers": "text",
            "silent_after_seconds": 3600,
            "most_open": 50,
            "codes": {
                "HAS_READ_DATA": {"about": "agent", "then": "hold", "says": READ_DATA}
            },
        },
    )

    def report(self, *agents: str) -> None:
        found = [{"code": "HAS_READ_DATA", "about": [agent]} for agent in agents]
        key = self.settings.api_keys["data-gate"]
        answer = PrivateVaultHttpTransport(
            base_url=self.address,
            headers_provider=lambda: {"X-API-Key": key},
            allow_insecure_localhost=True,
        ).post_json("/v1/guards/findings", {"findings": found})
        assert answer.status_code == 202, answer


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        world = Watched(tmp_path_factory.mktemp("remembered"))
        for name, value in world.environment.items():
            patch.setenv(name, value)
        with world.privatevault():
            world.report()
            yield world
        world.tally.shutdown()


@pytest.fixture()
def world(running):
    running.forget_questions()
    return running


@pytest.fixture()
def entry(request):
    """A fact of the company that nobody has written yet."""
    return f"company/{abs(hash(request.node.name))}"


def ask(world, entry, text, was=None, **more) -> str:
    asked = world.memory.write(entry, text, was=was, **more)
    assert asked.state is WAITING and asked.request_id is not None
    return asked.request_id


def known(world, entry, text) -> None:
    number = ask(world, entry, text)
    assert world.answer(OWNER, number) == "APPROVED"
    assert world.memory.hand_in(number) is DONE


# ---- the usual way -------------------------------------------------------------------


def test_a_note_needs_nobody_and_a_fact_needs_the_owner(world, entry):
    memory = world.memory
    assert memory.write("notes/today", "call Gupta", was=None) == Written(DONE)
    assert memory.write("notes/today", None, was="call Gupta") == Written(DONE)
    assert world.waiting() == []

    number = ask(world, entry, "50,000 a month")
    assert memory.write(entry, "50,000 a month", was=None) == Written(WAITING, number)
    (question,) = world.waiting()  # one question, however often
    shown = world.desk_here.wording.presentation(question, "en")
    assert shown["ask"] == f"Let {AGENT} remember this as {entry}?"
    assert memory.read(entry) is None
    assert world.answer(OWNER, number) == "APPROVED"
    assert memory.read(entry) is None  # the desk writes nothing
    assert memory.hand_in(number) is DONE
    assert memory.read(entry) == "50,000 a month"
    # The same wish once more finds it there, and asks nobody.
    assert memory.write(entry, "50,000 a month", was=None) == Written(DONE)

    change = ask(world, entry, "60,000 a month", "50,000 a month")
    shown = world.desk_here.wording.presentation(world.waiting()[0], "en")
    assert shown["ask"] == f"Change what {AGENT} remembers as {entry}?"
    world.answer(OWNER, change)
    assert memory.hand_in_all() == [DONE]
    gone = ask(world, entry, None, "60,000 a month")
    world.answer(OWNER, gone)
    assert memory.hand_in_all() == [DONE] and memory.read(entry) is None


def test_no_sidecar_runs_it(world, entry):
    world.answer(OWNER, ask(world, entry, "x"))
    assert world.carry_out() == []
    assert world.memory.read(entry) is None


def test_a_no_is_a_no(world, entry):
    number = ask(world, entry, "9,00,00,000 a month")
    assert world.answer(OWNER, number, "DENY") == "REFUSED"
    again = world.memory.write(entry, "9,00,00,000 a month", was=None)
    assert again == Written(QuestionState.REFUSED, number)
    assert world.waiting() == [] and world.memory.read(entry) is None
    assert ask(world, entry, "9,00,00,000 a month", again=True) != number


def test_only_who_the_company_file_names_may_sign(world, entry):
    number = ask(world, entry, "x")
    with pytest.raises(DeskError, match="somebody else"):
        world.answer(CFO, number)
    assert world.answer(OWNER, number) == "APPROVED"


def test_the_auditor_finds_both_texts(world, entry):
    known(world, entry, "50,000")
    world.answer(OWNER, ask(world, entry, "60,000", "50,000"))
    out = world.folder / f"out-{entry[8:]}"
    people = world.desk_here.people
    register.export(people, world.approvals, out, since=0, until=time.time() + 1)
    assert register.verify(out)[0] >= 2
    papers = json.loads((out / "papers.json").read_text("utf-8"))["papers"]
    body = papers[-1]["approval"]["request"]["action"]["parameters"]["body"]
    assert body == {"entry": entry, "text": "60,000", "was": "50,000"}


# ---- attacks -------------------------------------------------------------------------


def test_an_entry_of_another_agent_is_not_even_asked(world):
    with pytest.raises(MemoryRefusedError, match="memory_not_the_owner"):
        world.memory.write("other/x", "x", was=None)
    with pytest.raises(MemoryRefusedError, match="memory_no_owner"):
        world.memory.write("nobody/x", "x", was=None)
    assert world.waiting() == []


def test_an_old_text_that_is_not_there(world, entry):
    """The owner would read "until now: 40,000" where 50,000 is."""
    known(world, entry, "50,000")
    with pytest.raises(MemoryRefusedError, match="memory_changed"):
        world.memory.write(entry, "60,000", was="40,000")
    assert world.waiting() == []


def test_the_text_changes_while_the_owner_reads(world, entry, monkeypatch):
    known(world, entry, "50,000")
    first = ask(world, entry, "60,000", "50,000")
    with pytest.raises(MemoryRefusedError, match="waits for a person already"):
        world.memory.write(entry, "70,000", was="50,000")
    # Another computer, which does not know of the first question.
    monkeypatch.setattr(writes.AgentMemory, "_not_too_many", lambda *_: None)
    second = ask(world, entry, "70,000", "50,000")
    for number in (first, second):
        world.answer(OWNER, number)
    assert world.memory.hand_in(second) is DONE
    assert world.memory.hand_in(first) is QuestionState.REFUSED
    assert "memory_changed" in world.approvals.question(first).reason
    assert world.memory.read(entry) == "70,000"


def change_the_file(world, number, old, new) -> None:
    """Somebody who can write into the file of questions, and knows how it works."""
    with sqlite3.connect(world.folder / "approvals.db") as db:
        for column in ("intent", "execution_action"):
            db.execute(
                f"UPDATE approval_questions SET {column}=replace({column}, ?, ?) "
                "WHERE request_id=?",
                (old, new, number),
            )
    binding = world.memory._binding(world.approvals.question(number).intent)
    with sqlite3.connect(world.folder / "approvals.db") as db:
        db.execute(
            "UPDATE approval_questions SET digest=? WHERE request_id=?",
            (approval._digest(binding), number),
        )


def test_another_text_after_the_signature(world, entry):
    number = ask(world, entry, "50,000")
    world.answer(OWNER, number)
    change_the_file(world, number, "50,000", "9,99,99,999")
    assert world.memory.hand_in(number) in (WAITING, QuestionState.REFUSED)
    assert world.memory.read(entry) is None


def test_one_signature_writes_once(world, entry):
    number = ask(world, entry, "50,000")
    world.answer(OWNER, number)
    with sqlite3.connect(world.folder / "approvals.db") as db:
        ((signed,),) = db.execute("SELECT approval FROM approval_questions")
    assert world.memory.hand_in(number) is DONE
    world.answer(OWNER, ask(world, entry, None, "50,000"))
    assert world.memory.hand_in_all() == [DONE]
    # The old yes, put back into the file.
    with sqlite3.connect(world.folder / "approvals.db") as db:
        db.execute(
            "UPDATE approval_questions SET state='APPROVED', approval=? "
            "WHERE request_id=?",
            (signed, number),
        )
    assert world.memory.hand_in(number) is WAITING
    assert world.memory.read(entry) is None


def held_message(world) -> None:
    """From one agent to another: the same capability, and no memory."""
    memory = world.memory
    memory.channel = "team.notes"
    body = {"entry": "x", "text": "hello"}
    intent = memory._intent("message-1", "channel.write", {"body": body})
    binding = memory._binding(intent)
    world.approvals.put(intent, binding, reason="held")


def test_an_agent_that_asks_and_asks(world, entry):
    """Nobody reads the eleventh question as they read the first."""
    held_message(world)
    for n in range(writes.MOST_OPEN):
        ask(world, f"{entry}/{n}", "x")
    with pytest.raises(MemoryRefusedError, match="10 changes wait"):
        world.memory.write(f"{entry}/more", "x", was=None)
    assert len(world.waiting()) == writes.MOST_OPEN + 1
    assert world.memory.write("notes/n", "x", was=None).state is DONE
    world.memory.write("notes/n", None, was="x")


def test_after_reading_personal_data_a_note_needs_the_owner_too(world):
    """PrivateVault's ADR 0080: an agent could keep an address for another agent."""
    world.report(AGENT)
    try:
        number = ask(world, "notes/meena", "12 MG Road")
        (question,) = world.waiting()
        assert [warning.says for warning in question.warnings] == [READ_DATA]
        world.answer(OWNER, number)
        assert world.memory.hand_in(number) is DONE
        assert world.memory.read("notes/meena") == "12 MG Road"
    finally:
        with sqlite3.connect(world.folder / "privatevault.db") as db:
            db.execute("DELETE FROM guard_findings")
    world.memory.write("notes/meena", None, was="12 MG Road")


def test_one_bad_question_does_not_hold_up_the_others(world, entry):
    numbers = [ask(world, f"{entry}/{n}", "x") for n in (1, 2)]
    for number in numbers:
        world.answer(OWNER, number)
    with sqlite3.connect(world.folder / "approvals.db") as db:
        db.execute(
            "UPDATE approval_questions SET digest='0' WHERE request_id=?",
            (numbers[0],),
        )
    with pytest.raises(ApprovalError):
        world.memory.hand_in_all()
    assert world.memory.read(f"{entry}/1") is None
    assert world.memory.read(f"{entry}/2") == "x"


def test_an_agent_hands_in_only_its_own(world, entry):
    """One file of questions for all agents. PrivateVault would refuse the write, and
    the other agent's yes would be gone."""
    number = ask(world, entry, "x")
    world.answer(OWNER, number)
    config = json.loads((world.folder / CONFIG).read_text("utf-8"))
    for other in ({"agent_id": "somebody"}, {"channel": "store.other"}):
        assert cli.load(config | other).hand_in_all() == []
    assert world.memory.hand_in_all() == [DONE]


def test_everything_is_stopped(world, entry):
    number = ask(world, entry, "x")
    world.answer(OWNER, number)
    world.approvals.stop_all()
    assert world.memory.hand_in_all() == []
    assert world.memory.read(entry) is None


# ---- when something breaks -----------------------------------------------------------


class Lost:
    """PrivateVault gets it, and its answer gets lost."""

    def __init__(self, real) -> None:
        self.real, self.lose = real, True

    def post_json(self, path, payload):
        answer = self.real.post_json(path, payload)
        if self.lose and "approval" in payload:
            self.lose = False
            raise PrivateVaultTransportError("the line is dead")
        return answer


def test_the_answer_gets_lost_after_the_write(world, entry):
    number = ask(world, entry, "50,000")
    world.answer(OWNER, number)
    memory = world.memory
    memory._decisions._transport = Lost(memory.privatevault)
    assert memory.hand_in(number) is QuestionState.APPROVED
    assert memory.hand_in(number) is DONE
    assert world.approvals.question(number).reason == "it is there already"
    assert memory.read(entry) == "50,000"


def test_an_agent_that_was_suspended_after_the_signature(world, entry):
    """It can neither write nor look, and the question ends all the same."""
    number = ask(world, entry, "50,000")
    world.answer(OWNER, number)
    book = world.folder / "privatevault.db"
    with sqlite3.connect(book) as db:
        db.execute(
            "INSERT INTO suspensions VALUES ('agent', ?, 'found', 'x', '2026-01-01')",
            (AGENT,),
        )
    try:
        assert world.memory.hand_in(number) is QuestionState.REFUSED
        assert world.approvals.question(number).reason.startswith("PrivateVault said:")
    finally:
        with sqlite3.connect(book) as db:
            db.execute("DELETE FROM suspensions")
    assert world.memory.read(entry) is None


def test_the_agent_asks_while_its_yes_is_handed_in(world, entry):
    """`serve` does both at once. The question must not be put a second time."""
    number = ask(world, entry, "50,000")
    world.answer(OWNER, number)
    memory, inside, go_on = world.memory, threading.Event(), threading.Event()
    real = memory.privatevault

    class Slow:
        def post_json(self, path, payload):
            if "approval" in payload:
                inside.set()
                assert go_on.wait(10)
            return real.post_json(path, payload)

    memory._decisions._transport = Slow()
    said: list[Written] = []
    handing = threading.Thread(target=memory.hand_in, args=(number,))
    handing.start()
    assert inside.wait(10)
    asking = threading.Thread(
        target=lambda: said.append(memory.write(entry, "50,000", was=None))
    )
    asking.start()
    time.sleep(0.2)
    go_on.set()
    for thread in (handing, asking):
        thread.join(10)
    assert said == [Written(DONE)] and world.waiting() == []
    assert world.approvals.question(number).state is DONE


@pytest.mark.parametrize("written", [False, True])
def test_a_process_that_died_on_the_way(world, entry, written):
    number = ask(world, entry, "50,000")
    world.answer(OWNER, number)
    if written:
        assert world.memory.hand_in(number) is DONE
    with sqlite3.connect(world.folder / "approvals.db") as db:
        db.execute("UPDATE approval_questions SET state='RUNNING'")
    now = world.memory.write(entry, "50,000", was=None)
    assert now == (Written(DONE) if written else Written(WAITING, number))


def test_a_privatevault_that_is_not_there(world, monkeypatch, capsys):
    config = json.loads((world.folder / CONFIG).read_text("utf-8"))
    config["privatevault"]["address"] = "http://127.0.0.1:9"
    memory, stop = cli.load(config), threading.Event()
    monkeypatch.setattr(cli, "EVERY_SECONDS", 0.01)
    assert cli.Tools(memory).recall("notes/x").startswith("NOT DONE. PrivateVault")
    monkeypatch.setattr(
        memory,
        "hand_in_all",
        lambda: (_ for _ in ()).throw(PrivateVaultTransportError("no line")),
    )
    timer = threading.Timer(0.3, stop.set)
    timer.start()
    assert cli.run(memory, stop) == 0
    assert capsys.readouterr().err == "cbrain-memory: no line\n"  # said once


# ---- the command and the agent's tools -----------------------------------------------


def test_the_command(world, entry, capsys, tmp_path):
    file = tmp_path / "limit.txt"
    file.write_text("50,000\nAsk Asha\u202e\n", encoding="utf-8")
    assert world.memory_command("write", entry, str(file)) == 1
    assert "A person has been asked" in capsys.readouterr().out
    (question,) = world.waiting()
    world.answer(OWNER, question.intent.request_id, "DENY")
    assert world.memory_command("write", entry, str(file)) == 1
    assert capsys.readouterr().out == "NOT WRITTEN: a person said no\n"
    assert world.memory_command("write", entry, str(file), "--ask-again") == 1
    (question,) = world.waiting()
    world.answer(OWNER, question.intent.request_id)
    capsys.readouterr()
    assert world.memory_command("write", entry, str(file)) == 0
    assert capsys.readouterr().out == "Done\n"
    assert world.memory_command("show", entry) == 0
    assert capsys.readouterr().out == "50,000\nAsk Asha[U+202E]\n"
    assert world.memory_command("show") == 0
    assert entry in capsys.readouterr().out.splitlines()
    assert world.memory_command("show", "notes/nothing") == 1
    empty = tmp_path / "empty.txt"
    empty.write_text("\n")
    assert world.memory_command("write", entry, str(empty)) == 2
    assert "To delete an entry: delete" in capsys.readouterr().err
    assert world.memory_command("write", "other/x", str(file)) == 2
    assert "memory_not_the_owner" in capsys.readouterr().err


def test_the_command_waits_for_the_signature(world, entry, tmp_path):
    file = tmp_path / "limit.txt"
    file.write_text("50,000", encoding="utf-8")

    def sign() -> None:
        while not (waiting := world.waiting()):
            time.sleep(0.05)
        world.answer(OWNER, waiting[0].intent.request_id)

    owner = threading.Thread(target=sign)
    owner.start()
    assert world.memory_command("write", entry, str(file), "--wait", "1") == 0
    owner.join()
    assert world.memory.read(entry) == "50,000"


def test_the_agents_tools_as_a_program(world, entry):
    """MCP over stdio, as an agent starts it. The yes comes while it runs."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "cbrain.memory.cli", "serve", str(world.folder / CONFIG)],
        env=dict(world.environment),
        cwd=str(ROOT),
    )

    async def talk() -> None:
        async with stdio_client(server) as pipes, ClientSession(*pipes) as session:
            if True:
                await session.initialize()
                listed = await session.list_tools()
                assert {tool.name for tool in listed.tools} == {
                    "recall",
                    "remember",
                    "forget",
                    "list_entries",
                }

                async def call(name: str, **arguments: str) -> str:
                    answer = await session.call_tool(name, arguments)
                    return "".join(part.text for part in answer.content)

                assert await call("recall", entry=entry) == (
                    "Nothing is kept under this name."
                )
                wish = {"entry": entry, "text": "50,000"}
                assert "A person has been asked" in await call("remember", **wish)
                (question,) = world.waiting()
                world.answer(OWNER, question.intent.request_id)
                with anyio.fail_after(20):
                    while await call("recall", entry=entry) != "50,000":
                        await anyio.sleep(0.2)
                assert await call("remember", **wish) == "Done."
                assert entry in await call("list_entries", prefix="company/")
                refused = await call("remember", entry="other/x", text="x")
                assert refused.startswith("NOT DONE. PrivateVault said:")
                assert "A person has been asked" in await call("forget", entry=entry)

    anyio.run(talk)


def test_a_write_over_a_text_that_was_not_read(world, entry):
    known(world, entry, "50,000")
    tools = cli.Tools(world.memory)
    assert "memory_changed" in tools.remember(entry, "60,000")
    assert tools.recall(entry) == "50,000"
    assert "A person has been asked" in tools.remember(entry, "60,000")
    # What it has written itself, it has read.
    assert tools.remember("notes/plan", "first") == "Done."
    assert tools.remember("notes/plan", "second") == "Done."
    assert tools.forget("notes/plan") == "Done."
    assert tools.recall("notes/plan") == "Nothing is kept under this name."


def test_the_loop_as_a_program(world, entry):
    number = ask(world, entry, "50,000")
    process = subprocess.Popen(
        [sys.executable, "-m", "cbrain.memory.cli", "run", str(world.folder / CONFIG)],
        cwd=ROOT,
        env=dict(world.environment),
    )
    try:
        world.answer(OWNER, number)
        end = time.monotonic() + 20
        while world.memory.read(entry) != "50,000":
            assert process.poll() is None and time.monotonic() < end
            time.sleep(0.1)
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_what_is_in_the_file_is_checked(world, capsys):
    config = json.loads((world.folder / CONFIG).read_text("utf-8"))
    assert config["channel"] == CHANNEL
    for changes, said in (
        ({"question_minutes": 0}, "from 1 to 10080"),
        ({"question_minutes": 10081}, "from 1 to 10080"),
        ({"channel": ""}, "channel"),
        ({"more": 1}, "unknown more"),
    ):
        world.write("bad.json", config | changes)
        assert cli.main(["show", str(world.folder / "bad.json")]) == 2
        assert said in capsys.readouterr().err
    config["privatevault"]["key_environment_variable"] = "NOT_SET_HERE"
    world.write("bad.json", config)
    assert cli.main(["show", str(world.folder / "bad.json")]) == 2
    assert "NOT_SET_HERE is not set" in capsys.readouterr().err
