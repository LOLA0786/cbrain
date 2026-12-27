# The mail guard

"Our bank has changed, please pay to this account from now on." `cbrain-mail-guard` reads
the mailbox for vendors' mail, finds the bank accounts in it, and reports to PrivateVault
the ones that are not in the vendor book. When somebody is then asked to approve such an
account, they read on the phone that it came by mail.

```text
mailbox ──▶ cbrain-mail-guard ──▶ PrivateVault ──▶ owner's phone: "This account came
              ▲       (read-only)  (holds or stops)  by mail. It was not in the vendor book."
              └── vendor book
```

| It reports | When | PrivateVault |
|---|---|---|
| `ACCOUNT_CAME_BY_MAIL` | an account number in a mail is not in the vendor book, whoever sent it | holds, and the person who approves reads it |
| `SENDER_NOT_THE_VENDOR` | also: the mail pretends to be from a vendor and is not | stops. Nobody is asked until a person ends the warning (`cbrain-guards`, see [the approval desk](approval-desk.md)) |

It uses no model. It cannot approve, pay or stop anything itself: its key can report and do
nothing else. No word of a mail reaches the phone or PrivateVault. The sentences are the
operator's, and its own output has the last four digits of an account only.

## Who is the vendor

`vendor_senders` lists the vendors' addresses, or a domain that is only theirs
(`deploy/vendor-senders.example.json`). A mail pretends when

- it shows a vendor's name with another address,
- its address looks like a vendor's: a letter more, less or changed, `rn` for `m`, a letter
  of another alphabet, another ending, `vendor-pay.example`,
- it has a vendor's address, and your own mail server has written into it that the check
  failed (`dmarc=fail`, or `spf=fail` without a good signature).

For the last one, `writes_checks_as` is the name your mail server uses. Look at the source of
any mail you have received: it is the first word after `Authentication-Results:`. Only the
topmost check counts, since a sender can write others below it. A server that puts no name
there cannot be used for this yet; leave the setting out.

`cbrain-mail-guard senders CONFIG` lists who writes to the mailbox. Pick the vendors from it.
**Add your own company with its domain**: colleagues forward vendors' mails, and some groups
put the vendor's name before their own address.

**A mail from the vendor's own mailbox, taken over by somebody, passes all of this.** It is
reported as `ACCOUNT_CAME_BY_MAIL` like any other. Phone the vendor on the number you already
have.

## Set it up

1. A mailbox for vendors' mail, with a password of its own for this program. **Never one that
   receives one-time codes or links that set a new password.** Who can read those can become
   anybody. The guard opens the folder read-only and marks nothing as read.
2. `"mail_guard": "observe"` in the company file. `cbrain-payments company` then writes a
   `guards.json`; PrivateVault reads it as `PV_GUARDS_FILE`. If you have a guards file
   already, put this entry into it, and add your operations for payments by an API to
   `covers`.
3. A key in PrivateVault with the name `mail-guard` and the scope `guards:report`.
4. `deploy/mail-guard.example.json`, then

```bash
uv sync --extra mail
cbrain-mail-guard try  /etc/cbrain/mail-guard.json saved.eml   # reports nothing
cbrain-mail-guard once /etc/cbrain/mail-guard.json
cbrain-mail-guard run  /etc/cbrain/mail-guard.json             # as a service
cbrain-guards show     /etc/cbrain/guards.json                 # what it has found
```

While it observes, PrivateVault only counts, and nobody sees a warning. `cbrain-guards show` says how many payments and
questions met a warning, and how many warnings a person called wrong. When that is a number
the company can live with, set `"mail_guard": "enforce"`, run `company` again and restart
PrivateVault.

**When it cannot look, it does not say that it has.** The mailbox, the vendor book or
PrivateVault does not answer: it reports nothing, and after 15 minutes PrivateVault holds
what the guard covers. The next look begins where the last report ended.

## Try it

`python tests/mail_demo.py FOLDER` runs all of it on one computer, with made-up mails as
files that you can change, and your own fingerprint.

## Limits

- It reads text, web pages in mails, PDFs with text, and mails inside mails. Not pictures,
  scanned pages, Word or Excel files, links, WhatsApp or the telephone. It prints which kinds
  it has not looked into. The payment check still stops such an account; only the warning is
  missing.
- It takes a number for an account when it stands near an IFSC or a word such as "a/c",
  "account" or "bank". A number that was none costs nothing: nobody is asked to pay to it.
- Whoever knows the mailbox's address can send many mails with many numbers. Above 1,000 open
  warnings PrivateVault holds everything the guard covers. That can delay payments, and lets
  none through.
- The accounts in the vendor book are never reported, so a mail cannot hold the vendors that
  are paid today.
- The mail server must speak IMAP with TLS and take a user and a password. A server that takes
  only OAuth cannot be read yet. Tested with Dovecot; not yet with a company's real mailbox.
- Its token for the vendor book reads the vendors' accounts, and could count payments that
  never were. That asks people more often, and lets nothing through.
