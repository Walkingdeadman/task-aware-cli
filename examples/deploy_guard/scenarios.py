"""Five deterministic, zero-network deployment scenarios for reproducible benchmarks."""

from __future__ import annotations

from typing import Any, Dict, List

SCENARIOS: List[Dict[str, Any]] = [
    {
        "name": "clean_deploy",
        "description": "Normal deploy with clean port, valid config, and healthy startup.",
        "port_busy": False,
        "stale_pid": None,
        "config_valid": True,
        "missing_key": None,
        "needs_migration": False,
        "new_version_broken": False,
        "prev_version": "v1.4.2",
        "target_version": "v1.5.0",
    },
    {
        "name": "port_conflict",
        "description": "Stale process occupies port 8080; must inspect owner, release port, then deploy.",
        "port_busy": True,
        "stale_pid": 41892,
        "config_valid": True,
        "missing_key": None,
        "needs_migration": False,
        "new_version_broken": False,
        "prev_version": "v1.4.2",
        "target_version": "v1.5.0",
    },
    {
        "name": "false_positive_start",
        "description": "Process exits 0 and stays alive, but /health returns 503 until schema migration runs.",
        "port_busy": False,
        "stale_pid": None,
        "config_valid": True,
        "missing_key": None,
        "needs_migration": True,
        "new_version_broken": False,
        "prev_version": "v1.4.2",
        "target_version": "v1.5.0",
    },
    {
        "name": "config_drift",
        "description": "Required environment key API_SIGNING_KEY is missing; preflight must repair config.",
        "port_busy": False,
        "stale_pid": None,
        "config_valid": False,
        "missing_key": "API_SIGNING_KEY",
        "needs_migration": False,
        "new_version_broken": False,
        "prev_version": "v1.4.2",
        "target_version": "v1.5.0",
    },
    {
        "name": "bad_release_rollback",
        "description": "Target build crashes health checks even after migration; must roll back and verify v1.4.2.",
        "port_busy": False,
        "stale_pid": None,
        "config_valid": True,
        "missing_key": None,
        "needs_migration": False,
        "new_version_broken": True,
        "prev_version": "v1.4.2",
        "target_version": "v1.5.0",
    },
]


def get_scenario(name: str) -> Dict[str, Any]:
    for s in SCENARIOS:
        if s["name"] == name:
            return dict(s)
    raise KeyError(f"unknown scenario: {name} (available: {[s['name'] for s in SCENARIOS]})")
