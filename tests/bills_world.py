"""The payment check's world, with an agent that pays bills through an API. PrivateVault
asks the bill book, and the bank is a stand-in that counts. Never imported by cbrain/.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

from payments_world import ASK_BILLS, KNOWN, PaymentsWorld
from sidecar_world import TOKEN, Accounts, process

from cbrain.contracts import GovernedExecution
from cbrain.deploy import gateway as gateway_file
from cbrain.payments.accounts import Account
from cbrain.payments.bills import COLUMNS

PAY = "payments.transfer"
GUPTA, VERMA = KNOWN["Gupta Traders"], KNOWN["Verma Steel"]


def row(
    bill: str,
    invoice: str,
    to_pay: str = "45000",
    *,
    vendor: str = "Gupta Traders",
    to: Account = GUPTA,
    whole: str = "",
    closed: str = "",
) -> str:
    return (
        f"{bill},{vendor},{invoice},26-12-2026,{to.ifsc},{to.number},{to_pay},{whole},"
        f"{closed}"
    )


class BillsWorld(PaymentsWorld):
    def __init__(self, folder: Path, **more: Any) -> None:
        super().__init__(folder, **more)
        self.bank = Accounts(self.certificates.server("accounts"))
        self.paid = 0
        rules = folder / "privatevault"
        text = {"type": "string"}
        self._add(
            rules / "operations.json",
            "operations",
            {
                "operation_id": PAY,
                "capability": PAY,
                "transport": "https",
                "destination": "bank",
                "operation": "POST /v1/transfers",
                "parameters_schema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "bill": text,
                        "account": text,
                        "ifsc": text,
                        "paise": {"type": "integer"},
                    },
                },
                "moves": {
                    "amount": "paise",
                    "unit": "minor",
                    "currencies": ["INR"],
                    "to": ["account"],
                    "to_kind": "bank account",
                },
                "names": {"IFSC": ["ifsc"]},
                "bill": "bill",
            },
        )
        self._add(
            rules / "grants.json",
            None,
            {"agent_id": self.agent, "capability": PAY, "granted_by": "test"},
        )
        routes = json.loads((rules / "routes.json").read_text("utf-8"))
        routes[PAY] = next(iter(routes.values())) | {
            "destination": "bank",
            "operation": "POST /v1/transfers",
            "credential_audience": "bank",
            "parameters": ["bill", "account", "ifsc", "paise"],
        }
        (rules / "routes.json").write_text(json.dumps(routes), encoding="utf-8")
        (folder / "ask-bills-token").write_text(ASK_BILLS)
        self.write(
            "bill-book.json",
            {
                "spec": "pv-bill-book/0.1",
                "asks": {
                    "url": f"https://localhost:{self.ports['book']}"
                    "/v1/firms/steel/bills",
                    "token_file": str(folder / "ask-bills-token"),
                    "ca_file": self.certificates.path("ca.pem"),
                    "timeout_seconds": 10,
                },
            },
        )
        environment = dict(self.settings.environment)
        environment["PV_BILL_BOOK_FILE"] = str(folder / "bill-book.json")
        environment["PV_BASELINE_CAPABILITIES"] += f",{PAY}"
        self.settings = replace(self.settings, environment=environment)
        self.config["targets"].append(
            {
                "destination": "bank",
                "host": "localhost",
                "port": self.bank.server_address[1],
                "operations": ["POST /v1/transfers"],
                "credential": {
                    "audience": "bank",
                    "environment_variable": "BANK_TOKEN",
                },
            }
        )

    @property
    def agent(self) -> str:
        name: str = json.loads((self.folder / "company.json").read_text())["agent_id"]
        return name

    @staticmethod
    def _add(path: Path, key: str | None, entry: dict[str, Any]) -> None:
        content = json.loads(path.read_text("utf-8"))
        (content if key is None else content[key]).append(entry)
        path.write_text(json.dumps(content), encoding="utf-8")

    def sidecar(self) -> Any:
        path = self.folder / "sidecar.json"
        path.write_text(json.dumps(self.config), encoding="utf-8")
        return process(
            ["-m", "cbrain.deploy.sidecar", str(path)],
            self.ports["sidecar"],
            {
                "VENDOR_BOOK_WRITE_TOKEN": "write-" + "w" * 32,
                "BANK_TOKEN": TOKEN,
            },
            self.folder / "sidecar.log",
        )

    def forget(self) -> None:
        """No bill, no attempt, no question, nothing paid."""
        self.bank.held.clear()
        for file, tables in (
            ("approvals.db", ("approval_questions",)),
            ("book.db", ("two_bills", "bills", "stops")),
            ("privatevault.db", ("bill_attempts",)),
            ("desk/desk.db", ("signatures", "stops")),
        ):
            with sqlite3.connect(self.folder / file) as db:
                for table in tables:
                    db.execute(f"DELETE FROM {table}")
        self.desk_here.switch.tell()

    def bills(self, *rows: str, more: tuple[str, ...] = ()) -> int:
        """The office writes these down."""
        path = self.folder / "bills.csv"
        path.write_text("\n".join([",".join(COLUMNS), *rows, ""]), encoding="utf-8")
        return self.command("bills", str(path), *more)

    def gateway(self) -> gateway_file.Gateway:
        return gateway_file.load(
            json.loads((self.folder / "gateway.json").read_text("utf-8"))
        )

    def pay(
        self, bill: str, paise: int = 45_000_00, to: Account = GUPTA
    ) -> GovernedExecution:
        """The agent pays it."""
        gateway = self.gateway()
        self.paid += 1
        intent = gateway.intent(
            PAY,
            f"pay-{self.paid}",
            arguments={
                "bill": bill,
                "account": to.number,
                "ifsc": to.ifsc,
                "paise": paise,
            },
        )
        return gateway.runtime.execute(intent, lambda _: None)


__all__ = ["GUPTA", "PAY", "VERMA", "BillsWorld", "row"]
