"""PrivateVault, the sidecar and a target, each a process or server of its own, with
mutual TLS between them. The test is the agent. Never imported by cbrain/.
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pinned_privatevault_server import ServerSettings, write_settings

from cbrain import ActionIntent, GovernedRuntime
from cbrain.adapters.privatevault import PrivateVaultDecisionClient
from cbrain.adapters.privatevault_execution import (
    AgentDNAVerifiers,
    PrivateVaultAgentDNAVerifier,
)
from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport
from cbrain.execution import (
    HTTPSidecarRPC,
    PrivateVaultExecutionGateway,
    SidecarDispatchTransport,
    WitnessIdentity,
)
from cbrain.execution.approval import SqliteApprovals
from cbrain.execution.authorize_client import PrivateVaultAuthorizationClient
from cbrain.execution.planner import HttpDispatchPlanner, ToolRoute
from cbrain.execution.security_events import SealedDecisionInvokeEvidence
from cbrain.execution.tls import peer_identity_from_der_certificate

signer = pytest.importorskip("agent_dna.quickstart.approvals")
action_v01 = pytest.importorskip("agent_dna.action_v01")

ORG, AGENT, HOLD = "sharma-steel.example", "payment-rakshak", "payments.vendor.hold"
TOKEN = "the-accounts-token"
OPERATION = "POST /v1/vendors/hold"
ARGUMENTS = {"vendor_id": "V-17", "minutes": 1440}


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Certificates:
    """One authority for this world. `other` is of an authority nobody here knows."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        for authority, names in {
            "ca": ("sidecar", "accounts", AGENT, "stranger"),
            "other-ca": ("other",),
        }.items():
            ca_key = ec.generate_private_key(ec.SECP256R1())
            ca = self._write(authority, ca_key, authority, ca_key)
            for name in names:
                key = ec.generate_private_key(ec.SECP256R1())
                self._write(name, key, ca, ca_key)

    def path(self, name: str) -> str:
        return str(self.folder / name)

    def certificate(self, name: str) -> x509.Certificate:
        return x509.load_pem_x509_certificate((self.folder / name).read_bytes())

    def client(self, name: str | None = AGENT) -> ssl.SSLContext:
        context = ssl.create_default_context(cafile=self.path("ca.pem"))
        if name is not None:
            context.load_cert_chain(self.path(f"{name}.pem"), self.path(f"{name}.key"))
        return context

    def server(self, name: str) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.path(f"{name}.pem"), self.path(f"{name}.key"))
        return context

    def _write(self, name: str, key: Any, issuer: Any, issuer_key: Any) -> x509.Name:
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        own = issuer_key is key
        extensions: list[tuple[Any, bool]] = [
            (x509.BasicConstraints(ca=own, path_length=None), True),
            (x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False),
            (
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    issuer_key.public_key()
                ),
                False,
            ),
            (
                x509.KeyUsage(True, False, False, False, False, own, own, False, False),
                True,
            ),
        ]
        if not own:
            extensions.append(
                (x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
            )
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject if own else issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(minutes=5))
            .not_valid_after(datetime.now(UTC) + timedelta(days=1))
        )
        for extension, critical in extensions:
            builder = builder.add_extension(extension, critical)
        signed = builder.sign(issuer_key, hashes.SHA256())
        pem = serialization.Encoding.PEM
        (self.folder / f"{name}.pem").write_bytes(signed.public_bytes(pem))
        (self.folder / f"{name}.key").write_bytes(
            key.private_bytes(
                pem,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return subject


class Accounts(ThreadingHTTPServer):
    """The target. It knows one thing: who has the token may act."""

    def __init__(self, tls: ssl.SSLContext) -> None:
        self.held: list[dict[str, Any]] = []
        self.refused = 0
        self.delay = 0.0
        self.status = 200  # 0: it takes the request, and hangs up
        world = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                known = self.headers.get("Authorization") == f"Bearer {TOKEN}"
                if known:
                    world.held.append(json.loads(body))
                    time.sleep(world.delay)
                else:
                    world.refused += 1
                if known and not world.status:
                    self.close_connection = True
                    return
                answer = b'{"held":true}' if known else b"{}"
                self.send_response(world.status if known else 401)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *_: object) -> None:
                return

        super().__init__(("127.0.0.1", 0), Handler)
        self.socket = tls.wrap_socket(self.socket, server_side=True)
        threading.Thread(target=self.serve_forever, daemon=True).start()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@contextmanager
def process(
    command: list[str],
    port: int,
    environment: dict[str, str],
    log: Path,
    program: str = sys.executable,
) -> Iterator[subprocess.Popen[bytes]]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("PV_")}
    with log.open("ab") as output:
        running = subprocess.Popen(
            [program, *command],
            env=base | environment,
            stdout=output,
            stderr=output,
        )
    try:
        for _ in range(300):
            if running.poll() is not None:
                raise RuntimeError(log.read_text())
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                time.sleep(0.1)
        yield running
    finally:
        running.terminate()
        running.wait(20)


class World:
    """`approvers` is the bundle of who may approve. Without it, `sign` is."""

    guards: tuple[Mapping[str, Any], ...] = ()

    def __init__(
        self,
        folder: Path,
        approvers: Path | None = None,
        parameters: Mapping[str, Any] = ARGUMENTS,
    ) -> None:
        self.folder = folder
        self.certificates = Certificates(folder)
        self.accounts = Accounts(self.certificates.server("accounts"))
        self.owner = folder / "owner"
        self.ports = {"privatevault": free_port(), "sidecar": free_port()}
        self.settings: ServerSettings = write_settings(
            folder,
            organisation_id=ORG,
            grants={AGENT: (HOLD,)},
            review_capabilities=(HOLD,),
            approvers=approvers
            or signer.init_approvers(self.owner, f"mr-sharma@{ORG}"),
            secure_profile=True,
            presenters={AGENT: self.presenter(AGENT)},
            operations=[
                {
                    "operation_id": "hold-a-vendor",
                    "capability": HOLD,
                    "transport": "https",
                    "destination": "accounts",
                    "operation": OPERATION,
                    "parameters_schema": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "vendor_id": {"type": "string"},
                            "vendor_name": {"type": "string"},
                            "minutes": {"type": "integer"},
                        },
                    },
                    "moves": False,
                    "names": {"vendor": ["vendor_id"]},
                }
            ],
            guards=self.guards,
        )
        for name in ("witness", "closure"):
            key = getattr(self.settings.keyring, name)
            (folder / f"{name}.key").write_bytes(bytes(key))
        self.config = self.sidecar_config()
        self.approvals = SqliteApprovals(folder / "approvals.db", ttl_seconds=600)
        accounts = self.certificates.certificate("accounts.pem")
        self.planner = HttpDispatchPlanner(
            {
                HOLD: ToolRoute(
                    tool_id="accounts.vendor.hold",
                    capability=HOLD,
                    destination="accounts",
                    operation=OPERATION,
                    credential_audience="accounts",
                    peer_identity=peer_identity_from_der_certificate(
                        accounts.public_bytes(serialization.Encoding.DER)
                    ),
                    allowed_parameters=tuple(parameters),
                    required_parameters=tuple(parameters),
                )
            },
            subject_principal=f"{AGENT}@{ORG}",
            subject_key_id=AGENT,
        )

    def presenter(self, name: str) -> str:
        """As an operator would: `openssl x509 -pubkey | openssl pkey -outform DER |
        sha256sum`, not the sidecar's own function."""
        digest = hashes.Hash(hashes.SHA256())
        digest.update(
            self.certificates.certificate(f"{name}.pem")
            .public_key()
            .public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
        return f"sha256:{digest.finalize().hex()}"

    def sidecar_config(self) -> dict[str, Any]:
        """`deploy/sidecar.example.json`, with the paths and ports of this world."""
        example = Path(__file__).parents[1] / "deploy/sidecar.example.json"
        config: dict[str, Any] = json.loads(example.read_text(encoding="utf-8"))
        config["listen"] = {"host": "127.0.0.1", "port": self.ports["sidecar"]}
        config["tls"] = {
            "certificate": self.certificates.path("sidecar.pem"),
            "key": self.certificates.path("sidecar.key"),
            "client_ca": self.certificates.path("ca.pem"),
        }
        config["target_ca"] = self.certificates.path("ca.pem")
        config["trust_bundle"] = str(self.folder / "trust-bundle.json")
        config["used_permits"] = str(self.folder / "used-permits.db")
        for name in ("witness", "closure"):
            config[name]["key"] = str(self.folder / f"{name}.key")
        port = self.accounts.server_address[1]
        config["targets"][0] |= {"host": "localhost", "port": port}
        return config

    def privatevault(self) -> Any:
        port = self.ports["privatevault"]
        command = ["-m", "uvicorn", "agent_dna.api.server:app", "--port", str(port)]
        environment = dict(self.settings.environment)
        return process(command, port, environment, self.folder / "privatevault.log")

    def sidecar(self) -> Any:
        path = self.folder / "sidecar.json"
        path.write_text(json.dumps(self.config), encoding="utf-8")
        return process(
            ["-m", "cbrain.deploy.sidecar", str(path)],
            self.ports["sidecar"],
            {"ACCOUNTS_TOKEN": TOKEN},
            self.folder / "sidecar.log",
        )

    def runtime(self, *, certificate: str = AGENT) -> GovernedRuntime:
        privatevault = PrivateVaultHttpTransport(
            base_url=f"http://127.0.0.1:{self.ports['privatevault']}",
            headers_provider=lambda: {"X-API-Key": self.settings.api_keys[AGENT]},
            allow_insecure_localhost=True,
        )
        gateway = PrivateVaultExecutionGateway(
            decision_client=PrivateVaultDecisionClient(privatevault),
            planner=self.planner,
            issuer=PrivateVaultAuthorizationClient(
                privatevault,
                organisation_id=ORG,
                presenter_identity_digest=self.presenter(AGENT),
                security_event_provider=SealedDecisionInvokeEvidence(clock=now),
            ),
            claim_coordinator=None,  # type: ignore[arg-type]  # the sidecar claims
            verifier=PrivateVaultAgentDNAVerifier(AgentDNAVerifiers.load()),
            transport=SidecarDispatchTransport(
                rpc=HTTPSidecarRPC(
                    endpoint=f"https://localhost:{self.ports['sidecar']}/v1/dispatch",
                    ssl_context=self.certificates.client(certificate),
                    timeout_seconds=15,
                ),
                identity=WitnessIdentity("sidecar", "witness-signer-01", True),
            ),
            clock=now,
            witness_id_factory=lambda _: f"witness-{uuid.uuid4().hex}",
            approvals=self.approvals,
        )
        return GovernedRuntime(gateway)

    def intent(self, request_id: str, **changed: Any) -> ActionIntent:
        return ActionIntent.capture(
            request_id=request_id,
            agent_id=AGENT,
            framework="test",
            tool_name=HOLD,
            capability=HOLD,
            arguments=ARGUMENTS | changed,
            # The secure profile wants to know which run a payment belongs to.
            context={"execution_id": f"run-{request_id}"},
        )

    def sign(self, request_id: str) -> None:
        """The owner reads the question, says yes, and PrivateVault's code signs."""
        action = dict(self.approvals.question(request_id).execution_action)
        signed = signer.sign_approval(
            self.owner,
            {
                "id": request_id,
                "execution_action": action,
                "action_digest": action_v01.execution_action_digest(action),
            },
        )
        self.approvals.answer(request_id, signed)


__all__ = ["AGENT", "ARGUMENTS", "HOLD", "ORG", "TOKEN", "World", "signer"]
