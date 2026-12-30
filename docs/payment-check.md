# The payment check

Is the money going to an account that the owner knows? `cbrain-payments` looks at a
payment file before it is uploaded to net banking, and at the vendors in Tally. An
account that is not in the vendor book stops the file, and the owner is asked on the
phone. Their yes puts the account into the book. A guess never does.

```text
payment file ─┐                       ┌─ known ──▶ ready folder ──▶ a person uploads it
              ├─▶ cbrain-payments ────┤
Tally ────────┘         ▲             └─ not known ──▶ owner's phone ──▶ yes
                        │ reads                                           │
                   vendor book ◀── cbrain-sidecar ◀── PrivateVault ◀──────┘
```

Banks credit by account number and do not look at the name. So the check does the same:
a known account passes, whatever name stands beside it (and is pointed out if that name
is another vendor's). Every other account stops.

## A bank's layout

Every bank has a file of its own. Each one is written down once, column by column:

```bash
cbrain-payments layout the-banks-template.csv      # the columns, with nothing guessed
```

Fill in `fields` from the bank's own guide, and put the result into the file that
`layouts` names. `deploy/bank-layouts.example.json` shows the form and belongs to no real
bank.

- Every column stands once: in `fields`, in `fixed` (the one value it may have) or in
  `unused`. Think before you write `unused`. If the bank pays by a beneficiary code and
  not by the account number, this check does not fit that file.
- `bill` in `fields` names the column with the bill's ID. Then the file pays
  [bills](bills.md#files-for-net-banking), each once. Leave out `reference` if it is the same
  column.
- A file is read only if its header is exactly the one written down. No header: name the
  layout with `--layout`.
- Quotes are refused unless `quotes` says that the bank reads them.
- `5.01E+13`, letters in an account number, an IFSC of another form, a date of another
  form, hidden characters: the whole file is refused, and every bad line is named.
- Excel files are not read, only text files. Files with control lines at the start or
  the end (`H`, `T`) are not either.

## The company, its people, and how much each may approve

One file says it all: `deploy/company.example.json`. Firms with their plants, people with
their roles at each firm, and steps:

```json
{ "up_to_rupees": 500000,  "approvals": 1, "roles": ["accounts-head", "cfo", "promoter"] },
{ "up_to_rupees": 5000000, "approvals": 1, "roles": ["cfo", "promoter"] },
{ "up_to_rupees": 1000000000, "approvals": 2, "roles": ["cfo", "promoter"], "require": { "promoter": 1 } }
```

`cbrain-payments company company.json OUT` turns it into PrivateVault's own files, and
refuses a step that nobody in the company could sign. PrivateVault enforces the steps,
not this program: each firm and step is an action of its own, with the firm and the upper
amount in what gets signed. A check that was taken over and asks for more than the step
allows is stopped before anybody is asked.

- A yes is for one account of one vendor at one firm, up to a step's amount **in 30
  days**. What is above that goes to the people of the step above.
- Small pieces count as the whole. All payments to an account are added up, in one file,
  in several files and from all plants of the firm. The vendor book keeps that count, not
  the computer that checks, and looks at it once more before a file is ready.
- Who is asked goes by everything in the file that needs a yes. Twelve new accounts with
  4.4 lakh each are 52.8 lakh, and go to the people for that. Each yes is still for the
  one account and its own amount.
- A question stays with the people who have it, and so does their no, when the file gets
  smaller afterwards.
- Where two must sign, both sign the same paper. One no ends it.
- The accounts of the first list hold for any amount.
- Each phone shows only what its owner may approve.

## The first weeks: only looking

With `"mode": "observe"` nothing is stopped and nothing goes to the ready folder. The
check says what it would have stopped, the people are asked as usual, and
`cbrain-payments report CONFIG --days 7` counts:

```text
  accounts asked about     5
    they said: right       4   <- disturbed for nothing
    they said: NO          1
```

When that number is one the company can live with, set the mode to `"stop"`.

## Stop everything

"Sab roko" stands at the top of the phone page. One person who may approve is enough,
with one fingerprint and without opening the desk first. From then on, for all firms:

- no file passes, and what lies in the ready folder is put aside in `ready/stopped`;
- no account is added, and every open question ends, and every yes that was not carried
  out yet;
- the vendor book holds the stop. Neither the desk nor the check can end it.

If the book does not answer, the phone says that it is not certain yet, and the desk goes
on telling it. If the phones do not work, `cbrain-vendor-book stop CONFIG "Your Name"` on
the book's machine does the same.

Then find out what happened. A wrong account is taken out with `cbrain-vendor-book forget
CONFIG FIRM IFSC ACCOUNT`.

`cbrain-payments restart CONFIG` puts the question whether to go on. `restart` in the
company file says who signs it: two people is what we advise. Their role has to be theirs
at every firm. The yes is for this stop: if somebody stops everything again meanwhile, it
counts for nothing. The files in `ready/stopped` have to be checked again.

**It does not stop what has reached the bank**, or what somebody types into the bank's
website. Phone the bank, and 1930. With the mode "observe" it stops nothing either.

## Payments by an API

An agent that pays through an API writes no file, so the check never sees the payment.
PrivateVault asks the vendor book about each one, before it decides and again before it
gives the permit:

| The book says | |
|---|---|
| `ACCOUNT_NOT_KNOWN` | nobody at this firm has accepted this account and IFSC |
| `LIMIT_PASSED` | with this payment, more than was signed for goes there in 30 days |
| `EVERYTHING_STOPPED` | somebody has pressed the button that stops everything |

Files and API payments share one count. A payment that PrivateVault does not allow is
taken out of it again. If the book does not answer, the payment is held.

In PrivateVault (0.8.0 or later), the operation names the account, and the guards file
says what each answer does ([its guide](https://github.com/LOLA0786/privatevault-agent-dna/blob/master/docs/GUARDS.md)):

```json
"names": {"bank account": ["account_number"], "IFSC": ["ifsc"]}
```

```json
{"id": "payment-guard", "mode": "observe", "covers": ["bank-transfer"],
 "asks": {"url": "https://vendor-book:8460/v1/firms/FIRM/payments",
          "token_file": "/run/secrets/book-ask-token", "ca_file": "/etc/pv/book-ca.pem"},
 "codes": {
   "ACCOUNT_NOT_KNOWN": {"about": "bank account", "then": "hold",
     "says": "The owner has not accepted this account."},
   "LIMIT_PASSED": {"about": "bank account", "then": "hold",
     "says": "This is more than was signed for this account in 30 days."},
   "EVERYTHING_STOPPED": {"about": "bank account", "then": "stop",
     "says": "All payments are stopped."}}}
```

`VENDOR_BOOK_ASK_TOKEN` opens this and nothing else: with it nobody can list the vendors.

Which bill such a payment pays, and that it is paid once, is for
[the bill book](bills.md).

## Accounts that come by mail

[The mail guard](mail-guard.md) reads the vendors' mailbox, and whoever approves a new
account then reads that it came by mail.

## For the auditor

```bash
cbrain-desk export /etc/cbrain/desk.json december --from 2026-12-01 --to 2026-12-31
cbrain-desk verify december          # on any computer
```

`register.csv` says who answered what, for which account and amount, when, on which
phone, and what came of it, and who stopped everything when. `papers.json` holds the signed originals. `verify` checks
each signature, that it covers the text the person saw, and that the register says the
same. It prints the fingerprint of the root key; compare it with the one written down when
the desk began. What the phone says about itself ("iPhone, Safari") is its own word; its
key is proven.

## Set it up

1. The vendor book, on a machine that the office does not work on
   (`deploy/vendor-book.example.json`). Two tokens: with one the check reads, and reports
   the files that pass. Only the sidecar has the other, which adds accounts. The desk may
   have a third, `VENDOR_BOOK_STOP_TOKEN`: with it the phones can stop everything. For
   PrivateVault there is a fourth, `VENDOR_BOOK_ASK_TOKEN`: with it, it asks about
   payments by an API. The two for [bills](bills.md) may be left out.
2. The first entries, firm by firm, from Tally or typed:
   `cbrain-payments tally CONFIG --save list.csv`. **A person looks through this list.**
   What is wrong in it is "known" from then on. Then
   `cbrain-vendor-book learn CONFIG FIRM list.csv`, once.
3. The sidecar gets the book as a target: destination `vendor-book`, operations
   `POST /v1/accounts` and `POST /v1/restart`, and the token that writes.
4. `cbrain-payments company company.json /etc/cbrain/privatevault`, and PrivateVault in
   its secure profile with `PV_APPROVAL_POLICY_FILE`, `PV_OPERATIONS_FILE`,
   `PV_GRANTS_FILE` and `PV_POLICY_FILE` pointing there. After a change of the company
   file: again, and restart PrivateVault and the desk.
5. `deploy/gateway.example.json`, `deploy/payments.example.json` (one for each firm and
   plant) and the desk (`docs/approval-desk.md`) with `approval_policy`, `stop` and
   `deploy/wording.example.json`.

```bash
cbrain-payments check  /etc/cbrain/payments.json today.csv --wait 30
cbrain-payments tally  /etc/cbrain/payments.json          # every morning, say
cbrain-payments run    /etc/cbrain/payments.json          # as a service: also puts
                                                          # ready files aside
```

`check` and `tally` end with 0 if every account is known, 1 if something stops, 2 if it
could not be checked.

## Limits

- **It cannot stop somebody who types a payment into the bank's website**, or uploads a
  file from outside the ready folder. That is a rule for the office.
- Whoever controls the computer of the check can put any file into the ready folder.
  They cannot add an account to the book without the people who have to sign.
- **No real bank's file and no real Tally has been read yet.** The layout in the example
  is made up, and the names of Tally's fields are from memory.
  `cbrain-payments tally-fields` shows the ones a real Tally sends, without values.
- Pieces with a new account each, in files of their own, are weighed file by file. Each
  is a question of its own, and a small one goes to a small step. There is no limit yet
  for all new accounts of a firm together.
- A ready file that is uploaded to the bank twice is counted once.
- A file that passed and was never uploaded counts all the same. If it pays bills,
  `cbrain-payments not-paid` takes it out of the count.
- The plant is written down and does not decide who approves. The firm does.
- Who made the file is written down by their computer login (`checked_by`). That the
  maker does not approve it as well is not enforced: give the roles accordingly.
- Zoho Books, RazorpayX and SAP Business One are not here yet.
- An API payment that names a number of the payment company (a fund account ID) instead of
  the bank account is not known to the book, and is held each time.
- A payment by an API that was allowed and then never made counts all the same.
- An account that a vendor has given up stays known until somebody takes it out with
  `cbrain-vendor-book forget`.
- The time of a stop in the register is the desk's word. That this phone ordered it is
  proven.

`python tests/payments_demo.py FOLDER` runs all of it on one computer, with a file to
change by hand.
