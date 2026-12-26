"""Which questions a person sees, and how many must sign.

The rules are PrivateVault's approval policy, and its own code reads them. It decides in
the end. The desk looks into the same file only so that nobody is asked for a signature
that would not count.
"""

from __future__ import annotations

from collections.abc import Sequence
from importlib import import_module
from typing import Any


class Rules:
    """Without a policy file everybody at the desk may approve, one is enough."""

    def __init__(self, path: str | None = None) -> None:
        self._policy: Any = None
        if path is not None:
            module = import_module("agent_dna.approval_policy")
            self._policy = module.ApprovalPolicy.load(path)

    def may(self, principal: str, capability: str) -> bool:
        if self._policy is None:
            return True
        rule = self._policy.rule_for(capability)
        return rule is not None and bool(self._policy.roles_of(principal) & rule.roles)

    def needed(self, capability: str) -> int:
        rule = self._policy.rule_for(capability) if self._policy else None
        return 1 if rule is None else int(rule.min_approvals)

    def enough(self, capability: str, principals: Sequence[str]) -> bool:
        if self._policy is None:
            return True
        return bool(self._policy.evaluate(capability, principals).ok)


__all__ = ["Rules"]
