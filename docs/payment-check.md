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
- A file is read only if its header is exactly the one written down. No header: name the
  layout with `--layout`.
- Quotes are refused unless `quotes` says that the bank reads them.
- `5.01E+13`, letters in an account number, an IFSC of another form, a date of another
  form, hidden characters: the whole file is refused, and every bad line is named.
- Excel files are not read, only text files. Files with control lines at the start or
  the end (`H`, `T`) are not either.

## Set it up

1. The vendor book, on a machine that the office does not work on
   (`deploy/vendor-book.example.json`). Two tokens: the check reads with one, only the
   sidecar has the one that writes.
2. The first entries, from Tally or typed: `cbrain-payments tally CONFIG --save list.csv`.
   **A person looks through this list.** What is wrong in it is "known" from then on.
   Then `cbrain-vendor-book learn CONFIG list.csv`, once.
3. The sidecar gets the book as a target: destination `vendor-book`, operation
   `POST /v1/accounts`, and the token that writes.
4. PrivateVault: grants for `payments.vendor.accept_account` and
   `payments.vendor.accept_vendor`, both with the policy `require_approval`.
5. `deploy/gateway.example.json`, `deploy/payments.example.json` and the desk
   (`docs/approval-desk.md`) with `deploy/wording.example.json`.

```bash
cbrain-payments check /etc/cbrain/payments.json today.csv --wait 30
cbrain-payments tally /etc/cbrain/payments.json          # every morning, say
cbrain-payments run   /etc/cbrain/payments.json          # as a service
```

`check` and `tally` end with 0 if every account is known, 1 if something stops, 2 if it
could not be checked.

## Limits

- **It cannot stop somebody who types a payment into the bank's website**, or uploads a
  file from outside the ready folder. That is a rule for the office.
- Whoever controls the computer of the check can put any file into the ready folder.
  They cannot add an account to the book without the owner's finger.
- **No real bank's file and no real Tally has been read yet.** The layout in the example
  is made up, and the names of Tally's fields are from memory.
  `cbrain-payments tally-fields` shows the ones a real Tally sends, without values.
- Zoho Books and RazorpayX are not here yet.
- An account that a vendor has given up stays known. There is no way to retire it yet.

`python tests/payments_demo.py FOLDER` runs all of it on one computer, with a file to
change by hand.
