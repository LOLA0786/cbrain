"""Read a JSON configuration that says exactly what it should, or refuse it."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from cbrain.deploy.config import ConfigurationError


def object_of(
    raw: object, where: str, *, needed: Sequence[str], optional: Sequence[str] = ()
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConfigurationError(f"{where} must be an object")
    if missing := sorted(set(needed) - set(raw)):
        raise ConfigurationError(f"{where} needs {', '.join(missing)}")
    if unknown := sorted(set(raw) - set(needed) - set(optional)):
        raise ConfigurationError(f"{where} has unknown {', '.join(unknown)}")
    return raw


def text(raw: Mapping[str, Any], key: str) -> str:
    value = raw[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"{key} must be non-empty text")
    return value


def path(raw: Mapping[str, Any], key: str) -> str:
    value = text(raw, key)
    if not Path(value).is_absolute():
        raise ConfigurationError(f"{key} must be an absolute path")
    return value


def texts(raw: Mapping[str, Any], key: str) -> frozenset[str]:
    value = raw[key]
    if not isinstance(value, list) or not value:
        raise ConfigurationError(f"{key} must be a list with at least one entry")
    return frozenset(text({key: item}, key) for item in value)


def port(raw: Mapping[str, Any]) -> int:
    value = raw["port"]
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 65536:
        raise ConfigurationError("port must be a number from 1 to 65535")
    return value


def json_file(name: str) -> Any:
    return json.loads(Path(name).read_text(encoding="utf-8"))
