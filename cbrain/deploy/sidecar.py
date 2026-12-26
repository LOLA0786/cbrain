"""`cbrain-sidecar CONFIG.json`: the one process that holds the targets' credentials
and may reach them.

The configuration is read whole before the port opens. A setting that is unknown,
missing or does not fit the others ends the program. Credentials and keys are named
in the file and never stand in it.
"""

from __future__ import annotations

import argparse
import os
import signal
import ssl
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from http.server import ThreadingHTTPServer
from importlib import import_module
from typing import Any

from cbrain.adapters.privatevault_claim import PrivateVaultAuthorizationClaimCoordinator
from cbrain.adapters.privatevault_closure import PrivateVaultClosureWriter
from cbrain.adapters.privatevault_consumption import PrivateVaultAuthorizationUseFactory
from cbrain.adapters.privatevault_execution import (
    AgentDNAVerifiers,
    PrivateVaultAgentDNAVerifier,
)
from cbrain.consumption import SqliteAuthorizationConsumptionStore
from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.execution.sidecar import (
    EnvironmentCredentialBinding,
    EnvironmentCredentialProvider,
    HTTPSRoute,
    PinnedHTTPSConnector,
    SidecarDispatchService,
    bind_sidecar_server,
)
from cbrain.execution.transport import WitnessIdentity

_SIDECAR_USAGES = {"dispatch_witness_signer", "closure_signer"}


def load(raw: object) -> Callable[[], ThreadingHTTPServer]:
    """The sidecar of this configuration. Calling it opens the port."""
    config = strict.object_of(
        raw,
        "config",
        needed=(
            "listen",
            "tls",
            "clients",
            "trust_bundle",
            "witness",
            "closure",
            "used_permits",
            "targets",
        ),
        optional=("target_ca", "target_timeout_seconds"),
    )
    listen = strict.object_of(config["listen"], "listen", needed=("host", "port"))
    tls = strict.object_of(
        config["tls"], "tls", needed=("certificate", "key", "client_ca")
    )

    trust = strict.json_file(strict.path(config, "trust_bundle"))
    import_module("agent_dna.authority_v01").validate_trust_bundle(trust)
    witness = _signer(config["witness"], "witness", "dispatch_witness_signer", trust)
    closure = _signer(config["closure"], "closure", "closure_signer", trust)
    routes, credentials = _targets(config["targets"])
    timeout = config.get("target_timeout_seconds", 10)
    if type(timeout) not in (int, float) or not 0 < timeout <= 300:
        raise ConfigurationError("target_timeout_seconds must be from 0 to 300")

    service = SidecarDispatchService(
        claimant=PrivateVaultAuthorizationClaimCoordinator(
            verifier=PrivateVaultAgentDNAVerifier(AgentDNAVerifiers.load()),
            use_factory=PrivateVaultAuthorizationUseFactory(),
            consumption_store=SqliteAuthorizationConsumptionStore(
                strict.path(config, "used_permits")
            ),
        ),
        connector=PinnedHTTPSConnector(
            routes=routes,
            ssl_context=ssl.create_default_context(
                cafile=strict.path(config, "target_ca")
                if "target_ca" in config
                else None
            ),
            timeout_seconds=float(timeout),
        ),
        credential_provider=EnvironmentCredentialProvider(credentials),
        witness_signer=import_module("agent_dna.dispatch_v01").create_dispatch_witness,
        witness_signing_key=witness.key,
        identity=WitnessIdentity(
            witness_component_id=witness.component_id,
            signer_key_id=witness.key_id,
            independent=True,
        ),
        closure_writer=PrivateVaultClosureWriter(
            signing_key=closure.key,
            signer_key_id=closure.key_id,
            component_id=closure.component_id,
            clock=_now,
        ),
        clock=_now,
        pinned_trust_bundle=trust,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(strict.path(tls, "certificate"), strict.path(tls, "key"))
    context.load_verify_locations(strict.path(tls, "client_ca"))
    context.verify_mode = ssl.CERT_REQUIRED
    return partial(
        bind_sidecar_server,
        service=service,
        host=strict.text(listen, "host"),
        port=strict.port(listen),
        ssl_context=context,
        allowed_client_principals=strict.texts(config, "clients"),
    )


@dataclass(frozen=True, slots=True)
class _Signer:
    component_id: str
    key_id: str
    key: Any


def _signer(raw: object, name: str, usage: str, trust: Mapping[str, Any]) -> _Signer:
    """A key of this sidecar. The trust bundle has to know it, or the evidence it
    signs would turn out worthless only after the target has acted."""
    value = strict.object_of(raw, name, needed=("component_id", "key_id", "key"))
    key = import_module("agent_dna.key_custody").signer_from_seed_file(
        strict.text(value, "key")
    )
    signer = _Signer(
        strict.text(value, "component_id"), strict.text(value, "key_id"), key
    )
    public_key = import_module("agent_dna.authority_v01").encode_public_key(key)
    pinned = [entry for entry in trust["keys"] if entry["public_key"] == public_key]
    if not any(
        entry["key_id"] == signer.key_id and usage in entry["usages"]
        for entry in pinned
    ):
        raise ConfigurationError(
            f"{name}.key is not the {usage} {signer.key_id!r} of the trust bundle"
        )
    if any(not set(entry["usages"]) <= _SIDECAR_USAGES for entry in pinned):
        raise ConfigurationError(f"{name}.key may sign more than a sidecar should")
    return signer


def _targets(
    raw: object,
) -> tuple[dict[str, HTTPSRoute], dict[str, EnvironmentCredentialBinding]]:
    if not isinstance(raw, list) or not raw:
        raise ConfigurationError("targets must be a list with at least one target")
    routes: dict[str, HTTPSRoute] = {}
    credentials: dict[str, EnvironmentCredentialBinding] = {}
    for index, item in enumerate(raw):
        where = f"targets[{index}]"
        target = strict.object_of(
            item,
            where,
            needed=("destination", "host", "port", "operations", "credential"),
        )
        credential = strict.object_of(
            target["credential"],
            f"{where}.credential",
            needed=("audience", "environment_variable"),
            optional=("header", "prefix"),
        )
        prefix = credential.get("prefix", "Bearer ")
        if not isinstance(prefix, str):
            raise ConfigurationError(f"{where}.credential: prefix must be text")
        route = HTTPSRoute(
            destination=strict.text(target, "destination"),
            host=strict.text(target, "host"),
            port=strict.port(target),
            operations=strict.texts(target, "operations"),
            credential_audience=strict.text(credential, "audience"),
        )
        binding = EnvironmentCredentialBinding(
            strict.text(credential, "environment_variable"),
            strict.text({"header": "Authorization"} | credential, "header"),
            prefix,
        )
        if route.destination in routes:
            raise ConfigurationError(f"{where}: this destination stands twice")
        if credentials.setdefault(route.credential_audience, binding) != binding:
            raise ConfigurationError(f"{where}: this audience has two credentials")
        if not os.environ.get(binding.environment_variable):
            raise ConfigurationError(f"{binding.environment_variable} is not set")
        routes[route.destination] = route
    return routes, credentials


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cbrain-sidecar", description=__doc__)
    parser.add_argument("config", help="the JSON configuration")
    parser.add_argument(
        "--check", action="store_true", help="read the configuration and stop"
    )
    args = parser.parse_args(argv)
    try:
        sidecar = load(strict.json_file(args.config))
        if args.check:
            print("cbrain-sidecar: the configuration is good")
            return 0
        server = sidecar()
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        print(f"cbrain-sidecar: {exc}", file=sys.stderr)
        return 2

    def stop(*_: object) -> None:
        # No new request. Those that run are finished: one cut off now would be
        # one that nobody knows the end of.
        threading.Thread(target=server.shutdown).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(f"cbrain-sidecar: listening on port {server.server_address[1]}", flush=True)
    server.serve_forever()
    server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
