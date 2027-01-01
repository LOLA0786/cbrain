# Look back: a year of vendor payments

`look-back/look-back.html` is one file. Open it in Chrome or Edge: no install, no login,
no server. It reads a list of past payments on this computer. It moves no money and stops
none; [the payment check](payment-check.md) is for tomorrow's payments.

So far it reads the lists and says what it could not read. The findings come next.

## Nothing leaves the computer

The page forbids itself the network: no request, picture, form or socket gets out, and only
its own script runs. One way stays open in every browser: a page may send its reader to
another address. This one has no line for that, and a test keeps it so. Switching the
internet off settles it, and the page works without.

## The lists

| | Needed | Useful |
|---|---|---|
| Payments | day, vendor, amount, and the account or the invoice number | both of these, bank reference, status, full amount of the invoice |
| Bank statement | day, text, money in (or an amount with Dr/Cr) | bank reference |
| Vendor list | vendor, account | |

`.xlsx` and `.csv`, several at once. The names of the columns suggest what they are, and a
person says yes. Old `.xls` files, PDFs and files with a password are refused.

**Ask for the bank statement**, or for a list with the status. A payment that the bank
sent back and that was made again looks as if it was paid twice.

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

## Limits

No real company's list has been read yet. Tested with Excel files from LibreOffice and from
two libraries that write them, not yet from Excel itself, and in Chromium, on which Chrome
and Edge are built. Other browsers are not tested.
