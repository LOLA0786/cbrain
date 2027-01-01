"""A made-up year of payments: ordinary habits that look like mistakes, and mistakes.

It says how the rules behave. It does not say how often this happens in a company.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

LIMIT = 500_000


@dataclass
class Paid:
    day: date
    vendor: str
    account: str
    rupees: int
    invoice: str
    planted: str = ""
    came_back: bool = False
    reference: str = ""
    line: int = 0

    def row(self) -> list[object]:
        status = "Returned" if self.came_back else "Paid"
        return [self.day.isoformat(), self.vendor, self.account, self.invoice,
                self.rupees, self.reference, status]  # fmt: skip


@dataclass
class Year:
    seed: int
    payments: list[Paid] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.dice = random.Random(self.seed)
        self.vendors = [
            (f"Sample {n:03d} Traders", self._account()) for n in range(400)
        ]
        for n in (390, 392, 394):  # two firms of one family, with one account
            self.vendors[n + 1] = (self.vendors[n + 1][0], self.vendors[n][1])
        self._habits()
        self._trade()
        for name, _ in self.dice.sample(self.vendors[50:380], 12):
            self._moves(name)
        self._mistakes()
        self.payments.sort(key=lambda one: one.day)
        for line, one in enumerate(self.payments, 2):
            one.line, one.reference = line, f"N{self.seed:03d}{line:08d}"

    def _account(self) -> str:
        return str(self.dice.randint(10**11, 10**12 - 1))

    def _pay(
        self, day: int, vendor: tuple[str, str], rupees: int, invoice: str
    ) -> Paid:
        when = date(2025, 4, 1) + timedelta(days=day)
        self.payments.append(Paid(when, *vendor, rupees, invoice))
        return self.payments[-1]

    def _habits(self) -> None:
        dice = self.dice
        for vendor in self.vendors[:40]:  # rent, with a number or without
            rent, numbered = dice.choice([25000, 60000, 118000]), dice.random() < 0.5
            for month in range(12):
                number = f"R/{month + 1:02d}/25-26" if numbered else ""
                self._pay(month * 30 + dice.randint(0, 5), vendor, rent, number)
        for vendor in self.vendors[40:50]:  # labour, every week
            wage = dice.choice([48000, 75000])
            for week in range(52):
                self._pay(week * 7, vendor, wage, "")

    def _trade(self) -> None:
        dice = self.dice
        for vendor in self.vendors[50:]:
            number, usual = dice.randint(1, 900), dice.randint(20, 900) * 1000
            for _ in range(dice.randint(1, 40)):
                number += dice.randint(1, 9)
                price = usual if dice.random() < 0.15 else self._price()
                invoice = "" if dice.random() < 0.12 else f"INV-{number:04d}"
                day, kind = dice.randint(0, 330), dice.random()
                if kind < 0.04 and invoice:  # an advance, and the rest
                    self._pay(day, vendor, price * 3 // 10, invoice)
                    self._pay(day + 20, vendor, price - price * 3 // 10, invoice)
                    continue
                if kind < 0.055:  # sent back by the bank, and made again
                    self._pay(day, vendor, price, invoice).came_back = True
                    day += 2
                self._pay(day, vendor, price, invoice)

    def _price(self) -> int:
        return int(self.dice.lognormvariate(11.6, 1.1)) + 1

    def _moves(self, name: str) -> None:
        new = self._account()
        since = date(2025, 4, 1) + timedelta(days=self.dice.randint(90, 300))
        for one in self.payments:
            if one.vendor == name and one.day >= since:
                one.account = new

    def _mistakes(self) -> None:
        dice = self.dice
        big = [
            one
            for one in self.payments
            if one.invoice.startswith("INV")
            and one.rupees > 50000
            and not one.came_back
        ]
        for at, one in enumerate(dice.sample(big, 24)):
            later = one.day + timedelta(days=dice.randint(3, 25))
            copy = replace(one, day=later, planted="twice")
            if 10 <= at < 16:  # typed in another way
                copy.invoice = one.invoice.replace("INV-0", "INV-").lower()
                copy.invoice = copy.invoice.replace("-", " / ")
            elif 16 <= at < 20:
                copy.invoice, copy.planted = "", "again"
            elif at >= 20:
                copy.invoice, copy.planted = f"INV-9{at}{at}", "strange"
                copy.account, copy.rupees = self._account(), one.rupees + 7001
            self.payments.append(copy)
        for n in range(4):
            day = dice.randint(30, 330)
            for piece in range(3):
                rupees = dice.randint(455, 499) * 1000
                one = self._pay(day, self.vendors[300 + n], rupees, f"S-{n}{piece}")
                one.planted = "pieces"
        for n in range(5):
            ghost = ("Shree Sample Consultants", self.vendors[200][1])
            self._pay(60 * n + 10, ghost, 95000 + n, f"C{n}").planted = "shared"


__all__ = ["LIMIT", "Paid", "Year"]
