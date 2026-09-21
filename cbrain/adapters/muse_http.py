"""WSGI endpoint for our experimental Muse proposal contract.

TLS, authentication, rate limits, and request deadlines belong to the ingress.
The mandatory binding callback resolves a tenant bridge and stable invocation
from authenticated server state. This module never trusts body-supplied identity.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from cbrain.adapters.muse import (
    MAX_PROPOSAL_BYTES,
    MuseInvocation,
    MuseProposalBridge,
)
from cbrain.contracts import ExecutionStatus


@dataclass(frozen=True, slots=True)
class MuseRequestBinding:
    bridge: MuseProposalBridge
    invocation: MuseInvocation


BindRequest = Callable[[dict[str, Any]], MuseRequestBinding]
StartResponse = Callable[[str, list[tuple[str, str]]], Any]


class MuseProposalApplication:
    """Expose POST /v1/muse/actions with no unauthenticated default mode."""

    def __init__(self, *, bind_request: BindRequest) -> None:
        if not callable(bind_request):
            raise ValueError("an authenticated request binding is required")
        self._bind_request = bind_request

    def __call__(
        self, environ: dict[str, Any], start_response: StartResponse
    ) -> list[bytes]:
        if environ.get("PATH_INFO") != "/v1/muse/actions":
            return _response(start_response, "404 Not Found", {"error": "not_found"})
        if environ.get("REQUEST_METHOD") != "POST":
            return _response(
                start_response, "405 Method Not Allowed", {"error": "post_required"}
            )
        try:
            binding = self._bind_request(environ)
            if not isinstance(binding, MuseRequestBinding):
                raise ValueError("invalid binding")
        except Exception:
            return _response(
                start_response, "401 Unauthorized", {"error": "authentication_required"}
            )
        if environ.get("CONTENT_TYPE", "").split(";", 1)[0].strip() != (
            "application/json"
        ):
            return _response(
                start_response, "415 Unsupported Media Type", {"error": "json_required"}
            )
        try:
            length_text = environ.get("CONTENT_LENGTH", "")
            if not isinstance(length_text, str) or not length_text.isdecimal():
                raise ValueError("length required")
            length = int(length_text)
            if not 0 < length <= MAX_PROPOSAL_BYTES:
                raise ValueError("invalid length")
            raw = environ["wsgi.input"].read(length)
            if not isinstance(raw, bytes) or len(raw) != length:
                raise ValueError("incomplete body")
        except Exception:
            return _response(
                start_response, "400 Bad Request", {"error": "invalid_body"}
            )
        result = binding.bridge.execute(raw, binding.invocation)
        status = {
            ExecutionStatus.EXECUTED: "200 OK",
            ExecutionStatus.BLOCKED: "403 Forbidden",
            ExecutionStatus.REVIEW_REQUIRED: "202 Accepted",
            ExecutionStatus.CONTROL_FAILURE: "503 Service Unavailable",
            ExecutionStatus.INDETERMINATE: "409 Conflict",
        }[result.status]
        return _response(
            start_response,
            status,
            {
                "status": result.status.value,
                "request_id": result.request_id,
                "decision_id": result.decision_id,
                "tool_executed": result.tool_executed,
                "reason": result.reason,
                "retryable": False,
            },
        )


def _response(
    start_response: StartResponse, status: str, payload: dict[str, Any]
) -> list[bytes]:
    body = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
    start_response(
        status,
        [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
        ],
    )
    return [body]
