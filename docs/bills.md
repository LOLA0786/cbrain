# The bill book

One bill is paid once, whichever agent or payment system asks. PrivateVault sees to that
([its guide](https://github.com/LOLA0786/privatevault-agent-dna/blob/master/docs/BILLS.md)),
and asks this book what a bill is: vendor, account, amount. The office writes the bills. An
agent cannot.

```text
office's list ──▶ cbrain-payments bills ──▶ the book ◀── PrivateVault ◀── an agent pays
                          │                    ▲
        looks like an earlier bill?            │ "these are two bills"
                          └──▶ phone ──▶ yes ──┴── cbrain-sidecar
```

**Not for real payments yet.** See the limits.

## The list

A CSV file in utf-8 with exactly these columns. `deploy/bills.example.csv` has made-up ones.

| Column | |
|---|---|
| `bill` | the bill's ID in your own books, always the same for the same bill. Letters, digits and `. _ : / -` |
| `vendor` | the name, as the books have it |
| `invoice` | the number on the vendor's paper |
| `date` | of the invoice, `31-12-2026` |
| `ifsc`, `account` | where the money goes |
| `to_pay` | in rupees, after TDS |
| `whole` | for an instalment only: what the whole invoice comes to, after TDS |
| `closed` | why it is not to be paid any more, such as `paid by cheque 004821` |

```bash
cbrain-payments bills /etc/cbrain/payments.json bills.csv --wait 30
cbrain-payments bills /etc/cbrain/payments.json                       # what waits now
```

It ends with 0 when no bill waits, 1 when one does, and 2 when the file was not taken. A file
is taken whole or not at all, and every bad line is named. What is not in the file stays as
it is, so a list of what is new will do.

- **An ID that is there already is a correction.** The bill gets a new version. PrivateVault
  gives no permit for the old one, and a bill that was paid stays paid.
- **`closed` ends a bill.** It is never paid from then on, and it still counts when the same
  invoice comes again.

## The same invoice twice

Each new or corrected bill is compared with every bill of that vendor, and with every bill
that goes to the same account number under another name. Capitals, spaces, signs and zeros at
the start of a number do not count: `INV-4821`, `inv 04821` and `INV/48-21` are one.

It does not matter which of the owner's companies has it in its books. If exports has entered
what steel has already, the phone shows it with "in the books of steel".

If the number is the same, the later bill cannot be paid until somebody has signed on the
phone that they are two. The phone shows both, in the book's words. The book takes the
signature for exactly those words, so the computer in the office cannot show the owner
another bill. Who is asked goes by the amount, as for a new account.

After a no the bill keeps waiting. Close it in the next list. An invoice that was entered at the
wrong company is closed there and entered at the right one. That one waits as well, because the
book does not know whether the first was paid by cheque.

The same amount to the same account within 30 days, with another number, is only pointed out.

## Instalments

Each is a bill of its own with the same `invoice` and the same `whole`. The book takes no
list in which they come to more than `whole`. To correct the invoice's amount, put all of its
instalments into one list.

An invoice is to one company. If two companies pay parts of the same one, the later part waits
for a signature, and nobody adds the two up.

## What may have been paid

The book does not see payments. So when it has once told PrivateVault that a bill may be
paid, that version counts for good: the same invoice under another ID waits, and an
instalment counts with the most that it was. A typing mistake that is corrected before
anybody has asked costs no question.

## Files for net banking

If the bank's layout says which column has the bill (`"bill": "Remarks"` in `fields`, see
[payment-check.md](payment-check.md#a-banks-layout)), `cbrain-payments check` takes the bill
of every payment at PrivateVault before the file is ready:

- the payment has to be its bill exactly: account and amount;
- what an agent has paid does not go by file, and what goes by file no agent can pay;
- a bill goes with one file. The same file again is the same file.

If one payment cannot go, the file is not ready. A bill that was taken already goes with the
next file. 500 bills took 17 seconds on a small computer.

A line without a bill, such as a salary, does not fit that layout. Keep it in a file with a
layout of its own.

## When it was not paid

A file was never uploaded, the bank sent a payment back, or gave an agent no clear answer:

```bash
cbrain-payments not-paid /etc/cbrain/payments.json today.csv --wait 30
cbrain-payments not-paid /etc/cbrain/payments.json --bill AP-2026-0412 --wait 30
```

Somebody signs on the phone that it is certain. Who is asked goes by the amount. The file is
taken out of the ready folder before that. After the yes, the sidecar signs that nothing was
paid, `pv bills ask` brings that to PrivateVault, and the bill can be paid. What an agent has
paid, and the bank has said yes to, cannot be signed away.

## Set it up

1. **One book is for the companies of one owner.** The office and whoever signs for one company
   then read one line about a bill of another. Different owners need books of their own.
2. The vendor book's server keeps the bills too, in the same database. Two more tokens for it:
   `VENDOR_BOOK_BILLS_TOKEN` for the office, which writes bills, and
   `VENDOR_BOOK_ASK_BILLS_TOKEN` for PrivateVault, which asks. Neither opens anything else.
3. `bills` in `deploy/payments.example.json` names the first one.
4. The sidecar may call `POST /v1/two-bills`, `POST /v1/by-file` and `POST /v1/not-paid` at
   `vendor-book`, beside `/v1/accounts` and `/v1/restart`.
5. `"files_pay_bills": true` in the company file, if files pay them. Then
   `cbrain-payments company` once more, and restart PrivateVault and the desk. There are two
   new questions, `payments.two_bills` and `payments.not_paid`, with the steps and people that
   you have. For files, add `payments.by_file.FIRM` to `PV_BASELINE_CAPABILITIES`. Leave it
   out of the payment guard: the book counts those payments when the file passes.
6. In PrivateVault (0.8.0 or later), the operation that pays says which field has the bill,
   and `PV_BILL_BOOK_FILE` where to ask:

```json
"names": {"IFSC": ["ifsc"]},
"bill": "reference_id"
```

```json
{"spec": "pv-bill-book/0.1",
 "asks": {"url": "https://vendor-book:8460/v1/bills",
          "token_file": "/run/secrets/ask-bills-token", "ca_file": "/etc/pv/book-ca.pem"}}
```

7. The sidecar needs [its part about bills](run-the-sidecar.md#bills). Without it a bill whose
   payment failed stays taken for good, and `not-paid` does nothing.

From then on every permit of that PrivateVault names its bill, or that it has none. The
gateway here does that by itself.

"Sab roko" stops the bills as well: while it holds, the book says of each one that it cannot
be paid.

## Limits

- Nothing here asks the bank. That a file was paid, or was not, is what a person says.
- **Whoever signs `not-paid` for something that was paid has it paid twice.** Look at the
  bank's statement first.
- A copy of a ready file that somebody has kept can still be uploaded after that.
- Only files whose layout names the bill are looked at. The same bill in a file of another
  layout, or typed into the bank's website, is not seen.
- When a check breaks off in the middle, one bill can stay taken for some five minutes.
- Every bill that went by file stays on the list that `pv bills ask` goes through: nobody
  tells it that the bank has paid. It asks about 300 a second.
- The book does not look whether the owner knows the account of a bill. The office is told,
  and the payment guard ([payment-check.md](payment-check.md#payments-by-an-api)) holds such a
  payment. Turn it on.
- An invented bill to a vendor that the owner knows is paid. Comparing order, delivery and
  invoice is another control.
- A vendor who sends the same invoice with a wholly different number is not found. If the
  amount is the same too, it is pointed out.
- Companies with separate books are not compared, also when they have one owner.
- Whoever writes the bills may also be somebody who can sign. Give the roles accordingly.
- A book that is started from a backup has forgotten the bills of the time since, and what
  it told about them. Put those lists in again before anything is paid.
- PrivateVault knows a bill by its ID alone. Two firms in one book need IDs that differ, such
  as `steel/AP-0412`, and the book takes no others.
- No list from a real Tally or another program has been read yet. The one above has to be made
  from it.
