"""Example concurrency models (a runnable seed corpus).

Each module exposes `MODEL: ConcurrencyModel`. In a real scan the agent writes
these (as Lean, lowered from the code); here they double as a corpus the
dependency-free checker can run directly, and as the fixtures for the test
suite and the MCP demo.
"""

from __future__ import annotations

import importlib
import pkgutil

from ..checker import ConcurrencyModel

# Short name -> fully-qualified module path.
BUILTIN_SPECS: dict[str, str] = {
    "lost_update": "invariex.specs.lost_update",
    "lease_double_charge": "invariex.specs.lease_double_charge",
    "toctou": "invariex.specs.toctou",
    "bank_overdraft": "invariex.specs.bank_overdraft",
    "fsync_retry": "invariex.specs.fsync_retry",
    "stale_leader_revoke": "invariex.specs.stale_leader_revoke",
    "crash_recovery_lock": "invariex.specs.crash_recovery_lock",
    "lock_order_deadlock": "invariex.specs.lock_order_deadlock",
    "inv_conservation": "invariex.specs.inv_conservation",
    "inv_monotonic": "invariex.specs.inv_monotonic",
    "inv_unique_ids": "invariex.specs.inv_unique_ids",
    "inv_at_most_once": "invariex.specs.inv_at_most_once",
    "inv_check_act_lock": "invariex.specs.inv_check_act_lock",
    "inv_no_lost_write": "invariex.specs.inv_no_lost_write",
    "async_toctou": "invariex.specs.async_toctou",
}


def list_specs() -> list[str]:
    """All built-in spec module paths, discovered on disk (stable order)."""
    found: list[str] = []
    for mod in pkgutil.iter_modules(__path__):
        if mod.ispkg or mod.name.startswith("_"):
            continue
        full = f"{__name__}.{mod.name}"
        m = importlib.import_module(full)
        if isinstance(getattr(m, "MODEL", None), ConcurrencyModel):
            found.append(full)
    return sorted(found)


def load_model(spec: str) -> ConcurrencyModel:
    """Load a built-in ConcurrencyModel by short name or `invariex.specs.*` path.

    Arbitrary module paths are refused: importing one runs its import-time code
    on the host, outside any sandbox.
    """
    module_path = BUILTIN_SPECS.get(spec, spec)
    allowed = set(BUILTIN_SPECS.values()) | set(list_specs())
    if module_path not in allowed:
        raise ValueError(
            f"unknown spec {spec!r}: only built-in specs and invariex.specs.* modules are allowed"
        )
    module = importlib.import_module(module_path)
    model = getattr(module, "MODEL", None)
    if not isinstance(model, ConcurrencyModel):
        raise ValueError(f"{module_path} does not define a ConcurrencyModel `MODEL`")
    return model
