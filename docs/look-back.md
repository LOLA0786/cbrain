# Look back: a year of vendor payments

`look-back/look-back.html` is one file. Open it in Chrome or Edge: no install, no login,
no server. It reads the payments of last year on this computer and lists what somebody
should look at again. It moves no money and stops none; [the payment
check](payment-check.md) is for tomorrow's payments.

Try it with the lists in `look-back/sample`. The company in them is made up.

## Nothing leaves the computer

The page forbids itself the network: no request, picture, form or socket gets out, and only
its own script runs. One way stays open in every browser: a page may send its reader to
another address. This one has no line for that, and a test keeps it so. Switching the
internet off settles it, and the page works without.

The report and the sheet show the last four digits of an account.

## The lists

| | Needed | Useful |
|---|---|---|
| Payments | day, vendor, amount, account or invoice number | both of these, bank reference, status, full invoice amount |
| Bank statement | day, text, money in (or an amount with Dr/Cr) | bank reference |
| Vendor list | vendor, account | |

`.xlsx` and `.csv`, several at once. The names of the columns suggest what they are, and a
person says yes. Old `.xls` files, PDFs and files with a password are refused.

**Ask for the bank statement**, or for a list with the status. A payment that the bank
sent back and that was made again looks as if it was paid twice.

## What it looks for

Look at these first:

- **One invoice paid twice.** The same vendor or the same account, the same number compared
  as [the bill book](bills.md) does it (`INV-0042` is `inv/42`), and the same amount. Or up
  to a tenth less within 120 days: once in full, and once after tax was held back.
- **One strange account.** One or two payments went to another account, and before and
  after them the money went to the usual one.
- **Cut into pieces.** On one day to one vendor, each within the approval limit, two of
  them less than a tenth under it. You type the limit; more than one with `;` between.

These are often in order:

- **The account changed**, or two are in use side by side.
- **One account, two vendor names.**
- **The same amount again within 30 days**, and one of the two names no invoice. Not if the
  vendor gets that amount more than three times.
- **Not as in the vendor list**, if there is one.

What a list says nothing about is "not looked at", and not 0. With several companies of
one owner, give each list its company's name: the invoices and accounts are compared over
all of them.

What was left out is named at the end of the report: instalments, a text like `RENT 25-26`
that stands at more than three equal payments, and a name with more than six accounts, like
"Salary".

Every finding has its lines, a question, and a place for the answer. Print the report or
save it as a PDF. The answers are kept nowhere else.

## What came back

- A status that a person ticked.
- A line with a minus, or a `Cr` among payments: it takes back the vendor's last payment of
  that amount.
- Money in on the statement: if it names the payment's bank reference, or if its text says
  that it is a return (`RTN`, `REVERSAL`, …), comes within 10 days, and names the vendor or
  fits one vendor only. Any other money of the same amount is only pointed out.

A statement speaks for its own days and its own account. If the company pays from three
accounts, it takes three statements.

## What is not guessed

Each of these is named with its file and line, and more than one line in twenty ends it:

- An account number that Excel has cut: `5.01E+13`, or more than 15 digits as a number.
- A day like 03/04/2025, until the list or a person says which of the two it is.
- `1.250,50`, `5 lakh`, `#N/A` as an amount.
- A number in the column of days that has no date format.

A list in which Excel has swapped day and month is refused. That happens when a CSV with
25/04/2025 is opened with American settings.

## How the rules behave

20 made-up years of about 8,600 payments (`tests/look_back_year.py`), with rent, weekly
labour, instalments and payments that the bank sent back, and with planted mistakes. Findings
in a year, on average:

| | Findings | With a planted mistake |
|---|---|---|
| One invoice paid twice | 16.0 | 16.0 |
| The same, and nobody says what came back | 108.6 | 16.0 |
| One strange account | 3.7 | 3.7 |
| Cut into pieces | 4.4 | 4.0 |
| The account changed | 10.9 | 0.4 |
| One account, two names | 4.0 | 1.0 |
| The same amount again | 10.7 | 3.7 |
| For comparison: any same amount to a vendor within 30 days | 1,206.3 | 20.7 |

This says how the rules behave. It does not say how often it happens in a real company.

## Limits

- **No real company's list has been read yet.** Tested with Excel files from LibreOffice
  and from two libraries that write them, not yet from Excel itself, and in Chromium, on
  which Chrome and Edge are built. Other browsers are not tested.
- It is a list of questions. It is not an audit and not a certificate, and it calls nothing
  fraud.
- It sees what the list has. A vendor who was paid once, on a wrong account, never before
  and never after, looks like any other.
- Two equal halves of one invoice look like two payments of it, unless the list has the
  full amount. The report asks.
- A payment for several invoices is compared as it stands: `INV-1, INV-2` is one text.
- It does not know who approved a payment.
- One bank account is one number. The IFSC is not looked at.
