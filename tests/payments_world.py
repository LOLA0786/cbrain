"""The payment check with everything behind it: the vendor book, the sidecar and
PrivateVault are processes of their own. Tally is a stand-in, and so is the bank's file.
Never imported by cbrain/.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from cryptography.hazmat.primitives import serialization
from pinned_privatevault_server import write_settings
from sidecar_world import AGENT, ARGUMENTS, ORG, World, free_port, process, signer

from cbrain.execution.tls import peer_identity_from_der_certificate
from cbrain.payments.accounts import Account, Claim
from cbrain.payments.book import Book
from cbrain.payments.cli import main

ROOT = Path(__file__).resolve().parents[1]
READ, WRITE = "read-" + "r" * 32, "write-" + "w" * 32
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


class PaymentsWorld(World):
    """`World`, with the vendor book in the place of the accounts."""

    def __init__(
        self,
        folder: Path,
        approvers: Path | None = None,
        parameters: Mapping[str, Any] = ARGUMENTS,
    ) -> None:
        super().__init__(folder, approvers, parameters)
        self.accounts.shutdown()
        self.accounts.server_close()
        self.tally = TallyStandIn()
        self.ports["book"] = free_port()
        self.ready = folder / "ready"
        self.ready.mkdir()
        routes = example("gateway.example.json")["routes"]
        self.settings = write_settings(
            folder,
            organisation_id=ORG,
            grants={AGENT: tuple(routes)},
            review_capabilities=tuple(routes),
            approvers=approvers or self.owner / "approvers/bundle.json",
            secure_profile=True,
            presenters={AGENT: self.presenter(AGENT)},
            operations=[
                {
                    "operation_id": f"vendor-book-{index}",
                    "capability": capability,
                    "transport": "https",
                    "destination": route["destination"],
                    "operation": route["operation"],
                    "parameters_schema": {"type": "object"},
                }
                for index, (capability, route) in enumerate(routes.items())
            ],
        )
        for name in ("witness", "closure"):
            key = getattr(self.settings.keyring, name)
            (folder / f"{name}.key").write_bytes(bytes(key))
        self.config["targets"] = [
            {
                "destination": "vendor-book",
                "host": "localhost",
                "port": self.ports["book"],
                "operations": ["POST /v1/accounts"],
                "credential": {
                    "audience": "vendor-book",
                    "environment_variable": "VENDOR_BOOK_WRITE_TOKEN",
                },
            }
        ]
        self.write("wording.json", example("wording.example.json"))
        self.write("layouts.json", example("bank-layouts.example.json"))
        self.write("gateway.json", self.gateway_config(routes))
        self.write(
            "payments.json",
            example("payments.example.json")
            | {
                "gateway": str(folder / "gateway.json"),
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
        Book(folder / "book.db").learn(
            Claim("", name, account) for name, account in KNOWN.items()
        )

    @property
    def payments_config(self) -> Any:
        return json.loads((self.folder / "payments.json").read_text("utf-8"))

    def write(self, name: str, value: Any) -> None:
        (self.folder / name).write_text(json.dumps(value), encoding="utf-8")

    def gateway_config(self, routes: Mapping[str, Any]) -> dict[str, Any]:
        config: dict[str, Any] = example("gateway.example.json")
        ca = self.certificates.path("ca.pem")
        book = self.certificates.certificate("accounts.pem")
        pin = peer_identity_from_der_certificate(
            book.public_bytes(serialization.Encoding.DER)
        )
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
            "routes": {
                name: route | {"peer_identity": pin} for name, route in routes.items()
            },
        }

    @property
    def environment(self) -> dict[str, str]:
        """What the payment check may know: no token that writes."""
        return {
            "PV_API_KEY": self.settings.api_keys[AGENT],
            "VENDOR_BOOK_READ_TOKEN": READ,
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
            {"VENDOR_BOOK_READ_TOKEN": READ, "VENDOR_BOOK_WRITE_TOKEN": WRITE},
            self.folder / "book.log",
        ):
            yield

    def command(self, name: str, *arguments: str) -> int:
        return main([name, str(self.folder / "payments.json"), *arguments])


__all__ = [
    "KNOWN",
    "READ",
    "STRANGE",
    "Account",
    "PaymentsWorld",
    "payment_file",
    "signer",
]
