"""The payment check's world, where the agent keeps a memory at PrivateVault and the
company's facts in it need the promoter. Never imported by cbrain/.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

from payments_world import AGENT, ORG, PaymentsWorld, example

from cbrain.execution.approval import QuestionState
from cbrain.memory import cli
from cbrain.memory.writes import AgentMemory

CONFIG, CHANNEL = "memory.example.json", "store.memory"
ENTRIES = {
    "notes/*": {"owner": AGENT, "ask": "never"},
    "company/*": {"owner": AGENT, "ask": "always"},
    "other/*": {"owner": "somebody", "ask": "never"},
}


class Remembered(PaymentsWorld):
    def __init__(self, folder: Path, **more: Any) -> None:
        super().__init__(folder, **more)
        self.write(
            "channels.json",
            {
                "channels": {
                    CHANNEL: {
                        "writers": [AGENT, "somebody"],
                        "readers": [AGENT],
                        "format": "text",
                        "max_bytes": 16384,
                        "entries": ENTRIES,
                    }
                }
            },
        )
        environment = dict(self.settings.environment)
        baseline = environment["PV_BASELINE_CAPABILITIES"]
        environment |= {
            "PV_CHANNELS_FILE": str(folder / "channels.json"),
            "PV_BASELINE_CAPABILITIES": f"{baseline},channel.write,channel.read",
        }
        self.settings = replace(self.settings, environment=environment)
        self.address = f"http://127.0.0.1:{self.ports['privatevault']}"
        config = example(CONFIG)
        assert (config["agent_id"], config["channel"]) == (AGENT, CHANNEL)
        self.write(
            CONFIG,
            config
            | {
                "organisation_id": ORG,
                "privatevault": config["privatevault"] | {"address": self.address},
                "approvals": str(folder / "approvals.db"),
            },
        )

    @property
    def memory(self) -> AgentMemory:
        return cli.load(json.loads((self.folder / CONFIG).read_text("utf-8")))

    def waiting(self) -> list[Any]:
        return self.approvals.questions(QuestionState.WAITING)

    def forget_questions(self) -> None:
        with sqlite3.connect(self.folder / "approvals.db") as db:
            db.execute("DELETE FROM approval_questions")

    def memory_command(self, name: str, *rest: str) -> int:
        return cli.main([name, str(self.folder / CONFIG), *rest])


__all__ = ["CHANNEL", "CONFIG", "Remembered"]
