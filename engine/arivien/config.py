"""Load arivien.yml. `${VAR}` and `${VAR:-default}` are expanded from the
environment so secrets (WhatsApp token, MQTT password) stay out of the file."""

from __future__ import annotations

import os
import re
from typing import Any

import yaml

_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        return _ENV.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


def load(path: str) -> dict[str, Any]:
    with open(path) as f:
        cfg = yaml.safe_load(f) or {}
    cfg = _expand(cfg)
    cfg.setdefault("mqtt", {})
    cfg.setdefault("rules", [])
    return cfg
