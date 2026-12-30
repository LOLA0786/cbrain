"""`cbrain-payments`: is the money going to an account that the owner knows?

    cbrain-payments check   CONFIG FILE       a payment file, before it is uploaded
    cbrain-payments tally   CONFIG            the vendors' accounts in Tally
    cbrain-payments bills   CONFIG [FILE]     what is owed, for the bill book
    cbrain-payments not-paid CONFIG FILE      a file that never went to the bank
    cbrain-payments not-paid CONFIG --bill ID one bill that the bank did not pay
    cbrain-payments run     CONFIG            do what was signed
    cbrain-payments restart CONFIG            after a stop: ask whether to go on
    cbrain-payments report  CONFIG --days 7   what it saw, and how often for nothing
    cbrain-payments company COMPANY OUT       PrivateVault's files, from one about you
    cbrain-payments layout  TEMPLATE          a start for the layout of a new bank
    cbrain-payments tally-fields CONFIG       which fields Tally sends, without values

`check` and `tally` end with 0 if every account is known, 1 if something stops, and 2 if
it could not be checked. Only a file that passes is put into the ready folder. With the
mode "observe" nothing stops: it says what it would have stopped, and counts.

`bills` ends with 1 while a bill waits: it looks like an earlier one, and nobody has
signed that they are two.

When somebody has stopped everything on the phone, no file passes and no account is
added. What lay in the ready folder is put aside in ready/stopped.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from cbrain.deploy import gateway as gateway_file
from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.deploy.gateway import Gateway
from cbrain.desk.wording import rupees, visible
from cbrain.execution.approval import ApprovalError, QuestionState, run_approved
from cbrain.payments import company as company_file
from cbrain.payments.accounts import Account, Claim, Payment, PaymentDataError
from cbrain.payments.ask import (
    NotAsked,
    ask,
    ask_not_paid,
    ask_restart,
    ask_two_bills,
    take_by_file,
    user,
)
from cbrain.payments.bills import BillsClient, Waiting, read_bills
from cbrain.payments.book import BookClient, Stop, write_list
from cbrain.payments.by_file import TAKE, TAKEN
from cbrain.payments.check import DAYS, Finding, Hint, Result, check
from cbrain.payments.company import Company, Firm
from cbrain.payments.findings import CLEAN, STOP, UNREADABLE, Findings
from cbrain.payments.layouts import MAX_BYTES, Layouts, describe
from cbrain.payments.tally import Tally, fields, ledgers

_HINTS = {
    Hint.OTHER_NAME: "this is the account of {vendor}",
    Hint.IFSC_ONLY: "only the IFSC is another. Did their bank merge or move?",
    Hint.ZEROS_LOST: "zeros at the start are missing. Excel does that",
    Hint.LOOKS_LIKE: "the name looks like {vendor}, and is not",
    Hint.SAME_NAMES: "several vendors have this name",
}
_ASKED = {
    QuestionState.WAITING: "the approver is asked",
    QuestionState.APPROVED: "the approver said yes, it is being done",
    QuestionState.RUNNING: "the approver said yes, it is being done",
    QuestionState.REFUSED: "the approver said NO. To ask once more: --ask-again",
}


@dataclass(frozen=True, slots=True)
class Config:
    gateway: Gateway
    firm: Firm
    plant: str
    observe: bool
    findings: Findings
    book: BookClient
    layouts: Layouts
    ready: Path
    tally: Tally | None
    bills: BillsClient | None


@dataclass(slots=True)
class _Seen:
    """What the first look found, and how it ended."""

    results: list[tuple[Result, str | None]]
    stopped: bool
    halted: bool = False  # not because of this file: everything is stopped


def load(raw: object) -> Config:
    config = strict.object_of(
        raw,
        "config",
        needed=("gateway", "company", "firm", "mode", "findings")
        + ("book", "layouts", "ready"),
        optional=("tally", "plant", "bills"),
    )
    company = Company.read(strict.json_file(strict.path(config, "company")))
    key = strict.text(config, "firm")
    if key not in company.firms:
        raise ConfigurationError(f"the company has no firm {key!r}")
    firm = company.firms[key]
    plant = strict.text(config, "plant") if "plant" in config else ""
    if plant and plant not in firm.plants:
        raise ConfigurationError(f"{firm.name} has no plant {plant!r}")
    if config["mode"] not in ("observe", "stop"):
        raise ConfigurationError('mode must be "observe" or "stop"')
    book = strict.object_of(
        config["book"],
        "book",
        needed=("address", "token_environment_variable"),
        optional=("ca",),
    )
    address = strict.text(book, "address")
    ca, bills = strict.path(book, "ca") if "ca" in book else None, None
    if "bills" in config:
        name = ("token_environment_variable",)
        mine = strict.object_of(config["bills"], "bills", needed=name)
        bills = BillsClient(address, firm=key, token=_token(mine), ca_file=ca)
    ready = Path(strict.path(config, "ready"))
    if not ready.is_dir():
        raise ConfigurationError(f"{ready} is not a folder")
    return Config(
        gateway=gateway_file.load(strict.json_file(strict.path(config, "gateway"))),
        firm=firm,
        plant=plant,
        observe=config["mode"] == "observe",
        findings=Findings(strict.path(config, "findings")),
        book=BookClient(address, firm=key, token=_token(book), ca_file=ca),
        bills=bills,
        layouts=Layouts(strict.json_file(strict.path(config, "layouts"))),
        ready=ready,
        tally=_tally(config["tally"]) if "tally" in config else None,
    )


def _token(raw: Mapping[str, Any]) -> str:
    name = strict.text(raw, "token_environment_variable")
    if not (token := os.environ.get(name)):
        raise ConfigurationError(f"{name} is not set")
    return token


def _tally(raw: object) -> Tally:
    value = strict.object_of(raw, "tally", needed=("address", "company"))
    return Tally(strict.text(value, "address"), strict.text(value, "company"))


# --------------------------------------------------------------------- the check


def check_file(config: Config, args: argparse.Namespace) -> int:
    path = Path(args.file)
    with path.open("rb") as file:
        content = file.read(MAX_BYTES + 1)
    digest = hashlib.sha256(content).hexdigest()
    try:
        layout, claims = config.layouts.read(content, args.layout)
    except PaymentDataError:
        _keep(config, path.name, digest, UNREADABLE)
        raise
    total = sum(claim.paise or 0 for claim in claims)
    print(f"{path.name}: {len(claims)} payments, {rupees(total, '')}, layout {layout}")
    seen = _compare(config, args, path.name, claims, digest)
    bills = None
    if claims[0].bill and (config.observe or not seen.stopped):
        payments = [Payment(c.bill, c.account, c.paise or 0) for c in claims]
        bills = path.name, payments
        seen.stopped |= not _take_bills(config, args, digest, payments)
    if config.observe or not seen.stopped:
        config.book.let_pass(digest, _sums(claims), config.observe, bills)
    _keep(config, path.name, digest, STOP if seen.stopped else CLEAN, seen)
    if seen.halted:
        return _stop(config, "Nothing goes to the bank now.")
    if seen.stopped:
        return _stop(config, "Do not upload this file.")
    if config.observe:
        print("\nOBSERVING. Every account is known.")
        return 0
    # The bytes that were checked, whatever became of the file meanwhile.
    ready = config.ready / f"{path.stem}-{digest[:12]}{path.suffix}"
    if not ready.exists():
        handle = os.open(ready, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o440)
        with open(handle, "wb") as out:
            out.write(content)
    elif ready.read_bytes() != content:
        raise PaymentDataError(f"{ready} is there already, and is another file")
    if (stop := config.book.stopped()) is not None:  # in this very moment
        _halted(config, stop)
        return _stop(config, "Nothing goes to the bank now.")
    print(f"\nEvery account is known. Upload this one: {ready}\nsha256 {digest}")
    return 0


def _take_bills(
    config: Config, args: argparse.Namespace, digest: str, payments: list[Payment]
) -> bool:
    """Every payment's bill at PrivateVault, so that nobody else pays it. False if one
    cannot be paid with this file. While the book says no to one, none is taken."""
    until, told = time.monotonic() + args.wait * 60, ""
    while True:
        said = config.book.look(digest, payments)
        against = [one for one in said if one != TAKEN and not one.startswith(TAKE)]
        lines, waits = [], False
        for payment, one in zip(payments, said, strict=True):
            if one.startswith(f"{TAKE} "):
                if against and not config.observe:
                    continue
                number = one.removeprefix(f"{TAKE} ")
                one, asked = take_by_file(
                    config.gateway, config.firm, payment, number, again=args.ask_again
                )
                waits |= asked
            if one not in ("", TAKEN):
                lines.append(f"  {payment.bill}, {rupees(payment.paise, '')}: {one}")
        args.ask_again = False
        if not lines:
            print(f"  {len(payments)} bills, each paid with this file only")
            return True
        if (report := "\n".join(lines)) != told:
            print(report, flush=True)
            told = report
        if not waits or time.monotonic() >= until:
            return False
        time.sleep(1)
        run_approved(config.gateway.runtime, config.gateway.approvals)


def not_paid(config: Config, args: argparse.Namespace) -> int:
    """Somebody signs that a file, or one bill, was not paid. Then it can be paid."""
    if (args.file is None) == (args.bill is None):
        raise ConfigurationError("name a file, or a bill with --bill")
    of = f"bill:{args.bill}"
    if args.file:
        content = Path(args.file).read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        of = f"file:{digest}"
        _put_aside(config, f"-{digest[:12]}")  # or it is uploaded after the yes
    signed = config.book.signed_for(of)
    print(f"Not paid? {visible(signed['what'])}")
    number = ask_not_paid(config.gateway, config.firm, signed, again=args.ask_again)
    until, told = time.monotonic() + args.wait * 60, ""
    while (state := config.gateway.approvals.question(number).state) in _ASKED:
        if _ASKED[state] != told:
            told = _ASKED[state]
            print(f"  {told}", flush=True)
        if state is QuestionState.REFUSED or time.monotonic() >= until:
            return 1
        time.sleep(1)
        run_approved(config.gateway.runtime, config.gateway.approvals)
    if state is not QuestionState.DONE:
        raise PaymentDataError(f"it was not done: the question is {state.value}")
    print("Signed. It can be paid again once PrivateVault has the sidecar's word.")
    return 0


def check_tally(config: Config, args: argparse.Namespace) -> int:
    if config.tally is None:
        raise ConfigurationError("tally is not in the configuration")
    answer = config.tally.export()
    found = ledgers(answer)
    print(f"Tally: {found.vendors} vendors, {len(found.claims)} bank accounts")
    for problem in found.problems:
        print(f"  cannot be read: {problem}")
    if args.save:
        with open(args.save, "x", encoding="utf-8") as file:
            file.write(write_list(found.claims))
        print(f"Saved to {args.save}. Look through it, then let the book learn it.")
        return 0
    seen = _compare(config, args, "Tally", list(found.claims))
    stopped = seen.stopped or bool(found.problems)
    digest = hashlib.sha256(answer).hexdigest()
    _keep(config, "Tally", digest, STOP if stopped else CLEAN, seen)
    if seen.halted:
        return _stop(config, "Nobody is asked about Tally now.")
    if stopped:
        return _stop(config, "Tally has accounts that nobody has approved.")
    print("\nEvery account in Tally is known.")
    return 0


def enter_bills(config: Config, args: argparse.Namespace) -> int:
    """Write the file's bills, and ask about each one that looks like an earlier one,
    from this file or not."""
    if config.bills is None:
        raise ConfigurationError("bills is not in the configuration")
    if args.file:
        path = Path(args.file)
        with path.open("rb") as file:
            found = read_bills(file.read(MAX_BYTES + 1))
        done = config.bills.write(found, by=user())
        print(
            f"{path.name}: {done.new} new, {done.corrected} corrected,"
            f" {done.as_before} as before"
        )
        for one in done.same_sum:
            print(f"  LOOK AT IT: {one}")
        for one in done.unknown_accounts:
            print(f"  {one} is no account that the owner knows")
    until, told = time.monotonic() + args.wait * 60, ""
    while waiting := config.bills.waiting():
        if (stop := config.book.stopped()) is not None:
            _halted(config, stop)
            return 1
        report, still_open = _ask_about(config, waiting, args)
        args.ask_again = False
        if report != told:
            told = report
            print(report, flush=True)
        if not still_open or time.monotonic() >= until:
            print(f"\nSTOP. {len(waiting)} bills cannot be paid.")
            return 1
        time.sleep(1)
        run_approved(config.gateway.runtime, config.gateway.approvals)
    print("\nNo bill waits.")
    return 0


def _ask_about(
    config: Config, waiting: list[Waiting], args: argparse.Namespace
) -> tuple[str, bool]:
    lines, still_open = [], False
    for bill in waiting:
        lines.append(f"  {visible(bill.signed['this_bill'])}")
        lines.append(f"      LOOKS LIKE {visible(bill.signed['looks_like'])}")
        try:
            again = args.ask_again
            state = ask_two_bills(config.gateway, config.firm, bill, again=again)
            still_open |= state is not QuestionState.REFUSED
            lines.append(f"      {_ASKED[state]}")
        except NotAsked as exc:
            lines.append(f"      NOBODY COULD BE ASKED: {exc}")
    return "\n".join(lines), still_open


def _stop(config: Config, what: str) -> int:
    if config.observe:
        print("\nOBSERVING. This would have been stopped. Nothing was.")
        return 0
    print(f"\nSTOP. {what}")
    return 1


def _halted(config: Config, stop: Stop) -> None:
    """Say so, and take the ready files out of everybody's way."""
    when = datetime.fromtimestamp(stop.at).astimezone().strftime("%d-%m-%Y %H:%M")
    print(f"\nEVERYTHING IS STOPPED, by {visible(stop.by)}, {when}.")
    print("To go on: cbrain-payments restart CONFIG")
    _put_aside(config)


def _put_aside(config: Config, which: str = "") -> None:
    if config.observe:
        return
    aside = config.ready / "stopped"
    ready = [path for path in config.ready.iterdir() if path.is_file()]
    for path in [path for path in ready if path.stem.endswith(which)]:
        aside.mkdir(exist_ok=True)
        path.replace(aside / path.name)
        print(f"Put aside, not to be uploaded: {aside / path.name}", flush=True)


def _keep(
    config: Config, source: str, digest: str, outcome: str, seen: _Seen | None = None
) -> None:
    config.findings.keep(
        firm=config.firm.key,
        plant=config.plant,
        source=source,
        digest=digest,
        outcome=outcome,
        results=seen.results if seen else (),
    )


def _sums(claims: list[Claim]) -> dict[Account, int]:
    sums: dict[Account, int] = {}
    for claim in claims:
        sums[claim.account] = sums.get(claim.account, 0) + (claim.paise or 0)
    return sums


def _compare(
    config: Config,
    args: argparse.Namespace,
    source: str,
    claims: list[Claim],
    digest: str = "",
) -> _Seen:
    """Compare, and ask. With --wait, until everything has its answer."""
    until = time.monotonic() + args.wait * 60
    told, first = "", None
    while True:
        results = check(claims, config.book.vendors(digest))
        if (stop := config.book.stopped()) is not None:
            _halted(config, stop)
            unasked: list[tuple[Result, str | None]] = [(r, None) for r in results]
            return _Seen(first or unasked, stopped=True, halted=True)
        report, numbers, open_questions = _report(config, results, source, args)
        if report != told:
            print(report, flush=True)
            told = report
        first = first or list(zip(results, numbers, strict=True))
        if not any(result.stops for result in results):
            return _Seen(first, stopped=False)
        if not open_questions or time.monotonic() >= until:
            return _Seen(first, stopped=True)
        args.ask_again = False
        time.sleep(1)
        run_approved(config.gateway.runtime, config.gateway.approvals)


def _report(
    config: Config, results: list[Result], source: str, args: argparse.Namespace
) -> tuple[str, list[str | None], bool]:
    lines: list[str] = []
    numbers: list[str | None] = []
    waiting = False
    told: dict[Account, str | None] = {}
    for result in results:
        number, account = None, result.claim.account
        if result.asks and account in told:
            # One account, one question, in however many pieces it is to be paid.
            lines += [_line(result), "      to the same account"]
            numbers.append(told[account])
            continue
        if result.stops or result.hint is not None:
            lines += _facts(result)
        if result.hint is Hint.ZEROS_LOST:
            lines.append("      Correct the file. Nobody is asked for this")
        elif result.asks:
            try:
                number, state = ask(
                    config.gateway,
                    config.firm,
                    result,
                    source,
                    plant=config.plant,
                    again=args.ask_again,
                )
                waiting |= state is not QuestionState.REFUSED
                lines.append(f"      {_ASKED[state]}")
            except NotAsked as exc:
                lines.append(f"      NOBODY COULD BE ASKED: {exc}")
            told[account] = number
        numbers.append(number)
    return "\n".join(lines), numbers, waiting


def _line(result: Result) -> str:
    claim = result.claim
    amount = f", {rupees(claim.paise, '')}" if claim.paise is not None else ""
    where = f"{claim.where}: " if claim.where else ""
    return f"  {where}{visible(claim.name)}{amount}"


def _facts(result: Result) -> list[str]:
    claim, vendor = result.claim, result.vendor
    lines = [_line(result)]
    if result.finding is Finding.TWICE:
        lines.append(f"      TWICE: the same payment is on {result.where}")
    elif result.finding is Finding.CHANGED and vendor:
        known = ", ".join(map(str, vendor.accounts))
        lines.append(f"      ACCOUNT CHANGED  known: {known}")
        lines.append(f"                       now:   {claim.account}")
    elif result.finding is Finding.ABOVE and vendor:
        limit = rupees(vendor.limits[claim.account], "")
        lines.append(f"      ABOVE THE LIMIT: {claim.account} is approved")
        lines.append(f"                       up to {limit} in {DAYS} days")
    elif result.finding is Finding.NEW:
        lines.append(f"      NEW, never paid before: {claim.account}")
    if result.stops and result.count > 1:
        total = rupees(result.here, "")
        lines.append(f"      {result.count} payments to this account, {total} together")
    if result.stops and result.before:
        lines.append(f"      and {rupees(result.before, '')} went to it before")
    if result.hint is not None:
        name = visible(vendor.name) if vendor else ""
        lines.append(f"      {_HINTS[result.hint].format(vendor=name)}")
    return lines


# ---------------------------------------------------------------------- the rest


def run(config: Config, stop: threading.Event) -> int:
    away = ""
    while not stop.wait(1.0):
        try:
            if config.book.stopped() is not None:
                _put_aside(config)
        except PaymentDataError as exc:
            # Nothing can be carried out without the book, and nothing passes.
            if str(exc) != away:
                print(exc, file=sys.stderr, flush=True)
            away = str(exc)
            continue
        away = ""
        for result in run_approved(config.gateway.runtime, config.gateway.approvals):
            print(f"{result.request_id}: {result.status.value}", flush=True)
    return 0


def restart(config: Config, args: argparse.Namespace) -> int:
    until, told = time.monotonic() + args.wait * 60, ""
    while (stop := config.book.stopped()) is not None:
        state = ask_restart(config.gateway, stop, again=args.ask_again)
        args.ask_again = False
        if _ASKED[state] != told:
            told = _ASKED[state]
            print(f"Stopped by {visible(stop.by)}. To go on: {told}", flush=True)
        if state is QuestionState.REFUSED or time.monotonic() >= until:
            return 1
        time.sleep(1)
        run_approved(config.gateway.runtime, config.gateway.approvals)
    print("Nothing is stopped. Check the files in ready/stopped again before you")
    print("upload them.")
    return 0


def tell(config: Config, args: argparse.Namespace) -> int:
    seen = config.findings.report(config.firm.key, args.days, config.gateway.approvals)
    print(f"{config.firm.name}, the last {args.days} days")
    print(f"  files, and Tally         {seen.files}")
    print(f"  not readable             {seen.unreadable}")
    print(f"  payments                 {seen.payments}, {rupees(seen.paise, '')}")
    print(f"  accounts asked about     {seen.alarms}")
    print(f"    they said: right       {seen.right}   <- disturbed for nothing")
    print(f"    they said: NO          {seen.wrong}")
    print(f"    no answer yet          {seen.open}")
    print(f"  same payment twice       {seen.twice}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cbrain-payments",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "tally", "bills", "not-paid", "restart"):
        command = commands.add_parser(name)
        command.add_argument("config")
        if name == "check":
            command.add_argument("file")
            command.add_argument("--layout", help="for a file that has no header")
        elif name in ("bills", "not-paid"):
            command.add_argument("file", nargs="?")
            if name == "not-paid":
                command.add_argument("--bill", metavar="ID")
        elif name == "tally":
            command.add_argument("--save", help="write the accounts to a new CSV file")
        command.add_argument("--wait", type=int, default=0, metavar="MINUTES")
        command.add_argument("--ask-again", action="store_true")
    commands.add_parser("run").add_argument("config")
    report = commands.add_parser("report")
    report.add_argument("config")
    report.add_argument("--days", type=int, default=7)
    company = commands.add_parser("company")
    company.add_argument("company")
    company.add_argument("out")
    commands.add_parser("layout").add_argument("template")
    commands.add_parser("tally-fields").add_argument("config")
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except (PaymentDataError, ApprovalError, OSError, ValueError, RuntimeError) as exc:
        print(f"cbrain-payments: {exc}", file=sys.stderr)
        return 2


def _run(args: argparse.Namespace) -> int:
    if args.command == "layout":
        print(json.dumps(describe(Path(args.template)), indent=2, ensure_ascii=False))
        return 0
    if args.command == "company":
        company = Company.read(strict.json_file(args.company))
        for path in company_file.write(company, Path(args.out)):
            print(path)
        return 0
    raw = strict.json_file(args.config)
    if args.command == "tally-fields":
        # Before there is a book or a gateway: this comes first.
        if not isinstance(raw, dict) or "tally" not in raw:
            raise ConfigurationError("tally is not in the configuration")
        for name, count in sorted(fields(_tally(raw["tally"]).export()).items()):
            print(f"{count:6}  {name}")
        return 0
    config = load(raw)
    if args.command == "run":
        stop = threading.Event()
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, lambda *_: stop.set())
        return run(config, stop)
    work: dict[str, Callable[[Config, argparse.Namespace], int]] = {
        "check": check_file,
        "tally": check_tally,
        "bills": enter_bills,
        "not-paid": not_paid,
        "report": tell,
        "restart": restart,
    }
    return work[args.command](config, args)


if __name__ == "__main__":
    raise SystemExit(main())
