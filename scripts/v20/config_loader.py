"""Single-source-of-truth config loader for v20.0.1."""

import json
import os
from typing import Any, Dict, Optional

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEFAULT_CONFIG_PATH = os.path.join(REPO_ROOT, "config", "engine_params.json")


def load_engine_params(path: Optional[str] = None) -> Dict[str, Any]:
    target = path or DEFAULT_CONFIG_PATH
    with open(target, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if "regime_tiers" not in cfg or "friction" not in cfg or "stops_and_exits" not in cfg:
        raise ValueError(f"Invalid v20 config schema at {target}")
    return cfg
