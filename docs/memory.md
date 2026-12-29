# An agent's memory

PrivateVault keeps the texts, one owner for each entry, and says which entries change only
with a person's yes ([its guide](https://github.com/LOLA0786/privatevault-agent-dna/blob/master/docs/MEMORY.md)).
`cbrain-memory` is the agent's side. It writes, asks at
[the desk](approval-desk.md#what-an-agent-wants-to-remember) where a person has to sign, and
writes once the signature is there.

## The agent's tools

`cbrain-memory serve CONFIG` is an MCP server over stdio:

| Tool | |
|---|---|
| `recall(entry)` | the text, from PrivateVault each time |
| `remember(entry, text)` | writes over the text the agent has recalled. Something else there by now: refused |
| `forget(entry)` | deletes it, in the same way |
| `list_entries(prefix)` | the names |

Where a person has to sign, the agent is told `NOT WRITTEN YET` and goes on with its work.
The text goes in within a second or two after the signature. Until then `recall` gives the
old one.

Use it in place of `pv memory serve`, which asks nobody and only says that a write is held.

## For people and scripts

```bash
cbrain-memory show   /etc/cbrain/memory.json                          # all names
cbrain-memory show   /etc/cbrain/memory.json company/gupta-account
cbrain-memory write  /etc/cbrain/memory.json company/gupta-account text.txt --wait 30
cbrain-memory delete /etc/cbrain/memory.json company/gupta-account --wait 30
cbrain-memory run    /etc/cbrain/memory.json                          # as a service
```

`write` and `delete` end with 0 if it is done, 1 if it is not (yet), 2 if it cannot be. A
signature is good for five minutes: without `--wait`, `serve` or `run` has to be running.

## What it asks, and what it does not

- The same wish again is the same question, and after a no it stays a no. To put it again:
  `--ask-again`. The agent's tools cannot.
- One open question for each entry, and ten for memory in all. More are refused.
- What PrivateVault refuses anyway goes to nobody: another agent's entry, or an old text
  that is not there.
- If the entry changes while somebody reads the question, their yes writes nothing.
- If the answer to the write gets lost, the same yes is handed in again. It writes once.
- After an agent has read personal data, PrivateVault's data gate can hold its notes too.
  Those then come to the phone with that warning.

## Set it up

1. In PrivateVault, a channel with `entries` in `PV_CHANNELS_FILE`, and `channel.write` and
   `channel.read` in `PV_BASELINE_CAPABILITIES`.
2. In the company file, who signs, at every firm:

   ```json
   "memory": {"channel": "store.memory", "agents": ["payment-rakshak"],
              "approvals": 1, "roles": ["promoter"]}
   ```

   `cbrain-payments company` puts it into the approval policy, the operations and the
   grants. Restart PrivateVault and the desk. Without a company file, write a rule for
   `channel.write` and an operation without a money amount (`"moves": false`) yourself.
3. `deploy/memory.example.json`, one for each agent. `approvals` is the desk's file.

```bash
uv sync --extra privatevault
```

## Limits

- **Nobody checks whether a text is true.** A person sees it, and may say yes to something
  wrong.
- An agent can ask for the same thing in other words after a no.
- If the program dies just as it hands in a signed text, nothing tries again by itself. The
  next `remember` or `write` of the same text finds out, and asks again where it has to.
- An agent's program starts `serve`, so both have the same rights on the machine. It can
  reach the key and the file of questions, and can spoil or delete questions there.
  PrivateVault still writes only what somebody has signed, word for word.
- The texts also lie in the file of questions, without encryption. A no does not delete
  them there.
- Only the memory in PrivateVault. What a framework or a model provider keeps for itself
  does not come past here.
