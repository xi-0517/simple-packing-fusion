"""V3.0 P4: shared three-mode strategy switch and permission boundary.

production   original production flow; no candidate engine is called.
shadow       run the full candidate comparison but adopt the production result.
experiment   adopt a qualifying winner; fallback to the original production Base.

The P1 boolean ``candidate_optimization`` is kept as a deprecated alias of
"experiment" so existing callers do not silently lose their opt-in. The
explicit ``strategy_mode`` always wins.
"""

from __future__ import annotations

from fastapi import HTTPException

from app.services import auth as quote_auth

STRATEGY_MODES = frozenset({"production", "shadow", "experiment"})


def resolve_strategy_mode(requested: str | None, legacy_opt_in: bool) -> str:
    """Return a validated mode; explicit mode wins over the legacy boolean."""
    mode = str(requested or "production").strip().lower()
    if mode == "production" and legacy_opt_in:
        mode = "experiment"
    if mode not in STRATEGY_MODES:
        raise HTTPException(status_code=422, detail={
            "code": "UNKNOWN_STRATEGY_MODE",
            "message": f"未知策略运行模式：{mode}；只能是 production / shadow / experiment"})
    return mode


def enforce_experiment_permission(mode: str, user) -> None:
    """Only loading-experiments WRITE may leave production mode.

    Reuses the project's module_guard semantics: a logged-in account is always
    checked; a tokenless local/dev caller keeps the existing toolchain
    behaviour, and STRICT_MODULE_ACCESS closes that back door in deployment.
    """
    if mode == "production":
        return
    quote_auth.module_guard("loading-experiments", write=True)(user)
