"""One file about the company: its firms, its people, and who may approve how much.

PrivateVault has to enforce it, not this program. So `build` turns the file into
PrivateVault's own files. Each firm and step gets an action of its own name, and the
rules for that name say who signs. The amount and the firm stand in the signed
parameters, and PrivateVault gives a permit only if they fit that name. A payment check
that was taken over can ask under another name, and gets no permit for it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

from cbrain.deploy import strict
from cbrain.deploy.config import ConfigurationError
from cbrain.execution.approval import GUARDS_CLEAR, MEMORY_WRITE
from cbrain.execution.tls import PeerIdentityError, require_peer_identity
from cbrain.guards.codes import mail_guard
from cbrain.memory.writes import MEMORY_READ
from cbrain.payments.bills import SIGNED

# What the owner is asked: another account, a new vendor, or a larger payment.
ACCOUNT, VENDOR, LIMIT = ("accept_account", "accept_vendor", "raise_limit")
TWO_BILLS = "two_bills"  # and whether bills that look the same are two
KINDS = (ACCOUNT, VENDOR, LIMIT, TWO_BILLS)
RESTART = "payments.restart"  # and whether to go on after everything was stopped
# For all firms at once, and what each is called in the file.
_ONLY_WHO = {RESTART: "restart", GUARDS_CLEAR: "end_warnings"}
ANYWHERE = _ONLY_WHO | {MEMORY_WRITE: "memory"}
DESTINATION = "vendor-book"
OPERATION, RESTART_OPERATION = "POST /v1/accounts", "POST /v1/restart"
TWO_BILLS_OPERATION = "POST /v1/two-bills"
PARAMETERS = (
    "firm",
    "vendor_id",
    "vendor_name",
    "ifsc",
    "account",
    "up_to_paise",
)
MOST_PAISE = 10**15  # ten lakh crore rupees; no payment is larger
_SHORT = re.compile(r"[a-z][a-z0-9-]{0,30}")
_PERSON = re.compile(r"[^@\s]+@[^@\s]+")


@dataclass(frozen=True, slots=True)
class Step:
    number: int
    up_to_paise: int
    approvals: int
    roles: tuple[str, ...]
    require: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class Firm:
    key: str
    name: str
    plants: tuple[str, ...]
    steps: tuple[Step, ...]

    def step_for(self, paise: int | None) -> Step | None:
        """The first step that covers the amount. Without one, the first."""
        for step in self.steps:
            if paise is None or paise <= step.up_to_paise:
                return step
        return None


@dataclass(frozen=True, slots=True)
class Company:
    organisation_id: str
    agent_id: str
    firms: Mapping[str, Firm]
    roles: Mapping[str, Mapping[str, tuple[str, ...]]]  # person: firm: roles
    names: Mapping[str, str]
    everywhere: Mapping[str, Step]  # for all firms: `ANYWHERE`
    book_pin: str
    mail_guard: str | None = None  # its mode, if there is one
    memory: tuple[str, tuple[str, ...]] | None = None  # the channel, and whose

    @classmethod
    def read(cls, raw: object) -> Company:
        value = strict.object_of(
            raw,
            "company",
            needed=("organisation_id", "agent_id", "firms", "people", "steps")
            + ("restart", "vendor_book_peer_identity"),
            optional=("end_warnings", "mail_guard", "memory"),
        )
        try:
            pin = require_peer_identity(value["vendor_book_peer_identity"])
        except PeerIdentityError as exc:
            raise ConfigurationError(f"vendor_book_peer_identity: {exc}") from exc
        if (mail_guard := value.get("mail_guard")) not in (None, "observe", "enforce"):
            raise ConfigurationError('mail_guard must be "observe" or "enforce"')
        usual = value["steps"]
        firms = {}
        for key, item in _entries(value["firms"], "firms"):
            firm = strict.object_of(
                item, f"firms.{key}", needed=("name",), optional=("plants", "steps")
            )
            plants = firm.get("plants", [])
            firms[key] = Firm(
                key=key,
                name=strict.text(firm, "name"),
                plants=tuple(sorted(strict.texts(firm, "plants"))) if plants else (),
                steps=_steps(firm.get("steps", usual), f"firms.{key}.steps"),
            )
        names, roles = {}, {}
        for person, item in _entries(value["people"], "people", key=_PERSON):
            entry = strict.object_of(item, person, needed=("name", "roles"))
            names[person] = strict.text(entry, "name")
            held = entry["roles"]
            if not isinstance(held, dict) or not held:
                raise ConfigurationError(f"{person}: roles must name a firm, or *")
            if unknown := set(held) - set(firms) - {"*"}:
                raise ConfigurationError(f"{person}: no firm {sorted(unknown)[0]!r}")
            everywhere = strict.texts(held, "*") if "*" in held else frozenset()
            roles[person] = {
                firm: tuple(
                    sorted(
                        everywhere
                        | (strict.texts(held, firm) if firm in held else set())
                    )
                )
                for firm in firms
            }
        anywhere = {
            action: _anywhere(value[name], name)
            for action, name in _ONLY_WHO.items()
            if name in value
        }
        memory = None
        if "memory" in value:
            kept = strict.object_of(
                value["memory"],
                "memory",
                needed=("channel", "agents", "approvals", "roles"),
                optional=("require",),
            )
            memory = (
                strict.text(kept, "channel"),
                tuple(sorted(strict.texts(kept, "agents"))),
            )
            anywhere[MEMORY_WRITE] = Step(0, 0, *_who(kept, "memory"))
        company = cls(
            organisation_id=strict.text(value, "organisation_id"),
            agent_id=strict.text(value, "agent_id"),
            firms=firms,
            roles=roles,
            names=names,
            everywhere=anywhere,
            book_pin=pin,
            mail_guard=mail_guard,
            memory=memory,
        )
        company._somebody_can()
        return company

    # ------------------------------------------------------- PrivateVault's files

    def files(self) -> dict[str, Any]:
        steps = [
            (capability(kind, firm.key, step), kind, firm, step)
            for kind in KINDS
            for firm in self.firms.values()
            for step in firm.steps
        ]
        # Each is about an account, but for the last kind.
        actions = [
            (n, firm, step) for n, kind, firm, step in steps if kind != TWO_BILLS
        ]
        bills = [(n, firm, step) for n, kind, firm, step in steps if kind == TWO_BILLS]
        restart = f"After a stop: {_wanted(self.everywhere[RESTART])}"
        files: dict[str, Any] = {
            "approval-policy.json": self._approval_policy(),
            "operations.json": {
                "spec": "pv-operations/0.1",
                "operations": [
                    {
                        "operation_id": name,
                        "capability": name,
                        "transport": "https",
                        "destination": DESTINATION,
                        "operation": OPERATION,
                        "parameters_schema": _schema(
                            firm, step, PARAMETERS, "up_to_paise"
                        ),
                        # No money moves here, but this is where it will go. So a
                        # guard's warning about the account counts (ADR 0078 there).
                        "moves": False,
                        "names": {"bank account": ["account"], "IFSC": ["ifsc"]},
                    }
                    for name, firm, step in actions
                ]
                + [
                    {
                        "operation_id": name,
                        "capability": name,
                        "transport": "https",
                        "destination": DESTINATION,
                        "operation": TWO_BILLS_OPERATION,
                        "parameters_schema": _schema(
                            firm, step, ("firm", *SIGNED), "to_pay_paise"
                        ),
                        "moves": False,
                    }
                    for name, firm, step in bills
                ]
                + [
                    {
                        "operation_id": RESTART,
                        "capability": RESTART,
                        "transport": "https",
                        "destination": DESTINATION,
                        "operation": RESTART_OPERATION,
                        "parameters_schema": _RESTART_SCHEMA,
                        "moves": False,
                    }
                ],
            },
            "grants.json": [
                {
                    "agent_id": self.agent_id,
                    "capability": name,
                    "granted_by": "cbrain-payments company",
                }
                for name in [*(name for name, *_ in steps), RESTART]
            ],
            "policy.json": {
                "version": "1.0",
                "policies": [
                    {
                        "id": f"ask-{name}",
                        "capability": name,
                        "outcome": "require_approval",
                        "reason": reason,
                    }
                    for name, reason in [
                        *((n, f"{f.name}: {_wanted(s)}") for n, _, f, s in steps),
                        (RESTART, restart),
                    ]
                ],
            },
            "routes.json": {
                name: {
                    "destination": DESTINATION,
                    "operation": operation,
                    "credential_audience": DESTINATION,
                    "peer_identity": self.book_pin,
                    "parameters": parameters,
                }
                for name, operation, parameters in [
                    *((name, OPERATION, list(PARAMETERS)) for name, _, _ in actions),
                    *(
                        (name, TWO_BILLS_OPERATION, ["firm", *SIGNED])
                        for name, _, _ in bills
                    ),
                    (RESTART, RESTART_OPERATION, ["stop"]),
                ]
            },
        }
        if self.memory:
            channel, agents = self.memory
            files["operations.json"]["operations"].append(_remembering(channel))
            files["grants.json"] += [
                {
                    "agent_id": agent,
                    "capability": name,
                    "granted_by": "cbrain-payments company",
                }
                for agent in agents
                for name in (MEMORY_WRITE, MEMORY_READ)
            ]
        if self.mail_guard:
            covers = [name for name, _, _ in actions]
            files["guards.json"] = {
                "spec": "pv-guards/0.1",
                "guards": [mail_guard(self.mail_guard, covers)],
            }
        return files

    def _approval_policy(self) -> dict[str, Any]:
        return {
            "spec": "pv-approval-policy/0.1",
            "approvers": {
                person: {
                    "roles": [
                        f"{firm}/{role}"
                        for firm, held in by_firm.items()
                        for role in held
                    ]
                    # A stop is for all firms, and so is a guard's warning.
                    + [f"*/{role}" for role in self._everywhere(person)]
                }
                for person, by_firm in self.roles.items()
                if any(by_firm.values())
            },
            "rules": [
                {
                    "capability": capability(kind, firm.key, step),
                    "min_approvals": step.approvals,
                    "roles": [f"{firm.key}/{role}" for role in step.roles],
                    "require": {
                        f"{firm.key}/{role}": count
                        for role, count in step.require.items()
                    },
                }
                for kind in KINDS
                for firm in self.firms.values()
                for step in firm.steps
            ]
            + [
                {
                    "capability": action,
                    "min_approvals": step.approvals,
                    "roles": [f"*/{role}" for role in step.roles],
                    "require": {
                        f"*/{role}": count for role, count in step.require.items()
                    },
                }
                for action, step in self.everywhere.items()
            ],
        }

    def _everywhere(self, person: str) -> list[str]:
        held = [set(roles) for roles in self.roles[person].values()]
        return sorted(set.intersection(*held))

    def _somebody_can(self) -> None:
        """A step that nobody can sign would stop a payment on the day it is due."""
        module = import_module("agent_dna.approval_policy")
        try:
            policy = module.ApprovalPolicy(self._approval_policy(), digest="")
        except ValueError as exc:
            raise ConfigurationError(f"people and steps do not fit: {exc}") from exc
        for firm in self.firms.values():
            for step in firm.steps:
                name = capability(ACCOUNT, firm.key, step)
                rule = policy.rule_for(name)
                able = [p for p in self.roles if policy.roles_of(p) & rule.roles]
                if not policy.evaluate(name, able).ok:
                    raise ConfigurationError(
                        f"{firm.name}, step {step.number}: it wants {_wanted(step)},"
                        f" and only {len(able)} of your people can sign it"
                    )
        for action, step in self.everywhere.items():
            rule = policy.rule_for(action)
            able = [p for p in self.roles if policy.roles_of(p) & rule.roles]
            if not policy.evaluate(action, able).ok:
                raise ConfigurationError(
                    f"{ANYWHERE[action]}: it wants {_wanted(step)}, and only"
                    f" {len(able)} of your people can sign it. The role has to be"
                    " theirs at every firm"
                )


def capability(kind: str, firm: str, step: Step) -> str:
    return f"payments.{kind}.{firm}.step{step.number}"


def write(company: Company, folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for name, content in company.files().items():
        path = folder / name
        path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n")
        written.append(path)
    return written


def _schema(
    firm: Firm, step: Step, names: Sequence[str], amount: str
) -> dict[str, Any]:
    text = {"type": "string", "minLength": 1}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(names),
        "properties": {
            **{name: text for name in names},
            "firm": {"type": "string", "const": firm.key},
            amount: {
                "type": "integer",
                "minimum": 1,
                "maximum": step.up_to_paise,
            },
        },
    }


_RESTART_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["stop"],
    "properties": {"stop": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
}


def _remembering(channel: str) -> dict[str, Any]:
    """A write to the agents' memory that a person can sign. PrivateVault carries it out
    itself, and looks at what is in it."""
    text = {"type": ["string", "null"]}
    return {
        "operation_id": MEMORY_WRITE,
        "capability": MEMORY_WRITE,
        "transport": "https",
        "destination": "privatevault",
        "operation": "POST /v1/decide",
        "parameters_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["channel", "body"],
            "properties": {
                "channel": {"type": "string", "const": channel},
                "body": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["entry", "text", "was"],
                    "properties": {
                        "entry": {"type": "string"},
                        "text": text,
                        "was": text,
                    },
                },
            },
        },
        "moves": False,
    }


def _anywhere(raw: object, name: str) -> Step:
    value = strict.object_of(
        raw, name, needed=("approvals", "roles"), optional=("require",)
    )
    return Step(0, 0, *_who(value, name))


def _steps(raw: object, where: str) -> tuple[Step, ...]:
    if not isinstance(raw, list) or not raw:
        raise ConfigurationError(f"{where} must be a list with at least one step")
    steps: list[Step] = []
    for number, item in enumerate(raw, 1):
        here = f"{where}[{number}]"
        value = strict.object_of(
            item,
            here,
            needed=("up_to_rupees", "approvals", "roles"),
            optional=("require",),
        )
        rupees = value["up_to_rupees"]
        if type(rupees) is not int or not 0 < rupees * 100 <= MOST_PAISE:
            raise ConfigurationError(f"{here}: up_to_rupees must be a whole number")
        if steps and rupees * 100 <= steps[-1].up_to_paise:
            raise ConfigurationError(f"{here}: each step goes higher than the last")
        steps.append(Step(number, rupees * 100, *_who(value, here)))
    return tuple(steps)


def _who(
    value: Mapping[str, Any], here: str
) -> tuple[int, tuple[str, ...], Mapping[str, int]]:
    approvals, require = value["approvals"], value.get("require", {})
    if type(approvals) is not int or approvals < 1:
        raise ConfigurationError(f"{here}: approvals must be 1 or more")
    if not isinstance(require, dict):
        raise ConfigurationError(f"{here}: require names roles and how many")
    return approvals, tuple(sorted(strict.texts(value, "roles"))), require


def _wanted(step: Step) -> str:
    people = "one yes" if step.approvals == 1 else f"{step.approvals} people's yes"
    must = ", ".join(f"{count} {role}" for role, count in step.require.items())
    return f"{people} from {', '.join(step.roles)}" + (f", with {must}" if must else "")


def _entries(
    raw: object, where: str, key: re.Pattern[str] = _SHORT
) -> Sequence[tuple[str, Any]]:
    if not isinstance(raw, dict) or not raw:
        raise ConfigurationError(f"{where} must have at least one entry")
    for name in raw:
        if key.fullmatch(name) is None:
            raise ConfigurationError(f"{where}: {name!r} is not a good key")
    return list(raw.items())


__all__ = [
    "ACCOUNT",
    "LIMIT",
    "RESTART",
    "TWO_BILLS",
    "VENDOR",
    "Company",
    "Firm",
    "Step",
    "capability",
    "write",
]
