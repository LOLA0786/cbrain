# CBrain public claims matrix

Every public sentence about enforcement must cite a pinned test and an
evidence level. Competitors invent “exactly-once”; we refuse to claim it.

Evidence levels:

| Level | Meaning |
|-------|---------|
| `unit` | In-process pytest, no external network authority |
| `real-server` | Pinned PrivateVault server via TestClient |
| `independent-process` | Separate process / mTLS sidecar path |
| `ci-isolation` | Compose network probe (`CBRAIN_ISOLATION=1`) |
| `live` | Real provider/DB with explicit live gate |
| `reference-target` | Clearly labeled simulator / stub, not ERP |

| Claim | Evidence | Pin |
|-------|----------|-----|
| PrivateVault alone authorizes production dispatch | `real-server` | `tests/test_privatevault_http_contract.py` |
| First-mint action≠wire body cannot authorize | `real-server` | `tests/test_privatevault_http_contract.py::test_first_mint_refuses_action_wire_mismatch_via_direct_http` |
| Caller-selected trust bundle cannot reach target | `unit` | `tests/test_independent_sidecar.py::test_forged_request_trust_bundle_never_reaches_credentials_or_target` |
| Worker without target credentials cannot write | `unit` | `tests/test_isolation_boundary.py::test_worker_without_credentials_cannot_authorize_write` |
| Network isolation worker↛write is proven in CI | `ci-isolation` | `deploy/isolation/probe.sh` + `tests/test_isolation_boundary.py::test_compose_network_isolation_probe_passed` |
| REVIEW lease expiry ≠ “write never happened” | `unit` | `tests/test_durable_review.py::test_lease_expiry_returns_parked_and_is_not_proof_of_non_execution` |
| Competing workers cannot both hold a REVIEW lease | `unit` | `tests/test_durable_review.py::test_competing_workers_cannot_both_hold_lease` |
| Wrong-role approval cannot consume | `unit` | `tests/test_durable_review.py::test_wrong_role_approval_refused_and_consume_once` |
| HTTP 202 is pending acceptance, not completion | `reference-target` | `tests/test_governed_po_idempotency.py::test_http_202_is_pending_acceptance_not_confirmed` |
| Uncertain PO create reconciles by business key; no blind resubmit | `reference-target` | `tests/test_governed_po_idempotency.py` |
| Unapproved REVIEW never mints or executes | `real-server` | `tests/test_privatevault_http_contract.py::test_unapproved_review_cannot_mint_and_never_calls_authorize` |
| An action that needs a person runs only with their signed approval of exactly its arguments, and at most once | `real-server` | `tests/test_owner_approval.py` |
| A payment file is ready only if its layout is known exactly and every account in it is in the vendor book | `independent-process` | `tests/test_payments_process.py`, `tests/test_payments.py` |
| Who may approve how much, and at which firm, is enforced by PrivateVault: a payment check that was taken over cannot stretch a small yes | `independent-process` | `tests/test_payments_process.py::test_a_check_that_was_taken_over_cannot_stretch_a_small_yes`, `tests/test_payments_process.py::test_a_large_payment_takes_two` |
| A limit holds for everything that goes to an account in 30 days: small pieces, several files and two plants at once do not get past it, in files that go through the check | `independent-process` | `tests/test_payments_process.py::test_one_small_yes_is_not_one_for_110_payments`, `tests/test_payments_process.py::test_pieces_in_several_files_count_together`, `tests/test_payments_process.py::test_when_two_plants_check_at_once_the_book_decides`, `tests/test_payments.py::test_many_files_at_once_do_not_get_past_the_limit` |
| One person stops everything on the phone; two signatures that PrivateVault checks start it again, and neither the desk nor the check can | `independent-process` (Chromium, simulated sensor) | `tests/test_payments_browser.py::test_one_finger_stops_and_two_phones_start_again`, `tests/test_payments_process.py::test_nobody_starts_it_again_without_the_two`, `tests/test_payments_process.py::test_a_stop_in_the_middle_of_a_check` |
| An approved action that its target refused is not called done | `independent-process` | `tests/test_payments_process.py::test_what_the_book_refused_is_not_called_done` |
| The auditor's folder proves who approved which account, when and with which phone's key, without a server | `independent-process` | `tests/test_payments_process.py::test_papers_that_were_changed_do_not_hold` |
| Only the owner's signed yes adds an account to the vendor book after the first list; the check itself cannot | `independent-process` | `tests/test_payments_process.py::test_the_check_cannot_write_into_the_book` |
| An agent pays a bill of the bill book exactly and once, and cannot write one | `independent-process` | `tests/test_bills_process.py::test_a_bill_is_paid_exactly_and_once`, `tests/test_bills_process.py::test_nobody_but_the_office_writes_a_bill` |
| One invoice that stands in the bill book twice, in another spelling or under another name with the same account, is paid a second time only after a person has signed for exactly those two bills | `independent-process` | `tests/test_bills_process.py::test_one_invoice_in_the_books_twice_waits_for_the_owner`, `tests/test_bills_process.py::test_an_office_that_was_taken_over_cannot_hide_what_it_looks_like`, `tests/test_bills.py::test_no_way_through_pays_one_invoice_twice` |
| One invoice that two companies of one owner have in the same bill book is paid by the second one only after a person has signed for exactly those two bills | `independent-process` | `tests/test_bills_process.py::test_one_invoice_in_two_companies_of_one_owner_waits`, `tests/test_bills.py::test_one_invoice_in_two_companies_waits`, `tests/test_bills.py::test_instalments_in_two_companies_do_not_count_as_one_invoice` |
| The instalments of an invoice in the bill book never come to more than the invoice, also after corrections | `independent-process` | `tests/test_bills_process.py::test_two_instalments_and_a_third_that_is_too_much`, `tests/test_bills.py::test_a_part_that_may_be_paid_counts_with_the_most_it_was` |
| The sidecar lets each bill through once over all its targets, also when PrivateVault was started from an old backup. Only its signed word that nothing was paid frees a bill, and it never signs that when the target's answer was not clear | `independent-process` | `tests/test_sidecar_receiver.py::test_a_privatevault_from_yesterdays_backup_pays_no_bill_twice`, `tests/test_sidecar_receiver.py::test_what_the_bank_refused_can_be_paid_again`, `tests/test_sidecar_receiver.py::test_when_nobody_knows_the_bill_stays_taken` |
| A bill is paid by one file for net banking or by one payment of an agent, never both, when the bank's layout names the bill | `independent-process` | `tests/test_files_with_bills.py::test_what_goes_by_file_is_not_paid_by_an_agent`, `tests/test_files_with_bills.py::test_what_an_agent_has_paid_does_not_go_by_file`, `tests/test_files_with_bills.py::test_an_agent_and_a_file_at_the_same_moment` |
| A bill that went out can be paid again only after a person has signed that exactly this was not paid, and never when the bank had said yes to an agent | `independent-process` | `tests/test_files_with_bills.py::test_a_file_that_was_never_uploaded_gives_its_bills_back`, `tests/test_files_with_bills.py::test_an_office_that_was_taken_over_frees_nothing_with_a_lie`, `tests/test_files_with_bills.py::test_what_an_agent_has_paid_cannot_be_signed_away` |
| The look-back page sends nothing: a server that listens hears nothing when the page is made to try, and the page has no line that leads to another address | `unit` (Chromium) | `tests/test_look_back_reading.py::test_nothing_reaches_a_server_that_listens`, `tests/test_look_back_reading.py::test_the_page_never_leads_elsewhere_and_makes_no_page_of_a_cell` |
| In a list that it can read, the look-back page finds one invoice paid twice with the same amount: in another spelling, under another name with the same account, and in two companies of one owner. What it cannot read it names with its line | `unit` (Chromium) | `tests/test_look_back_findings.py`, `tests/test_look_back_reading.py::test_what_cannot_be_read_is_named_with_its_line` |
| We do **not** claim that the look-back page finds every wrong payment, or that its report is an audit. No real company's list has been read | — | Explicit non-claim; `docs/look-back.md` |
| The owner approves on a phone with a fingerprint; the server has no key that could approve, and the phone refuses a paper that differs from what it showed | `independent-process` (Chromium, simulated sensor) | `tests/test_desk_browser.py`, `tests/test_desk.py` |
| A yes is for exactly the guards' warnings on the screen. One that comes later ends the yes, and the phone signs nothing if a warning was hidden or changed on the way | `independent-process` (Chromium, simulated sensor) | `tests/test_desk_browser.py::test_a_warning_after_the_yes_is_asked_again`, `tests/test_desk_browser.py::test_a_warning_cannot_be_hidden_or_changed_on_the_way` |
| Before an agent's memory changes, the owner's phone shows the new text and what it replaces, made from what gets signed. Yes works after the end was on the screen; empty lines, unseen characters and look-alike letters are put in words | `independent-process` (Chromium, simulated sensor) | `tests/test_memory_browser.py` |
| An agent's memory entry that needs a person is written after the signature, once, word for word as signed, and only over the text the person saw as the old one. A changed question, an entry that changed meanwhile, a used yes and a no write nothing | `independent-process` | `tests/test_memory_process.py` |
| A guard's finding ends only by the signature of a person who may, over PrivateVault's own sentence about it | `independent-process` | `tests/test_guards_process.py` |
| A bank account that came by mail and is not in the vendor book is held with a warning, and stopped if the mail pretends to be from the vendor. Text, web pages and PDFs with text only | `independent-process` (Dovecot) | `tests/test_mail_guard_process.py`, `tests/test_mail_guard.py` |
| The mail guard changes nothing in the mailbox, and does not say that it has looked when it could not | `independent-process` (Dovecot) | `tests/test_mail_guard_process.py::test_nothing_in_the_mailbox_changes`, `tests/test_mail_guard_process.py::test_who_could_not_look_does_not_say_that_he_has` |
| From the approval to the target through `cbrain-sidecar`, over mutual TLS, with PrivateVault's secure profile; a used, stolen or changed permit is refused | `independent-process` | `tests/test_sidecar_process.py` |
| When it is not known whether an approved action ran, it is not run again | `real-server` | `tests/test_owner_approval.py::test_an_action_that_may_have_run_is_not_run_again` |
| We do **not** claim exactly-once purchase delivery | — | Explicit non-claim; INDETERMINATE + reconcile |
| Production config refuses in-process dispatch | `unit` | `tests/test_production_dispatch_mode.py` |
| Computer-use navigate enters GovernedRuntime; model never sees URL | `unit` | `tests/test_computer_use.py` |
| DEV_ONLY browser backend refused for production assembly | `unit` | `tests/test_computer_use.py::test_production_refuses_dev_only_backend` |
| Out-of-process computer worker + RemoteComputerBackend | `independent-process` | `tests/test_computer_worker.py` |
| FoundationAgent computer tools resolve catalog URLs only | `unit` | `tests/test_computer_worker.py::test_foundation_agent_runs_computer_navigate` |
| Agent↛web; computer-worker sole browser path (compose) | `ci-isolation` | `deploy/computer/probe.sh` + `tests/test_computer_isolation_boundary.py` |
| Screenshot evidence is digest-only in model context | `unit` | `tests/test_computer_worker.py::test_remote_backend_is_production_grade` |

## Forbidden language unless evidence exists

- “exactly-once purchase”
- “ERP / Oracle / SAP connected” without a live sandbox pin
- “network isolated” without `ci-isolation` evidence
- “production ready approvals” without durable REVIEW pins
- “works with (a bank's name)”, “works with Tally” before a real file or a real Tally was read
- “stops every payment”: a person can still type one into the bank's website
- “stops a hack of the bank”, “calls money back”: what has reached the bank is the bank's
- “works on iPhone / Android” before it ran on a real one
- “we already beat Microsoft / Zenity on enforcement coverage”
- “computer use dials the open web from the agent pod” (must be sidecar / worker)
