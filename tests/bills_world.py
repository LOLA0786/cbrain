"""The payment check's world, with an agent that pays bills through an API. PrivateVault
asks the bill book, and the bank is a stand-in that counts. Never imported by cbrain/.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

from agent_dna.authority_v01 import encode_public_key
from agent_dna.cli import main as privatevault
from nacl.signing import SigningKey
from payments_world import ASK_BILLS, KNOWN, PaymentsWorld, example, payment_file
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
    company_more = {"files_pay_bills": True}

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
        # For one firm PrivateVault holds every bill that goes by file.
        self._add(
            rules / "policy.json",
            "policies",
            {
                "id": "ask-by-file",
                "capability": "payments.by_file.exports",
                "outcome": "require_approval",
                "reason": "test",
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
        receipts = SigningKey.generate()
        (folder / "receipts.key").write_bytes(bytes(receipts))
        key = {"sidecar-1": encode_public_key(receipts)}
        self.write(
            "bill-book.json",
            {
                "spec": "pv-bill-book/0.1",
                "asks": {
                    "url": f"https://localhost:{self.ports['book']}/v1/bills",
                    "token_file": str(folder / "ask-bills-token"),
                    "ca_file": self.certificates.path("ca.pem"),
                    "timeout_seconds": 10,
                },
                "receivers": {"bank": key, "vendor-book": key},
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
                "pays_bills": ["POST /v1/transfers"],
                "credential": {
                    "audience": "bank",
                    "environment_variable": "BANK_TOKEN",
                },
            }
        )

        self.config["targets"][0] |= {
            "pays_bills": ["POST /v1/by-file"],
            "not_paid": "POST /v1/not-paid",
        }
        # The bank's remarks have the bill.
        layouts = example("bank-layouts.example.json")
        fields = layouts["example-no-real-bank"]["fields"]
        fields["bill"] = fields.pop("reference")
        self.write("layouts.json", layouts)
        self.config["receiver"] = {
            "ledger": str(folder / "receiver.db"),
            "key_id": "sidecar-1",
            "key": str(folder / "receipts.key"),
        }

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
        self.bank.status = 200
        for file, tables in (
            ("approvals.db", ("approval_questions",)),
            ("book.db", ("by_file", "two_bills", "bills", "stops", "passed")),
            ("privatevault.db", ("bill_attempts",)),
            ("desk/desk.db", ("signatures", "stops")),
            ("receiver.db", ("receiver_transactions",)),
        ):
            with sqlite3.connect(self.folder / file) as db:
                for table in tables:
                    db.execute(f"DELETE FROM {table}")
        self.desk_here.switch.tell()
        shutil.rmtree(self.ready)
        self.ready.mkdir()

    def file(self, *payments: tuple[str, str], name: str = "today.csv") -> Path:
        """A file for net banking: each bill to Gupta Traders, with its amount."""
        path = self.folder / name
        path.write_text(
            payment_file(
                *(("Gupta Traders", GUPTA, amount, bill) for bill, amount in payments)
            ),
            encoding="utf-8",
        )
        return path

    def bills(self, *rows: str, more: tuple[str, ...] = ()) -> int:
        """The office writes these down."""
        path = self.folder / "bills.csv"
        path.write_text("\n".join([",".join(COLUMNS), *rows, ""]), encoding="utf-8")
        return self.command("bills", str(path), *more)

    def ask_the_sidecar(self, receiver: str = "bank", *more: str) -> int:
        """What PrivateVault's operator runs every few minutes."""
        tls = self.certificates
        return privatevault(
            [
                *("bills", "ask", "--db", str(self.folder / "privatevault.db")),
                *("--receiver", receiver),
                *("--url", f"https://localhost:{self.ports['sidecar']}"),
                *("--book-file", str(self.folder / "bill-book.json")),
                *("--ca", tls.path("ca.pem")),
                *("--cert", tls.path(f"{self.agent}.pem")),
                *("--key", tls.path(f"{self.agent}.key")),
                *more,
            ]
        )

    def gateway(self) -> gateway_file.Gateway:
        return gateway_file.load(
            json.loads((self.folder / "gateway.json").read_text("utf-8"))
        )

    @staticmethod
    def arguments(
        bill: str, paise: int = 45_000_00, to: Account = GUPTA
    ) -> dict[str, Any]:
        return {
            "bill": bill,
            "account": to.number,
            "ifsc": to.ifsc,
            "paise": paise,
        }

    def pay(
        self, bill: str, paise: int = 45_000_00, to: Account = GUPTA
    ) -> GovernedExecution:
        """The agent pays it."""
        gateway = self.gateway()
        self.paid += 1
        intent = gateway.intent(
            PAY,
            f"pay-{self.paid}",
            arguments=self.arguments(bill, paise, to),
        )
        return gateway.runtime.execute(intent, lambda _: None)


__all__ = ["GUPTA", "PAY", "VERMA", "BillsWorld", "row"]
