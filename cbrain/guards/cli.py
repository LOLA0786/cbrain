"""`cbrain-guards`: what the guards have reported, and a person's signature to end it.

    cbrain-guards show  CONFIG
    cbrain-guards clear CONFIG FINDING... --because wrong|settled [--wait MINUTES]

`wrong` is a false alarm, and is counted as one. `settled` was true, and is dealt with.
Somebody who may approve signs it at the desk. `clear` ends with 0 if the findings are
ended, 1 if not (yet), and 2 if it could not be asked. Without --wait, call it again
after the signature.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Sequence
from typing import Any

from cbrain.adapters.privatevault import PrivateVaultAdapterError
from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport
from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.desk.wording import visible
from cbrain.execution.approval import ApprovalError, QuestionState, SqliteApprovals
from cbrain.guards.clearing import ASKED, REASONS, Clearing

_STANDS = {
    QuestionState.WAITING: "asked at the desk, not answered yet",
    QuestionState.APPROVED: "signed. PrivateVault does not answer; call this again",
    QuestionState.REFUSED: "not ended: {reason}. To ask once more: --ask-again",
    QuestionState.DONE: "ended",
}


def load(raw: object) -> Clearing:
    config = strict.object_of(
        raw,
        "guards",
        needed=("organisation_id", "privatevault", "approvals", "question_minutes"),
    )
    vault = strict.object_of(
        config["privatevault"],
        "privatevault",
        needed=("address", "key_name", "key_environment_variable"),
        optional=("ca",),
    )
    name = strict.text(vault, "key_environment_variable")
    if not (key := os.environ.get(name)):
        raise ConfigurationError(f"{name} is not set")
    minutes = config["question_minutes"]
    if type(minutes) is not int or not 1 <= minutes <= 7 * 24 * 60:
        raise ConfigurationError("question_minutes must be from 1 to 10080")
    return Clearing(
        PrivateVaultHttpTransport(
            base_url=strict.text(vault, "address"),
            headers_provider=lambda: {"X-API-Key": key},
            allow_insecure_localhost=True,
            ca_file=strict.path(vault, "ca") if "ca" in vault else None,
        ),
        SqliteApprovals(strict.path(config, "approvals"), ttl_seconds=minutes * 60),
        organisation_id=strict.text(config, "organisation_id"),
        reader=strict.text(vault, "key_name"),
    )


def show(clearing: Clearing) -> int:
    seen = clearing.overview()
    for name, guard in seen["guards"].items():
        if "answers" in guard:
            continue  # it is asked about each payment, and leaves nothing to end
        last = guard["last_report"] or "never"
        print(f"{name} ({guard['mode']}), last report {last}")
        print(
            f"  open {guard['open']}, ended as wrong {guard['cleared_as_wrong']},"
            f" ended as settled {guard['cleared_as_settled']},"
            f" payments and questions it met {guard['requests_met']}"
        )
    for one in seen["findings"]:
        print(f"\n{one['finding_id']}  {one['guard']}, since {one['first_seen']}")
        print(f"  {visible(one['about'])}: {one['says'] or one['code']}")
        print(f"  met {one['requests']} payments and questions")
        if one["source_digest"]:
            print(f"  seen in {one['source_digest']}")
    if not seen["findings"]:
        print("\nNothing is open.")
    return 0


def clear(clearing: Clearing, args: argparse.Namespace) -> int:
    request_id, state = clearing.ask(args.finding, args.because, again=args.ask_again)
    until, told = time.monotonic() + args.wait * 60, None
    while True:
        if state is QuestionState.APPROVED:
            state = clearing.hand_in(request_id)
        if state is not told:
            told = state
            reason = clearing.approvals.question(request_id).reason
            reason = "the answer was no" if reason == ASKED else reason
            words = _STANDS.get(state, "not ended: the question is " + state.value)
            print(words.format(reason=visible(reason)), flush=True)
        if state is QuestionState.DONE:
            return 0
        open_still = state in (QuestionState.WAITING, QuestionState.APPROVED)
        if not open_still or time.monotonic() >= until:
            return 1
        time.sleep(1)
        state = clearing.approvals.question(request_id).state


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cbrain-guards",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show").add_argument("config")
    ending = commands.add_parser("clear")
    ending.add_argument("config")
    ending.add_argument("finding", nargs="+")
    ending.add_argument("--because", choices=REASONS, required=True)
    ending.add_argument("--wait", type=int, default=0, metavar="MINUTES")
    ending.add_argument("--ask-again", action="store_true")
    args: Any = parser.parse_args(argv)
    try:
        clearing = load(strict.json_file(args.config))
        return show(clearing) if args.command == "show" else clear(clearing, args)
    except (ConfigurationError, ApprovalError, PrivateVaultAdapterError) as exc:
        print(f"cbrain-guards: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
