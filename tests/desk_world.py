"""The desk as a process of its own, and a phone: Chromium with a fingerprint sensor
that the test controls. Never imported by cbrain/.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from sidecar_world import AGENT, HOLD, ORG, World, free_port, process

from cbrain import ActionIntent
from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport
from cbrain.desk.cli import main as desk_command
from cbrain.desk.people import People
from cbrain.execution.approval import run_approved

playwright_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[1]
OWNER = f"mr-sharma@{ORG}"
HELD = {"vendor_id": "V-17", "vendor_name": "Gupta Traders", "minutes": 1440}
SEEN = {
    "old_account": "HDFC0001234 / 50100011112222",
    "new_account": "WXYZ0004321 / 000405060708",
    "sender": "accounts@gupta-traders-pay.example",
}


class Phone:
    """One phone: its browser, its passkeys, its finger."""

    def __init__(self, browser: Any, *, prf: bool = True) -> None:
        self.context = browser.new_context(
            viewport={"width": 390, "height": 844},
            device_scale_factor=2,
            has_touch=True,
            is_mobile=True,
        )
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on(
            "console",
            lambda message: (
                self.errors.append(message.text)
                if "Content Security Policy" in message.text
                else None
            ),
        )
        self._devtools = self.context.new_cdp_session(self.page)
        self._devtools.send("WebAuthn.enable")
        self._sensor = self._devtools.send(
            "WebAuthn.addVirtualAuthenticator",
            {
                "options": {
                    "protocol": "ctap2",
                    "ctap2Version": "ctap2_1",
                    "transport": "internal",
                    "hasResidentKey": True,
                    "hasUserVerification": True,
                    "isUserVerified": True,
                    "hasPrf": prf,
                    "automaticPresenceSimulation": True,
                }
            },
        )["authenticatorId"]

    def finger(self, right: bool) -> None:
        self._devtools.send(
            "WebAuthn.setUserVerified",
            {"authenticatorId": self._sensor, "isUserVerified": right},
        )

    def tap(self, name: str) -> None:
        self.page.get_by_role("button", name=name, exact=True).click()

    def sees(self, words: str, seconds: float = 15) -> None:
        playwright_api.expect(self.page.locator("main")).to_contain_text(
            words, timeout=seconds * 1000
        )

    def is_offered(self, name: str, seconds: float = 15) -> None:
        button = self.page.get_by_role("button", name=name, exact=True)
        playwright_api.expect(button).to_be_visible(timeout=seconds * 1000)

    def sees_no_more(self, words: str, seconds: float = 15) -> None:
        playwright_api.expect(self.page.locator("main")).not_to_contain_text(
            words, timeout=seconds * 1000
        )


WARNING = "A mail that the vendor did not send asked for this."


class DeskWorld(World):
    """`World`, where the owner approves on a phone and in no other way."""

    guards = (
        {
            "id": "mail-guard",
            "mode": "enforce",
            "covers": ["hold-a-vendor"],
            "silent_after_seconds": 3600,
            "most_open": 50,
            "codes": {
                "MAIL_NOT_FROM_THE_VENDOR": {
                    "about": "vendor",
                    "then": "hold",
                    "says": WARNING,
                }
            },
        },
    )
    desk_environment: Mapping[str, str] = {}

    def __init__(self, folder: Path, port: int = 0, origin: str = "") -> None:
        self.desk_port = port or free_port()
        self.origin = origin or f"http://localhost:{self.desk_port}"
        self.desk_folder = folder / "desk"
        self.root_key = self.desk_folder / "root.key"
        self.desk_config = folder / "desk.json"
        example = json.loads((ROOT / "deploy/desk.example.json").read_text("utf-8"))
        example |= {
            "origin": self.origin,
            "listen": {"host": "127.0.0.1", "port": self.desk_port},
            "organisation_id": ORG,
            "folder": str(self.desk_folder),
            "approvals": str(folder / "approvals.db"),
            "wording": str(ROOT / "deploy/wording.example.json"),
        }
        for part in ("notify", "approval_policy", "stop"):
            del example[part]
        self.desk_config.write_text(json.dumps(example), encoding="utf-8")
        assert desk_command(["init", str(self.desk_config)]) == 0
        super().__init__(
            folder,
            approvers=self.desk_folder / "approvers.json",
            parameters=HELD,
        )

    @contextmanager
    def desk(self) -> Iterator[None]:
        with process(
            ["-m", "cbrain.desk.cli", "serve", str(self.desk_config)],
            self.desk_port,
            self.desk_environment,
            self.folder / "desk.log",
        ):
            yield

    def people(self) -> People:
        """The office, at the same folder as the desk."""
        return People(self.desk_folder)

    def join(self, phone: Phone, link: str) -> str:
        """The person opens the link and adds the phone. Returns the number."""
        phone.page.goto(link)
        phone.tap("Is phone ko jodein")
        phone.tap("Ek baar aur fingerprint")
        phone.sees("Yeh number office ko batayein")
        return phone.page.locator(".number").inner_text()

    def report(self, *vendors: str) -> None:
        """What the guard sends to PrivateVault. Without a vendor: "I have looked"."""
        code, key = "MAIL_NOT_FROM_THE_VENDOR", self.settings.api_keys["mail-guard"]
        findings = [{"code": code, "about": [vendor]} for vendor in vendors]
        answer = PrivateVaultHttpTransport(
            base_url=f"http://127.0.0.1:{self.ports['privatevault']}",
            headers_provider=lambda: {"X-API-Key": key},
            allow_insecure_localhost=True,
        ).post_json("/v1/guards/findings", {"findings": findings})
        assert answer.status_code == 202, answer

    def propose(self, request_id: str, **changed: Any) -> str:
        """The guard wants to hold a vendor, and asks."""
        action = ActionIntent.capture(
            request_id=request_id,
            agent_id=AGENT,
            framework="test",
            tool_name=HOLD,
            capability=HOLD,
            arguments=HELD | changed,
            context={"execution_id": f"run-{request_id}"},
            evidence=SEEN,
        )
        return self.runtime().execute(action, pytest.fail).status.value

    def run_approved(self) -> list[Any]:
        return run_approved(self.runtime(), self.approvals)


@contextmanager
def chromium() -> Iterator[Any]:
    with playwright_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("CBRAIN_CHROMIUM") or None,
            args=["--disable-background-networking", "--disable-component-update"],
        )
        yield browser
        browser.close()


__all__ = ["HELD", "ORG", "OWNER", "DeskWorld", "Phone", "chromium", "desk_command"]
