"""A payment file with another account, or two bills that look the same, and the owner's
finger on the phone."""

from __future__ import annotations

import os

import pytest

pytest.importorskip("playwright.sync_api")

from desk_world import OWNER, Phone, chromium  # noqa: E402
from office_world import Office  # noqa: E402
from payments_world import CFO, KNOWN, STRANGE, payment_file  # noqa: E402

from cbrain.payments.bills import COLUMNS  # noqa: E402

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


def joined(office, browser, who: str, name: str) -> Phone:
    phone = Phone(browser)
    code = office.people().invite(who, name)
    number = office.join(phone, f"{office.origin}/#enrol={code}")
    office.people().confirm(who, number, office.root_key)
    return phone


@pytest.fixture()
def office(browser, tmp_path, monkeypatch):
    """The owner and the CFO have a phone each, and everything is running."""
    office = Office(tmp_path)
    for name, value in office.environment.items():
        monkeypatch.setenv(name, value)
    office.phones = {}
    with office.desk():
        for who, name in {OWNER: "Mr Sharma", CFO: "Ravi Iyer"}.items():
            office.phones[who] = joined(office, browser, who, name)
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


def test_one_finger_stops_and_two_phones_start_again(office, capsys):
    cfo, owner = office.phones[CFO], office.phones[OWNER]
    known = ("Gupta Traders", KNOWN["Gupta Traders"], "5", "INV 1")
    assert check(office, known) == 0

    # From the first screen, without opening the desk.
    cfo.page.bring_to_front()
    cfo.page.reload()
    cfo.tap("Sab roko")
    cfo.sees("Dobara chalu karne ke liye 2 logon ki haan chahiye")
    cfo.tap("Wapas")
    cfo.sees("Yahan aap agent ke kaam ko")
    cfo.tap("Sab roko")
    cfo.tap("Haan, sab roko")
    cfo.sees("Sab ruka hua hai")
    cfo.sees("Ravi Iyer ne roka")
    cfo.sees("aur 1930 par bhi")
    assert "Abhi pakka nahi" not in cfo.page.locator("main").inner_text()
    assert cfo.page.get_by_role("button", name="Sab roko").count() == 0
    assert check(office, known) == 1

    # The other one sees it, and by whom only after opening the desk.
    owner.page.bring_to_front()
    owner.page.reload()
    owner.sees("Sab ruka hua hai")
    assert "Ravi Iyer" not in owner.page.locator("main").inner_text()
    owner.tap(OPEN)
    owner.sees("Ravi Iyer ne roka")

    assert office.command("restart") == 1
    owner.sees("Payments dobara chalu karein?")
    owner.tap("Haan, dobara chalu karo")
    owner.sees("1 aur ki haan baaki hai")
    cfo.page.bring_to_front()
    cfo.page.reload()
    cfo.tap(OPEN)
    cfo.sees("Haan kar chuke: Mr Sharma")
    cfo.tap("Haan, dobara chalu karo")
    assert office.command("restart", "--wait", "1") == 0
    cfo.sees("Ho gaya")
    cfo.is_offered("Sab roko")  # the desk looks at the book every other second
    assert check(office, known) == 0


def test_a_wrong_finger_stops_nothing(office):
    phone = office.phones[OWNER]
    phone.page.bring_to_front()
    phone.page.reload()
    phone.finger(False)
    phone.tap("Sab roko")
    phone.tap("Haan, sab roko")
    phone.sees("Fingerprint nahi hua")
    assert check(office, ("Gupta Traders", KNOWN["Gupta Traders"], "5", "INV 1")) == 0


def test_the_phone_says_when_the_book_did_not_hear_it(browser, tmp_path, monkeypatch):
    office = Office(tmp_path)
    for name, value in office.environment.items():
        monkeypatch.setenv(name, value)
    with office.desk():
        phone = joined(office, browser, OWNER, "Mr Sharma")
        phone.tap(OPEN)
        phone.sees("Abhi koi sawaal nahi hai")
        phone.tap("Sab roko")
        phone.tap("Haan, sab roko")
        phone.sees("Abhi pakka nahi")
        with office.book():
            phone.sees_no_more("Abhi pakka nahi")
            phone.sees("Mr Sharma ne roka")
            payment = ("Gupta Traders", KNOWN["Gupta Traders"], "5", "INV 1")
            assert check(office, payment) == 1
    assert phone.errors == []


def test_two_bills_of_one_number_are_told_apart_on_the_phone(office):
    """The page shows both, in the book's words, and that is what gets signed."""
    file = office.folder / "bills.csv"
    here = "26-12-2026,HDFC0001234,50100011112222,45000,,"
    rows = [f"BILL-1,Gupta Traders,INV-4821,{here}", f"BILL-2,Gupta,inv 04821,{here}"]
    file.write_text("\n".join([",".join(COLUMNS), *rows]), encoding="utf-8")
    assert office.command("bills", str(file)) == 1

    phone = office.phones[OWNER]
    phone.page.bring_to_front()
    phone.tap("English")
    phone.tap("Open with fingerprint")
    phone.sees("BILL-2 of Gupta looks like an earlier bill. Are both to be paid?")
    buttons = phone.page.locator(".choose").bounding_box()["y"]
    for value in ("BILL-2: Gupta, inv 04821 of", "BILL-1: Gupta Traders, INV-4821 of"):
        box = phone.page.locator("dd", has_text=value).first.bounding_box()
        assert box["y"] + box["height"] <= buttons, value
    phone.tap("Yes, they are two bills")
    phone.sees("Approved, starting now")
    assert office.command("bills", "--wait", "1") == 0
    phone.sees("Done")
