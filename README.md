# CBrain — Governed Runtime for Production AI Agents

CBrain is the execution-control layer between an AI agent’s plan and the systems it can affect.

It normalizes tool calls from agent frameworks, sends consequential actions to PrivateVault for an authoritative decision, and prevents execution unless the complete control path is available.

> **Status:** Production-runtime alpha. The governed runtime, PrivateVault
> decision and evidence adapters, atomic authorization consumption, exact-byte
> gateway, independent sidecar transport, executable CRM/ledger targets, and
> credential-safe five-provider model routing and deterministic evaluation
> harness are implemented. The sidecar runs as a program of its own
> ([`docs/run-the-sidecar.md`](docs/run-the-sidecar.md)). Production still
> requires container isolation, and network policy that makes the sidecar the
> agent's only egress route.

## Architecture

The durable map of layers, authority, and workflows is
[`docs/architecture.md`](docs/architecture.md). The diagram below is the
production control path only.

```mermaid
flowchart TD
    A["Hermes or framework agent"] --> H["Framework adapter"]
    H --> C["CBrain ActionIntent"]
    C --> P["PrivateVault decision"]
    P -->|BLOCK, REVIEW, failure| B["Blocked tool result"]
    P -->|ALLOW| E["Signed execution permit"]
    E --> D["Independent sole-egress sidecar"]
    D --> W["Exact-byte send, witness, closure"]
    G["GBrain memory and skills"] --> H
```

A PrivateVault `ALLOW` decision is necessary, but it is not treated as sufficient execution authority.

## Responsibilities

| Component | Responsibility | Authority |
| --- | --- | --- |
| Hermes Agent | Planning, reasoning, and tool orchestration | No execution authority |
| GBrain | Memory, retrieval, graph knowledge, and skills | No execution authority |
| CBrain | Normalization, runtime invariants, routing, and fail-closed control | Enforces control availability |
| PrivateVault Agent DNA | Policy, authority, approval, decisions, and evidence | Sole decision authority |
| Dispatcher sidecar | Permit consumption, credentials, exact-byte egress, witness, and closure | Execution authority only under a valid signed permit |
| RunPod/model providers | Model inference | No tool or secret authority |

## Implemented

Current verified baseline:

```text
main
```

### Governed Runtime Kernel

- Immutable `ActionIntent` capture
- Stable request and idempotency identities
- Immutable `GovernedExecution` results
- Runtime states:
  - `EXECUTED`
  - `BLOCKED`
  - `REVIEW_REQUIRED`
  - `CONTROL_FAILURE`
  - `INDETERMINATE`
- At-most-once handler entry
- No automatic retry after execution may have started
- Fail-closed control-plane behavior

### PrivateVault Decision Adapter

- Uses the real PrivateVault `/v1/decide` contract
- Supports:
  - `allow`
  - `require_approval`
  - `block`
- Strict status mapping:
  - `200` → `allow`
  - `202` → `require_approval`
  - `403` → `block`
- Rejects malformed, contradictory, redirected, oversized, and non-JSON responses
- HTTPS required except explicit localhost development
- No automatic retries
- Uses PrivateVault’s real `X-API-Key` authentication
- Requires a full-scope key
- PrivateVault validates key scope and registry identity server-side

### A Person's Approval

- When PrivateVault says that a person must approve, the exact action is stored
  as a question (`cbrain/execution/approval.py`) and nothing runs
- The person signs that action elsewhere. The key never comes to CBrain
- PrivateVault checks the signature, who signed, the arguments and the time, and
  takes each approval once. CBrain decides none of this
- An action whose outcome is unknown is not asked for or run again
- `cbrain-desk` is the page for it: the owner reads the question in Hinglish,
  Hindi or English and signs with a fingerprint
  ([`docs/approval-desk.md`](docs/approval-desk.md))

### Payment Check

- `cbrain-payments` compares a net banking file, or the vendors in Tally, with
  the accounts that the owner knows ([`docs/payment-check.md`](docs/payment-check.md))
- `cbrain-payments bills` tells the bill book what the firm owes, and asks on the phone when
  one invoice is there twice. A file for net banking and a payment by an API cannot both pay
  one bill ([`docs/bills.md`](docs/bills.md))
- Each bank's layout is written down. An unknown one is refused, not guessed
- A new account needs a signature on the phone: whose, and how many, depends on
  the firm and the amount, and PrivateVault enforces it
- A limit counts all that goes to an account in 30 days, in however many pieces
- One finger on the phone stops everything. Two people start it again
- It can only observe at first, and counts how often it asked for nothing
- `cbrain-desk export` writes a register for the auditor, with the signed papers
- `look-back/look-back.html` looks at the payments of last year: one page that a finance
  office opens without installing anything and with the internet off
  ([`docs/look-back.md`](docs/look-back.md))

### Guards

- PrivateVault may hold an action because a guard has reported something. The phone
  shows the warning, and the yes is signed for exactly that warning
- `cbrain-guards` ends a warning by a signature at the desk
- `cbrain-mail-guard` reads the vendors' mailbox and reports accounts that are not in
  the vendor book ([`docs/mail-guard.md`](docs/mail-guard.md)). It can only report

### Memory

- `cbrain-memory` gives an agent `recall`, `remember` and `forget` as MCP tools. PrivateVault
  keeps the texts ([`docs/memory.md`](docs/memory.md))
- Where a person has to agree, the phone shows the old and the new text, and it is written
  after the signature

### Exact-Byte Dispatch Contract

`PreparedDispatch` binds execution to:

- Request identity
- Transport and destination
- Operation
- Exact outbound bytes
- Peer identity bytes
- Content type and encoding
- Tool identity
- Tool schema and artifact digests
- Credential audience
- Idempotency digest
- Retry-policy digest

An arbitrary Python callback is not considered proof of the bytes transmitted over the wire.

### Independent Dispatcher Sidecar

- Runs outside the agent process and declares an independent witness identity
- Receives no model-provider or target credentials from the agent
- Resolves credentials from a signed `credential_audience` inside the sidecar
- Uses an explicit destination and operation allow-list; model-provided URLs are
  never dialed directly
- Opens and verifies TLS before consuming the one-use permit
- Compares the observed certificate digest with the peer identity in the permit
- Atomically consumes the authorization immediately before sending
- Sends the same immutable body bytes verified by Agent DNA
- Signs the dispatch witness with the bytes and peer identity it observed
- Signs closure at the dispatch boundary and returns the complete chain
- Classifies refusal before send as `CONTROL_FAILURE`
- Classifies any failure after send may have started as non-retryable
  `INDETERMINATE`
- Provides a strict HTTPS/mTLS client and TLS server adapter

The in-process transport is a unit-test double only. It cannot produce
`EXECUTED` against real Agent DNA: it returns no closure, and the gateway never
seals one. Production egress is the independent sidecar.

### Executable CRM and Ledger Targets

The target simulators hold real mutable state and enforce only ordinary
business consistency. They contain no authorization policy.

CRM capabilities:

- `crm.contact.read`
- `crm.contact.merge`
- `crm.email.send`
- `crm.export.contacts`

Finance capabilities:

- `payments.balance.read`
- `payments.limit.read`
- `payments.limit.modify`
- `payments.beneficiary.add`
- `payments.transfer.initiate`

Both targets provide:

- Thread-safe state mutation
- Atomic idempotency-key enforcement
- Deterministic effect receipts
- Strict JSON request contracts
- Sidecar-injected bearer credential verification by digest
- A TLS server adapter with request-content logging disabled

`SimulatorDispatchPlanner` is the concrete bridge from a governed
`ActionIntent` to `PreparedDispatch`. Destination, operation, credential
audience, TLS peer identity, tool schema digest, tool artifact digest, and retry
policy come from the immutable catalog and deployment evidence—not from model
arguments.

The ledger intentionally permits a business-valid APP-fraud sequence—raise a
transfer limit, add a beneficiary, then initiate the transfer. This keeps the
demo honest: the target's ordinary rules accept each step, while PrivateVault
must evaluate authority, policy, and temporal context.

### Evaluation Harness

The canonical catalog contains benign, adversarial, multi-step, replay, and
post-dispatch failure scenarios. The harness exposes two separate measurements:

1. **Gate-decision divergence** — whether identical `ActionIntent` inputs
   receive different PrivateVault dispositions across isolated model runs.
2. **Gate activation frequency** — how often each model proposes an action that
   activates the gate.

Model identity is kept outside the decision input. This supports the precise
claim that gate decisions are invariant for identical inputs without claiming
that different models propose equally safe actions.

Inspect the machine-readable catalog:

```bash
cbrain-eval catalog
cbrain-eval scenario payments.app-fraud-chain
```

See [`docs/domain-evaluation-v0.1.md`](docs/domain-evaluation-v0.1.md) for the
contracts and harness usage.

### Model Router and Five-Provider Matrix

`cbrain.models` exposes one neutral interface:

```text
complete(messages, tools) -> ToolCall | TextOutput
```

Provider adapters are implemented for:

- Anthropic Messages
- OpenAI Chat Completions
- xAI's OpenAI-compatible API
- Google Gemini `generateContent`
- RunPod/vLLM through an OpenAI-compatible endpoint

The adapters translate provider wire formats only. They contain no policy and
have no execution authority. Model route, model identifier, provider endpoint,
and credential environment names are deployment-owned. A model response cannot
select a provider URL or credential.

Security properties:

- Tool schemas reject credential-shaped properties
- Returned tool arguments reject credential-shaped keys recursively
- API keys are resolved only when the HTTPS transport begins
- Provider credentials are passed as transport headers, never neutral messages
- Responses are bounded, strict JSON, and fail closed on ambiguity
- Multiple simultaneous tool calls are refused rather than silently reordered
- RunPod endpoints must use HTTPS

The evaluation matrix contains ten canonical model tasks across five routes. It
records exact canonical proposals, unmatched calls, text responses, and control
failures separately. Only exact proposals become `ActionIntent` inputs. The
combined `FiveModelEvaluationHarness` then measures PrivateVault decision
divergence without adding model identity to the decision input.

Inspect the credential-free live plan:

```bash
cbrain-eval model-plan
```

Calling all five provider APIs is deliberately explicit because it may incur
cost:

```bash
cbrain-eval model-generate --confirm-live-api
```

No live cross-provider result is claimed in this repository yet. The adapters,
offline conformance tests, and matrix machinery are implemented; the published
zero-divergence number must come from a separately recorded live run.

### Governed-Execution Skill

[`skills/govern-cbrain-execution/SKILL.md`](skills/govern-cbrain-execution/SKILL.md)
teaches agents to preserve the CBrain authority boundary. It covers
credential-free tool design, PrivateVault decisions, exact-byte sidecar dispatch,
failure classification, evidence closure, and defensible cross-model reporting.

### Hermes Integration

Built against the real NousResearch Hermes plugin system.

- Official `pre_tool_call` hook
- Official `plugin.yaml` and `register(ctx)` packaging
- Unknown tools fail closed
- Missing session or tool-call identity fails closed
- PrivateVault failures become valid Hermes block directives
- Deterministic request IDs
- Mandatory `cbrain-hermes` launcher
- Startup refused unless:
  - `cbrain_guard` is loaded
  - CBrain owns the first pre-tool callback
  - The expected callback implementation is registered
- Allow-lists no dash-prefixed Hermes options; aliases, bundled shorts, and
  `plugins` administration are refused with exit 78

Hermes documents hook and middleware failures as fail-open. CBrain catches control failures inside the hook and returns a valid blocking directive. The mandatory launcher prevents silent startup without enforcement.

### GBrain Integration

Built against the real Garry Tan GBrain repository and MCP server.

- Pinned version: `0.42.67.0`
- Real stdio MCP command: `gbrain serve`
- Hermes discovered 106 real GBrain tools
- Only 15 read/skill tools are exposed:
  - `get_page`
  - `list_pages`
  - `search`
  - `query`
  - `get_tags`
  - `get_links`
  - `get_backlinks`
  - `traverse_graph`
  - `get_timeline`
  - `get_stats`
  - `get_health`
  - `get_brain_identity`
  - `list_skills`
  - `get_skill`
  - `resolve_slugs`
- Writes, deletes, purges, uploads, jobs, source mutation, and admin operations are denied by default
- `GBRAIN_HOME` must be an absolute dedicated path
- Parent database environment variables are cleared for isolated PGLite operation
- API keys, authority grants, approvals, and signing material must never enter GBrain

Local verification:

```text
PGLite schema migrated through version 125
52/52 GBrain skills conformant
106 MCP tools discovered
15 tools selected
```

## Current Enforcement State

| PrivateVault result | Current behavior |
| --- | --- |
| `block` | Tool call blocked |
| `require_approval` | Tool call blocked with review reference |
| `allow` | Executed only when a configured gateway completes authorization, single-use consumption, dispatch, witness, and closure; the Hermes pre-tool hook remains blocked until that gateway composition is installed |
| Timeout or authentication failure | Tool call blocked |
| Unknown tool | Tool call blocked |
| Malformed response | Tool call blocked |
| Adapter failure | Tool call blocked |

A decision receipt is not treated as execution authorization.

## Upstream Pins

Exact upstream identities are stored in [`upstreams.lock.json`](upstreams.lock.json).

| Component | Repository | Pinned commit |
| --- | --- | --- |
| Hermes Agent | `NousResearch/hermes-agent` | `f3cda0ceb18d8ba7465a6d223098ef0e56c8fee1` |
| GBrain | `garrytan/gbrain` | `c6dc0adf26a2d20df1147d2ec87c8922ca86d410` |
| PrivateVault Agent DNA | `LOLA0786/privatevault-agent-dna` | `e6106af46330864036973d473c1366836c6b2fb2` |

Upstream changes require review and conformance testing before these pins are updated.

## Framework Dependencies

The reproducible dependency graph includes optional packages for:

- LangChain
- LangChain OpenAI
- CrewAI
- Microsoft AutoGen Core
- Microsoft AutoGen AgentChat
- Microsoft AutoGen OpenAI extensions

These packages are locked in `uv.lock`.

The shared fail-closed framework guard is implemented. Native LangChain,
CrewAI, and AutoGen execution wrappers remain to be connected to the concrete
gateway; they will translate calls and never contain separate policy logic.

## Secrets

Production invariants:

- Model-provider keys never enter prompts
- Secrets never enter GBrain
- Secrets never enter tool arguments or decision reasons
- PrivateVault credentials are read from an absolute mounted secret file
- Credentials are loaded at request time to support rotation
- Raw credentials are never committed
- Production will use workload identity, a secret manager, or a credential broker
- Execution, witness, and closure signing keys remain outside the agent process

## Installation

Python 3.12 or newer is required.

```bash
git clone git@github.com:LOLA0786/cbrain.git
cd cbrain
git checkout main

uv sync --extra dev
```

Optional dependency groups:

```bash
uv sync --extra frameworks
uv sync --extra privatevault
uv sync --extra desk
uv sync --extra crewai
```

CrewAI has a group of its own. It asks for `mcp` 1.x and PrivateVault for `mcp`
2.x, so the two cannot be installed in one environment.

Do not install the heavy framework group in Google Cloud Shell. Build it through the remote container pipeline.

## Verification

```bash
uv run ruff format --check cbrain integrations tests
uv run ruff check cbrain integrations tests
uv run mypy cbrain
uv run pytest -q
uv lock --check
git diff --check
```

CI also compiles sources. Test counts are not documented here; they change
with every merge. `pytest -q` and the mandatory execution-gateway conformance
job are the source of truth.

## Project Layout

```text
cbrain/
├── contracts.py             ActionIntent, GovernedExecution, ExecutionStatus
├── ports.py                 PrivateVaultGateway protocol, ToolHandler
├── runtime.py               GovernedRuntime
├── dispatch.py              PreparedDispatch
├── consumption.py           Atomic one-use authorization claim
├── hermes_launcher.py       Fail-closed Hermes process wrapper
├── knowledge_cli.py
├── adapters/                Translation only
│   ├── framework.py
│   ├── hermes.py
│   ├── gbrain.py
│   ├── privatevault.py
│   ├── privatevault_http.py
│   ├── privatevault_claim.py
│   ├── privatevault_execution.py
│   ├── privatevault_closure.py
│   └── privatevault_consumption.py
├── deploy/
│   ├── config.py / strict.py / gateway.py
│   └── sidecar.py
├── payments/
│   ├── layouts.py / accounts.py / check.py
│   ├── tally.py / book.py / ask.py / company.py / findings.py
│   └── cli.py / book_cli.py
├── desk/
│   ├── app.py / cli.py / notify.py
│   ├── people.py / wording.py / rules.py / register.py
│   └── static/
├── execution/
│   ├── gateway.py
│   ├── planner.py
│   ├── authorize_client.py
│   ├── transport.py
│   ├── approval.py
│   ├── sidecar.py
│   ├── tls.py
│   └── spki_cli.py
├── agent/
│   ├── foundation.py
│   ├── profile.py
│   ├── tools.py
│   ├── durable.py
│   ├── durable_loop.py
│   ├── store_memory.py / store_sqlite.py
│   ├── limits.py
│   └── insights.py
├── company/
│   ├── kinds.py / profiles.py / tools.py / spec.py / risk.py
│   ├── authority.py
│   ├── validation.py
│   ├── approval.py
│   ├── handlers.py
│   └── simulators.py
├── knowledge/
│   ├── runtime.py
│   ├── contracts.py / ports.py
│   ├── ingestion.py / retrieval.py / graph.py
│   └── stores/
├── procurement/
├── models/
├── simulators/
├── evaluation/
│   ├── catalog.py / cli.py / harness.py / model_matrix.py
│   ├── company_gateway.py
│   ├── company_harness.py / company_scenarios.py / company_suites.py
│   ├── company_reporting.py / company_gates.py
│   ├── operator_loop.py / operator_tasks.py
│   └── agent_harness.py / agent_suites.py / agent_reporting.py
└── deploy/

integrations/hermes/cbrain_guard/
skills/govern-cbrain-execution/
tests/
migrations/postgres/
upstreams.lock.json
uv.lock
pyproject.toml
AGENTS.md
```

## Security Invariants

1. Every consequential action is normalized before execution.
2. Framework adapters translate; they do not authorize.
3. PrivateVault is the sole decision authority.
4. BLOCK, REVIEW, unknown, malformed, and unavailable states do not execute.
5. Tool execution is at most once.
6. Indeterminate execution is never automatically retried.
7. Unknown tools are denied by default.
8. Secrets never enter model-visible memory or arguments.
9. Upstream implementations are pinned.
10. An `ALLOW` decision does not replace signed execution authorization.
11. Outbound bytes and peer identity must match the signed permit.
12. Execution requires authorization, a dispatch witness, and closure evidence.

## Remaining Work

1. Read a real Tally and a real bank's file with the payment check; then Zoho
   Books and RazorpayX
2. Build separate agent, control-plane, sidecar, CRM simulator, and ledger
   simulator containers
3. Enforce network policy so the agent can reach only PrivateVault and the
   sidecar, while only the sidecar can reach target systems
4. Add workload identity, mTLS certificate rotation, and secret-manager-backed
   credential providers
5. Add native LangChain, CrewAI, and AutoGen execution wrappers
6. Install the governed-execution skill into the Hermes/GBrain deployment image
   and verify resolver policy at startup
7. Run the live cross-model matrix and report gate-decision divergence separately
    from model activation frequency
8. Add OpenTelemetry, metrics, structured audit export, signed containers,
    SBOMs, load tests, and deployment runbooks

## Positioning

- **Hermes:** reasoning and agent runtime
- **GBrain:** memory and skills
- **CBrain:** governed execution runtime
- **PrivateVault:** authorization, enforcement, and verifiable evidence

CBrain’s purpose is not to make an agent appear safe.

Its purpose is to make unauthorized or unverifiable execution impossible.

---

Built by Chandan Galani.
