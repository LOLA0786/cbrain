"""Desk, phones, payment check, vendor book, sidecar and PrivateVault, all at once.
Never imported by cbrain/.
"""

from __future__ import annotations

import json
from pathlib import Path

from desk_world import DeskWorld
from payments_world import STOP, PaymentsWorld


class Office(DeskWorld, PaymentsWorld):
    desk_environment = {"VENDOR_BOOK_STOP_TOKEN": STOP}
    guards = ()

    def __init__(self, folder: Path, port: int = 0, origin: str = "") -> None:
        super().__init__(folder, port, origin)
        config = json.loads(self.desk_config.read_text("utf-8"))
        config["approval_policy"] = str(folder / "privatevault/approval-policy.json")
        config["stop"] = {
            "address": f"https://localhost:{self.ports['book']}",
            "token_environment_variable": "VENDOR_BOOK_STOP_TOKEN",
            "ca": self.certificates.path("ca.pem"),
        }
        self.desk_config.write_text(json.dumps(config), encoding="utf-8")


__all__ = ["Office"]
