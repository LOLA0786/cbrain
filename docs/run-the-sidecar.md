# Run the sidecar

`cbrain-sidecar` is the one process that holds the targets' credentials. An agent
brings it a PrivateVault permit over mutual TLS; it checks and uses up the permit,
sends exactly the permitted bytes, and signs what happened.

```bash
uv sync --extra privatevault
cp deploy/sidecar.example.json /etc/cbrain/sidecar.json   # and edit it
ACCOUNTS_TOKEN=... cbrain-sidecar /etc/cbrain/sidecar.json --check
ACCOUNTS_TOKEN=... cbrain-sidecar /etc/cbrain/sidecar.json
```

`--check` reads everything the file names and opens no port. A setting that is
unknown, missing or does not fit the others ends the program with exit code 2.

| Setting | What it is |
| --- | --- |
| `tls` | The sidecar's certificate and key, and the authority of its clients |
| `clients` | Certificate names (CN, DNS or URI) that may call it. Everybody else gets 403 |
| `trust_bundle` | PrivateVault's `PV_TRUST_BUNDLE`. A permit is checked against this file, never against one that a request brings |
| `witness`, `closure` | The sidecar's signing keys: a 32-byte seed file, or `awskms:` / `gcpkms:`. The trust bundle must know each for its use, and neither may sign permits |
| `used_permits` | SQLite file of the permits that are used up. It must survive a restart |
| `target_ca` | The authority of the targets. Without it, the system's |
| `targets` | Where it may go, with which operations, and the environment variable that holds the credential |
| `receiver` | Only for bills, see below |

SIGTERM takes no new request and finishes those that run. New certificates, keys and
credentials need a restart.

## Bills

When an agent pays bills ([bills.md](bills.md)), the sidecar is also the receiver that
PrivateVault's ADR 0082 asks for. It lets each bill through once over all its targets, also
when PrivateVault was started from an old backup, and it signs what became of a permit.

```json
"receiver": {"ledger": "/var/lib/cbrain/receiver.db", "key_id": "sidecar-1", "key": "/run/keys/receipts.key"}
```

and at the target that pays, `"pays_bills": ["POST /v1/transfers"]`. At `vendor-book` it is
`"pays_bills": ["POST /v1/by-file"], "not_paid": "POST /v1/not-paid"`: with the second one a
person says that a bill was not paid, and the sidecar takes that only with an approval in the
permit, and only for bills whose end it does not know. The key is one more seed
file, of its own: it must not be in the trust bundle. `--check` prints its public half. That
goes into PrivateVault's `PV_BILL_BOOK_FILE`, under the `audience` of each target that pays:

```json
"receivers": {"bank": {"sidecar-1": "<the printed key>"}}
```

| The target answers | The bill |
| --- | --- |
| 2xx | was paid, and stays taken |
| 400, 401, 403, 404, 405, 415, 422 | was not paid. The sidecar signs that, and it can be paid again |
| 202, everything else, or nothing | stays taken: nobody knows |

PrivateVault's operator brings the signed words home, every few minutes. The client
certificate has to be on the sidecar's list:

```bash
pv bills ask --db pv.db --receiver bank --url https://sidecar:8443 \
    --book-file bill-book.json --ca ca.pem --cert client.pem --key client.key
```

After the ledger was started from a backup, set `"restored_at": "2026-12-30T10:00:00Z"` in
`receiver` first. It has forgotten what it let through since, and would sign that it never did.

## What PrivateVault needs

For an action that a person must approve, in PrivateVault's secure profile:

- a grant for the agent, and a policy rule with the outcome `require_approval`.
  Without a grant the answer is a block, and no approval changes that
- `PV_APPROVER_TRUST_BUNDLE`: who may approve
- `PV_PRESENTER_BUNDLE`: the agent's TLS key. The permit then names it, and the
  sidecar refuses the permit from anybody else
- `PV_OPERATIONS_FILE`: the operation and the shape of its parameters
- `execution_id` in the context of a payment action

The gateway gets a `SqliteApprovals` and asks the question there. `resume` runs the
action once the signed approval is in.

## What was tested, and what was not

`tests/test_sidecar_process.py` runs PrivateVault (the commit in `upstreams.lock.json`),
the sidecar and the agent as three processes on one machine with mutual TLS, against a
test target. It covers a used permit, a stolen one, a changed one, a restart, a stop and a
kill in the middle.

- The network is not part of it. That the agent cannot reach the target past the
  sidecar is the deployment's work; see `docs/sidecar-isolation.md`.
- One sidecar per `used_permits` file, and per `ledger`. Several at once are not supported
  here.
- No real accounting, payment or bank system was connected.
- If the gateway gives up before the target has answered, the result is
  `INDETERMINATE`. Give `HTTPSidecarRPC` a longer timeout than
  `target_timeout_seconds`.
