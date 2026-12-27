"""The payment check's world, with the mail guard enforced in PrivateVault. Never
imported by cbrain/.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from payments_world import ORG, PaymentsWorld, company

from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport
from cbrain.guards import cli
from cbrain.guards.clearing import Clearing
from cbrain.guards.codes import CAME, SENDER, mail_guard
from cbrain.payments.company import Company

CONFIG = "cbrain-guards.json"
_FILES = Company.read(company("tls-spki-sha256:" + "0" * 64)).files()
_CODES = mail_guard("enforce", [])["codes"]
CAME_SAYS, SENDER_SAYS = _CODES[CAME]["says"], _CODES[SENDER]["says"]


class Guarded(PaymentsWorld):
    # What the company file makes, switched on.
    guards = tuple(one | {"mode": "enforce"} for one in _FILES["guards.json"]["guards"])

    def __init__(self, folder: Path, **more: Any) -> None:
        super().__init__(folder, **more)
        self.address = f"http://127.0.0.1:{self.ports['privatevault']}"
        self.write(
            CONFIG,
            {
                "organisation_id": ORG,
                "privatevault": {
                    "address": self.address,
                    "key_name": "guards",
                    "key_environment_variable": "PV_GUARDS_KEY",
                },
                "approvals": str(folder / "approvals.db"),
                "question_minutes": 60,
            },
        )

    @property
    def environment(self) -> dict[str, str]:
        return super().environment | {"PV_GUARDS_KEY": self.settings.api_keys["guards"]}

    def report(self, *findings: tuple[str, str]) -> None:
        """As the mail guard does."""
        key = self.settings.api_keys["mail-guard"]
        answer = PrivateVaultHttpTransport(
            base_url=self.address,
            headers_provider=lambda: {"X-API-Key": key},
            allow_insecure_localhost=True,
        ).post_json(
            "/v1/guards/findings",
            {"findings": [{"code": code, "about": [who]} for code, who in findings]},
        )
        assert answer.status_code == 202, answer

    def forget(self) -> None:
        """No question, no finding, nothing signed. And the guard was just here."""
        for file, table in (
            ("approvals.db", "approval_questions"),
            ("privatevault.db", "guard_findings"),
            ("desk/desk.db", "signatures"),
        ):
            with sqlite3.connect(self.folder / file) as db:
                db.execute(f"DELETE FROM {table}")
        with sqlite3.connect(self.folder / "book.db") as db:
            db.execute("DELETE FROM accounts WHERE how='APPROVED'")
        self.report()

    @property
    def clearing(self) -> Clearing:
        return cli.load(json.loads((self.folder / CONFIG).read_text("utf-8")))

    def open(self) -> list[dict[str, Any]]:
        listed: list[dict[str, Any]] = self.clearing.overview()["findings"]
        return listed

    def guards_command(self, name: str, *rest: str) -> int:
        return cli.main([name, str(self.folder / CONFIG), *rest])


__all__ = ["CAME", "CAME_SAYS", "CONFIG", "SENDER", "SENDER_SAYS", "Guarded"]
