"""`cbrain-desk`: people approve on their phone.

cbrain-desk init    CONFIG                       a new desk
cbrain-desk invite  CONFIG you@org "Your Name"   a link for one phone
cbrain-desk confirm CONFIG you@org "1234 5678"   the number that phone shows
cbrain-desk people  CONFIG                       who is here
cbrain-desk remove  CONFIG you@org               a lost phone, or a person who left
cbrain-desk serve   CONFIG                       the page
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.desk.people import DeskError, People
from cbrain.desk.wording import Wording
from cbrain.execution.approval import SqliteApprovals

_LOCAL = {"localhost", "127.0.0.1"}
_NEW_BUNDLE = "Now restart PrivateVault: it reads {} when it starts."


@dataclass(frozen=True, slots=True)
class Config:
    origin: str
    host: str
    port: int
    certificate: str | None
    key: str | None
    organisation_id: str
    folder: Path
    approvals: Path
    ttl_seconds: float
    wording: str
    notify: dict[str, Any] | None


def load(raw: object) -> Config:
    config = strict.object_of(
        raw,
        "config",
        needed=("origin", "listen", "organisation_id", "folder", "approvals")
        + ("question_minutes", "wording"),
        optional=("tls", "notify"),
    )
    listen = strict.object_of(config["listen"], "listen", needed=("host", "port"))
    host, port = strict.text(listen, "host"), strict.port(listen)
    origin = strict.text(config, "origin")
    parts = urlsplit(origin)
    if origin != f"{parts.scheme}://{parts.netloc}" or not parts.hostname:
        raise ConfigurationError("origin must look like https://desk.company.example")
    if parts.scheme != "https" and parts.hostname != "localhost":
        raise ConfigurationError("origin must be https, but for http://localhost")
    tls = config.get("tls")
    if tls is not None:
        tls = strict.object_of(tls, "tls", needed=("certificate", "key"))
    elif host not in _LOCAL:
        raise ConfigurationError(
            "without tls it listens on this machine only, behind a proxy that has tls"
        )
    minutes = config["question_minutes"]
    if type(minutes) is not int or not 1 <= minutes <= 7 * 24 * 60:
        raise ConfigurationError("question_minutes must be from 1 to 10080")
    notify = config.get("notify")
    if notify is not None:
        notify = strict.object_of(
            notify, "notify", needed=("address_environment_variable", "body")
        )
        strict.text(notify, "address_environment_variable")
    return Config(
        origin=origin,
        host=host,
        port=port,
        certificate=strict.path(tls, "certificate") if tls else None,
        key=strict.path(tls, "key") if tls else None,
        organisation_id=strict.text(config, "organisation_id"),
        folder=Path(strict.path(config, "folder")),
        approvals=Path(strict.path(config, "approvals")),
        ttl_seconds=minutes * 60.0,
        wording=strict.path(config, "wording"),
        notify=notify,
    )


def serve(config: Config) -> None:
    app = import_module("cbrain.desk.app")
    people = People(config.folder)
    if people.organisation_id != config.organisation_id:
        raise ConfigurationError("this folder is the desk of another organisation")
    approvals = SqliteApprovals(config.approvals, ttl_seconds=config.ttl_seconds)
    desk = app.Desk(
        origin=config.origin,
        people=people,
        approvals=approvals,
        wording=Wording(strict.json_file(config.wording)),
    )
    stop = threading.Event()
    if config.notify is not None:
        _notify(config, config.notify, approvals, stop)
    try:
        import_module("uvicorn").run(
            app.create_app(desk),
            host=config.host,
            port=config.port,
            ssl_certfile=config.certificate,
            ssl_keyfile=config.key,
            access_log=False,
            server_header=False,
            log_level="warning",
        )
    finally:
        stop.set()


def _notify(
    config: Config,
    notify: dict[str, Any],
    approvals: SqliteApprovals,
    stop: threading.Event,
) -> None:
    from cbrain.desk.notify import Notifier, post_to

    name = notify["address_environment_variable"]
    if not (address := os.environ.get(name)):
        raise ConfigurationError(f"{name} is not set")
    notifier = Notifier(
        approvals=approvals,
        link=config.origin,
        body=notify["body"],
        send=post_to(address),
    )

    def watch() -> None:
        while not stop.wait(2.0):
            try:
                notifier.look()
            except Exception:
                logging.getLogger("cbrain.desk").exception("looking for questions")

    threading.Thread(target=watch, daemon=True).start()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cbrain-desk",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "invite", "confirm", "people", "remove", "serve"):
        command = commands.add_parser(name)
        command.add_argument("config")
        if name in ("invite", "confirm", "remove"):
            command.add_argument("principal")
        if name == "invite":
            command.add_argument("name")
        if name == "confirm":
            command.add_argument("number")
            command.add_argument("--root-key", help="if it is not in the desk's folder")
    args = parser.parse_args(argv)
    try:
        _run(args, load(strict.json_file(args.config)))
    except (DeskError, OSError, ValueError, RuntimeError, ImportError) as exc:
        print(f"cbrain-desk: {exc}", file=sys.stderr)
        return 2
    return 0


def _run(args: argparse.Namespace, config: Config) -> None:
    if args.command == "serve":
        serve(config)
        return
    if args.command == "init":
        People.begin(config.folder, config.organisation_id)
        print(
            f"The desk is in {config.folder}.\n"
            "Its root.key says who may approve. Once your people are confirmed,"
            " move it off this machine."
        )
        return
    people = People(config.folder)
    if args.command == "invite":
        code = people.invite(args.principal, args.name)
        print(f"{config.origin}/#enrol={code}")
        print("Open this on the phone. It works once, for 15 minutes.")
    elif args.command == "confirm":
        root = Path(args.root_key) if args.root_key else config.folder / "root.key"
        person = people.confirm(args.principal, args.number, root)
        print(f"{person.name} may approve with this phone, for a year.")
        print(_NEW_BUNDLE.format(people.bundle_path))
    elif args.command == "remove":
        print(f"{people.remove(args.principal)} phone(s) removed.")
        print(_NEW_BUNDLE.format(people.bundle_path))
    else:
        for person, confirmed in people.people():
            state = "may approve" if confirmed else "waits to be confirmed"
            print(f"{person.principal}  {person.name}  {person.key_id}  {state}")


if __name__ == "__main__":
    raise SystemExit(main())
