"""A payment file with another account, and the owner's finger on the phone."""

from __future__ import annotations

import os

import pytest

pytest.importorskip("playwright.sync_api")

from desk_world import OWNER, DeskWorld, Phone, chromium  # noqa: E402
from payments_world import KNOWN, STRANGE, PaymentsWorld, payment_file  # noqa: E402


class Office(DeskWorld, PaymentsWorld):
    """Desk, payment check, vendor book, sidecar and PrivateVault."""


@pytest.fixture()
def browser():
    try:
        with chromium() as started:
            yield started
    except Exception as exc:
        if os.environ.get("CBRAIN_BROWSER") == "1":
            raise
        pytest.skip(f"no browser here: {type(exc).__name__}")


def test_the_file_is_ready_only_after_the_owners_finger(
    browser, tmp_path, monkeypatch, capsys
):
    office = Office(tmp_path)
    for name, value in office.environment.items():
        monkeypatch.setenv(name, value)
    with office.desk():
        phone = Phone(browser)
        code = office.people().invite(OWNER, "Mr Sharma")
        number = office.join(phone, f"{office.origin}/#enrol={code}")
        office.people().confirm(OWNER, number, office.root_key)
        with office.privatevault(), office.book(), office.sidecar():
            file = tmp_path / "today.csv"
            payments = [
                ("Verma Steel", KNOWN["Verma Steel"], "9999", "INV 2"),
                ("Gupta Trader", STRANGE, "125000", "INV 1"),
            ]
            file.write_text(payment_file(*payments), encoding="utf-8")
            assert office.command("check", str(file)) == 1
            assert list(office.ready.iterdir()) == []

            phone.tap("Fingerprint se kholein")
            phone.sees(f"Gupta Trader naya vendor hai. Account {STRANGE.number} par")
            # What gets signed is on the screen before anybody can tap.
            buttons = phone.page.locator(".choose").bounding_box()["y"]
            for value in (STRANGE.number, STRANGE.ifsc):
                box = phone.page.locator("dd", has_text=value).first.bounding_box()
                assert box["y"] + box["height"] <= buttons, value
            phone.sees("Naam purane vendor jaisa hai, par account unka nahi hai")
            phone.sees("₹1,25,000")
            phone.sees(STRANGE.number)
            phone.tap("Haan, inhe paisa bhej sakte hain")
            phone.sees("Haan ho gayi")

            assert office.command("check", str(file), "--wait", "1") == 0
            (ready,) = office.ready.iterdir()
            assert ready.read_bytes() == file.read_bytes()
            phone.sees("Ho gaya")
    assert phone.errors == []
