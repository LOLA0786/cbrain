"""Change a payment file with your own hands and see what happens:
`python tests/payments_demo.py FOLDER`.

Everything runs on this computer. The vendors, the file and Tally are made up.
"""

from __future__ import annotations

import os
import sys
import tempfile
import webbrowser
from pathlib import Path

from desk_world import OWNER, DeskWorld
from payments_world import KNOWN, STRANGE, Account, PaymentsWorld, payment_file
from phone_demo import PORT, ask_number, say


class Office(DeskWorld, PaymentsWorld):
    pass


def main() -> int:
    files = Path(sys.argv[1]).resolve()
    files.mkdir(parents=True, exist_ok=True)
    office = Office(Path(tempfile.mkdtemp(prefix="agent-c-")), port=PORT)
    os.environ.update(office.environment)
    gupta, verma = KNOWN["Gupta Traders"], KNOWN["Verma Steel"]
    good = files / "1-sahi.csv"
    good.write_text(
        payment_file(
            ("Gupta Traders", gupta, "125000.50", "INV 881"),
            ("Verma Steel", verma, "48200", "INV 12"),
        )
    )
    changed = files / "2-account-badla.csv"
    changed.write_text(
        payment_file(
            ("Gupta Traders", STRANGE, "125000.50", "INV 881"),
            ("Verma Steel", verma, "48200", "INV 12"),
        )
    )
    unknown = files / "3-anjaan-layout.csv"
    unknown.write_text("Name,Acc No,IFSC Code,Amt\nGupta Traders,1,2,3\n")

    with office.desk():
        link = f"{office.origin}/#enrol={office.people().invite(OWNER, 'Mr Sharma')}"
        say(f"1. Page khul raha hai. Fingerprint lagayein:\n\n   {link}")
        webbrowser.open(link)
        ask_number(office)
        with office.privatevault(), office.book(), office.sidecar():
            say("2. Sahi file, dono account pehle se maloom:")
            if office.command("check", str(good)) != 0:
                return 1
            say("3. Wahi file, par Gupta Traders ka account kisi ne badal diya:")
            print("   (page par jawab dein: haan ya nahi)")
            office.command("check", str(changed), "--wait", "10")
            say("4. Aisi file jiska layout kisi ne nahi likha:")
            office.command("check", str(unknown))
            say("5. Tally mein kisi ne Verma Steel ka account badla:")
            office.tally.accounts["Verma Steel"] = Account(
                "ABCD0001111", "777700001111"
            )
            office.command("tally")
            say(f"6. Ab khud: {changed} ko TextEdit mein badlein aur save karein.")
            while input("   Phir Enter dabayein (band karne ke liye q): ") != "q":
                office.command("check", str(changed), "--wait", "2")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
