"""Config loading. All tunables live in config.yaml (documented there)."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
_cfg = None


def load() -> dict:
    global _cfg
    if _cfg is None:
        _cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    return _cfg


def scoring_cfg() -> dict:
    return load()["scoring"]


def weights() -> dict:
    return dict(scoring_cfg()["weights"])


def movement_cfg() -> dict:
    m = load()["movement"]
    return {"modes": {k: tuple(v) for k, v in m["modes"].items()},
            "network_detour_factor": m.get("network_detour_factor", 1.3)}
