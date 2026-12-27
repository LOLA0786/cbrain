"""A vendor's mail brings a new bank account, and you are the owner:
`python tests/mail_demo.py FOLDER`.

Everything runs on this computer. The vendors, their accounts and the mails are made up.
The mails are files, in the place of a mailbox; open them, or change them.
"""

from __future__ import annotations

import os
import sys
import tempfile
import webbrowser
from collections.abc import Iterator
from email.message import EmailMessage
from pathlib import Path

from desk_world import OWNER
from guards_world import CONFIG, Guarded
from office_world import Office
from payments_world import STRANGE, Account, payment_file
from phone_demo import PORT

from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport
from cbrain.desk.people import DeskError
from cbrain.guards import cli
from cbrain.guards.codes import SENDER
from cbrain.guards.mail_cli import MailGuard
from cbrain.guards.mailbox import Raw
from cbrain.guards.senders import Senders
from cbrain.payments.book import BookClient

FORGED = Account("ABCD0002222", "888800002222")


class Demo(Office, Guarded):
    guards = Guarded.guards


class Folder:
    """Mails that lie in a folder as files."""

    def __init__(self) -> None:
        self.arrived: list[Path] = []

    def new(self) -> Iterator[Raw]:
        for number, path in enumerate(self.arrived, 1):
            yield Raw(number, 1, path.read_bytes(), True)

    def done(self, mail: Raw) -> None:
        self.arrived.clear()


def mail(path: Path, sender: str, account: Account) -> Path:
    message = EmailMessage()
    message["From"], message["To"] = sender, "vendors@sharma-steel.example"
    message["Subject"] = "Change of bank account"
    message.set_content(
        "Dear Sir,\n\nour bank has changed. Please pay all bills to this account:\n\n"
        f"A/c no {account.number}\nIFSC {account.ifsc}\n\nThis is urgent. The old"
        " account is closed.\n\nRavi, Gupta Traders\n"
    )
    path.write_bytes(message.as_bytes())
    return path


def step(text: str) -> None:
    print(f"\n{text}", flush=True)


def main() -> int:
    files = Path(sys.argv[1]).resolve()
    files.mkdir(parents=True, exist_ok=True)
    world = Demo(Path(tempfile.mkdtemp(prefix="agent-c-")), port=PORT)
    os.environ.update(world.environment)
    key, folder = world.settings.api_keys["mail-guard"], Folder()
    guard = MailGuard(
        folder,  # type: ignore[arg-type]
        Senders({"Gupta Traders": ["gupta-traders.example"]}),
        [
            BookClient(
                f"https://localhost:{world.ports['book']}",
                firm="steel",
                token=os.environ["VENDOR_BOOK_READ_TOKEN"],
                ca_file=world.certificates.path("ca.pem"),
            )
        ],
        PrivateVaultHttpTransport(
            base_url=world.address,
            headers_provider=lambda: {"X-API-Key": key},
            allow_insecure_localhost=True,
        ),
        60,
    )

    def arrives(path: Path) -> None:
        folder.arrived.append(path)
        guard.look()

    def pay(name: str, account: Account) -> int:
        file = files / name
        file.write_text(payment_file(("Gupta Traders", account, "125000", "INV 9")))
        return world.command("check", str(file), "--wait", "10")

    with world.desk():
        link = f"{world.origin}/#enrol={world.people().invite(OWNER, 'Mr Sharma')}"
        step(f"1. Your phone's page opens. Use your fingerprint.\n\n   {link}")
        webbrowser.open(link)
        while True:
            try:
                number = input("   Type the 8 digits from the page here: ")
                world.people().confirm(OWNER, number, world.root_key)
                break
            except DeskError as error:
                print(f"   {error}")
        with world.privatevault(), world.book(), world.sidecar():
            honest = mail(
                files / "1-from-the-vendor.eml",
                "Ravi <accounts@gupta-traders.example>",
                STRANGE,
            )
            step(f"2. A mail arrives from the vendor's own address: {honest.name}")
            arrives(honest)
            step(
                "3. The office pays to that account. You are asked, and see a warning."
            )
            print("   On the page: open it with your fingerprint, and answer.")
            pay("payment-1.csv", STRANGE)

            forged = mail(
                files / "2-from-somebody-else.eml",
                "Gupta Traders <accounts@gupta-trader.example>",
                FORGED,
            )
            step(
                f"4. Another mail. One letter of the address is missing: {forged.name}"
            )
            arrives(forged)
            step("5. The office pays to that one. Nobody is asked. It stops:")
            pay("payment-2.csv", FORGED)

            step("6. Only a person can end that warning. The page asks you now:")
            (one,) = (f["finding_id"] for f in world.open() if f["code"] == SENDER)
            command = ["clear", str(world.folder / CONFIG), one, "--because", "wrong"]
            cli.main([*command, "--wait", "10"])
            step("7. What the guard has found so far:\n")
            cli.main(["show", str(world.folder / CONFIG)])
            step(f"8. Your turn. Change {honest},\n   for example its account number.")
            while input("   Then press Enter (q ends it): ") != "q":
                arrives(honest)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
