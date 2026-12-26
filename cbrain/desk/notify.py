"""Tell the people that a question waits. Only that: no name, no amount.

One HTTPS POST of JSON to an address that the operator names, which is how Telegram,
Slack and the SMS and WhatsApp services take a message. The address holds a token, so
it comes from the environment.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from cbrain.execution.approval import QuestionState, SqliteApprovals

log = logging.getLogger("cbrain.desk")
Send = Callable[[bytes], None]


class Notifier:
    def __init__(
        self,
        *,
        approvals: SqliteApprovals,
        link: str,
        body: Mapping[str, Any],
        send: Send,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._approvals, self._link, self._body = approvals, link, body
        self._send, self._clock = send, clock
        self._told: set[tuple[str, float]] = set()
        self._not_before, self._wait = 0.0, 0.0

    def look(self) -> bool:
        """One look. True if a message went out."""
        waiting = {
            (question.intent.request_id, question.asked_at)
            for question in self._approvals.questions(QuestionState.WAITING)
        }
        self._told &= waiting
        if not waiting - self._told or self._clock() < self._not_before:
            return False
        try:
            self._send(json.dumps(_filled(self._body, self._link)).encode())
        except Exception as exc:
            # Never the address: it holds the token.
            log.warning("the message did not go out: %s", type(exc).__name__)
            self._wait = min(max(self._wait * 2, 5.0), 300.0)
            self._not_before = self._clock() + self._wait
            return False
        self._told, self._wait = waiting, 0.0
        return True


def post_to(address: str) -> Send:
    if not address.startswith("https://"):
        raise ValueError("messages go to an https address")

    def send(body: bytes) -> None:
        request = urllib.request.Request(
            address, data=body, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            response.read(1024)

    return send


def _filled(value: Any, link: str) -> Any:
    if isinstance(value, str):
        return value.replace("{link}", link)
    if isinstance(value, Mapping):
        return {key: _filled(item, link) for key, item in value.items()}
    if isinstance(value, list):
        return [_filled(item, link) for item in value]
    return value


__all__ = ["Notifier", "post_to"]
