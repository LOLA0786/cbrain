"""An owner approves on a phone, and a vendor's payments stop.

Chromium in the size of a phone, with a fingerprint sensor under the test's control.
PrivateVault (secure profile), the sidecar and the desk are processes of their own.
Set CBRAIN_BROWSER=1 to make this a must; without a browser it is skipped.
"""

from __future__ import annotations

import json
import os
import sqlite3

import pytest

pytest.importorskip("playwright.sync_api")
sha256_digest = pytest.importorskip("agent_dna.authority_v01").sha256_digest

from desk_world import (  # noqa: E402
    HELD,
    ORG,
    OWNER,
    WARNING,
    DeskWorld,
    Phone,
    chromium,
    desk_command,
)

from cbrain.adapters.privatevault_http import PrivateVaultHttpTransport  # noqa: E402
from cbrain.execution.approval import QuestionState  # noqa: E402
from cbrain.guards.clearing import Clearing  # noqa: E402

YES, NO = "Haan, payment rokein", "Nahi, chalne dein"
OPEN = "Fingerprint se kholein"


@pytest.fixture(scope="module")
def browser():
    try:
        with chromium() as started:
            yield started
    except Exception as exc:
        if os.environ.get("CBRAIN_BROWSER") == "1":
            raise
        pytest.skip(f"no browser here: {type(exc).__name__}")


@pytest.fixture(scope="module")
def world(browser, tmp_path_factory):
    """The desk is running, and one phone was added, before PrivateVault starts."""
    world = DeskWorld(tmp_path_factory.mktemp("desk-world"))
    with world.desk():
        code = world.people().invite(OWNER, "Mr Sharma")
        world.phone = Phone(browser)
        number = world.join(world.phone, f"{world.origin}/#enrol={code}")
        world.people().confirm(OWNER, number, world.root_key)
        with world.privatevault(), world.sidecar():
            world.report()
            yield world
    world.accounts.shutdown()


@pytest.fixture()
def held(world):
    world.accounts.held.clear()
    return world.accounts.held


@pytest.fixture()
def phone(world, held):
    """The owner's phone, at the door, with nothing left over from before."""
    with sqlite3.connect(world.folder / "approvals.db") as db:
        db.execute("DELETE FROM approval_questions")
    with sqlite3.connect(world.desk_folder / "desk.db") as db:
        db.execute("DELETE FROM signatures")
    phone = world.phone
    phone.page.unroute_all()
    phone.page.bring_to_front()
    phone.page.goto(world.origin)
    phone.sees(OPEN)
    yield phone
    assert phone.errors == []


def state(world, request_id) -> QuestionState:
    return world.approvals.question(request_id).state


def test_a_fingerprint_stops_the_payments_once(world, phone, held):
    phone.tap(OPEN)
    phone.sees("Abhi koi sawaal nahi hai")
    assert world.propose("b-1") == "REVIEW_REQUIRED"
    # It comes by itself.
    phone.sees("Gupta Traders ka bank account badla hua lag raha hai")
    phone.sees("Unki payment 24 ghante rokein?")
    phone.sees("WXYZ0004321 / 000405060708")
    assert world.run_approved() == [] and held == []

    phone.tap(YES)
    phone.sees("Haan ho gayi")
    assert held == []  # the desk itself does nothing
    (result,) = world.run_approved()
    assert result.status.value == "EXECUTED", result.reason
    assert held == [HELD]
    phone.sees("Ho gaya")
    assert world.run_approved() == [] and world.propose("b-1") == "CONTROL_FAILURE"
    assert held == [HELD]

    # What the owner saw is kept, and its digest is in what they signed.
    with sqlite3.connect(world.desk_folder / "desk.db") as db:
        ((seen, signed),) = db.execute("SELECT presentation, approval FROM signatures")
    assert json.loads(signed)["artifact"]["presentation_digest"] == sha256_digest(
        json.loads(seen)
    )
    # The browser keeps the passkey's name, and nothing of the key.
    kept = phone.page.evaluate("Object.keys(localStorage)")
    assert set(kept) <= {"language", "passkey"}
    assert phone.page.evaluate("indexedDB.databases()") == []


def test_a_browser_that_forgot_the_passkeys_name_still_opens(world, phone):
    phone.page.evaluate("localStorage.clear()")
    phone.tap(OPEN)
    phone.sees("Abhi koi sawaal nahi hai")


def test_a_no_lets_the_payments_run(world, phone, held):
    world.propose("b-2")
    phone.tap(OPEN)
    phone.sees("Gupta Traders")
    phone.tap(NO)
    phone.sees("Nahi kiya gaya")
    assert world.run_approved() == [] and held == []
    assert state(world, "b-2") is QuestionState.REFUSED


def test_another_finger_signs_nothing(world, phone, held, browser):
    """With phones of its own: this sensor locks itself after a wrong finger."""
    world.propose("b-3")
    for good_at_the_door in (False, True):
        other = Phone(browser)
        code = world.people().invite(f"second@{ORG}", "Second")
        number = world.join(other, f"{world.origin}/#enrol={code}")
        world.people().confirm(f"second@{ORG}", number, world.root_key)
        other.finger(good_at_the_door)
        other.tap(OPEN)
        if good_at_the_door:
            other.sees("Gupta Traders")
            other.finger(False)
            other.tap(YES)
        other.sees("Fingerprint nahi hua")
        assert state(world, "b-3") is QuestionState.WAITING


def test_a_phone_that_was_not_added_sees_nothing(world, phone, browser):
    world.propose("b-4")
    stranger = Phone(browser)
    stranger.page.goto(world.origin)
    stranger.tap(OPEN)
    stranger.sees("Fingerprint nahi hua")  # it has no passkey for this desk
    code = world.people().invite(f"thief@{ORG}", "Thief")
    world.join(stranger, f"{world.origin}/#enrol={code}")
    stranger.tap(OPEN)
    stranger.sees("Is phone ko abhi haan kehne ki ijaazat nahi hai")
    assert "Gupta" not in stranger.page.content()


def test_a_phone_that_cannot_do_it_says_so_and_the_link_stays_good(
    world, phone, browser
):
    code = world.people().invite(f"old-phone@{ORG}", "Old Phone")
    old = Phone(browser, prf=False)
    old.page.goto(f"{world.origin}/#enrol={code}")
    old.tap("Is phone ko jodein")
    old.sees("Yeh phone ya browser isme nahi chalega")
    world.join(Phone(browser), f"{world.origin}/#enrol={code}")


def another_action(paper) -> None:
    paper["request"]["action"]["parameters"]["minutes"] = 525600


def another_text(paper) -> None:
    for part in ("request", "artifact"):
        paper[part]["presentation_digest"] = "sha256:" + "0" * 64


def another_digest(paper) -> None:
    for part in ("request", "artifact"):
        paper[part]["action_digest"] = "sha256:" + "0" * 64


def another_question(paper) -> None:
    for part in ("request", "artifact"):
        paper[part]["request_id"] = "b-0"


def another_answer(paper) -> None:
    paper["artifact"]["decision"] = "APPROVE"


def another_paper(paper) -> None:
    paper["artifact"]["approval_request_digest"] = "sha256:" + "0" * 64


def a_warning_not_shown(paper) -> None:
    for part in ("request", "artifact"):
        paper[part]["decision_input_digest"] = "sha256:" + "1" * 64


def a_warning_in_the_request(paper) -> None:
    paper["request"]["decision_input_digest"] = "sha256:" + "1" * 64


def a_warning_in_the_artifact(paper) -> None:
    paper["artifact"]["decision_input_digest"] = "sha256:" + "1" * 64


@pytest.mark.parametrize(
    "lie",
    [
        another_action,
        another_text,
        another_digest,
        another_question,
        another_answer,
        another_paper,
        a_warning_not_shown,
        a_warning_in_the_request,
        a_warning_in_the_artifact,
    ],
)
def test_a_paper_that_is_not_what_was_shown_is_not_signed(world, phone, held, lie):
    world.propose("b-5")
    phone.tap(OPEN)
    phone.sees("Gupta Traders")

    def change(route) -> None:
        paper = route.fetch().json()
        paper["artifact"]["approval_request_digest"] = None
        lie(paper)
        if paper["artifact"]["approval_request_digest"] is None:
            # A careful liar: the two halves fit each other.
            digest = sha256_digest(paper["request"])
            paper["artifact"]["approval_request_digest"] = digest
        route.fulfill(json=paper)

    answers: list[str] = []
    phone.page.route("**/api/draft", change)
    phone.page.on("request", lambda request: answers.append(request.url))
    phone.tap(NO if lie is another_answer else YES)
    phone.sees("Jo dikhaya gaya aur jo sign hona tha woh alag hai")
    assert not [url for url in answers if url.endswith("/answer")]
    assert state(world, "b-5") is QuestionState.WAITING


def test_a_guards_warning_is_read_before_the_yes(world, phone, held):
    world.report("V-66")
    world.propose("w-1", vendor_id="V-66")
    phone.tap(OPEN)
    phone.sees(WARNING)
    phone.sees("Your yes says that you have read this.")
    phone.tap(YES)
    phone.sees("Haan ho gayi")
    (result,) = world.run_approved()
    assert result.status.value == "EXECUTED", result.reason
    assert held == [HELD | {"vendor_id": "V-66"}]


def test_a_warning_after_the_yes_is_asked_again(world, phone, held):
    world.propose("w-2", vendor_id="V-67")
    phone.tap(OPEN)
    phone.sees("Gupta Traders")
    phone.sees_no_more(WARNING, 1)
    phone.tap(YES)
    phone.sees("Haan ho gayi")
    world.report("V-67")
    (result,) = world.run_approved()
    assert result.status.value == "REVIEW_REQUIRED" and held == []
    assert "APPROVAL_FINDINGS_MISMATCH" in world.approvals.question("w-2").reason
    phone.sees(WARNING)
    phone.sees("This came after the first yes, so you are asked again.")
    phone.sees_no_more("sha256:")
    phone.tap(NO)
    phone.sees("Nahi kiya gaya")
    assert world.run_approved() == [] and held == []


def test_a_warning_while_the_finger_is_on_its_way(world, phone, held):
    world.propose("w-4", vendor_id="V-70")
    phone.tap(OPEN)
    phone.sees("Gupta Traders")

    def meanwhile(route) -> None:
        world.report("V-70")
        assert world.propose("w-4", vendor_id="V-70") == "REVIEW_REQUIRED"
        route.continue_()

    phone.page.route("**/api/answer", meanwhile)
    phone.tap(YES)
    phone.sees("A new warning has just come.")
    # It comes by itself, and only now a yes counts.
    phone.sees(WARNING)
    phone.page.unroute_all()
    assert state(world, "w-4") is QuestionState.WAITING
    phone.tap(YES)
    phone.sees("Haan ho gayi")


def test_a_warning_cannot_be_hidden_or_changed_on_the_way(world, phone, held):
    """Whoever sits between the phone and the desk."""
    world.report("V-68")
    world.propose("w-3", vendor_id="V-68")

    def change(route) -> None:
        answer = route.fetch().json()
        for question in answer["waiting"]:
            question["presentation"]["warnings"] = []
        route.fulfill(json=answer)

    phone.page.route("**/api/questions", change)
    phone.tap(OPEN)
    phone.sees("Gupta Traders")
    phone.tap(YES)
    phone.sees("Jo dikhaya gaya aur jo sign hona tha woh alag hai")
    assert state(world, "w-3") is QuestionState.WAITING


def test_a_warning_is_ended_on_the_phone(world, phone):
    world.report("V-71")
    key = world.settings.api_keys["guards"]
    clearing = Clearing(
        PrivateVaultHttpTransport(
            base_url=f"http://127.0.0.1:{world.ports['privatevault']}",
            headers_provider=lambda: {"X-API-Key": key},
            allow_insecure_localhost=True,
        ),
        world.approvals,
        organisation_id=ORG,
        reader="guards",
    )

    def about_it() -> list[str]:
        listed = clearing.overview()["findings"]
        return [one["finding_id"] for one in listed if "V-71" in one["about"]]

    request_id, _ = clearing.ask(about_it(), "wrong")
    phone.tap(OPEN)
    phone.sees("End this warning?")
    phone.sees(f"vendor V-71: {WARNING}")
    phone.tap("Yes, end it")
    phone.sees("Haan ho gayi")
    assert clearing.hand_in(request_id) is QuestionState.DONE
    assert about_it() == []


def test_the_values_shown_are_those_that_get_signed(world, phone):
    """Even where the words around them lie."""
    world.propose("b-6")

    def change(route) -> None:
        answer = route.fetch().json()
        for question in answer["waiting"]:
            question["presentation"]["signed"] = [["minutes", "Kitne minute", "5"]]
        route.fulfill(json=answer)

    phone.page.route("**/api/questions", change)
    phone.tap(OPEN)
    phone.sees("Kitne minute1440")
    phone.sees("vendor_idV-17")


def test_the_vendors_name_is_text_whatever_is_in_it(world, phone, held):
    name = '<img src=x onerror=alert(1)> "\\\u2028\u202e\t\u007f क्\u200dष 😀 é'
    world.propose("b-7", vendor_name=name)
    phone.tap(OPEN)
    phone.sees("<img src=x onerror=alert(1)>")
    phone.sees("[U+202E]")
    assert phone.page.locator("main img").count() == 0
    # Both sides write the same bytes for it, or the signature would not hold.
    phone.tap(YES)
    phone.sees("Haan ho gayi")
    (result,) = world.run_approved()
    assert result.status.value == "EXECUTED", result.reason
    assert held[0]["vendor_name"] == name


def test_the_other_owner_was_faster(world, phone):
    world.propose("b-8")
    phone.tap(OPEN)
    phone.sees("Gupta Traders")
    # Its next look at the questions does not come through.
    phone.page.route("**/api/questions", lambda route: route.abort())
    with sqlite3.connect(world.folder / "approvals.db") as db:
        db.execute("UPDATE approval_questions SET state='REFUSED'")
    phone.tap(YES)
    phone.sees("Is sawaal ka jawab ho chuka hai")


def test_the_three_languages(world, phone):
    world.propose("b-9")
    phone.tap(OPEN)
    phone.sees("Gupta Traders")
    phone.tap("हिन्दी")
    phone.sees("उनकी पेमेंट 24 घंटे रोकें?")
    phone.tap("English")
    phone.sees("Hold their payments for 24 hours?")
    phone.page.reload()
    phone.sees("Open with fingerprint")
    phone.tap("Hinglish")
    phone.sees(OPEN)


def test_the_whole_page_fits_a_small_phone(world, phone):
    world.report("V-69")
    world.propose("b-10", vendor_id="V-69", vendor_name="Shree Venkateshwara" * 6)
    with sqlite3.connect(world.folder / "approvals.db") as db:
        reason = f"approval refused: APPROVAL_UNKNOWN (sha256:{'0' * 64})"
        db.execute("UPDATE approval_questions SET reason=?", (reason,))
    phone.page.set_viewport_size({"width": 320, "height": 568})
    try:
        phone.tap(OPEN)
        phone.sees("Shree")
        phone.sees("APPROVAL_UNKNOWN")
        # Not against innerWidth: a phone zooms out when something is too wide.
        assert phone.page.evaluate("document.documentElement.scrollWidth") <= 320
        for name in (YES, NO):
            box = phone.page.get_by_role("button", name=name).bounding_box()
            assert box["height"] >= 48 and box["y"] + box["height"] <= 568
    finally:
        phone.page.set_viewport_size({"width": 390, "height": 844})


def test_removed_is_removed(world, phone, browser, capsys):
    """The last one: the owner's phone is lost."""
    world.propose("b-11")
    phone.tap(OPEN)
    phone.sees("Gupta Traders")
    assert desk_command(["remove", str(world.desk_config), OWNER]) == 0
    phone.sees(OPEN)
    phone.tap(OPEN)
    phone.sees("Is phone ko abhi haan kehne ki ijaazat nahi hai")
