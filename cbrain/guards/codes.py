"""What the mail guard may say, for PrivateVault's guards file. The owner reads these
sentences on the phone, and never a word from a mail."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

MAIL_GUARD = "mail-guard"
CAME, SENDER = "ACCOUNT_CAME_BY_MAIL", "SENDER_NOT_THE_VENDOR"


def mail_guard(mode: str, covers: Sequence[str]) -> dict[str, Any]:
    return {
        "id": MAIL_GUARD,
        "mode": mode,
        "covers": list(covers),
        "silent_after_seconds": 900,
        "most_open": 1000,
        "codes": {
            CAME: {
                "about": "bank account",
                "then": "hold",
                "says": "This account came by mail. It was not in the vendor book.",
            },
            SENDER: {
                "about": "bank account",
                "then": "stop",
                "says": "The mail with this account did not come from the vendor's"
                " address.",
            },
        },
    }
