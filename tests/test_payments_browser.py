"""A payment file with another account, and the owner's finger on the phone."""

from __future__ import annotations

import os

import pytest

pytest.importorskip("playwright.sync_api")

from desk_world import OWNER, Phone, chromium  # noqa: E402
from office_world import Office  # noqa: E402
from payments_world import CFO, KNOWN, STRANGE, payment_file  # noqa: E402

OPEN = "Fingerprint se kholein"


@pytest.fixture()
def browser():
    try:
        with chromium() as started:
            yield started
    except Exception as exc:
        if os.environ.get("CBRAIN_BROWSER") == "1":
            raise
        pytest.skip(f"no browser here: {type(exc).__name__}")


@pytest.fixture()
def office(browser, tmp_path, monkeypatch):
    """The owner and the CFO have a phone each, and everything is running."""
    office = Office(tmp_path)
    for name, value in office.environment.items():
        monkeypatch.setenv(name, value)
    office.phones = {}
    with office.desk():
        for who, name in {OWNER: "Mr Sharma", CFO: "Ravi Iyer"}.items():
            phone = office.phones[who] = Phone(browser)
            code = office.people().invite(who, name)
            number = office.join(phone, f"{office.origin}/#enrol={code}")
            office.people().confirm(who, number, office.root_key)
        with office.privatevault(), office.book(), office.sidecar():
            yield office
    assert [phone.errors for phone in office.phones.values()] == [[], []]


def check(office, *payments, wait: str = "0") -> int:
    file = office.folder / "today.csv"
    file.write_text(payment_file(*payments), encoding="utf-8")
    return office.command("check", str(file), "--wait", wait)


def test_the_file_is_ready_only_after_the_owners_finger(office):
    payments = [
        ("Verma Steel", KNOWN["Verma Steel"], "9999", "INV 2"),
        ("Gupta Trader", STRANGE, "125000", "INV 1"),
    ]
    assert check(office, *payments) == 1
    assert list(office.ready.iterdir()) == []

    phone = office.phones[OWNER]
    phone.page.bring_to_front()
    phone.tap(OPEN)
    phone.sees("Gupta Trader naya vendor hai")
    phone.sees("Naam purane vendor jaisa hai, par account unka nahi hai")
    # What gets signed is on the screen before anybody can tap.
    buttons = phone.page.locator(".choose").bounding_box()["y"]
    for value in ("₹1,25,000", STRANGE.number, STRANGE.ifsc, "₹5,00,000"):
        box = phone.page.locator("dd", has_text=value).first.bounding_box()
        assert box["y"] + box["height"] <= buttons, value
    # The rest is one tap away.
    assert not phone.page.get_by_text("Vendor number").is_visible()
    phone.page.get_by_text("Poori jaankari").click()
    assert phone.page.get_by_text("Vendor number").is_visible()
    phone.tap("Haan, inhe paisa bhej sakte hain")
    phone.sees("Haan ho gayi")

    assert check(office, *payments, wait="1") == 0
    (ready,) = office.ready.iterdir()
    assert ready.read_bytes() == (office.folder / "today.csv").read_bytes()
    phone.sees("Ho gaya")


def test_two_phones_for_a_large_payment(office):
    payment = ("Gupta Traders", STRANGE, "20000000", "INV 1")
    assert check(office, payment) == 1
    cfo, owner = office.phones[CFO], office.phones[OWNER]
    cfo.page.bring_to_front()
    cfo.tap(OPEN)
    cfo.sees("2 logon ki haan chahiye")
    cfo.tap("Haan, naya account sahi hai")
    cfo.sees("Aapki haan mil gayi. 1 aur ki haan baaki hai")
    assert cfo.page.get_by_role("button", name="Haan, naya account").count() == 0
    assert check(office, payment) == 1

    owner.page.bring_to_front()
    owner.tap(OPEN)
    owner.sees("Haan kar chuke: Ravi Iyer")
    owner.tap("Haan, naya account sahi hai")
    owner.sees("Haan ho gayi")
    assert check(office, payment, wait="1") == 0
    cfo.sees("Ho gaya")
