"""`cbrain-vendor-book`: the accounts that the owner knows, firm by firm.

cbrain-vendor-book learn CONFIG FIRM LIST.csv   the first list, read by a person
cbrain-vendor-book show  CONFIG FIRM            what stands in it
cbrain-vendor-book forget CONFIG FIRM IFSC ACCOUNT   take a wrong account out
cbrain-vendor-book stop  CONFIG "Your Name"     stop everything, if the phones cannot
cbrain-vendor-book serve CONFIG                 the check reads, the sidecar writes,
                                                and the office writes bills
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from collections.abc import Sequence
from importlib import import_module
from pathlib import Path
from typing import Any

from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.payments.accounts import Account, Claim, clean_name
from cbrain.payments.bills import Bills
from cbrain.payments.book import Book, create_app, read_list, write_list


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cbrain-vendor-book",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("learn", "show", "forget", "stop", "serve"):
        command = commands.add_parser(name)
        command.add_argument("config")
        if name in ("learn", "show", "forget"):
            command.add_argument("firm")
        if name == "forget":
            command.add_argument("ifsc")
            command.add_argument("account")
        if name == "stop":
            command.add_argument("name")
        if name == "learn":
            command.add_argument("list")
    args = parser.parse_args(argv)
    try:
        _run(args)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"cbrain-vendor-book: {exc}", file=sys.stderr)
        return 2
    return 0


def _run(args: argparse.Namespace) -> None:
    config = strict.object_of(
        strict.json_file(args.config),
        "config",
        needed=("listen", "tls", "database")
        + ("read_token_environment_variable", "write_token_environment_variable"),
        optional=tuple(
            f"{name}_token_environment_variable"
            for name in ("stop", "ask", "bills", "ask_bills")
        ),
    )
    book = Book(strict.path(config, "database"))
    if args.command == "learn":
        count = book.learn(args.firm, read_list(Path(args.list).read_bytes()))
        print(
            f"{count} accounts learned. From now on the owner signs for each new one."
        )
        return
    if args.command == "show":
        claims = [
            Claim("", vendor.name, account)
            for vendor in book.vendors(args.firm)
            for account in vendor.accounts
        ]
        print(write_list(claims), end="")
        return
    if args.command == "forget":
        account = Account.read(args.ifsc, args.account)
        book.forget(args.firm, account)
        print(f"{account} is out. Paying it needs a new yes.")
        return
    if args.command == "stop":
        book.stop(secrets.token_hex(32), clean_name(args.name))
        print("Everything is stopped. To start again: cbrain-payments restart")
        return
    listen = strict.object_of(config["listen"], "listen", needed=("host", "port"))
    tls = strict.object_of(config["tls"], "tls", needed=("certificate", "key"))
    tokens: dict[str, Any] = {}
    for name in ("read", "write", "stop", "ask", "bills", "ask_bills"):
        name += "_token"
        if f"{name}_environment_variable" not in config:
            continue
        variable = strict.text(config, f"{name}_environment_variable")
        if not (token := os.environ.get(variable)):
            raise ConfigurationError(f"{variable} is not set")
        tokens[name] = token
    import_module("uvicorn").run(
        create_app(book, bills=Bills(strict.path(config, "database")), **tokens),
        host=strict.text(listen, "host"),
        port=strict.port(listen),
        ssl_certfile=strict.path(tls, "certificate"),
        ssl_keyfile=strict.path(tls, "key"),
        access_log=False,
        server_header=False,
        log_level="warning",
        timeout_graceful_shutdown=5,  # a line left open would take 30 s
    )


if __name__ == "__main__":
    raise SystemExit(main())
