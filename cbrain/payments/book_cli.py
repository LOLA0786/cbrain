"""`cbrain-vendor-book`: the accounts that the owner knows, firm by firm.

cbrain-vendor-book learn CONFIG FIRM LIST.csv   the first list, read by a person
cbrain-vendor-book show  CONFIG FIRM            what stands in it
cbrain-vendor-book serve CONFIG                 the check reads, the sidecar writes
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from importlib import import_module
from pathlib import Path

from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.payments.accounts import Claim
from cbrain.payments.book import Book, create_app, read_list, write_list


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cbrain-vendor-book",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("learn", "show", "serve"):
        command = commands.add_parser(name)
        command.add_argument("config")
        if name != "serve":
            command.add_argument("firm")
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
    listen = strict.object_of(config["listen"], "listen", needed=("host", "port"))
    tls = strict.object_of(config["tls"], "tls", needed=("certificate", "key"))
    tokens = []
    for name in ("read_token_environment_variable", "write_token_environment_variable"):
        variable = strict.text(config, name)
        if not (token := os.environ.get(variable)):
            raise ConfigurationError(f"{variable} is not set")
        tokens.append(token)
    import_module("uvicorn").run(
        create_app(book, read_token=tokens[0], write_token=tokens[1]),
        host=strict.text(listen, "host"),
        port=strict.port(listen),
        ssl_certfile=strict.path(tls, "certificate"),
        ssl_keyfile=strict.path(tls, "key"),
        access_log=False,
        server_header=False,
        log_level="warning",
    )


if __name__ == "__main__":
    raise SystemExit(main())
