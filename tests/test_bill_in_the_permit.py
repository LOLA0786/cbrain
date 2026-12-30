"""A payment names its bill, and so does its permit (PrivateVault's ADR 0082).

PrivateVault is the real pinned server. The bill book is a stand-in that knows one bill;
the real one is in tests/test_bills_process.py.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from pinned_privatevault_server import pinned_privatevault_server
from test_execution_gateway_conformance import MemoryConsumptionStore
from test_privatevault_http_contract import (
    BUYER,
    ORG,
    PEER_IDENTITY,
    ZERO,
    Harness,
    intent,
)

from cbrain import ExecutionStatus, GovernedRuntime
from cbrain.adapters.privatevault import PrivateVaultProtocolError, _bill_digest
from cbrain.execution.planner import HttpDispatchPlanner, ToolRoute

PAY, HOLD = "bank.transfer", "vendor.hold"
PAYMENT = {"bill": "BILL-1", "paise": 4500000, "account": "50100012345678"}
OPERATIONS = {
    PAY: {
        "moves": {
            "amount": "paise",
            "unit": "minor",
            "currencies": ["INR"],
            "to": ["account"],
            "to_kind": "bank account",
        },
        "bill": "bill",
    },
    HOLD: {"moves": False},
}


class Book(HTTPServer):
    def __init__(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                bill = {
                    "id": "BILL-1",
                    "version": 1,
                    "payable": True,
                    "minor_units": PAYMENT["paise"],
                    "currency": "INR",
                    "to": {"bank account": [PAYMENT["account"]]},
                }
                answer = json.dumps(
                    {
                        "spec": "pv-bill-answer/0.1",
                        "question": asked["question"],
                        "bill": bill if asked["bill"] == bill["id"] else None,
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *_: object) -> None:
                return

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


def route(name: str) -> ToolRoute:
    return ToolRoute(
        tool_id=name,
        capability=name,
        destination="bank.example",
        operation=f"POST /v1/{name}",
        credential_audience="bank.example",
        peer_identity=PEER_IDENTITY,
        allowed_parameters=tuple(PAYMENT),
    )


@pytest.fixture()
def agent(tmp_path, monkeypatch):
    book = Book()
    operations = [
        {
            "operation_id": name,
            "capability": name,
            "transport": "https",
            "destination": "bank.example",
            "operation": f"POST /v1/{name}",
            "parameters_schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "bill": {"type": "string"},
                    "paise": {"type": "integer"},
                    "account": {"type": "string"},
                },
            },
            **more,
        }
        for name, more in OPERATIONS.items()
    ]
    (tmp_path / "book-token").write_text("b" * 32)
    files = {
        "PV_OPERATIONS_FILE": {"spec": "pv-operations/0.1", "operations": operations},
        "PV_BILL_BOOK_FILE": {
            "spec": "pv-bill-book/0.1",
            "asks": {
                "url": f"http://127.0.0.1:{book.server_port}/v1/firms/steel/bills",
                "token_file": str(tmp_path / "book-token"),
            },
        },
    }
    environment = {}
    for name, content in files.items():
        (tmp_path / name).write_text(json.dumps(content))
        environment[name] = str(tmp_path / name)
    with pinned_privatevault_server(
        tmp_path,
        monkeypatch,
        organisation_id=ORG,
        grants={BUYER: (PAY, HOLD)},
        environment=environment,
    ) as server:
        harness = Harness(server)
        harness.planner = HttpDispatchPlanner(
            {name: route(name) for name in OPERATIONS},
            subject_principal=f"{BUYER}@{ORG}",
            subject_key_id=BUYER,
        )
        yield harness
    book.shutdown()
    book.server_close()


def run(agent: Harness, name: str, number: str, arguments: dict[str, Any]) -> Any:
    runtime = GovernedRuntime(agent.gateway(MemoryConsumptionStore(), []))
    action = intent(name, request_id=number, arguments=arguments)
    return runtime.execute(action, lambda _: {"done": True})


def named(agent: Harness) -> str:
    """What the last permit was asked for."""
    path, body = agent.transport.calls[-1]
    assert path == "/v1/authorize"
    digest: str = body["dispatch"]["idempotency_key_digest"]
    return digest


def test_the_permit_names_the_bill_and_there_is_one_for_it(agent):
    paid = run(agent, PAY, "req-1", PAYMENT)
    assert paid.status is ExecutionStatus.EXECUTED, paid.reason
    assert named(agent) not in ("", ZERO)
    again = run(agent, PAY, "req-2", PAYMENT)
    assert (again.status, again.tool_executed) == (ExecutionStatus.BLOCKED, False)


def test_what_pays_no_bill_names_none(agent):
    done = run(agent, HOLD, "req-1", {"account": PAYMENT["account"]})
    assert done.status is ExecutionStatus.EXECUTED, done.reason
    assert named(agent) == ZERO


@pytest.mark.parametrize("bill", ["BILL-1", {}, {"digest": 1}, {"digest": "sha256:1"}])
def test_a_bill_that_cannot_be_read_is_no_decision(bill):
    with pytest.raises(PrivateVaultProtocolError, match="no digest"):
        _bill_digest({"bill": bill})
