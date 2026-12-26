"""See it with your own finger: `python tests/phone_demo.py`.

PrivateVault, the sidecar and the desk run on this computer. The accounts are a stand-in
that this script plays, and so is the mail. ORIGIN is the https address of a tunnel, if
a real phone is to open it.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import webbrowser
from contextlib import suppress
from pathlib import Path

from desk_world import HELD, OWNER, SEEN, DeskWorld

from cbrain.desk.people import DeskError
from cbrain.execution.approval import QuestionState

PORT = 8455


def say(text: str) -> None:
    print(f"\n{text}", flush=True)


def ask_number(world: DeskWorld) -> None:
    while True:
        number = input("Page par jo 8 ank ka number dikhe, yahan likhein: ")
        try:
            world.people().confirm(OWNER, number, world.root_key)
            return
        except DeskError as error:
            print(f"  {error}")


def main() -> int:
    folder = Path(tempfile.mkdtemp(prefix="agent-c-"))
    world = DeskWorld(folder, port=PORT, origin=os.environ.get("ORIGIN", ""))
    with world.desk():
        link = f"{world.origin}/#enrol={world.people().invite(OWNER, 'Mr Sharma')}"
        say(f"1. Is link ko kholein aur fingerprint lagayein:\n\n   {link}")
        if "ORIGIN" in os.environ:
            with suppress(ImportError):
                import segno  # type: ignore[import-not-found]

                segno.make(link).terminal(compact=True)
        else:
            webbrowser.open(link)
        ask_number(world)
        with world.privatevault(), world.sidecar():
            say(
                "2. Phone jud gaya. Ab ek mail aayi: 'Gupta Traders, hamara bank"
                f" badal gaya', {SEEN['sender']} se.\n   Agent payment rokna chahta"
                " hai. PrivateVault bola: pehle maalik se poocho.\n   Page par"
                " 'Fingerprint se kholein' dabayein aur jawab dein."
            )
            print(f"   (agent ko mila: {world.propose('mail-1')})")
            while world.approvals.question("mail-1").state is QuestionState.WAITING:
                time.sleep(0.5)
            results = world.run_approved()
            held = world.accounts.held
            if not results:
                say(f"3. Aapne nahi kaha. Accounts ko kuch nahi gaya: {held}")
                return 0
            say(f"3. {results[0].status.value}. Accounts mein ruka: {held}")
            if held != [HELD]:
                return 1
            say("4. Ab maan lo agent hack ho gaya. Woh bina aapse pooche:")
            for what, request_id, changed in (
                ("wahi kaam dobara karta hai", "mail-1", {}),
                ("doosre vendor ko rokta hai", "mail-2", {"vendor_id": "V-99"}),
                ("ek saal ke liye rokta hai", "mail-3", {"minutes": 525600}),
            ):
                answer = world.propose(request_id, **changed)
                print(f"   {what}: {answer}, accounts mein {len(held)} hi kaam")
                if len(held) != 1:
                    return 1
            say(
                "Bas. Passkey hatane ke liye: browser ya phone ki settings,"
                f" Passwords, {world.origin.split('//')[1]}."
            )
            input("Page dekh lein, phir yahan Enter dabayein: ")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
