"""Run the pinned PrivateVault Agent DNA HTTP server in-process for tests.

This is the real server from the commit pinned in `upstreams.lock.json`,
served through Starlette's TestClient with real API keys, a real grants file,
a real policy file and a real execution signer. Nothing here is a double of
PrivateVault; the only test-owned parts are the files the operator would
otherwise author.

Never imported by cbrain/.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from cbrain.adapters.privatevault import HttpJsonResponse

nacl_signing = pytest.importorskip("nacl.signing")
authority_v01 = pytest.importorskip("agent_dna.authority_v01")
pytest.importorskip("agent_dna.authorize_binding")
apikeys = pytest.importorskip("agent_dna.apikeys")
testclient = pytest.importorskip("fastapi.testclient")

SigningKey = nacl_signing.SigningKey


@dataclass(frozen=True, slots=True)
class ServerKeyring:
    """Ed25519 keys the trust bundle pins. The server holds only `execution`."""

    execution: Any
    witness: Any
    closure: Any

    def trust_bundle(self, organisation_id: str) -> dict[str, Any]:
        # The pinned server signs with `keys[0]`; the execution signer must
        # come first. Witness and closure keys are pinned so the returned
        # bundle can verify the whole evidence chain.
        return {
            "spec": authority_v01.TRUST_SPEC,
            "canonicalization": authority_v01.CANONICALIZATION,
            "organisation_id": organisation_id,
            "bundle_version": 1,
            "pinned_at": "2026-07-31T11:00:00Z",
            "keys": [
                {
                    "key_id": "execution-signer-01",
                    "principal": f"execution-runtime@{organisation_id}",
                    "algorithm": "ed25519",
                    "public_key": authority_v01.encode_public_key(self.execution),
                    "usages": ["execution_authorization_signer"],
                },
                {
                    "key_id": "witness-signer-01",
                    "principal": f"dispatcher@{organisation_id}",
                    "algorithm": "ed25519",
                    "public_key": authority_v01.encode_public_key(self.witness),
                    "usages": ["dispatch_witness_signer"],
                },
                {
                    "key_id": "closure-signer-01",
                    "principal": f"closer@{organisation_id}",
                    "algorithm": "ed25519",
                    "public_key": authority_v01.encode_public_key(self.closure),
                    "usages": ["closure_signer"],
                },
            ],
        }


@dataclass(frozen=True, slots=True)
class PinnedServer:
    client: Any
    server: Any
    keyring: ServerKeyring
    organisation_id: str
    api_keys: Mapping[str, str]
    presenters: Mapping[str, str]

    def transport(self, agent_id: str) -> TestClientTransport:
        return TestClientTransport(self.client, api_key=self.api_keys[agent_id])


class TestClientTransport:
    """`JsonTransport` over the in-process server, recording every call."""

    __test__ = False

    def __init__(self, client: Any, *, api_key: str) -> None:
        self._client = client
        self._api_key = api_key
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def post_json(self, path: str, payload: Mapping[str, Any]) -> HttpJsonResponse:
        body = json.loads(json.dumps(payload))
        self.calls.append((path, body))
        response = self._client.post(
            path,
            json=body,
            headers={"X-API-Key": self._api_key},
        )
        return HttpJsonResponse(status_code=response.status_code, body=response.json())

    def paths(self) -> list[str]:
        return [path for path, _ in self.calls]


@dataclass(frozen=True, slots=True)
class ServerSettings:
    """The files are written; these are the variables that name them."""

    environment: Mapping[str, str]
    keyring: ServerKeyring
    api_keys: Mapping[str, str]
    presenters: Mapping[str, str]


def write_settings(
    tmp_path: Path,
    *,
    organisation_id: str,
    grants: Mapping[str, tuple[str, ...]],
    blocked_capabilities: tuple[str, ...] = (),
    review_capabilities: tuple[str, ...] = (),
    loop_events_required: bool = False,
    secure_profile: bool = False,
    operations: Sequence[Mapping[str, Any]] = (),
    approvers: Path | None = None,
    presenters: Mapping[str, str] | None = None,
    guards: Sequence[Mapping[str, Any]] = (),
) -> ServerSettings:
    """Write what an operator would, with one full-scope API key per agent.

    `grants` maps agent_id -> capabilities that agent is granted. Any other
    capability is not covered by a grant and the pinned engine answers
    REQUIRE_APPROVAL, or BLOCK in the secure profile. The policy file blocks
    `blocked_capabilities` and sends `review_capabilities` to a person.
    `approvers` is the bundle of who may approve.
    `presenters` are the TLS keys of the agents, made up unless they are given.
    `guards` may report; each gets its key, and "guards" the one that reads them.
    """
    environment: dict[str, str] = {}
    keyring = ServerKeyring(
        execution=SigningKey.generate(),
        witness=SigningKey.generate(),
        closure=SigningKey.generate(),
    )

    api_keys: dict[str, str] = {}
    registry: dict[str, dict[str, str]] = {}
    for agent_id in grants:
        issued = apikeys.generate_key(agent_id, "full")
        api_keys[agent_id] = issued["key"]
        registry[issued["hash"]] = {"name": issued["name"], "scope": "full"}
    scopes = {guard["id"]: "guards:report" for guard in guards}
    for name, scope in (scopes | ({"guards": "guards:read"} if guards else {})).items():
        issued = apikeys.generate_key(name, scope)
        api_keys[name] = issued["key"]
        registry[issued["hash"]] = {"name": name, "scope": scope}
    if guards:
        (tmp_path / "guards.json").write_text(
            json.dumps({"spec": "pv-guards/0.1", "guards": list(guards)}),
            encoding="utf-8",
        )
        environment["PV_GUARDS_FILE"] = str(tmp_path / "guards.json")
    (tmp_path / "keys.json").write_text(json.dumps(registry), encoding="utf-8")

    (tmp_path / "grants.json").write_text(
        json.dumps(
            [
                {
                    "agent_id": agent_id,
                    "capability": capability,
                    "granted_by": "test-fixture",
                }
                for agent_id, capabilities in grants.items()
                for capability in capabilities
            ]
        ),
        encoding="utf-8",
    )

    (tmp_path / "policy.json").write_text(
        json.dumps(
            {
                "version": "1.0",
                "policies": [
                    {
                        "id": f"{outcome}-{capability}",
                        "capability": capability,
                        "outcome": outcome,
                        "reason": f"{capability}: {outcome} by policy",
                    }
                    for outcome, capabilities in {
                        "block": blocked_capabilities,
                        "require_approval": review_capabilities,
                    }.items()
                    for capability in capabilities
                ],
            }
        ),
        encoding="utf-8",
    )

    (tmp_path / "execution-signer.key").write_bytes(bytes(keyring.execution))
    (tmp_path / "trust-bundle.json").write_text(
        json.dumps(keyring.trust_bundle(organisation_id)),
        encoding="utf-8",
    )

    # Train the synthetic drift scorer on every granted capability so a
    # first-time ALLOW is not novelty-escalated to REVIEW. Matches the
    # Campfire evaluation's use of PV_BASELINE_CAPABILITIES.
    granted = sorted(
        {capability for capabilities in grants.values() for capability in capabilities}
    )
    environment["PV_BASELINE_CAPABILITIES"] = ",".join(granted)
    environment["PV_DB_PATH"] = str(tmp_path / "privatevault.db")
    environment["PV_API_KEYS_FILE"] = str(tmp_path / "keys.json")
    environment["PV_GRANTS_FILE"] = str(tmp_path / "grants.json")
    environment["PV_POLICY_FILE"] = str(tmp_path / "policy.json")
    environment["PV_EXECUTION_SIGNER_KEY"] = str(tmp_path / "execution-signer.key")
    environment["PV_TRUST_BUNDLE"] = str(tmp_path / "trust-bundle.json")
    if approvers is not None:
        environment["PV_APPROVER_TRUST_BUNDLE"] = str(approvers)
    if presenters is None:
        presenters = {
            agent_id: "sha256:" + hashlib.sha256(agent_id.encode()).hexdigest()
            for agent_id in (grants if secure_profile else ())
        }
    if secure_profile:
        from agent_dna.signer_python import ReceiptSigner

        (tmp_path / "presenters.json").write_text(
            json.dumps(
                {
                    "spec": "pv-presenter-bundle/0.1",
                    "organisation_id": organisation_id,
                    "presenters": {name: [key] for name, key in presenters.items()},
                }
            ),
            encoding="utf-8",
        )
        environment["PV_PRESENTER_BUNDLE"] = str(tmp_path / "presenters.json")
        (tmp_path / "operations.json").write_text(
            json.dumps({"spec": "pv-operations/0.1", "operations": list(operations)}),
            encoding="utf-8",
        )
        environment["PV_OPERATIONS_FILE"] = str(tmp_path / "operations.json")

        receipt_seed = "ab" * 32
        receipt = ReceiptSigner(seed_hex=receipt_seed)
        environment["PV_RECEIPT_SIGNING_KEY"] = receipt_seed
        environment["PV_TRUSTED_PUBLIC_KEYS"] = receipt.public_key
        # The server's own witness. The sidecar's is keyring.witness.
        server_witness = SigningKey.generate()
        execution_trust = {
            "spec": authority_v01.TRUST_SPEC,
            "canonicalization": authority_v01.CANONICALIZATION,
            "organisation_id": organisation_id,
            "bundle_version": 1,
            "pinned_at": "2026-07-31T11:00:00Z",
            "keys": [
                {
                    "key_id": "execution-signer-01",
                    "principal": f"execution-runtime@{organisation_id}",
                    "algorithm": "ed25519",
                    "public_key": authority_v01.encode_public_key(keyring.execution),
                    "usages": ["execution_authorization_signer"],
                },
                {
                    "key_id": "witness-signer-01",
                    "principal": f"dispatcher@{organisation_id}",
                    "algorithm": "ed25519",
                    "public_key": authority_v01.encode_public_key(server_witness),
                    "usages": ["dispatch_witness_signer", "closure_signer"],
                },
            ],
        }
        (tmp_path / "execution-trust.json").write_text(
            json.dumps(execution_trust), encoding="utf-8"
        )
        (tmp_path / "dispatch-witness.key").write_bytes(bytes(server_witness))
        environment["PV_EXECUTION_TRUST_BUNDLE_FILE"] = str(
            tmp_path / "execution-trust.json"
        )
        environment["PV_DISPATCH_WITNESS_KEY"] = str(tmp_path / "dispatch-witness.key")
        environment["PV_SECURE_PROFILE"] = "1"
    if loop_events_required or secure_profile:
        environment["PV_LOOP_EVENTS_REQUIRED"] = "1"
    return ServerSettings(environment, keyring, api_keys, presenters)


@contextmanager
def pinned_privatevault_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    organisation_id: str,
    environment: Mapping[str, str] = MappingProxyType({}),
    **settings: Any,
) -> Iterator[PinnedServer]:
    """The pinned server in this process. `settings` are those of `write_settings`, and
    `environment` has more variables."""
    written = write_settings(tmp_path, organisation_id=organisation_id, **settings)
    for name in [name for name in os.environ if name.startswith("PV_")]:
        monkeypatch.delenv(name)
    for name, value in (dict(written.environment) | dict(environment)).items():
        monkeypatch.setenv(name, value)

    import agent_dna.api.server as server

    server._pv_signer_cache.clear()
    server = importlib.reload(server)
    server._pv_signer_cache.clear()

    with testclient.TestClient(server.app) as client:
        yield PinnedServer(
            client=client,
            server=server,
            keyring=written.keyring,
            organisation_id=organisation_id,
            api_keys=written.api_keys,
            presenters=written.presenters,
        )

    server._pv_signer_cache.clear()


__all__ = [
    "PinnedServer",
    "ServerKeyring",
    "TestClientTransport",
    "pinned_privatevault_server",
    "write_settings",
]
