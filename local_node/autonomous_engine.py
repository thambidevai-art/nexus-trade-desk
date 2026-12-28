"""[NEXUS] Multi-Symbol Autonomous Swarm Engine with Staggered Cron, Currency Bucket & Risk Cap.

Single-node MVP (`:8022` Master VPS only):
- Dual-layout imports (`local_node.*` in 01-Repo, bare fallback in flattened `02-Live\\`).
- Lazy/optional `MetaTrader5`, `requests`, and `apscheduler` imports for offline pytest.
- Stdlib `GST_TZ = timezone(timedelta(hours=4))` + UTC timestamps (zero `tzdata`).
- Strictly read-only access to `bot_state.json` and `watcher_state.json`.
- Fail-closed Cloud Brain URL validation (blocks `mt5-sniper-brain`; non-fatal skip if unset).
- Session-targeted Mon-Fri GST cron per instrument (default `11:05/16:05` EURUSD,
  `11:07/16:07` EURGBP via `SWARM_CRON_HOURS_GST` + `cron_minute_offset`) for prefix caching.
- `SWARM_MODEL` / `HIGH_CONVICTION_MODEL` / `SWARM_THINKING_LEVEL` (default `LOW`) routing,
  `thoughtsTokenCount` logging, irreversible `desk_verdict` (`READY` only),
  Universal Currency Bucket (`max_same_direction_per_currency=1`), and
  `max_portfolio_open_risk_pct=6.0%` with conservative unprotected `Magic == 0` guard.
"""

from __future__ import annotations

import datetime
from decimal import Decimal
import json
import os
import sys
import threading
import time
from typing import Any, Mapping, Sequence

try:
    import requests
except ImportError:
    requests = None  # type: ignore[assignment]

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None  # type: ignore[assignment]

try:
    from apscheduler.executors.pool import ThreadPoolExecutor
    from apscheduler.schedulers.blocking import BlockingScheduler
except ImportError:
    BlockingScheduler = None  # type: ignore[assignment]
    ThreadPoolExecutor = None  # type: ignore[assignment]

try:
    from local_node.bookkeeper import (
        format_fx_price,
        log_decision_context,
        log_ledger_entry,
    )
    from local_node.execution import (
        AUTO_TRAPS_FILE,
        MAX_SPREAD_POINTS_DEFAULT,
        SEP,
        are_all_conditions_met,
        atomic_write_json,
        check_channel_position_limits,
        check_trap_invalidation,
        dispatch_scenario_order,
        enforce_isolated_oco,
        generate_batch_magic,
        get_namespace_directional_counts,
        is_auto_magic,
        is_invalidation_met,
        send_telegram_alert,
    )
    from local_node.instrument_registry import (
        InstrumentConfig,
        UnknownInstrumentError,
        round_price,
        select_conservative_tick_value,
        to_decimal,
        validate_spread_to_atr,
    )
    from local_node.logger import log_error, log_info, log_success, log_warning
    from local_node.outbound_broadcaster import broadcast_traps
    from local_node.risk_manager import (
        CIRCUIT_STATE_FILE,
        calculate_resulting_equity,
        get_instrument_registry,
        get_intraday_poc_and_vwap,
        get_m15_atr,
        initialize_isolated_mt5,
        load_bot_state,
    )
    from local_node.telegram_bridge import (
        CALENDAR_CACHE_FILE,
        assemble_macro_context_for_symbol,
        build_headless_telemetry,
    )
    from local_node.watcher import (
        WATCHER_STATE_FILE,
        is_77_entry_blackout,
        is_symbol_cb_paused,
        is_trading_enabled,
        load_watcher_state,
    )
except ImportError:
    from bookkeeper import (  # type: ignore[no-redef]
        format_fx_price,
        log_decision_context,
        log_ledger_entry,
    )
    from execution import (  # type: ignore[no-redef]
        AUTO_TRAPS_FILE,
        MAX_SPREAD_POINTS_DEFAULT,
        SEP,
        are_all_conditions_met,
        atomic_write_json,
        check_channel_position_limits,
        check_trap_invalidation,
        dispatch_scenario_order,
        enforce_isolated_oco,
        generate_batch_magic,
        get_namespace_directional_counts,
        is_auto_magic,
        is_invalidation_met,
        send_telegram_alert,
    )
    from instrument_registry import (  # type: ignore[no-redef]
        InstrumentConfig,
        UnknownInstrumentError,
        round_price,
        select_conservative_tick_value,
        to_decimal,
        validate_spread_to_atr,
    )
    from logger import log_error, log_info, log_success, log_warning  # type: ignore[no-redef]
    from outbound_broadcaster import broadcast_traps  # type: ignore[no-redef]
    from risk_manager import (  # type: ignore[no-redef]
        CIRCUIT_STATE_FILE,
        calculate_resulting_equity,
        get_instrument_registry,
        get_intraday_poc_and_vwap,
        get_m15_atr,
        initialize_isolated_mt5,
        load_bot_state,
    )
    from telegram_bridge import (  # type: ignore[no-redef]
        CALENDAR_CACHE_FILE,
        assemble_macro_context_for_symbol,
        build_headless_telemetry,
    )
    from watcher import (  # type: ignore[no-redef]
        WATCHER_STATE_FILE,
        is_77_entry_blackout,
        is_symbol_cb_paused,
        is_trading_enabled,
        load_watcher_state,
    )


VERSION_TAG = "nexus-v1"
GST_OFFSET = datetime.timedelta(hours=4)
GST_TZ = datetime.timezone(GST_OFFSET)

DEFAULT_SWARM_MODEL = "gemini-helium"
DEFAULT_HIGH_CONVICTION_MODEL = "gemini-4-neon"
DEFAULT_SWARM_THINKING_LEVEL = "LOW"
DEFAULT_SWARM_CRON_HOURS_GST: tuple[int, ...] = (11, 16)
VALID_THINKING_LEVELS = frozenset({"LOW", "MEDIUM", "HIGH"})
VALID_DESK_VERDICTS = frozenset({"SKIP", "BLOCKED", "WAIT", "READY"})

CLOUD_BRAIN_TIMEOUT_SEC = 90  # >= 60s for me-central1 Cloud Run
FORBIDDEN_LEGACY_BRAIN_HOST = "mt5-sniper-brain"

SWARM_EXECUTION_LOCK = threading.Lock()
RETRIGGER_COOLDOWN_SECONDS = 90
LAST_RETRIGGER_TS: dict[str, float] = {}
ACTIVE_77_TICKETS_CACHE: dict[str, set[int]] = {}
SCHEDULED_NEWS_IDS: set[str] = set()
DEBATE_DEDUP_SECONDS = 1800


# ---------------------------------------------------------------------------
# 1. Fail-Closed Env, URL & Model Config Helpers (bot_state.json Read-Only)
# ---------------------------------------------------------------------------


def _clean_env_secret(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val or "<REDACTED" in val.upper():
        return ""
    return val


def _get_webhook_secret_token() -> str:
    return _clean_env_secret("WEBHOOK_SECRET_TOKEN") or _clean_env_secret("SECRET_TOKEN")


def get_cloud_brain_url() -> tuple[str, str]:
    """Read `NEXUS_BRAIN_URL` or `CLOUD_BRAIN_URL`, blocking legacy Gold host & placeholders."""
    raw = _clean_env_secret("NEXUS_BRAIN_URL") or _clean_env_secret("CLOUD_BRAIN_URL")
    if not raw:
        return "", "UNSET_URL"
    if FORBIDDEN_LEGACY_BRAIN_HOST in raw.lower():
        log_error(
            f"Blocked forbidden legacy Cloud Brain URL containing '{FORBIDDEN_LEGACY_BRAIN_HOST}'."
        )
        return "", "FORBIDDEN_LEGACY_URL"
    return raw, "OK"


def get_swarm_model_config(
    trigger_reason: str = "",
    state: Mapping[str, Any] | None = None,
) -> tuple[str, str]:
    """Read `(model_name, thinking_level)` from `bot_state.json` (read-only)."""
    st = state if isinstance(state, Mapping) else load_bot_state()
    base_model = str(
        st.get("SWARM_MODEL") or st.get("swarm_model") or DEFAULT_SWARM_MODEL
    ).strip() or DEFAULT_SWARM_MODEL
    hc_model = str(
        st.get("HIGH_CONVICTION_MODEL")
        or st.get("high_conviction_model")
        or DEFAULT_HIGH_CONVICTION_MODEL
    ).strip() or DEFAULT_HIGH_CONVICTION_MODEL

    trig_u = str(trigger_reason or "").upper()
    use_hc = bool(st.get("use_high_conviction_model", False)) or ("HIGH_CONVICTION" in trig_u)
    model_name = hc_model if use_hc else base_model

    raw_lvl = str(
        st.get("SWARM_THINKING_LEVEL")
        or st.get("swarm_thinking_level")
        or DEFAULT_SWARM_THINKING_LEVEL
    ).strip().upper()
    if raw_lvl not in VALID_THINKING_LEVELS:
        log_warning(
            f"Invalid SWARM_THINKING_LEVEL='{raw_lvl}'; "
            f"defaulting to '{DEFAULT_SWARM_THINKING_LEVEL}'."
        )
        raw_lvl = DEFAULT_SWARM_THINKING_LEVEL
    return model_name, raw_lvl


def get_swarm_cron_hours_gst(state: Mapping[str, Any] | None = None) -> tuple[int, ...]:
    """Read validated Mon-Fri GST cron hours from `SWARM_CRON_HOURS_GST` (bot_state or env)."""
    st = state if isinstance(state, Mapping) else load_bot_state()
    raw: Any = st.get("SWARM_CRON_HOURS_GST")
    if raw is None:
        raw = st.get("swarm_cron_hours_gst")
    if raw is None:
        env_raw = os.getenv("SWARM_CRON_HOURS_GST", "").strip()
        raw = env_raw if env_raw else None

    if raw is None:
        return DEFAULT_SWARM_CRON_HOURS_GST

    tokens: list[Any]
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return DEFAULT_SWARM_CRON_HOURS_GST
        tokens = [part.strip() for part in cleaned.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple)):
        tokens = list(raw)
    else:
        log_warning(
            f"Invalid SWARM_CRON_HOURS_GST={raw!r}; defaulting to {list(DEFAULT_SWARM_CRON_HOURS_GST)}."
        )
        return DEFAULT_SWARM_CRON_HOURS_GST

    parsed: set[int] = set()
    for item in tokens:
        if isinstance(item, bool):
            parsed.clear()
            break
        try:
            if isinstance(item, int):
                hr = item
            elif isinstance(item, str) and item.isdigit():
                hr = int(item)
            else:
                raise ValueError("non-integer")
            if not (0 <= hr <= 23):
                raise ValueError("out-of-range")
            parsed.add(hr)
        except ValueError:
            parsed.clear()
            break

    if not parsed:
        log_warning(
            f"Invalid SWARM_CRON_HOURS_GST={raw!r}; defaulting to {list(DEFAULT_SWARM_CRON_HOURS_GST)}."
        )
        return DEFAULT_SWARM_CRON_HOURS_GST
    return tuple(sorted(parsed))


def get_now_utc() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def get_now_gst() -> datetime.datetime:
    return get_now_utc().astimezone(GST_TZ)


def get_debate_dedup_filepath(canonical_symbol: str) -> str:
    canon = str(canonical_symbol or "").strip().upper()
    return f"last_swarm_debate_ts_{canon}.txt"


# ---------------------------------------------------------------------------
# 2. Staggered Cron & Time/Circuit-Breaker Guards
# ---------------------------------------------------------------------------


def compute_staggered_cron_schedule(
    instruments: Sequence[InstrumentConfig] | None = None,
) -> list[tuple[InstrumentConfig, int]]:
    """Return `[(cfg, minute_offset)]` using `cron_minute_offset` or `5 + idx * 2`."""
    enabled = (
        list(instruments)
        if instruments is not None
        else get_instrument_registry().get_enabled_instruments()
    )
    # Deterministic order when deriving fallback offsets
    ordered = sorted(
        enabled,
        key=lambda c: (
            c.cron_minute_offset if c.cron_minute_offset is not None else 999,
            c.canonical,
        ),
    )
    schedule: list[tuple[InstrumentConfig, int]] = []
    for idx, cfg in enumerate(ordered):
        offset = cfg.cron_minute_offset if cfg.cron_minute_offset is not None else (5 + idx * 2)
        schedule.append((cfg, int(offset)))
    return schedule


def register_swarm_cron_jobs(
    scheduler: Any,
    instruments: Sequence[InstrumentConfig] | None = None,
    *,
    state: Mapping[str, Any] | None = None,
) -> list[tuple[str, int]]:
    """Register session-targeted Mon-Fri GST cron jobs (default 11 & 16 GST; `:05` EU, `:07` EG)."""
    hours = get_swarm_cron_hours_gst(state)
    hour_expr = ",".join(str(h) for h in hours)
    registered: list[tuple[str, int]] = []
    for cfg, minute_offset in compute_staggered_cron_schedule(instruments):
        job_id = f"cron_session_swarm_{cfg.canonical}"
        scheduler.add_job(
            run_swarm_analysis,
            "cron",
            day_of_week="mon-fri",
            hour=hour_expr,
            minute=minute_offset,
            timezone=GST_TZ,
            args=[f"SESSION_SCHEDULED_SYNC_{cfg.canonical}", False, cfg.broker_symbol],
            id=job_id,
            replace_existing=True,
        )
        registered.append((cfg.canonical, minute_offset))
    return registered


def is_weekend_or_pre_monday_8am_gst() -> tuple[bool, str]:
    now_gst = get_now_gst()
    wd = now_gst.weekday()
    if wd == 5:
        return True, "Saturday Weekend Market Closed"
    if wd == 6:
        return True, "Sunday Weekend Market Closed"
    if wd == 0 and now_gst.hour < 8:
        return True, f"Monday Pre-08:00 AM GST Gate Active ({now_gst.strftime('%H:%M GST')})"
    return False, "OK"


def is_circuit_breaker_locked(
    symbol: str | None = None,
    *,
    state: Mapping[str, Any] | None = None,
    w_state: Mapping[str, Any] | None = None,
) -> tuple[bool, str]:
    """Read-only check across `bot_state.json`, `watcher_state.json`, and `CIRCUIT_STATE_FILE`."""
    st = state if isinstance(state, Mapping) else load_bot_state()
    if st.get("kill_switch", False):
        return True, "Kill Switch is active in bot_state.json"

    ws = w_state if isinstance(w_state, Mapping) else load_watcher_state()
    if symbol:
        sym_paused, sym_rsn = is_symbol_cb_paused(symbol, ws)
        if sym_paused:
            return True, sym_rsn
    else:
        today_str = get_now_gst().strftime("%Y-%m-%d")
        g_cb = ws.get("daily_portfolio_cb") or {}
        if bool(g_cb.get("tripped")) and str(g_cb.get("date_gst", "")) == today_str:
            return True, str(g_cb.get("trip_reason") or "Global daily portfolio CB tripped")

    if os.path.exists(CIRCUIT_STATE_FILE):
        try:
            with open(CIRCUIT_STATE_FILE, "r", encoding="utf-8") as f:
                c = json.load(f)
            if c.get("manual_review_lock", False):
                return True, f"20% Drawdown Lock Active ({c.get('freeze_reason', '')})"
            if c.get("hibernating_today", False) and c.get("date_gst") == get_now_gst().strftime("%Y-%m-%d"):
                return True, "Daily Loss Circuit Breaker Hibernating Today"
        except Exception:
            pass
    return False, "OK"


# ---------------------------------------------------------------------------
# 3. Universal Currency Bucket & 6.0% Portfolio Open Risk Cap
# ---------------------------------------------------------------------------


def _load_armed_auto_traps() -> list[dict[str, Any]]:
    if not os.path.exists(AUTO_TRAPS_FILE):
        return []
    try:
        with open(AUTO_TRAPS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [t for t in data if isinstance(t, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def check_universal_currency_bucket(
    symbol: str,
    is_buy: bool,
    *,
    open_positions: Sequence[Any] | None = None,
    armed_traps: Sequence[Mapping[str, Any]] | None = None,
    max_same_dir_per_ccy: int | None = None,
) -> tuple[bool, str]:
    """Enforce `max_same_direction_per_currency` across open positions (incl. Magic 0) + armed traps."""
    registry = get_instrument_registry()
    cand_cfg = registry.resolve(symbol)
    limit = (
        int(max_same_dir_per_ccy)
        if max_same_dir_per_ccy is not None
        else int(registry.defaults.get("max_same_direction_per_currency", 1))
    )

    positions = (
        list(open_positions)
        if open_positions is not None
        else (list(mt5.positions_get() or []) if mt5 is not None else [])
    )
    traps = list(armed_traps) if armed_traps is not None else _load_armed_auto_traps()

    # Count directional exposure per individual currency leg: {(CCY, +1|-1): count}
    leg_counts: dict[tuple[str, int], int] = {}

    def _add_exposure(sym_str: str, pos_is_buy: bool) -> None:
        try:
            cfg = registry.resolve(sym_str)
        except UnknownInstrumentError:
            return
        dir_mult = 1 if pos_is_buy else -1
        for ccy, sign in cfg.currency_signs.items():
            eff = sign * dir_mult
            if eff != 0:
                key = (ccy.upper(), 1 if eff > 0 else -1)
                leg_counts[key] = leg_counts.get(key, 0) + 1

    for p in positions:
        p_is_buy = (p.type == getattr(mt5, "POSITION_TYPE_BUY", 0)) if hasattr(p, "type") else True
        _add_exposure(str(p.symbol), p_is_buy)

    for t in traps:
        t_sym = str(t.get("symbol") or "").strip()
        if not t_sym:
            continue
        t_ot = str(t.get("order_type", "BUY_LIMIT")).upper()
        _add_exposure(t_sym, "BUY" in t_ot)

    cand_dir = 1 if is_buy else -1
    for ccy, sign in cand_cfg.currency_signs.items():
        eff = sign * cand_dir
        if eff == 0:
            continue
        leg_dir = 1 if eff > 0 else -1
        cur_cnt = leg_counts.get((ccy.upper(), leg_dir), 0)
        if (cur_cnt + 1) > limit:
            dir_word = "LONG" if leg_dir > 0 else "SHORT"
            return (
                False,
                f"CURRENCY_BUCKET_CAP: {cand_cfg.canonical} {'BUY' if is_buy else 'SELL'} "
                f"would exceed {limit} concurrent {dir_word} {ccy.upper()} exposure (existing={cur_cnt})",
            )

    return True, "OK"


def check_portfolio_open_risk_cap(
    symbol: str,
    candidate_risk_usd: float,
    *,
    open_positions: Sequence[Any] | None = None,
    safe_equity_usd: float | None = None,
    max_open_risk_pct: float | None = None,
) -> tuple[bool, str]:
    """Enforce `max_portfolio_open_risk_pct` (6.0%) of True Safe Equity.

    If any open `Magic == 0` manual position has `SL <= 0` (unprotected), fails
    closed conservatively rather than counting `0.0` risk.
    """
    registry = get_instrument_registry()
    max_pct = to_decimal(
        max_open_risk_pct
        if max_open_risk_pct is not None
        else registry.defaults.get("max_portfolio_open_risk_pct", 6.0),
        field_name="max_portfolio_open_risk_pct",
    )
    safe_eq = to_decimal(
        safe_equity_usd if safe_equity_usd is not None else calculate_resulting_equity(),
        field_name="safe_equity",
    )
    if safe_eq <= Decimal("0"):
        return False, "PORTFOLIO_OPEN_RISK_CAP: True Safe Equity <= 0"

    positions = (
        list(open_positions)
        if open_positions is not None
        else (list(mt5.positions_get() or []) if mt5 is not None else [])
    )

    existing_risk_usd = Decimal("0")
    for p in positions:
        sl_dec = to_decimal(getattr(p, "sl", 0.0), field_name="position.sl")
        if int(getattr(p, "magic", 0)) == 0 and sl_dec <= Decimal("0"):
            return (
                False,
                f"UNPROTECTED_MANUAL_POSITION_OPEN: Manual Ticket #{getattr(p, 'ticket', 0)} "
                f"({getattr(p, 'symbol', '')}) has SL == 0; blocking new automated risk on {symbol}",
            )
        if sl_dec <= Decimal("0"):
            return (
                False,
                f"UNPROTECTED_POSITION_OPEN: Ticket #{getattr(p, 'ticket', 0)} has SL == 0",
            )

        s_info = mt5.symbol_info(p.symbol) if mt5 is not None else None
        if not s_info:
            continue
        tick_sz = to_decimal(s_info.trade_tick_size, field_name="trade_tick_size")
        tick_val = select_conservative_tick_value(
            getattr(s_info, "trade_tick_value_loss", 0),
            s_info.trade_tick_value,
        )
        usd_per_unit = tick_val / tick_sz
        open_p = to_decimal(p.price_open, field_name="price_open")
        vol = to_decimal(p.volume, field_name="volume")
        is_buy = p.type == getattr(mt5, "POSITION_TYPE_BUY", 0)
        # Only count remaining downside risk if SL is still on the loss side of entry
        if is_buy and sl_dec < open_p:
            existing_risk_usd += (open_p - sl_dec) * vol * usd_per_unit
        elif (not is_buy) and sl_dec > open_p:
            existing_risk_usd += (sl_dec - open_p) * vol * usd_per_unit

    cand_risk = to_decimal(max(0.0, float(candidate_risk_usd)), field_name="candidate_risk_usd")
    cap_usd = safe_eq * (max_pct / Decimal("100"))
    projected = existing_risk_usd + cand_risk
    if projected > cap_usd:
        return (
            False,
            f"PORTFOLIO_OPEN_RISK_CAP: Projected risk ${projected:.2f} > "
            f"{float(max_pct):.1f}% cap (${cap_usd:.2f} of Safe Equity ${safe_eq:.2f})",
        )
    return True, "OK"


# ---------------------------------------------------------------------------
# 4. Irreversible `desk_verdict` Gate & Cloud Brain HTTP Dispatch
# ---------------------------------------------------------------------------


def evaluate_desk_verdict(brain_resp: Mapping[str, Any]) -> tuple[bool, str]:
    """Fail closed when `desk_verdict` is present and not strictly `READY`."""
    raw = brain_resp.get("desk_verdict")
    if raw is None and isinstance(brain_resp.get("playbook"), Mapping):
        raw = brain_resp["playbook"].get("desk_verdict")
    if raw is None:
        # Backward-compatible until Phase 3 upgrades cloud_swarm.py
        return True, "OMITTED_COMPAT"

    verdict = str(raw).strip().upper()
    if verdict == "READY":
        return True, "READY"
    if verdict in VALID_DESK_VERDICTS:
        return False, f"DESK_VERDICT_{verdict}"
    return False, f"INVALID_DESK_VERDICT:{verdict}"


def call_cloud_brain(
    trigger_reason: str,
    symbol: str,
    telemetry: str,
    spot_price: float,
    *,
    global_spine: str = "",
    regional_lens: str = "",
    state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Dispatch normalized telemetry + model/thinking/macro payload to Cloud Brain."""
    brain_url, url_status = get_cloud_brain_url()
    if not brain_url:
        log_warning(f"[AUTO-SWARM] Skipping Cloud Brain HTTP call ({url_status}).")
        return {}
    if requests is None:
        log_warning("[AUTO-SWARM] Skipping Cloud Brain HTTP call (requests unavailable).")
        return {}

    cfg = get_instrument_registry().resolve(symbol)
    model_name, thinking_level = get_swarm_model_config(trigger_reason, state=state)
    token = _get_webhook_secret_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "trigger_reason": trigger_reason,
        "symbol": cfg.broker_symbol,
        "canonical_symbol": cfg.canonical,
        "style_bias": cfg.style_bias,
        "intervention_ceiling": float(cfg.intervention_ceiling) if cfg.intervention_ceiling is not None else None,
        "telemetry": telemetry,
        "spot_price": spot_price,
        "model_name": model_name,
        "thinking_level": thinking_level,
        "global_spine": global_spine,
        "regional_lens": regional_lens,
    }
    try:
        log_info(
            f"[AUTO-SWARM] Dispatching {cfg.broker_symbol} to Cloud Brain "
            f"(model={model_name} | thinking={thinking_level} | timeout={CLOUD_BRAIN_TIMEOUT_SEC}s)..."
        )
        r = requests.post(
            brain_url,
            json=payload,
            headers=headers,
            timeout=CLOUD_BRAIN_TIMEOUT_SEC,
        )
        if r.status_code == 200:
            data = r.json()
            um = data.get("usageMetadata") or data.get("usage") or {}
            t_tok = int(um.get("thoughtsTokenCount", 0) or 0) if isinstance(um, Mapping) else 0
            log_info(
                f"[CLOUD BRAIN USAGE] {cfg.canonical} | model={model_name} | "
                f"thinking={thinking_level} | thoughtsTokenCount={t_tok} | "
                f"desk_verdict={data.get('desk_verdict', 'N/A')}"
            )
            return data
        log_error(f"Cloud Brain HTTP {r.status_code}: {r.text[:300]}")
    except Exception as exc:
        log_error(f"Cloud Brain request exception: {exc}")
    return {}


def call_cloud_swarm_with_retry(
    trigger_reason: str,
    symbol: str,
    telemetry: str,
    spot: float,
    *,
    global_spine: str = "",
    regional_lens: str = "",
    state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    res = call_cloud_brain(
        trigger_reason,
        symbol,
        telemetry,
        spot,
        global_spine=global_spine,
        regional_lens=regional_lens,
        state=state,
    )
    if res and ("playbook" in res or "desk_verdict" in res):
        return res
    brain_url, _ = get_cloud_brain_url()
    if not brain_url:
        return {}
    time.sleep(3)
    return call_cloud_brain(
        trigger_reason,
        symbol,
        telemetry,
        spot,
        global_spine=global_spine,
        regional_lens=regional_lens,
        state=state,
    )


# ---------------------------------------------------------------------------
# 5. Per-Symbol Swarm Analysis & Trap Partitioning
# ---------------------------------------------------------------------------


def _save_symbol_auto_traps(broker_symbol: str, new_traps: list[dict[str, Any]]) -> None:
    """Replace ONLY `broker_symbol` traps in `auto_traps.json`, preserving other symbols."""
    existing = _load_armed_auto_traps()
    kept = [t for t in existing if str(t.get("symbol", "")).upper() != broker_symbol.upper()]
    atomic_write_json(AUTO_TRAPS_FILE, kept + new_traps)


def _get_local_gate_fn():
    try:
        from local_node.server import enforce_local_poc_vwap_and_rr_gate
    except ImportError:
        from server import enforce_local_poc_vwap_and_rr_gate  # type: ignore[no-redef]
    return enforce_local_poc_vwap_and_rr_gate


def run_swarm_analysis(
    trigger_reason: str = "SESSION_SCHEDULED_SYNC",
    dry_run: bool = False,
    symbol: str = "",
) -> None:
    """Run one symbol-scoped Cloud Brain Swarm cycle with full FX safety gates."""
    if not str(symbol or "").strip():
        log_warning("[AUTO-SWARM] Skipping run_swarm_analysis: explicit symbol is required.")
        return

    if not SWARM_EXECUTION_LOCK.acquire(blocking=False):
        log_info("[AUTO-SWARM] Analysis already in progress; skipping overlapping trigger.")
        return

    try:
        st = load_bot_state()
        ws = load_watcher_state()
        registry = get_instrument_registry()
        cfg = registry.resolve_tradable(symbol)
        sym = cfg.broker_symbol
        d = cfg.digits
        is_manual = "MANUAL" in str(trigger_reason).upper()

        brain_url, url_status = get_cloud_brain_url()
        if not brain_url:
            log_warning(f"[AUTO-SWARM SKIPPED] {cfg.canonical}: Cloud Brain URL unavailable ({url_status}).")
            return

        if not dry_run:
            wk_block, wk_reason = is_weekend_or_pre_monday_8am_gst()
            if wk_block:
                log_info(f"[AUTO-SWARM SKIPPED] {cfg.canonical}: {wk_reason}")
                return
            cb_block, cb_reason = is_circuit_breaker_locked(cfg.canonical, state=st, w_state=ws)
            if cb_block:
                log_warning(f"[AUTO-SWARM LOCKED] {cfg.canonical}: {cb_reason}")
                return

        dedup_file = get_debate_dedup_filepath(cfg.canonical)
        if not dry_run and not is_manual:
            db_blk, db_rsn = is_77_entry_blackout(cfg)
            if db_blk:
                log_info(f"[AUTO-SWARM PAUSED] {cfg.canonical}: {db_rsn}")
                return
            if os.path.exists(dedup_file):
                try:
                    with open(dedup_file, "r", encoding="utf-8") as df:
                        last_ts = float(df.read().strip() or 0.0)
                    if (time.time() - last_ts) < DEBATE_DEDUP_SECONDS:
                        log_info(f"[AUTO-SWARM DEDUP] Skipping {cfg.canonical} (< 30m since last run).")
                        return
                except Exception:
                    pass

        initialize_isolated_mt5()
        buys, sells, total_77 = get_namespace_directional_counts(sym, 77)
        if not dry_run and total_77 >= 3:
            log_info(
                f"[AUTO-SWARM] {cfg.canonical} 77XXXXX channel at max capacity "
                f"({total_77}/3 open: {buys}L/{sells}S)."
            )
            return

        hyd = registry.hydrate(sym, mt5_client=mt5)
        spot_dec = round_price((hyd.bid + hyd.ask) / Decimal("2"), d)
        spot = float(spot_dec)
        poc, vwap = get_intraday_poc_and_vwap(sym)
        try:
            m15_atr = get_m15_atr(sym, 14)
        except ValueError as exc:
            if not dry_run and not is_manual:
                log_warning(f"[AUTO-SWARM COST GATE] Skipping {cfg.canonical}: {exc}")
                return
            raise

        # Pre-dispatch cost gate for scheduled runs: skip Cloud Brain HTTP if spread/ATR > 0.22
        if not dry_run and not is_manual:
            ratio_ok, ratio_rsn, ratio_val = validate_spread_to_atr(
                hyd.spread_price,
                m15_atr,
                max_ratio=registry.max_spread_to_atr_ratio,
            )
            if not ratio_ok:
                ratio_str = f"{float(ratio_val):.3f}" if ratio_val is not None else "N/A"
                log_info(
                    f"[AUTO-SWARM COST GATE] Skipping {cfg.canonical} Cloud Brain dispatch: "
                    f"{ratio_rsn} (spread/ATR={ratio_str} > {registry.max_spread_to_atr_ratio})."
                )
                return

        force_macro = ("POST_TIER1" in trigger_reason) or is_manual
        _macro_txt, macro_meta = assemble_macro_context_for_symbol(
            cfg.canonical,
            force=force_macro,
            trigger_source=trigger_reason,
            state=st,
        )
        global_spine_txt = str((macro_meta.get("global_spine") or {}).get("summary", ""))
        lens_parts = [
            f"[{lk}]\n{str((macro_meta.get('lenses') or {}).get(lk, {}).get('summary', ''))}"
            for lk in macro_meta.get("lens_keys", [])
        ]
        regional_lens_txt = "\n\n".join(lens_parts)

        telemetry = build_headless_telemetry(trigger_reason, sym, force_macro_refresh=False)
        try:
            with open(dedup_file, "w", encoding="utf-8", newline="\n") as df:
                df.write(f"{time.time()}\n")
        except Exception:
            pass

        brain_resp = call_cloud_swarm_with_retry(
            trigger_reason,
            sym,
            telemetry,
            spot,
            global_spine=global_spine_txt,
            regional_lens=regional_lens_txt,
            state=st,
        )
        if not brain_resp:
            return

        verdict_ok, verdict_reason = evaluate_desk_verdict(brain_resp)
        if not verdict_ok:
            log_warning(f"[AUTO-SWARM] {cfg.canonical} halted by desk_verdict: {verdict_reason}")
            log_ledger_entry(
                source="AUTO_SWARM",
                event_type="DESK_VERDICT_BLOCKED",
                scenario_name=f"{cfg.canonical}_Desk_Verdict",
                symbol=sym,
                reason=verdict_reason,
                trigger_reason=trigger_reason,
                digits=d,
            )
            return

        playbook = brain_resp.get("playbook") or {}
        if not isinstance(playbook, dict) or not playbook:
            return

        transcript = brain_resp.get("raw_debate_transcript", [])
        batch_magic = generate_batch_magic(77)
        macro_sum = playbook.get("macro_summary", {})
        m_bias = macro_sum.get("bias", "NEUTRAL")
        m_score = macro_sum.get("macro_score", macro_sum.get("score", 50))
        scenarios = playbook.get("scenarios", {})
        risk_pct = float(st.get("auto_swarm_risk_pct", 2.0))

        armed_traps: list[dict[str, Any]] = []
        gate_verdicts: list[str] = []
        local_gate_fn = _get_local_gate_fn()

        log_ledger_entry(
            source="AUTO_SWARM",
            event_type="SWARM_GENERATED",
            scenario_name="Swarm_Debate_Complete",
            symbol=sym,
            reason=f"Generated {len(scenarios)} scenarios ({trigger_reason})",
            magic=batch_magic,
            trigger_reason=trigger_reason,
            digits=d,
        )

        safe_eq = calculate_resulting_equity()
        for sc_key, sc in scenarios.items():
            if not isinstance(sc, dict):
                continue
            sc_copy = dict(sc)
            sc_copy["symbol"] = sym
            sc_copy["name"] = f"AUTO_{cfg.canonical}_{sc.get('name', sc_key)}"
            ok, armed_sc, msg, rr = local_gate_fn(
                symbol=sym,
                sc_key=sc_key,
                sc=sc_copy,
                poc=poc,
                vwap=vwap,
                risk_pct=risk_pct,
            )

            if ok:
                is_buy = "BUY" in str(armed_sc.get("order_type", "BUY_LIMIT")).upper()
                bucket_ok, bucket_rsn = check_universal_currency_bucket(sym, is_buy)
                if not bucket_ok:
                    ok = False
                    msg = bucket_rsn
            if ok:
                cand_risk_usd = safe_eq * (float(armed_sc.get("effective_risk_pct", risk_pct)) / 100.0)
                port_ok, port_rsn = check_portfolio_open_risk_cap(sym, cand_risk_usd, safe_equity_usd=safe_eq)
                if not port_ok:
                    ok = False
                    msg = port_rsn

            gate_verdicts.append(f"{sc_key}: {msg}")
            if ok:
                armed_sc["symbol"] = sym
                armed_sc["magic"] = batch_magic
                armed_sc["source"] = "AUTO_SWARM"
                armed_traps.append(armed_sc)
                log_ledger_entry(
                    source="AUTO_SWARM",
                    event_type="PYTHON_ACCEPTED",
                    scenario_name=armed_sc["scenario_name"],
                    symbol=sym,
                    order_type=armed_sc["order_type"],
                    entry=armed_sc["entry_price"],
                    sl=armed_sc["stop_loss"],
                    tp=armed_sc["chosen_tp"],
                    lot_size=armed_sc["lot_size"],
                    confidence=armed_sc["confidence_score"],
                    risk_pct=armed_sc["effective_risk_pct"],
                    rr_ratio=rr,
                    reason=msg,
                    magic=batch_magic,
                    trigger_reason=trigger_reason,
                    digits=d,
                )
            else:
                log_ledger_entry(
                    source="AUTO_SWARM",
                    event_type="PYTHON_REJECTED",
                    scenario_name=sc_copy["name"],
                    symbol=sym,
                    order_type=str(sc.get("order_type", "")),
                    entry=float(sc.get("entry_price") or 0.0),
                    sl=float(sc.get("stop_loss") or 0.0),
                    tp=float(sc.get("take_profit_1") or 0.0),
                    confidence=int(sc.get("confidence_score") or 0),
                    rr_ratio=rr,
                    reason=msg,
                    magic=batch_magic,
                    trigger_reason=trigger_reason,
                    digits=d,
                )

        log_decision_context(
            magic_id=batch_magic,
            source="AUTO_SWARM",
            trigger_reason=trigger_reason,
            market_context={
                "symbol": sym,
                "canonical": cfg.canonical,
                "spot": spot,
                "poc": poc,
                "vwap": vwap,
                "m15_atr": m15_atr,
                "telemetry": telemetry,
            },
            raw_ai_response=transcript,
            python_gate_verdicts=gate_verdicts,
        )

        if not armed_traps:
            log_warning(
                f"[AUTO-SWARM] {cfg.canonical}: All scenarios rejected "
                f"({' ; '.join(gate_verdicts)})."
            )
            return

        if dry_run:
            log_success(f"[DRY-RUN COMPLETE] {cfg.canonical}: {len(armed_traps)} trap(s) passed.")
            return

        _save_symbol_auto_traps(sym, armed_traps)
        log_success(
            f"[AUTO-SWARM] Armed {len(armed_traps)} Virtual Trap(s) for {sym} (Batch #{batch_magic})."
        )

        trap_lines = []
        for t in armed_traps:
            rat = str(t.get("rationale", "")).strip()
            rat_line = f"\n    -> {rat[:140]}" if rat else ""
            trap_lines.append(
                f"  - {t['scenario_name']} ({t['order_type']}) @ {format_fx_price(t['entry_price'], d)} | "
                f"SL:{format_fx_price(t['stop_loss'], d)} | TP:{format_fx_price(t['chosen_tp'], d)} | "
                f"R:R:{t['rr_ratio']} | Lot:{t['lot_size']} ({t['effective_risk_pct']}%){rat_line}"
            )

        send_telegram_alert(
            f"[NEXUS] [AUTO-SWARM TRAPS ARMED{SEP}{cfg.canonical}{SEP}{trigger_reason}]\n"
            f"- Batch: #{batch_magic} | Spot: {format_fx_price(spot, d)} | "
            f"POC: {format_fx_price(poc, d)} | VWAP: {format_fx_price(vwap, d)}\n"
            f"- Macro Verdict: {m_bias} (Score: {m_score}/100)\n"
            + "\n".join(trap_lines)
        )
        broadcast_traps(armed_traps, source_tag="AUTO_SWARM", state=st)
    finally:
        SWARM_EXECUTION_LOCK.release()


def check_auto_position_closure_instantly(symbol: str) -> bool:
    if mt5 is None:
        return False
    initialize_isolated_mt5()
    positions = mt5.positions_get(symbol=symbol)
    current_77 = {int(p.ticket) for p in (positions or []) if is_auto_magic(p.magic)}
    prev = ACTIVE_77_TICKETS_CACHE.get(symbol, set())
    closed_detected = bool(prev and len(current_77) < len(prev))
    ACTIVE_77_TICKETS_CACHE[symbol] = current_77
    return closed_detected


def trigger_reanalysis_with_cooldown(symbol: str, reason_label: str) -> None:
    now = time.time()
    if (now - LAST_RETRIGGER_TS.get(symbol, 0.0)) < RETRIGGER_COOLDOWN_SECONDS:
        return
    LAST_RETRIGGER_TS[symbol] = now
    log_info(f"[AUTO-SWARM] Spawning immediate re-analysis for {symbol} ({reason_label})...")
    threading.Thread(
        target=run_swarm_analysis,
        args=(reason_label, False, symbol),
        daemon=True,
    ).start()


def manage_autonomous_state_and_traps() -> None:
    """Fast 2s monitor across enabled symbols for post-close retrigger & trap lifecycle."""
    st = load_bot_state()
    ws = load_watcher_state()
    cb_block, _ = is_circuit_breaker_locked(state=st, w_state=ws)
    if cb_block or mt5 is None:
        return

    initialize_isolated_mt5()
    enabled = get_instrument_registry().get_enabled_instruments()
    for cfg in enabled:
        enforce_isolated_oco(cfg.broker_symbol)
        if check_auto_position_closure_instantly(cfg.broker_symbol):
            sym_paused, _ = is_symbol_cb_paused(cfg.canonical, ws)
            if not sym_paused:
                trigger_reanalysis_with_cooldown(
                    cfg.broker_symbol,
                    f"INSTANT_POST_CLOSE_{cfg.canonical}",
                )


def sync_tier1_news_triggers(scheduler: Any) -> None:
    """Schedule per-symbol pre/post Tier-1 news Swarm triggers using `calendar_currencies`."""
    if not os.path.exists(CALENDAR_CACHE_FILE):
        return
    try:
        with open(CALENDAR_CACHE_FILE, "r", encoding="utf-8") as f:
            events = json.load(f)
        now_utc = get_now_utc()
        enabled = get_instrument_registry().get_enabled_instruments()
        for ev in events:
            ev_ccy = str(ev.get("country", "")).strip().upper()
            if str(ev.get("impact", "")).strip() != "High":
                continue
            dt = datetime.datetime.fromisoformat(str(ev.get("date")))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            title = str(ev.get("title", f"{ev_ccy}_News")).strip()
            pre_dt = dt - datetime.timedelta(minutes=60)
            post_dt = dt + datetime.timedelta(minutes=15)

            for cfg in enabled:
                if ev_ccy not in cfg.calendar_currencies:
                    continue
                pre_id = f"PRE_{cfg.canonical}_{int(dt.timestamp())}"
                if pre_dt > now_utc and pre_id not in SCHEDULED_NEWS_IDS:
                    scheduler.add_job(
                        run_swarm_analysis,
                        "date",
                        run_date=pre_dt,
                        args=[f"PRE_TIER1_60M_{cfg.canonical}_{title}", False, cfg.broker_symbol],
                        id=pre_id,
                    )
                    SCHEDULED_NEWS_IDS.add(pre_id)

                post_id = f"POST_{cfg.canonical}_{int(dt.timestamp())}"
                if post_dt > now_utc and post_id not in SCHEDULED_NEWS_IDS:
                    scheduler.add_job(
                        run_swarm_analysis,
                        "date",
                        run_date=post_dt,
                        args=[f"POST_TIER1_15M_{cfg.canonical}_{title}", False, cfg.broker_symbol],
                        id=post_id,
                    )
                    SCHEDULED_NEWS_IDS.add(post_id)
    except Exception:
        pass


def start_engine() -> None:
    initialize_isolated_mt5()
    if BlockingScheduler is None or ThreadPoolExecutor is None:
        log_error("[AUTONOMOUS ENGINE] APScheduler unavailable; cannot start scheduler.")
        return

    brain_url, url_status = get_cloud_brain_url()
    if not brain_url:
        log_warning(
            f"[AUTONOMOUS ENGINE] Cloud Brain URL unavailable ({url_status}); "
            "booting in standby mode (Swarm HTTP calls will skip cleanly without crashing)."
        )

    enabled = get_instrument_registry().get_enabled_instruments()
    if mt5 is not None:
        for cfg in enabled:
            positions = mt5.positions_get(symbol=cfg.broker_symbol)
            ACTIVE_77_TICKETS_CACHE[cfg.broker_symbol] = {
                int(p.ticket) for p in (positions or []) if is_auto_magic(p.magic)
            }

    scheduler = BlockingScheduler(
        executors={"default": ThreadPoolExecutor(6)},
        timezone=GST_TZ,
    )
    hours_gst = get_swarm_cron_hours_gst()
    staggered = register_swarm_cron_jobs(scheduler, enabled)
    scheduler.add_job(manage_autonomous_state_and_traps, "interval", seconds=2, id="fast_2s_monitor")
    scheduler.add_job(sync_tier1_news_triggers, "interval", minutes=30, args=[scheduler], id="news_sync")

    sync_tier1_news_triggers(scheduler)
    hrs_str = ",".join(str(h) for h in hours_gst)
    sched_str = ", ".join(f"{sym}@:{m:02d}" for sym, m in staggered)
    log_success(
        f"Autonomous Swarm Engine ({VERSION_TAG}) Online | "
        f"Session GST Cron (hours={hrs_str}): {sched_str}"
    )
    scheduler.start()


if __name__ == "__main__":
    if "--dry-run" in sys.argv:
        for cfg in get_instrument_registry().get_enabled_instruments():
            run_swarm_analysis(f"MANUAL_DRY_RUN_{cfg.canonical}", dry_run=True, symbol=cfg.broker_symbol)
    elif "--live-once" in sys.argv:
        for cfg in get_instrument_registry().get_enabled_instruments():
            run_swarm_analysis(f"MANUAL_LIVE_ONCE_{cfg.canonical}", dry_run=False, symbol=cfg.broker_symbol)
    else:
        start_engine()
