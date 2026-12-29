"""`cbrain-memory`: an agent's memory, where some entries need a person's yes.

    cbrain-memory serve  CONFIG           the agent's tools, MCP over stdio
    cbrain-memory run    CONFIG           write what was signed; keep it running
    cbrain-memory show   CONFIG [ENTRY]   all names, or the text of one
    cbrain-memory write  CONFIG ENTRY FILE [--wait MINUTES] [--ask-again]
    cbrain-memory delete CONFIG ENTRY      [--wait MINUTES] [--ask-again]

`write` takes the text from FILE, or from the standard input for "-". It ends with 0 if
the text is there, 1 if it is not (yet), and 2 if it cannot be. A signature is good for
five minutes: `serve` and `run` hand it in at once.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from cbrain.adapters.privatevault import PrivateVaultAdapterError
from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport
from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.desk.wording import visible
from cbrain.execution.approval import ApprovalError, QuestionState, SqliteApprovals
from cbrain.memory.writes import SAID, AgentMemory, Written

EVERY_SECONDS = 1.0
_STANDS = {
    QuestionState.WAITING: "NOT WRITTEN YET. A person has been asked. Call this again "
    "later, with the same text",
    QuestionState.APPROVED: "NOT WRITTEN YET. It is signed, and written in a moment",
    QuestionState.REFUSED: "NOT WRITTEN: {reason}",
    QuestionState.DONE: "Done",
}


def load(raw: object) -> AgentMemory:
    config = strict.object_of(
        raw,
        "memory",
        needed=("organisation_id", "agent_id", "channel", "privatevault")
        + ("approvals", "question_minutes"),
    )
    vault = strict.object_of(
        config["privatevault"],
        "privatevault",
        needed=("address", "key_environment_variable"),
        optional=("ca",),
    )
    name = strict.text(vault, "key_environment_variable")
    if not (key := os.environ.get(name)):
        raise ConfigurationError(f"{name} is not set")
    minutes = config["question_minutes"]
    if type(minutes) is not int or not 1 <= minutes <= 7 * 24 * 60:
        raise ConfigurationError("question_minutes must be from 1 to 10080")
    return AgentMemory(
        PrivateVaultHttpTransport(
            base_url=strict.text(vault, "address"),
            headers_provider=lambda: {"X-API-Key": key},
            allow_insecure_localhost=True,
            ca_file=strict.path(vault, "ca") if "ca" in vault else None,
        ),
        SqliteApprovals(strict.path(config, "approvals"), ttl_seconds=minutes * 60),
        organisation_id=strict.text(config, "organisation_id"),
        agent_id=strict.text(config, "agent_id"),
        channel=strict.text(config, "channel"),
    )


class Tools:
    """What the agent can call. A refusal is an answer: the agent has to read it."""

    def __init__(self, memory: AgentMemory) -> None:
        self._memory = memory
        self._read: dict[str, str | None] = {}

    def recall(self, entry: str) -> str:
        """Read one entry of your memory by its name, such as company/gupta-account."""

        def read() -> str:
            text = self._read[entry] = self._memory.read(entry)
            return "Nothing is kept under this name." if text is None else text

        return _answer(read)

    def remember(self, entry: str, text: str) -> str:
        """Keep a text under a name. If there is one already, recall it first: a write
        goes only over the text you have read. Some entries need a person's yes. Then
        nothing is written yet: go on with your work, and call this again later."""
        return self._write(entry, text)

    def forget(self, entry: str) -> str:
        """Delete one entry. Recall it first."""
        return self._write(entry, None)

    def list_entries(self, prefix: str = "") -> str:
        """The names of the entries, or of those that begin with a prefix."""
        return _answer(
            lambda: "\n".join(self._memory.names(prefix)) or "Nothing is kept."
        )

    def _write(self, entry: str, text: str | None) -> str:
        def write() -> str:
            written = self._memory.write(entry, text, was=self._read.get(entry))
            if written.state is QuestionState.DONE:
                self._read[entry] = text
            return f"{_stands(self._memory, written)}."

        return _answer(write)


def _answer(tool: Callable[[], str]) -> str:
    try:
        return tool()
    except (ApprovalError, PrivateVaultAdapterError) as exc:
        return f"NOT DONE. {exc}"


def _stands(memory: AgentMemory, written: Written) -> str:
    reason = ""
    if written.request_id is not None:
        reason = memory.approvals.question(written.request_id).reason
        if not reason.startswith(SAID):  # then it is still why somebody was asked
            reason = "a person said no"
    words = _STANDS.get(written.state, f"NOT WRITTEN: {written.state.value}")
    return words.format(reason=visible(reason))


def serve(memory: AgentMemory) -> int:
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("cbrain-memory")
    tools = Tools(memory)
    for tool in (tools.recall, tools.remember, tools.forget, tools.list_entries):
        server.tool()(tool)
    stop = threading.Event()
    threading.Thread(target=run, args=(memory, stop), daemon=True).start()
    try:
        server.run()
    finally:
        stop.set()
    return 0


def run(memory: AgentMemory, stop: threading.Event) -> int:
    """Hand in every yes, until it is stopped."""
    told = ""
    while not stop.wait(EVERY_SECONDS):
        try:
            memory.hand_in_all()
            said = ""
        except (ApprovalError, PrivateVaultAdapterError) as exc:
            said = f"cbrain-memory: {exc}"
        if said and said != told:  # the standard output belongs to the agent
            print(said, file=sys.stderr, flush=True)
        told = said
    return 0


def show(memory: AgentMemory, entry: str | None) -> int:
    if entry is None:
        print("\n".join(memory.names()) or "Nothing is kept.")
        return 0
    text = memory.read(entry)
    print("Nothing is kept under this name." if text is None else visible_lines(text))
    return 0 if text is not None else 1


def visible_lines(text: str) -> str:
    return "\n".join(visible(line) for line in text.split("\n"))


def change(memory: AgentMemory, args: argparse.Namespace, text: str | None) -> int:
    was = memory.read(args.entry)
    until, told = time.monotonic() + args.wait * 60, ""
    written = memory.write(args.entry, text, was=was, again=args.ask_again)
    while True:
        if written.state is QuestionState.APPROVED and written.request_id is not None:
            state = memory.hand_in(written.request_id)
            written = Written(state, written.request_id)
        said = _stands(memory, written)
        if said != told:
            print(said, flush=True)
        told = said
        if written.state is QuestionState.DONE:
            return 0
        waits = written.state in (QuestionState.WAITING, QuestionState.APPROVED)
        if not waits or written.request_id is None or time.monotonic() >= until:
            return 1
        time.sleep(1)
        state = memory.approvals.question(written.request_id).state
        written = Written(state, written.request_id)


def _text_of(file: str) -> str:
    text = sys.stdin.read() if file == "-" else Path(file).read_text(encoding="utf-8")
    if not (text := text.removesuffix("\n")):
        raise ConfigurationError("this text is empty. To delete an entry: delete")
    return text


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cbrain-memory",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "run", "show", "write", "delete"):
        command = commands.add_parser(name)
        command.add_argument("config")
        if name == "show":
            command.add_argument("entry", nargs="?")
        if name in ("write", "delete"):
            command.add_argument("entry")
            if name == "write":
                command.add_argument("file")
            command.add_argument("--wait", type=int, default=0, metavar="MINUTES")
            command.add_argument("--ask-again", action="store_true")
    args: Any = parser.parse_args(argv)
    try:
        memory = load(strict.json_file(args.config))
        if args.command == "serve":
            return serve(memory)
        if args.command == "run":
            return run(memory, threading.Event())
        if args.command == "show":
            return show(memory, args.entry)
        text = _text_of(args.file) if args.command == "write" else None
        return change(memory, args, text)
    except (
        ConfigurationError,
        ApprovalError,
        PrivateVaultAdapterError,
        OSError,
        ValueError,
    ) as exc:
        print(f"cbrain-memory: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
