"""The payment check of a group of two firms, with everything behind it: the vendor
book, the sidecar and PrivateVault are processes of their own. Tally is a stand-in, and
so is the bank's file. Never imported by cbrain/.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

import pytest
from cryptography.hazmat.primitives import serialization
from sidecar_world import AGENT, ARGUMENTS, ORG, World, free_port, process

from cbrain.deploy import gateway as gateway_file
from cbrain.desk.app import Desk
from cbrain.desk.people import STOP_SPEC, People
from cbrain.desk.rules import Rules
from cbrain.desk.stop import Switch
from cbrain.desk.wording import Wording
from cbrain.execution.approval import run_approved
from cbrain.execution.tls import peer_identity_from_der_certificate
from cbrain.payments.accounts import Account, Claim
from cbrain.payments.book import Book, StopLine
from cbrain.payments.cli import main

authority = pytest.importorskip("agent_dna.authority_v01")
SigningKey = pytest.importorskip("nacl.signing").SigningKey

ROOT = Path(__file__).resolve().parents[1]
READ, WRITE, STOP = "read-" + "r" * 32, "write-" + "w" * 32, "stop-" + "s" * 32
ASK = "ask-" + "a" * 32
BILLS, ASK_BILLS = "bills-" + "b" * 32, "ask-bills-" + "q" * 32
KNOWN = {
    "Gupta Traders": Account("HDFC0001234", "50100011112222"),
    "Verma Steel": Account("SBIN0004321", "000405060708"),
}
STRANGE = Account("WXYZ0004321", "912010055556666")
COLUMNS = json.loads((ROOT / "deploy/bank-layouts.example.json").read_text("utf-8"))[
    "example-no-real-bank"
]["columns"]


def example(name: str) -> Any:
    return json.loads((ROOT / "deploy" / name).read_text(encoding="utf-8"))


def payment_file(*payments: tuple[str, Account, str, str]) -> str:
    lines = [",".join(COLUMNS)]
    for name, account, amount, reference in payments:
        lines.append(
            f"NEFT,{name},{account.number},{account.ifsc},{amount},26/12/2026,"
            f"{reference},office@company.example"
        )
    return "\n".join(lines) + "\n"


class TallyStandIn(HTTPServer):
    """It answers the way TallyPrime is remembered to. No real one was asked yet."""

    def __init__(self) -> None:
        self.accounts: dict[str, Account] = dict(KNOWN)
        world = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers["Content-Length"]))
                ledgers = "".join(
                    f"<LEDGER NAME={quoteattr(name)}><PAYMENTDETAILS.LIST>"
                    f"<IFSCODE>{account.ifsc}</IFSCODE><ACCOUNTNUMBER>"
                    f"{escape(account.number)}</ACCOUNTNUMBER></PAYMENTDETAILS.LIST>"
                    "</LEDGER>"
                    for name, account in world.accounts.items()
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(f"<ENVELOPE>{ledgers}</ENVELOPE>".encode())

            def log_message(self, *_: object) -> None:
                return

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


OWNER, CFO, ACCOUNTS = (f"{who}@{ORG}" for who in ("mr-sharma", "cfo", "accounts"))
NAMES = {OWNER: "Mr Sharma", CFO: "Ravi Iyer", ACCOUNTS: "Meena Shah"}


def company(pin: str) -> dict[str, Any]:
    """The example, with the people of this world."""
    raw: dict[str, Any] = example("company.example.json")
    people = {
        person.replace("company.example", ORG).replace("owner@", "mr-sharma@"): entry
        for person, entry in raw["people"].items()
    }
    return raw | {
        "organisation_id": ORG,
        "agent_id": AGENT,
        "people": people,
        "vendor_book_peer_identity": pin,
    }


class PaymentsWorld(World):
    """`World`, with the vendor book in the place of the accounts."""

    company_more: Mapping[str, Any] = {}

    def __init__(
        self,
        folder: Path,
        approvers: Path | None = None,
        parameters: Mapping[str, Any] = ARGUMENTS,
    ) -> None:
        self.keys: dict[str, Any] = {}
        if approvers is None:
            desk = People.begin(folder / "desk", ORG)
            for person, name in NAMES.items():
                key = SigningKey.generate()
                public = authority.encode_public_key(key)
                number = desk.enrol(desk.invite(person, name), public, "Test phone")
                desk.confirm(person, number, folder / "desk/root.key")
                self.keys[person] = key
            approvers = desk.bundle_path
        super().__init__(folder, approvers, parameters)
        self.accounts.shutdown()
        self.accounts.server_close()
        self.tally = TallyStandIn()
        self.ports["book"] = free_port()
        self.ready = folder / "ready"
        self.ready.mkdir()
        book = self.certificates.certificate("accounts.pem")
        self.write(
            "company.json",
            company(
                peer_identity_from_der_certificate(
                    book.public_bytes(serialization.Encoding.DER)
                )
            )
            | self.company_more,
        )
        # What an operator does: PrivateVault reads what the company file says.
        rules = folder / "privatevault"
        assert main(["company", str(folder / "company.json"), str(rules)]) == 0
        environment = dict(self.settings.environment) | {
            "PV_APPROVAL_POLICY_FILE": str(rules / "approval-policy.json"),
            "PV_OPERATIONS_FILE": str(rules / "operations.json"),
            "PV_GRANTS_FILE": str(rules / "grants.json"),
            "PV_POLICY_FILE": str(rules / "policy.json"),
            "PV_BASELINE_CAPABILITIES": ",".join(
                json.loads((rules / "routes.json").read_text("utf-8"))
            ),
        }
        self.settings = replace(self.settings, environment=environment)
        self.config["targets"] = [
            {
                "destination": "vendor-book",
                "host": "localhost",
                "port": self.ports["book"],
                "operations": [
                    "POST /v1/accounts",
                    "POST /v1/restart",
                    "POST /v1/two-bills",
                    "POST /v1/by-file",
                    "POST /v1/not-paid",
                ],
                "credential": {
                    "audience": "vendor-book",
                    "environment_variable": "VENDOR_BOOK_WRITE_TOKEN",
                },
            }
        ]
        self.write("wording.json", example("wording.example.json"))
        self.write("layouts.json", example("bank-layouts.example.json"))
        self.write("gateway.json", self.gateway_config())
        self.write(
            "payments.json",
            example("payments.example.json")
            | {
                "gateway": str(folder / "gateway.json"),
                "company": str(folder / "company.json"),
                "findings": str(folder / "findings.db"),
                "mode": "stop",
                "book": {
                    "address": f"https://localhost:{self.ports['book']}",
                    "token_environment_variable": "VENDOR_BOOK_READ_TOKEN",
                    "ca": self.certificates.path("ca.pem"),
                },
                "layouts": str(folder / "layouts.json"),
                "ready": str(self.ready),
                "tally": {
                    "address": f"http://127.0.0.1:{self.tally.server_port}",
                    "company": "Sharma Steel",
                },
            },
        )
        self.write(
            "book.json",
            example("vendor-book.example.json")
            | {
                "listen": {"host": "127.0.0.1", "port": self.ports["book"]},
                "tls": {
                    "certificate": self.certificates.path("accounts.pem"),
                    "key": self.certificates.path("accounts.key"),
                },
                "database": str(folder / "book.db"),
            },
        )
        for firm in ("steel", "exports"):
            Book(folder / "book.db").learn(
                firm, [Claim("", name, account) for name, account in KNOWN.items()]
            )
        self.desk_here = Desk(
            origin="https://desk.example",
            people=People(approvers.parent),
            approvals=self.approvals,
            wording=Wording(example("wording.example.json")),
            rules=Rules(str(rules / "approval-policy.json")),
            switch=Switch(
                People(approvers.parent),
                self.approvals,
                StopLine(
                    f"https://localhost:{self.ports['book']}",
                    token=STOP,
                    ca_file=self.certificates.path("ca.pem"),
                ),
            ),
        )

    @property
    def payments_config(self) -> Any:
        return json.loads((self.folder / "payments.json").read_text("utf-8"))

    def write(self, name: str, value: Any) -> None:
        (self.folder / name).write_text(json.dumps(value), encoding="utf-8")

    def answer(self, who: str, request_id: str, decision: str = "APPROVE") -> str:
        """Everything that the desk and a phone do, but the network and the finger."""
        person = self.desk_here.people.person(
            authority.encode_public_key(self.keys[who])
        )
        assert person is not None
        body = {"request_id": request_id, "decision": decision, "language": "en"}
        paper = self.desk_here.draft(person, body)
        signed = authority.sign_document(
            paper["artifact"], self.keys[who], signature_field="signature"
        )
        body = {"draft": paper["draft"], "signature": signed["signature"]}
        state: str = self.desk_here.answer(person, body)["state"]
        return state

    def stop(self, who: str) -> None:
        """This person's phone, and the desk behind it."""
        nonce = self.desk_here.nonce({})["nonce"]
        key = self.keys[who]
        paper = {"spec": STOP_SPEC, "origin": self.desk_here.origin, "nonce": nonce}
        signed = authority.sign_document(paper, key, signature_field="signature")
        self.desk_here.stop(
            {
                "nonce": nonce,
                "public_key": authority.encode_public_key(key),
                "signature": signed["signature"],
            }
        )
        assert self.desk_here.switch is not None
        self.desk_here.switch.tell()

    def carry_out(self) -> list[Any]:
        gateway = gateway_file.load(
            json.loads((self.folder / "gateway.json").read_text("utf-8"))
        )
        return run_approved(gateway.runtime, gateway.approvals)

    def gateway_config(self) -> dict[str, Any]:
        config: dict[str, Any] = example("gateway.example.json")
        ca = self.certificates.path("ca.pem")
        return config | {
            "organisation_id": ORG,
            "agent_id": AGENT,
            "privatevault": {
                "address": f"http://127.0.0.1:{self.ports['privatevault']}",
                "key_environment_variable": "PV_API_KEY",
            },
            "sidecar": config["sidecar"]
            | {
                "address": f"https://localhost:{self.ports['sidecar']}",
                "ca": ca,
                "certificate": self.certificates.path(f"{AGENT}.pem"),
                "key": self.certificates.path(f"{AGENT}.key"),
            },
            "approvals": str(self.folder / "approvals.db"),
            "routes": str(self.folder / "privatevault/routes.json"),
        }

    @property
    def environment(self) -> dict[str, str]:
        """What the payment check may know: no token that writes."""
        return {
            "PV_API_KEY": self.settings.api_keys[AGENT],
            "VENDOR_BOOK_READ_TOKEN": READ,
            "VENDOR_BOOK_BILLS_TOKEN": BILLS,
        }

    def sidecar(self) -> Any:
        path = self.folder / "sidecar.json"
        path.write_text(json.dumps(self.config), encoding="utf-8")
        return process(
            ["-m", "cbrain.deploy.sidecar", str(path)],
            self.ports["sidecar"],
            {"VENDOR_BOOK_WRITE_TOKEN": WRITE},
            self.folder / "sidecar.log",
        )

    @contextmanager
    def book(self) -> Iterator[None]:
        with process(
            ["-m", "cbrain.payments.book_cli", "serve", str(self.folder / "book.json")],
            self.ports["book"],
            {
                "VENDOR_BOOK_READ_TOKEN": READ,
                "VENDOR_BOOK_WRITE_TOKEN": WRITE,
                "VENDOR_BOOK_STOP_TOKEN": STOP,
                "VENDOR_BOOK_ASK_TOKEN": ASK,
                "VENDOR_BOOK_BILLS_TOKEN": BILLS,
                "VENDOR_BOOK_ASK_BILLS_TOKEN": ASK_BILLS,
            },
            self.folder / "book.log",
        ):
            yield

    def command(self, name: str, *arguments: str) -> int:
        return main([name, str(self.folder / "payments.json"), *arguments])


__all__ = [
    "ACCOUNTS",
    "ASK",
    "ASK_BILLS",
    "BILLS",
    "CFO",
    "KNOWN",
    "OWNER",
    "READ",
    "STOP",
    "STRANGE",
    "Account",
    "PaymentsWorld",
    "example",
    "payment_file",
]
