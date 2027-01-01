"""The look-back page in Chromium, opened from the disk with the network off."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import pytest

playwright_api = pytest.importorskip("playwright.sync_api")

PAGE = Path(__file__).resolve().parents[1] / "look-back" / "look-back.html"
DATA = Path(__file__).parent / "data" / "look_back"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEAD = ["Date", "Vendor", "Account number", "Invoice", "Amount", "UTR", "Status"]
KINDS = {
    "payments": "Add the list of payments",
    "statements": "Add a bank statement",
    "vendors": "Add the vendor list",
}


class LookBack:
    def __init__(self, browser: Any) -> None:
        self.context = browser.new_context(offline=True)
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on(
            "console",
            lambda said: (
                self.errors.append(said.text) if said.type == "error" else None
            ),
        )
        self.page.goto(PAGE.as_uri())

    def give(self, name: str, content: bytes, kind: str = "payments") -> None:
        cards = self.page.locator(f"#{kind} .file")
        before = cards.count()
        self.page.get_by_label(KINDS[kind]).set_input_files(
            {"name": name, "mimeType": XLSX, "buffer": content}
        )
        playwright_api.expect(cards).to_have_count(before + 1, timeout=60_000)

    def choose(self, column: int, use: str, kind: str = "payments") -> None:
        select = self.page.locator(f"#{kind} .file").last
        select.get_by_label(f"Column {column}", exact=True).select_option(label=use)

    def wrong(self, kind: str = "payments") -> str:
        text: str = self.page.locator(f"#{kind} .wrong").last.inner_text()
        return text

    def report(self) -> str:
        """What stands on the screen after the button."""
        self.page.get_by_role("button", name="Look back").click()
        text: str = self.page.locator("#result").inner_text()
        assert self.errors == []
        return text

    def read(self) -> str:
        """The report, and back to the lists."""
        text = self.report()
        if "Back to the lists" in text:
            self.page.get_by_role("button", name="Back to the lists").click()
        return text

    def look(self, limits: str = "") -> dict[str, Any]:
        """The findings as data. A payment is the line that it stands in."""
        text = self.page.evaluate(
            """(limits) => {
              const { findings, left, blind } =
                lookBack(gather(lists), readLimits(limits));
              const lines = (some) => [...some].map((one) => one.line);
              return JSON.stringify({ left, blind, findings: findings.map((one) => ({
                ...one, lines: lines(one.lines), marked: lines(one.marked) })) });
            }""",
            limits,
        )
        found: dict[str, Any] = json.loads(text)
        return found

    def kinds(self, limits: str = "") -> list[tuple[str, list[int]]]:
        return [(one["kind"], one["lines"]) for one in self.look(limits)["findings"]]

    def gathered(self) -> dict[str, Any]:
        """What the page made of the lists, as data."""
        text = self.page.evaluate("JSON.stringify(gather(lists))")
        found: dict[str, Any] = json.loads(text)
        return found

    def payments(self) -> list[dict[str, Any]]:
        payments: list[dict[str, Any]] = self.gathered()["payments"]
        return payments


def csv(*rows: Sequence[object], head: Sequence[str] = HEAD) -> bytes:
    def cell(value: object) -> str:
        text = "" if value is None else str(value)
        return f'"{text}"' if "," in text else text

    lines = [",".join(cell(value) for value in row) for row in (head, *rows)]
    return ("\n".join(lines) + "\n").encode()


def xlsx(
    *rows: Sequence[object], packing: int = zipfile.ZIP_DEFLATED, **parts: str
) -> bytes:
    """An Excel file by hand, for what the programs that write them do not do.
    A cell is text, a number, a date, or XML that starts with "<c"."""

    def cell(value: object) -> str:
        if isinstance(value, date):
            return f'<c s="1"><v>{(value - date(1899, 12, 30)).days}</v></c>'
        if isinstance(value, int | float):
            return f"<c><v>{value!r}</v></c>"
        text = "" if value is None else str(value)
        if text.startswith("<c"):
            return text
        return f'<c t="inlineStr"><is><t>{escape(text)}</t></is></c>'

    lines = "".join(f"<row>{''.join(map(cell, row))}</row>" for row in rows)
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package = "http://schemas.openxmlformats.org/package/2006/relationships"
    files = {
        "xl/workbook.xml": f'<workbook xmlns="{main}" xmlns:r="{office}">'
        f"{parts.get('settings', '')}<sheets>"
        '<sheet name="Payments" sheetId="1" r:id="rId1"/>'
        f"{parts.get('sheets', '')}</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{package}">'
        '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/styles.xml": f'<styleSheet xmlns="{main}">{parts.get("formats", "")}'
        '<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="170"/></cellXfs>'
        "</styleSheet>",
        "xl/worksheets/sheet1.xml": parts.get("before", "")
        + f'<worksheet xmlns="{main}"><sheetData>{lines}</sheetData></worksheet>',
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", packing) as pack:
        for name, text in files.items():
            pack.writestr(name, text)
    return out.getvalue()


__all__ = ["DATA", "HEAD", "PAGE", "LookBack", "csv", "playwright_api", "xlsx"]
