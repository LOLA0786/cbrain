"""The web server behind the phone page.

It shows the questions to people who may approve, and takes back what they signed. It
cannot approve anything itself. But it serves the page that asks for the fingerprint,
so whoever controls this server controls what the page does: run it apart from the
agents.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from importlib import import_module, resources
from typing import Any
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from cbrain.desk.people import STOP_SPEC, DeskError, Draft, People, Person
from cbrain.desk.rules import Rules
from cbrain.desk.stop import Switch
from cbrain.desk.wording import LANGUAGES, Wording
from cbrain.execution.approval import (
    ApprovalError,
    NewWarning,
    Question,
    QuestionState,
    SqliteApprovals,
)
from cbrain.payments.company import RESTART

COOKIE = "__Host-desk"
SESSION_SECONDS = 10 * 60
NONCE_SECONDS = 2 * 60
DRAFT_SECONDS = 2 * 60
RECENT_SECONDS = 24 * 60 * 60
MAX_BODY = 32 * 1024
MAX_OPEN = 1000
LOGIN_SPEC = "cbrain-desk-login/0.1"
ENROL_SPEC = "cbrain-desk-enrol/0.1"

_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
}
_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self';"
        " connect-src 'self'; manifest-src 'self'; base-uri 'none';"
        " form-action 'none'; frame-ancestors 'none'"
    ),
    "Cache-Control": "no-store",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": (
        "publickey-credentials-get=(self), publickey-credentials-create=(self),"
        " camera=(), microphone=(), geolocation=()"
    ),
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
}


class _Refused(DeskError):
    def __init__(self, status: int, reason: str, code: str = "") -> None:
        super().__init__(reason, code)
        self.status = status


@dataclass(slots=True)
class _Kept[T]:
    """Things that are good for one use and a short time."""

    seconds: float
    clock: Callable[[], float]
    items: dict[str, tuple[float, T]] = field(default_factory=dict)

    def put(self, value: T) -> str:
        now = self.clock()
        self.items = {k: v for k, v in self.items.items() if v[0] > now}
        if len(self.items) >= MAX_OPEN:
            raise _Refused(503, "too many at once")
        name = secrets.token_urlsafe(32)
        self.items[name] = (now + self.seconds, value)
        return name

    def take(self, name: str) -> T | None:
        until, value = self.items.pop(name, (0.0, None))
        return value if until > self.clock() else None


@dataclass(slots=True)
class _Session:
    public_key: str
    until: float


class Desk:
    def __init__(
        self,
        *,
        origin: str,
        people: People,
        approvals: SqliteApprovals,
        wording: Wording,
        rules: Rules | None = None,
        switch: Switch | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.switch = switch
        self.origin, self.host = origin, urlsplit(origin).netloc
        self.people, self.approvals, self.wording = people, approvals, wording
        self.rules, self.clock = rules or Rules(), clock
        self._authority = import_module("agent_dna.authority_v01")
        self._sessions: dict[str, _Session] = {}
        self._nonces: _Kept[bool] = _Kept(NONCE_SECONDS, clock)
        self._drafts: _Kept[tuple[Person, Draft, dict[str, Any]]] = _Kept(
            DRAFT_SECONDS, clock
        )

    # ------------------------------------------------------------- without login

    def hello(self, _: Mapping[str, Any]) -> dict[str, Any]:
        # Who has stopped it is for those who are in.
        stop = {k: v for k, v in self.stops().items() if k not in ("by", "at")}
        return {"organisation": self.people.organisation_id, "stop": stop}

    def enrol(self, body: Mapping[str, Any]) -> dict[str, Any]:
        document = self._signed_by_phone(body, ENROL_SPEC, "code")
        device = body.get("device", "")
        if not isinstance(device, str):
            raise _Refused(400, "device is text")
        number = self.people.enrol(document["code"], body["public_key"], device)
        return {"number": number}

    def nonce(self, _: Mapping[str, Any]) -> dict[str, Any]:
        return {"nonce": self._nonces.put(True)}

    def login(self, body: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
        """The phone signs a number used once, with the key that signs approvals."""
        if not self._nonces.take(_text(body, "nonce")):
            raise _Refused(401, "this took too long", "late")
        self._signed_by_phone(body, LOGIN_SPEC, "nonce")
        person = self.people.person(body["public_key"])
        if person is None:
            raise _Refused(403, "this phone may not approve", "not_allowed")
        now = self.clock()
        self._sessions = {k: s for k, s in self._sessions.items() if s.until > now}
        token = secrets.token_urlsafe(32)
        self._sessions[_digest(token)] = _Session(
            person.public_key, now + SESSION_SECONDS
        )
        return {"name": person.name}, token

    def stop(self, body: Mapping[str, Any]) -> None:
        """Anybody who may approve may stop everything, without a login first. The
        signature says who it was."""
        if self.switch is None:
            raise _Refused(404, "this desk has no switch")
        if not self._nonces.take(_text(body, "nonce")):
            raise _Refused(401, "this took too long", "late")
        paper = self._signed_by_phone(body, STOP_SPEC, "nonce")
        person = self.people.person(body["public_key"])
        if person is None:
            raise _Refused(403, "this phone may not approve", "not_allowed")
        self.switch.stop(person, paper)

    def stops(self) -> dict[str, Any]:
        """For the phone: is there a switch, is it off, and how many put it on again."""
        if self.switch is None:
            return {}
        now = self.switch.now()
        state = {"needed": self.rules.needed(RESTART), "stopped": now is not None}
        return state | ({"by": now.by, "at": now.at, "sure": now.sure} if now else {})

    def _answerable(self, capability: str) -> bool:
        """While everything is stopped, only whether to start again."""
        return capability == RESTART or not self.stops().get("stopped")

    # ---------------------------------------------------------------- with login

    def who(self, token: str | None) -> Person:
        session = self._sessions.get(_digest(token or ""))
        if session is None or session.until <= self.clock():
            raise _Refused(401, "please open the desk with your fingerprint")
        # Looked up each time: who was removed is out at once.
        person = self.people.person(session.public_key)
        if person is None:
            raise _Refused(403, "this phone may not approve", "not_allowed")
        return person

    def leave(self, token: str | None) -> None:
        self._sessions.pop(_digest(token or ""), None)

    def questions(self, person: Person, body: Mapping[str, Any]) -> dict[str, Any]:
        language = _language(body)
        waiting = [
            {
                "request_id": question.intent.request_id,
                "presentation": self.wording.presentation(question, language),
                "action": dict(question.execution_action),
                "again": question.reason
                if "approval refused" in question.reason
                else "",
                "expires_at": question.expires_at,
                "needed": self.rules.needed(question.intent.capability),
                "signed_by": [self.people.name_of(who) for who in question.signed_by],
                "yours": person.principal in question.signed_by,
            }
            for question in self.approvals.questions(QuestionState.WAITING)
            if self.rules.may(person.principal, question.intent.capability)
            and self._answerable(question.intent.capability)
        ]
        open_now = {question["request_id"] for question in waiting}
        recent = []
        for request_id, seen in self.people.answered(
            person, self.clock() - RECENT_SECONDS
        ):
            try:
                state = self.approvals.question(request_id).state.value
            except ApprovalError:
                continue
            if request_id not in open_now:
                recent.append(
                    {"request_id": request_id, "ask": seen["ask"], "state": state}
                )
        return {
            "waiting": waiting,
            "recent": recent,
            "now": self.clock(),
            "stop": self.stops(),
        }

    def draft(self, person: Person, body: Mapping[str, Any]) -> dict[str, Any]:
        question = self._question(body)
        capability = question.intent.capability
        if not self.rules.may(person.principal, capability):
            raise _Refused(403, "this is for somebody else to approve", "not_yours")
        if not self._answerable(capability):
            raise _Refused(409, "everything is stopped", "stopped")
        if question.state is not QuestionState.WAITING:
            raise _Refused(409, f"this question is {question.state.value}", "answered")
        decision = _text(body, "decision")
        if decision not in ("APPROVE", "DENY"):
            raise _Refused(400, "the decision must be APPROVE or DENY")
        presentation = self.wording.presentation(question, _language(body))
        draft = self.people.draft(
            person,
            request_id=question.intent.request_id,
            execution_action=question.execution_action,
            presentation=presentation,
            evidence=question.intent.evidence,
            decision=decision,
            # With several to sign, the first signature waits for the last.
            good_until=(
                question.expires_at if self.rules.needed(capability) > 1 else None
            ),
        )
        return {
            "draft": self._drafts.put((person, draft, presentation)),
            "request": dict(draft.request),
            "artifact": dict(draft.artifact),
        }

    def answer(self, person: Person, body: Mapping[str, Any]) -> dict[str, Any]:
        found = self._drafts.take(_text(body, "draft"))
        if found is None or found[0] != person:
            raise _Refused(409, "this took too long", "late")
        _, draft, presentation = found
        approval = self.people.signed(draft, _text(body, "signature"))
        request_id = draft.request["request_id"]
        capability = self.approvals.question(request_id).intent.capability
        state = self.approvals.answer(
            request_id,
            approval,
            warnings=presentation["warnings"],
            enough=lambda people: self.rules.enough(capability, people),
        )
        self.people.keep(request_id, person, presentation, approval)
        return {"state": state.value}

    # -------------------------------------------------------------------- parts

    def _question(self, body: Mapping[str, Any]) -> Question:
        return self.approvals.question(_text(body, "request_id"))

    def _signed_by_phone(
        self, body: Mapping[str, Any], spec: str, what: str
    ) -> dict[str, Any]:
        """A small document that the phone made and signed: for this desk, for this
        purpose. It cannot be taken for an approval, and no approval for it."""
        document = {
            "spec": spec,
            "origin": self.origin,
            what: _text(body, what),
            "signature": _text(body, "signature"),
        }
        try:
            self._authority.verify_document_signature(
                document,
                signature_field="signature",
                public_key=_text(body, "public_key"),
            )
        except _Refused:
            raise
        except Exception as exc:
            raise _Refused(401, "the signature is not good") from exc
        return document


def create_app(desk: Desk) -> Starlette:
    files = {
        path: resources.files(__package__).joinpath("static", name).read_bytes()
        for path, (name, _) in _FILES.items()
    }

    async def page(request: Request) -> Response:
        path = request.url.path
        return Response(files[path], media_type=_FILES[path][1])

    async def health(_: Request) -> Response:
        return Response("ok")

    def open_to_all(
        handler: Callable[[Mapping[str, Any]], dict[str, Any]],
    ) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            return JSONResponse(handler(await _body(request, desk.origin)))

        return endpoint

    def for_people(
        handler: Callable[[Person, Mapping[str, Any]], dict[str, Any]],
    ) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            body = await _body(request, desk.origin)
            person = desk.who(request.cookies.get(COOKIE))
            return JSONResponse(handler(person, body))

        return endpoint

    async def login(request: Request) -> Response:
        answer, token = desk.login(await _body(request, desk.origin))
        response = JSONResponse(answer)
        response.set_cookie(
            COOKIE,
            token,
            max_age=SESSION_SECONDS,
            path="/",
            secure=True,
            httponly=True,
            samesite="strict",
        )
        return response

    async def stop(request: Request) -> Response:
        desk.stop(await _body(request, desk.origin))
        assert desk.switch is not None
        await run_in_threadpool(desk.switch.tell)
        return JSONResponse({"stop": desk.stops()})

    async def leave(request: Request) -> Response:
        await _body(request, desk.origin)
        desk.leave(request.cookies.get(COOKIE))
        response = JSONResponse({})
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
        return response

    async def refused(_: Request, exc: Exception) -> Response:
        status = exc.status if isinstance(exc, _Refused) else 409
        code = "new_warning" if isinstance(exc, NewWarning) else "answered"
        code = exc.code if isinstance(exc, DeskError) else code
        return JSONResponse({"error": str(exc), "code": code}, status_code=status)

    def post(path: str, endpoint: Callable[[Request], Awaitable[Response]]) -> Route:
        return Route(f"/api/{path}", endpoint, methods=["POST"])

    app = Starlette(
        routes=[
            *(Route(path, page) for path in _FILES),
            Route("/health", health),
            post("hello", open_to_all(desk.hello)),
            post("enrol", open_to_all(desk.enrol)),
            post("nonce", open_to_all(desk.nonce)),
            post("login", login),
            post("stop", stop),
            post("leave", leave),
            post("questions", for_people(desk.questions)),
            post("draft", for_people(desk.draft)),
            post("answer", for_people(desk.answer)),
        ],
        exception_handlers={
            DeskError: refused,
            ApprovalError: refused,
        },
    )
    app.add_middleware(_Guard, host=desk.host)
    return app


class _Guard:
    """Only this desk's own name, and the headers on every answer."""

    def __init__(self, app: Any, host: str) -> None:
        self.app, self.host = app, host

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message["headers"],
                    *((k.lower().encode(), v.encode()) for k, v in _HEADERS.items()),
                ]
            await send(message)

        hosts = [v.decode("latin-1") for k, v in scope["headers"] if k == b"host"]
        if scope["path"] != "/health" and hosts != [self.host]:
            wrong = Response("this is not the name of this desk", status_code=421)
            await wrong(scope, receive, with_headers)
            return
        await self.app(scope, receive, with_headers)


async def _body(request: Request, origin: str) -> dict[str, Any]:
    if request.headers.get("origin") != origin:
        raise _Refused(403, "this request came from another page")
    if request.headers.get("content-type") != "application/json":
        raise _Refused(415, "JSON only")
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise _Refused(413, "too much")
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise _Refused(400, "this is not JSON") from exc
    if not isinstance(body, dict):
        raise _Refused(400, "this is not an object")
    return body


def _text(body: Mapping[str, Any], name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value:
        raise _Refused(400, f"{name} is missing")
    return value


def _language(body: Mapping[str, Any]) -> str:
    language = _text(body, "language")
    if language not in LANGUAGES:
        raise _Refused(400, "this language is not here")
    return language


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


__all__ = ["COOKIE", "Desk", "create_app"]
