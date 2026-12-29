# The approval desk

A person approves on their phone, with their fingerprint. Until then nothing happens.

```text
agent ──▶ gateway ──▶ PrivateVault: "a person must approve"
             │
             ▼
        question (SQLite) ◀── cbrain-desk ◀──▶ phone: reads, fingerprint, signs
             │
             ▼
gateway ──▶ PrivateVault checks the signature ──▶ permit ──▶ cbrain-sidecar ──▶ target
```

## Whose key it is

The phone's passkey and a fingerprint give a secret (the WebAuthn `prf` extension).
From it the page makes the person's Ed25519 key, signs one approval, and forgets it.
The desk knows the public half only, and PrivateVault verifies the signature as it is.

Before the fingerprint, the phone checks that the paper it is to sign holds the action
and the text that it showed. The values on the screen come from the action itself.

## A guard's warning

PrivateVault may hold an action because a guard has reported something about it
([its guide](https://github.com/LOLA0786/privatevault-agent-dna/blob/master/docs/GUARDS.md)).
The page shows the warning above everything else, in the operator's sentence, never in
words from a mail or from the guard.

- The yes is signed for exactly the warnings on the screen. The phone works out their
  digest itself, and signs nothing if the desk's paper names another one.
- A warning that comes after a yes ends that yes, and whoever has signed is asked again.
  A no counts whatever has come since.
- The auditor's register has a column for the warnings, and `verify` checks them.

The page's own words around a warning are in English in all three languages.

A yes lets one action pass. The warning itself stays until a person ends it:

```bash
cbrain-guards show  /etc/cbrain/guards.json
cbrain-guards clear /etc/cbrain/guards.json gf-1a2b3c --because wrong --wait 60
```

`wrong` is a false alarm and is counted as one; `settled` was true and is dealt with.
The question goes to the desk. PrivateVault puts its own sentence about the warning into
what gets signed, so the computer that asks cannot show the owner another one.

- `deploy/guards.example.json` shows the configuration. The key has PrivateVault's scope
  `guards:read`, and `key_name` is its name there.
- `end_warnings` in the company file says who may end one, at every firm. Without it, or
  without a rule for `guards.clear` in your own approval policy, nobody can.

## What an agent wants to remember

PrivateVault keeps an agent's memory, and some entries change only with a person's yes
([its guide](https://github.com/LOLA0786/privatevault-agent-dna/blob/master/docs/MEMORY.md)).
The page then shows both texts, made on the phone from what gets signed:

- all of the new text, with what is new in it marked;
- the old text, with what goes away struck out. Where it is long, the page leaves out what
  stands in the new text word for word, and says so.
- Yes works only after the end of the text was on the screen. No works at once.
- Many empty lines or blanks are put in words (`[199 empty lines]`). So are characters that
  nobody sees, and a Cyrillic or Greek letter inside a Latin word.

These sentences are in English in all three languages. Your own, under `channel.write` in the
wording, may use `{entry}` and `{agent}`. `channel.write` is also the name of a message from
one agent to another; a held one is shown like any other action.

The page cannot tell whether somebody has read what was on the screen, or whether a text is
true. [The agent's side](memory.md) puts these questions and writes after the yes.

## Set it up

```bash
uv sync --extra desk
cbrain-desk init    /etc/cbrain/desk.json
cbrain-desk serve   /etc/cbrain/desk.json     # keep it running, as a service
cbrain-desk invite  /etc/cbrain/desk.json owner@company.example "Mr Sharma"
#   open the link on the phone; it shows a number
cbrain-desk confirm /etc/cbrain/desk.json owner@company.example "4796 4813"
#   start PrivateVault with PV_APPROVER_TRUST_BUNDLE=<folder>/approvers.json
```

Start from `deploy/desk.example.json` and `deploy/wording.example.json`. Compare the
number in person or on a call to a number you know. Not over the chat that carried the
link.

- `root.key` in the desk's folder says who may approve. The desk does not need it to
  serve. Move it off the machine, and give it with `--root-key` when you add a phone.
- A phone needs an https address. Without `tls` in the configuration the desk listens on
  its own machine only, behind a proxy that has it.
- `wording` is what the person reads, in Hinglish, Hindi and English. `{minutes:duration}`
  and `{paise:rupees}` say numbers the way people do. Every parameter is listed under
  it, whether the words mention it or not.
- `notify` posts "a question waits" and the link to one address, such as a Telegram bot.
  It says nothing of the question.
- `approval_policy` is the file that PrivateVault has as `PV_APPROVAL_POLICY_FILE`. With
  it each person sees only what they may approve, and an action that needs two waits for
  the second. PrivateVault decides in the end. Without it one yes of anybody is enough.
- `stop` is the address of the vendor book and the token that can stop everything. With it
  "Sab roko" stands on the page; see `docs/payment-check.md`. Leave it out while the check
  only observes: the button would promise something that does not happen.
- `main` in the wording names the few values that stand on the screen at once. Everything
  that gets signed is one tap further.
- `cbrain-desk export` and `verify` are for the auditor; see `docs/payment-check.md`.
- A lost phone: `cbrain-desk remove`. The desk refuses it at once, PrivateVault after
  its next start.

The program that holds the gateway calls `run_approved(runtime, approvals)` every second
or so. An approval is good for five minutes. Where two have to sign, the first
signature is good until the question ends.

## Try it

`python tests/phone_demo.py` runs all of it on one computer, with a stand-in for the
accounts.

## Limits

- Tested in Chromium with a simulated fingerprint sensor
  (`tests/test_desk_browser.py`). Not yet on a real iPhone or Android phone. A phone
  whose passkeys lack `prf` is told that it will not work.
- **Whoever controls the desk's server controls the page.** They could change the text,
  or a page of theirs could keep the key the next time a finger is on the sensor. Run
  it on a machine of its own, away from the agents.
- What "the agent saw" is the agent's word. The page says so.
- One desk process. A restart ends the logins.
