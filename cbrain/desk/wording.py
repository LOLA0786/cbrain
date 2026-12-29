"""Say an action in the words of the person who has to approve it.

The words come from the operator's file, the values from the action itself. Every
parameter of the action is listed too, whether the words mention it or not: what
gets signed is never hidden.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.execution.approval import MEMORY_WRITE, Question

LANGUAGES = ("hinglish", "hi", "en")
PRESENTATION_SPEC = "cbrain-presentation/0.2"
_PLACE = re.compile(r"\{(\w+)(?::(\w+))?\}")
_UNKNOWN = {
    "hinglish": ("Yeh kaam karne dein: {capability}?", "Haan, karne do", "Nahi"),
    "hi": ("यह काम करने दें: {capability}?", "हाँ, करने दो", "नहीं"),
    "en": ("Allow this: {capability}?", "Yes, allow it", "No"),
}
# What an agent wants to remember. The page shows the old and the new text by itself.
_MEMORY = {
    "add": ("Let {agent} remember this as {entry}?", "Yes, remember it", "No"),
    "change": (
        "Change what {agent} remembers as {entry}?",
        "Yes, change it",
        "No, keep the old text",
    ),
    "delete": ("Delete what {agent} remembers as {entry}?", "Yes, delete it", "No"),
}
_MEMORY_NOTE = "The agent acts on this from now on. Say yes only if it is right."
_UNITS = {
    "hinglish": (("din", "din"), ("ghanta", "ghante"), ("minute", "minute")),
    "hi": (("दिन", "दिन"), ("घंटा", "घंटे"), ("मिनट", "मिनट")),
    "en": (("day", "days"), ("hour", "hours"), ("minute", "minutes")),
}


class Wording:
    def __init__(self, raw: object) -> None:
        if not isinstance(raw, dict):
            raise ConfigurationError("the wording must be an object")
        self._actions: dict[str, dict[str, Any]] = {}
        for capability, value in raw.items():
            entry = strict.object_of(
                value,
                capability,
                needed=(),
                optional=(*LANGUAGES, "labels", "values", "main", "forms"),
            )
            spoken = [name for name in LANGUAGES if name in entry]
            if not spoken:
                raise ConfigurationError(f"{capability} has no language")
            for name in spoken:
                words = strict.object_of(
                    entry[name],
                    f"{capability}.{name}",
                    needed=("ask", "yes", "no"),
                    optional=("note",),
                )
                for key in words:
                    strict.text(words, key)
                for _, form in _PLACE.findall(words["ask"]):
                    if form and form not in _FORMS:
                        raise ConfigurationError(f"{capability}: no format {form!r}")
            for part in ("labels", "values"):
                for label, texts in entry.get(part, {}).items():
                    strict.object_of(texts, label, needed=(), optional=LANGUAGES)
                    for name in texts:
                        strict.text(texts, name)
            for form in entry.get("forms", {}).values():
                if form not in _FORMS:
                    raise ConfigurationError(f"{capability}: no format {form!r}")
            if "main" in entry:
                strict.texts(entry, "main")
            self._actions[capability] = entry

    def _entry(self, capability: str) -> dict[str, Any]:
        """The words for this action, or for the longest "beginning.*" of its name."""
        if capability in self._actions:
            return self._actions[capability]
        fitting = [
            name
            for name in self._actions
            if name.endswith(".*") and capability.startswith(name[:-1])
        ]
        return self._actions[max(fitting, key=len)] if fitting else {}

    def presentation(self, question: Question, language: str) -> dict[str, Any]:
        """Exactly what the phone shows. Its digest is part of what gets signed."""
        if language not in LANGUAGES:
            raise ValueError("this language is not here")
        capability = question.intent.capability
        entry = self._entry(capability)
        values = question.execution_action["parameters"]
        ask, yes, no = _UNKNOWN[language]
        note, known = "", {"capability": capability} | dict(values)
        if (memory := memory_change(question.execution_action)) is not None:
            ask, yes, no = _MEMORY[_kind_of(memory)]
            note = _MEMORY_NOTE
            known |= {"entry": memory["entry"], "agent": question.intent.agent_id}
        # A wording may be in English only.
        words = entry.get(language, entry.get("en"))
        if words is not None and all(
            name in known for name, _ in _PLACE.findall(words["ask"])
        ):
            ask, yes, no = words["ask"], words["yes"], words["no"]
            note = words.get("note", "")
        labels, spoken = entry.get("labels", {}), entry.get("values", {})

        def label(name: str) -> str:
            texts = labels.get(name, {})
            text: str = texts.get(language, texts.get("en", visible(name)))
            return text

        def order(name: str) -> int:
            return list(labels).index(name) if name in labels else len(labels)

        forms = entry.get("forms", {})

        def said(name: str, value: Any) -> str:
            form = _FORMS.get(forms.get(name))
            return form(value, language) if form else plain(value)

        def rows(source: Mapping[str, Any]) -> list[list[str]]:
            return [
                [visible(name), label(name), said(name, source[name])]
                for name in sorted(source, key=lambda name: (order(name), name))
            ]

        return {
            "spec": PRESENTATION_SPEC,
            "language": language,
            "ask": fill(ask, known, language),
            "yes": yes,
            "no": no,
            "note": note,
            # As PrivateVault gave them. The phone works out from this list what the
            # signature has to name.
            "warnings": [asdict(one) for one in question.warnings],
            "agent": visible(question.intent.agent_id),
            "main": entry.get("main", []),
            # The phone puts the signed values into these forms by itself.
            "forms": forms,
            "signed": rows(values),
            # What gets signed is shown as it is. Of the rest, codes are put in words.
            "said": [
                [name, text, spoken.get(value, {}).get(language, value)]
                for name, text, value in rows(question.intent.evidence)
            ],
        }


def memory_change(action: Mapping[str, Any]) -> dict[str, Any] | None:
    """`{"entry", "text", "was"}` of an action that changes an agent's memory. A message
    to another agent has the same name and another body."""
    body = action["parameters"].get("body")
    if action["action"] != MEMORY_WRITE or not isinstance(body, dict):
        return None
    if set(body) != {"entry", "text", "was"} or not isinstance(body["entry"], str):
        return None
    texts = body["text"], body["was"]
    return body if all(t is None or isinstance(t, str) for t in texts) else None


def _kind_of(memory: Mapping[str, Any]) -> str:
    if memory["text"] is None:
        return "delete"
    return "add" if memory["was"] is None else "change"


def fill(words: str, values: Mapping[str, Any], language: str) -> str:
    def value(place: re.Match[str]) -> str:
        name, form = place.groups()
        return _FORMS[form](values[name], language) if form else plain(values[name])

    return _PLACE.sub(value, words)


def plain(value: Any) -> str:
    if isinstance(value, str):
        return visible(value)
    return visible(json.dumps(value, ensure_ascii=False, sort_keys=True))


def visible(text: str) -> str:
    """Characters that nobody sees can turn a text around, or hide a part of it.
    The two joiners of Hindi are left alone."""
    return "".join(
        f"[U+{ord(char):04X}]"
        if unicodedata.category(char)[0] == "C" and char not in "\u200c\u200d"
        else char
        for char in text
    )


def duration(value: Any, language: str) -> str:
    """Minutes, as a person says them."""
    if type(value) is not int or value <= 0:
        return plain(value)
    parts = []
    days, rest = divmod(value, 1440) if value >= 2880 else (0, value)
    for amount, unit in zip((days, *divmod(rest, 60)), _UNITS[language], strict=True):
        if amount:
            parts.append(f"{amount} {unit[amount != 1]}")
    return " ".join(parts)


def rupees(value: Any, _language: str) -> str:
    """Paise, as rupees with the Indian grouping: 125000050 is ₹12,50,000.50."""
    if type(value) is not int or value < 0:
        return plain(value)
    whole, paise = divmod(value, 100)
    text = str(whole)
    head, tail = text[:-3], text[-3:]
    pairs = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head)
    number = f"{pairs},{tail}" if head else tail
    return f"₹{number}" + (f".{paise:02d}" if paise else "")


_FORMS = {"duration": duration, "rupees": rupees}

__all__ = ["LANGUAGES", "Wording", "memory_change", "visible"]
