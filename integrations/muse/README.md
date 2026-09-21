# PrivateVault enterprise bridge for Muse — experimental

This is an application-defined API for a possible Muse custom connector. It is
not a Meta SDK, an official integration, a Sentinel extension, or a tested Muse
installation. No Muse account, customer API, or production endpoint was used.

## What we verified on 2026-09-21

Meta describes custom connectors for services with APIs or CLIs. It also says
Sentinel controls connector actions and network egress, with credential handling
outside the agent's runtime cell. See [Meta's technical architecture](https://research.meta.ai/blog/security-and-safety-for-ai-agents-our-approach-with-muse).

The [launch announcement](https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/)
describes a US rollout. Availability for a particular account or country must be
checked in Muse. We did not verify Mark Zuckerberg's specific X developer
invitation, a public Sentinel extension API, or an official Muse agent source
repository. The [facebookresearch/MUSE repository](https://github.com/facebookresearch/MUSE)
is a multilingual word-embedding library. The [community Muse collection](https://github.com/Anil-matcha/awesome-meta-muse-agent)
is a collection of prompts and workflows, not Meta's agent runtime.

## Where PrivateVault fits

An enterprise can expose one business operation through its own authenticated
service. A Muse custom connector proposes that operation to the service; the
service applies the company's PrivateVault authorization and evidence contract.

Muse/Sentinel -> authenticated enterprise API -> MuseProposalBridge ->
GovernedRuntime -> PrivateVault decision and signed permit -> independent sidecar
-> enterprise API -> verified witness and closure.

This extends company controls to operations routed through this service. It does
not intercept Muse's built-in connectors, change Sentinel, or stop a user from
using another credentialed route. Keep the protected target's write credentials
and network access exclusively at the enterprise sidecar. Do not give Muse a
second credential or connector that can perform the same protected write.

## Implemented

- `cbrain.adapters.muse.MuseProposalBridge`: bounded, strict JSON proposals;
  server-bound identity and capability; immutable ActionIntent; no local handler.
- `cbrain.adapters.muse_http.MuseProposalApplication`: a WSGI application at
  `POST /v1/muse/actions`, with a mandatory authenticated request-binding callback.
- `SqliteMuseInvocationStore`: durable admission once per trusted invocation,
  including concurrent calls and process restart. No raw business payloads stored.
- Execution reuses the existing signed PrivateVault gateway and sidecar. BLOCK
  and REVIEW do not dispatch; uncertain send results remain INDETERMINATE.
- Responses omit arbitrary target output and never ask a model to retry.

## Proposal contract

Only these two fields are accepted. This is **our contract**, not a Meta format:

```json
{
  "tool_name": "set_discount",
  "arguments": {
    "opportunity_id": "opp-demo",
    "discount_bps": 1800
  }
}
```

The operator configures `set_discount` to a single target route and capability.
The model cannot submit an endpoint, headers, credentials, agent/tenant identity,
an approval claim, a policy decision, or a capability. The same route table must
be supplied to the bridge and `HttpDispatchPlanner`.

The adapter checks input shape, required/unknown parameter names, credential
fields, and authority/transport fields. Business field types, resource access,
discount limits, approvals, and current enterprise state still need validation
in the trusted business service and PrivateVault policy. The bridge contains no
discount policy or substitute authorization engine.

## Server assembly

Construct `MuseProposalBridge` in the enterprise service, using the existing
`PrivateVaultExecutionGateway` assembled with a `SidecarDispatchTransport`, pinned
trust, and real decision/authorization clients. Do not place that assembly,
keys, or the admission database in Muse's editable runtime cell.

```python
from cbrain.adapters.muse import MuseProposalBridge, SqliteMuseInvocationStore
from cbrain.adapters.muse_http import MuseProposalApplication, MuseRequestBinding

bridge = MuseProposalBridge(
    tenant_id=tenant_id,  # trusted service configuration
    agent_id=agent_id,
    routes=routes,  # same immutable mapping used by the planner
    gateway=privatevault_gateway,
    invocation_store=SqliteMuseInvocationStore("/var/lib/cbrain/muse.sqlite"),
)


def bind_request(environ):
    # Supplied by YOUR authenticated ingress/session service. It must reject
    # missing/invalid auth and cross-tenant access. Never use JSON body identity.
    # Resolve a stable invocation ID from the stored business-operation record;
    # retries of the same operation MUST resolve to the same ID.
    invocation = authenticated_operation_service.resolve(environ)
    return MuseRequestBinding(bridge, invocation)


application = MuseProposalApplication(bind_request=bind_request)
```

The names in this assembly example represent deployment dependencies, not an
included turnkey server. Host the WSGI app behind HTTPS and your existing
authentication, request timeout, and rate-limit middleware. An inbound bearer
credential is not target write authority. Integration with Muse's secure
credential mechanism must be verified in the account; do not paste secrets into
chat, tool arguments, or workspace files.

The database requires a persistent local filesystem outside the agent's control.
All bridge workers on one host must use the same database path. This SQLite
admission implementation is not a multi-host distributed ledger. For multi-host
deployments, provide equivalent transactional admission in the service's shared
database before scaling. Do not delete admissions to make an uncertain call retry.

## Response handling

| HTTP | Status | Target action | Caller behavior |
| --- | --- | --- | --- |
| 200 | EXECUTED | Verified closure reported by gateway | Record request/decision IDs |
| 403 | BLOCKED | No dispatch | Stop |
| 202 | REVIEW_REQUIRED | No dispatch | Use a trusted approval workflow |
| 503 | CONTROL_FAILURE | No dispatch proven | Operator investigates; no automatic retry |
| 409 | INDETERMINATE | May have happened previously or during this call | Reconcile target state and evidence; no automatic retry |

An exact duplicate never enters the gateway a second time. It returns
INDETERMINATE because this admission ledger does not retain the original result.
A changed proposal under the same invocation ID is refused. Even BLOCK/REVIEW
consume an admission. A trusted approval workflow may create a new operation
after authenticating the approval and binding the reviewed action; this bridge
does not implement approval creation or resume. Never let a model self-approve
or manufacture new IDs to get around a held operation.

## Run the proof

With the upstream PrivateVault checkout pinned by `upstreams.lock.json` present
at `../privatevault-agent-dna`:

```bash
uv sync --locked --extra dev --extra privatevault --extra knowledge
uv run python -m pytest -q tests/test_muse_bridge.py tests/test_muse_evidence.py
```

The first file tests parsing, tenant binding, duplicate admission, HTTP handling,
and failure behavior with gateway doubles. The second uses the pinned real
PrivateVault HTTP server and real permit/witness/closure signatures, while Muse,
sidecar RPC networking, and the business target are simulated. The latter tests
exercise ALLOW, BLOCK, REVIEW, wrong-peer refusal, and uncertainty after sending.
Passing them does not establish a live Muse integration or deployment isolation.

## First live pilot

Start with one CRM sandbox operation: `set_discount`. Configure its server-side
route and a policy such as allowing the approved discount and requiring review
above the company's limit. Capture a successful action, a policy refusal, a
changed-action refusal, and a duplicate attempt with the same stored operation
ID. Check the actual CRM state and the corresponding PrivateVault evidence.

Remaining work is deployment-specific: authenticated ingress/operation binding,
business parameter validation, policy/evidence configuration, live sidecar and
CRM access, and connection through an available Muse account. The exact X post
or developer onboarding link would establish which Meta program to apply to.
