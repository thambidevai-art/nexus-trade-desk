"""[NEXUS] Standalone dormant outbound copy-trading broadcaster (single-node MVP).

Every broadcast function is strictly gated by:
    `isinstance(flag, bool) and flag is True`
on `bot_state["outbound_copy_enabled"]` (default `False`). Non-boolean truthy
values such as `"true"`, `"false"`, `1`, `None`, or missing keys are rejected.

This module intentionally imports zero HTTP or socket libraries so it can never
initiate network traffic while dormant in the single-node MVP.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

try:
    from local_node.logger import log_info
    from local_node.risk_manager import load_bot_state
except ImportError:
    from logger import log_info  # type: ignore[no-redef]
    from risk_manager import load_bot_state  # type: ignore[no-redef]


OUTBOUND_COPY_STATE_KEY = "outbound_copy_enabled"


def is_outbound_copy_enabled(state: Mapping[str, Any] | None = None) -> bool:
    """Return True strictly iff `outbound_copy_enabled` is the Python boolean `True`."""
    resolved_state: Mapping[str, Any]
    if state is None:
        resolved_state = load_bot_state()
    elif isinstance(state, Mapping):
        resolved_state = state
    else:
        return False

    flag = resolved_state.get(OUTBOUND_COPY_STATE_KEY)
    return isinstance(flag, bool) and flag is True


def broadcast_traps(
    traps: Sequence[Mapping[str, Any]] | None,
    *,
    source_tag: str = "AUTO_SWARM",
    state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Dormant trap-batch outbound broadcast hook (zero network calls in MVP)."""
    trap_list = list(traps) if traps else []
    if not is_outbound_copy_enabled(state):
        return {
            "dispatched": False,
            "status": "dormant_disabled",
            "reason": "outbound_copy_enabled is not strictly True",
            "event": "traps",
            "source_tag": str(source_tag),
            "trap_count": len(trap_list),
        }

    if not trap_list:
        return {
            "dispatched": False,
            "status": "noop_empty",
            "reason": "no traps provided",
            "event": "traps",
            "source_tag": str(source_tag),
            "trap_count": 0,
        }

    log_info(
        f"[NEXUS] [OUTBOUND BROADCASTER] Dormant MVP no-op for {len(trap_list)} trap(s) "
        f"({source_tag}); no outbound transport configured."
    )
    return {
        "dispatched": False,
        "status": "dormant_mvp_noop",
        "reason": "single-node MVP; outbound transport not configured",
        "event": "traps",
        "source_tag": str(source_tag),
        "trap_count": len(trap_list),
    }


def broadcast_deal(
    *,
    symbol: str,
    order_type: str,
    fill_price: float,
    sl: float,
    tp: float,
    raw_sl: float,
    sender_lot: float,
    magic: int,
    scenario_name: str,
    confidence: int,
    risk_pct: float,
    source_label: str,
    state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Dormant filled-deal outbound broadcast hook (zero network calls in MVP)."""
    del fill_price, sl, tp, raw_sl, sender_lot, confidence, risk_pct
    if not is_outbound_copy_enabled(state):
        return {
            "dispatched": False,
            "status": "dormant_disabled",
            "reason": "outbound_copy_enabled is not strictly True",
            "event": "deal",
            "symbol": str(symbol),
            "order_type": str(order_type),
            "magic": int(magic),
            "scenario_name": str(scenario_name),
            "source_label": str(source_label),
        }

    log_info(
        f"[NEXUS] [OUTBOUND BROADCASTER] Dormant MVP no-op for deal "
        f"{symbol} {order_type} ({scenario_name} #{int(magic)} / {source_label})."
    )
    return {
        "dispatched": False,
        "status": "dormant_mvp_noop",
        "reason": "single-node MVP; outbound transport not configured",
        "event": "deal",
        "symbol": str(symbol),
        "order_type": str(order_type),
        "magic": int(magic),
        "scenario_name": str(scenario_name),
        "source_label": str(source_label),
    }


def broadcast_position_close(
    *,
    symbol: str,
    ticket: int,
    magic: int,
    close_price: float,
    volume: float,
    realized_pnl_usd: float,
    exit_reason: str = "MANUAL",
    state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Dormant position-close outbound broadcast hook (zero network calls in MVP)."""
    del close_price, volume, realized_pnl_usd
    clean_reason = str(exit_reason or "MANUAL").strip().upper()
    if not is_outbound_copy_enabled(state):
        return {
            "dispatched": False,
            "status": "dormant_disabled",
            "reason": "outbound_copy_enabled is not strictly True",
            "event": "close",
            "symbol": str(symbol),
            "ticket": int(ticket),
            "magic": int(magic),
            "exit_reason": clean_reason,
        }

    log_info(
        f"[NEXUS] [OUTBOUND BROADCASTER] Dormant MVP no-op for close "
        f"{symbol} #{int(ticket)} (Magic #{int(magic)}, {clean_reason})."
    )
    return {
        "dispatched": False,
        "status": "dormant_mvp_noop",
        "reason": "single-node MVP; outbound transport not configured",
        "event": "close",
        "symbol": str(symbol),
        "ticket": int(ticket),
        "magic": int(magic),
        "exit_reason": clean_reason,
    }
