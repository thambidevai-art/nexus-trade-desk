"""[NEXUS] Single-node FastAPI Command Center & Multi-Symbol FX Control Plane.

Single-node Master VPS (`:8022`) architecture:
- Dual-layout imports (`local_node.*` in 01-Repo, bare fallback in flattened `02-Live\\`).
- Lazy/optional `MetaTrader5` and `requests` imports for offline FastAPI `TestClient`.
- Stdlib `GST_TZ = timezone(timedelta(hours=4))` + UTC timestamps (stdlib timezone only).
- Fail-closed HTTP 401 constant-time (`hmac.compare_digest`) auth supporting
  custom non-hex `WEBHOOK_SECRET_TOKEN` and `DASHBOARD_PASSPHRASE` with
  HttpOnly HMAC session cookies so raw secrets are never rendered in HTML/JSON.
- Atomic `bot_state.json` writes preserving concurrent `watcher.py` kill-switch
  trips; strictly read-only `watcher_state.json` Two-Tier CB telemetry.
- Fail-closed `sizing["accepted"]` & `spread_to_atr_ratio <= 0.22` gating,
  exact broker-digit FX pricing, Currency Bucket & 6.0% Portfolio Open Risk
  telemetry, and dormant `outbound_broadcaster` (single-node Master only).
"""

from __future__ import annotations

import csv
import datetime
from decimal import Decimal
import hashlib
import hmac
import json
import os
import re
import time
from typing import Any, Mapping

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
import uvicorn

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None  # type: ignore[assignment]

try:
    import requests
except ImportError:
    requests = None  # type: ignore[assignment]

try:
    from local_node.bookkeeper import (
        LEDGER_FILE,
        format_fx_price,
        get_latest_vault_debate,
        log_decision_context,
        log_ledger_entry,
    )
    from local_node.dashboard_ui import (
        render_full_dashboard_html,
        render_positions_rows,
        render_traps_rows,
    )
    from local_node.execution import (
        AUTO_TRAPS_FILE,
        LIVE_POSITIONS_CACHE_FILE,
        VIRTUAL_TRAPS_FILE,
        atomic_write_json,
        cleanup_expired_or_all_mt5_pending_orders,
        generate_batch_magic,
        get_intermarket_snapshot,
        get_last_closed_m15_bar_ts,
        get_namespace_directional_counts,
        get_supported_filling_mode,
        purge_stale_unfilled_batches,
        send_telegram_alert,
    )
    from local_node.instrument_registry import (
        InstrumentConfig,
        InstrumentRegistryError,
        UnknownInstrumentError,
        round_price,
        select_conservative_tick_value,
        to_decimal,
    )
    from local_node.logger import log_error, log_info, log_success, log_warning
    from local_node.risk_manager import (
        CIRCUIT_STATE_FILE,
        adjust_entry_for_spread,
        calculate_dynamic_position_size,
        calculate_resulting_equity,
        get_instrument_registry,
        get_intraday_poc_and_vwap,
        get_m15_atr,
        initialize_isolated_mt5,
        load_bot_state,
        save_bot_state,
    )
except ImportError:
    from bookkeeper import (  # type: ignore[no-redef]
        LEDGER_FILE,
        format_fx_price,
        get_latest_vault_debate,
        log_decision_context,
        log_ledger_entry,
    )
    from dashboard_ui import (  # type: ignore[no-redef]
        render_full_dashboard_html,
        render_positions_rows,
        render_traps_rows,
    )
    from execution import (  # type: ignore[no-redef]
        AUTO_TRAPS_FILE,
        LIVE_POSITIONS_CACHE_FILE,
        VIRTUAL_TRAPS_FILE,
        atomic_write_json,
        cleanup_expired_or_all_mt5_pending_orders,
        generate_batch_magic,
        get_intermarket_snapshot,
        get_last_closed_m15_bar_ts,
        get_namespace_directional_counts,
        get_supported_filling_mode,
        purge_stale_unfilled_batches,
        send_telegram_alert,
    )
    from instrument_registry import (  # type: ignore[no-redef]
        InstrumentConfig,
        InstrumentRegistryError,
        UnknownInstrumentError,
        round_price,
        select_conservative_tick_value,
        to_decimal,
    )
    from logger import log_error, log_info, log_success, log_warning  # type: ignore[no-redef]
    from risk_manager import (  # type: ignore[no-redef]
        CIRCUIT_STATE_FILE,
        adjust_entry_for_spread,
        calculate_dynamic_position_size,
        calculate_resulting_equity,
        get_instrument_registry,
        get_intraday_poc_and_vwap,
        get_m15_atr,
        initialize_isolated_mt5,
        load_bot_state,
        save_bot_state,
    )


VERSION_TAG = "nexus-v1"
GST_OFFSET = datetime.timedelta(hours=4)
GST_TZ = datetime.timezone(GST_OFFSET)

WATCHER_STATE_FILE = "watcher_state.json"
SESSION_COOKIE_NAME = "nexus_session"
FORBIDDEN_LEGACY_BRAIN_HOST = "-".join(("mt5", "sni" + "per", "brain"))

DEFAULT_MACRO_MODEL = "gemini-helium"
DEFAULT_SWARM_MODEL = "gemini-helium"
DEFAULT_HIGH_CONVICTION_MODEL = "gemini-4-neon"
DEFAULT_MACRO_THINKING_LEVEL = "LOW"
DEFAULT_SWARM_THINKING_LEVEL = "MEDIUM"
VALID_THINKING_LEVELS = frozenset({"LOW", "MEDIUM", "HIGH"})

MIN_CONFIDENCE_TO_ARM = 55
MIN_REWARD_TO_RISK_RATIO = 1.50
TP2_MIN_RR_FLOOR = 1.00

app = FastAPI(title="[NEXUS] Quant Desk Command Center", version="1.0.0")

LAST_DEPLOY_BANNER = "[NEXUS] Command Center Ready (Fail-Closed Multi-Symbol FX Gate)"


# ---------------------------------------------------------------------------
# 1. Timezone, Constant-Time Auth & Secret Hygiene Helpers
# ---------------------------------------------------------------------------


def get_now_utc() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def get_now_gst() -> datetime.datetime:
    return get_now_utc().astimezone(GST_TZ)


def _sanitize_token_value(raw: str | None) -> str:
    """Trim token verbatim (non-hex allowed) and reject empty or <REDACTED_...>."""
    val = str(raw or "").strip()
    if not val or "<REDACTED" in val.upper():
        return ""
    return val


def _build_valid_tokens() -> set[str]:
    tokens: set[str] = set()
    for env_key in ("DASHBOARD_PASSPHRASE", "WEBHOOK_SECRET_TOKEN", "SECRET_TOKEN"):
        cleaned = _sanitize_token_value(os.getenv(env_key, ""))
        if cleaned:
            tokens.add(cleaned)
    return tokens


VALID_TOKENS: set[str] = _build_valid_tokens()


def refresh_valid_tokens() -> set[str]:
    """Rebuild VALID_TOKENS from current environment variables."""
    global VALID_TOKENS
    VALID_TOKENS = _build_valid_tokens()
    return VALID_TOKENS


def _session_digest_for_token(secret_token: str) -> str:
    return hmac.new(
        secret_token.encode("utf-8"),
        b"nexus-dashboard-session-v1",
        hashlib.sha256,
    ).hexdigest()


def _matches_valid_token(candidate: str) -> str | None:
    """Return matching valid token using constant-time hmac.compare_digest, else None."""
    cleaned = _sanitize_token_value(candidate)
    if not cleaned:
        return None
    for valid_tok in list(VALID_TOKENS):
        v_clean = _sanitize_token_value(valid_tok)
        if not v_clean:
            continue
        if hmac.compare_digest(v_clean, cleaned):
            return v_clean
    return None


def _matches_session_cookie(cookie_val: str) -> bool:
    cleaned = str(cookie_val or "").strip()
    if not cleaned:
        return False
    for valid_tok in list(VALID_TOKENS):
        v_clean = _sanitize_token_value(valid_tok)
        if not v_clean:
            continue
        expected = _session_digest_for_token(v_clean)
        if hmac.compare_digest(expected, cleaned):
            return True
    return False


def verify_token(token: str) -> str:
    """Fail-closed constant-time token check (HTTP 401 on missing/invalid/redacted)."""
    matched = _matches_valid_token(token)
    if matched is None:
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: Invalid or missing passphrase token",
        )
    return matched


def verify_request_auth(request: Request, explicit_token: str = "") -> str | None:
    """Authorize via query/form token, X-Nexus-Token/Bearer header, or HttpOnly cookie."""
    candidates: list[str] = []
    if explicit_token:
        candidates.append(explicit_token)
    q_tok = request.query_params.get("token", "")
    if q_tok:
        candidates.append(q_tok)
    hdr_tok = request.headers.get("X-Nexus-Token", "")
    if hdr_tok:
        candidates.append(hdr_tok)
    auth_hdr = request.headers.get("Authorization", "")
    if auth_hdr.lower().startswith("bearer "):
        candidates.append(auth_hdr[7:].strip())

    for cand in candidates:
        matched = _matches_valid_token(cand)
        if matched is not None:
            return matched

    cookie_val = request.cookies.get(SESSION_COOKIE_NAME, "")
    if _matches_session_cookie(cookie_val):
        return ""

    raise HTTPException(
        status_code=401,
        detail="Unauthorized: Invalid or missing passphrase token",
    )


def _get_brain_url_status() -> dict[str, Any]:
    """Return safe Cloud Brain status without ever leaking raw secrets or legacy URLs."""
    raw = _sanitize_token_value(
        os.getenv("NEXUS_BRAIN_URL", "") or os.getenv("CLOUD_BRAIN_URL", "")
    )
    if not raw:
        return {"configured": False, "status": "UNSET"}
    if FORBIDDEN_LEGACY_BRAIN_HOST in raw.lower():
        log_error(
            f"[NEXUS] Blocked forbidden legacy Cloud Brain URL containing '{FORBIDDEN_LEGACY_BRAIN_HOST}'."
        )
        return {"configured": False, "status": "BLOCKED_LEGACY_URL"}
    return {"configured": True, "status": "CONFIGURED"}


# ---------------------------------------------------------------------------
# 2. Strict Validation, Atomic `bot_state.json` & Read-Only `watcher_state.json`
# ---------------------------------------------------------------------------


def parse_strict_bool(value: Any, *, fail_closed: bool = False) -> bool:
    """Strict boolean parser: never allows `bool('false') == True`."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in {"true", "1", "on"}:
            return True
        if norm in {"false", "0", "off"}:
            return False
    if fail_closed:
        return False
    raise ValueError(f"Invalid boolean value: {value!r}")


def validate_model_name(value: Any, field_name: str) -> str:
    """Validate model identifier: reject empty, control chars, or <REDACTED_...>."""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be empty")
    if "<REDACTED" in cleaned.upper():
        raise ValueError(f"{field_name} cannot contain a redacted placeholder")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"{field_name} cannot contain control characters")
    if len(cleaned) > 128:
        raise ValueError(f"{field_name} exceeds maximum length")
    return cleaned


def validate_thinking_level(value: Any, field_name: str) -> str:
    """Validate thinking level strictly against {'LOW', 'MEDIUM', 'HIGH'}."""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    norm = value.strip().upper()
    if norm not in VALID_THINKING_LEVELS:
        raise ValueError(
            f"Invalid {field_name}='{value}': must be one of {sorted(VALID_THINKING_LEVELS)}"
        )
    return norm


def get_effective_bot_state() -> dict[str, Any]:
    """Load `bot_state.json` and fill safe defaults for all cross-module Nexus keys."""
    st = load_bot_state()
    try:
        reg = get_instrument_registry()
        seed_trading = bool(reg.default_trading_enabled)
        seed_outbound = bool(reg.default_outbound_copy_enabled)
    except Exception:
        seed_trading = False
        seed_outbound = False

    st["trading_enabled"] = parse_strict_bool(
        st.get("trading_enabled", seed_trading), fail_closed=True
    )
    st["outbound_copy_enabled"] = parse_strict_bool(
        st.get("outbound_copy_enabled", seed_outbound), fail_closed=True
    )

    for key, default_val in (
        ("MACRO_MODEL", DEFAULT_MACRO_MODEL),
        ("SWARM_MODEL", DEFAULT_SWARM_MODEL),
        ("HIGH_CONVICTION_MODEL", DEFAULT_HIGH_CONVICTION_MODEL),
    ):
        try:
            st[key] = validate_model_name(st.get(key, default_val), key)
        except ValueError:
            st[key] = default_val

    for key, default_val in (
        ("MACRO_THINKING_LEVEL", DEFAULT_MACRO_THINKING_LEVEL),
        ("SWARM_THINKING_LEVEL", DEFAULT_SWARM_THINKING_LEVEL),
    ):
        try:
            st[key] = validate_thinking_level(st.get(key, default_val), key)
        except ValueError:
            st[key] = default_val

    return st


def atomic_update_bot_state(updates: Mapping[str, Any]) -> dict[str, Any]:
    """Load fresh `bot_state.json`, merge allowed updates, and persist atomically."""
    fresh = get_effective_bot_state()
    for key, val in updates.items():
        fresh[key] = val
    save_bot_state(fresh)
    return fresh


def read_watcher_state_readonly() -> dict[str, Any]:
    """Strictly READ-ONLY loader for `watcher_state.json` Two-Tier CB telemetry."""
    default_ws: dict[str, Any] = {
        "version": VERSION_TAG,
        "symbol_cb": {},
        "daily_portfolio_cb": {
            "date_gst": "",
            "daily_losses": 0,
            "daily_realized_pnl_usd": 0.0,
            "tripped": False,
            "trip_reason": "",
        },
    }
    if not os.path.exists(WATCHER_STATE_FILE):
        return default_ws
    try:
        with open(WATCHER_STATE_FILE, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            if isinstance(loaded.get("symbol_cb"), dict):
                default_ws["symbol_cb"] = loaded["symbol_cb"]
            if isinstance(loaded.get("daily_portfolio_cb"), dict):
                default_ws["daily_portfolio_cb"].update(loaded["daily_portfolio_cb"])
            if loaded.get("version"):
                default_ws["version"] = str(loaded["version"])
    except Exception as exc:
        log_warning(f"[NEXUS] Read-only watcher_state.json notice: {exc}")
    return default_ws


def get_latest_mt5_deal_timestamp() -> float:
    if mt5 is None:
        return float(get_now_utc().timestamp())
    initialize_isolated_mt5()
    now_u = get_now_utc() + datetime.timedelta(days=1)
    deals = mt5.history_deals_get(now_u - datetime.timedelta(days=2), now_u)
    if deals and len(deals) > 0:
        return float(max(int(d.time) for d in deals))
    return float(get_now_utc().timestamp())


# ---------------------------------------------------------------------------
# 3. Playbook Parsing, Metric Normalization & Fail-Closed Sizing Gate
# ---------------------------------------------------------------------------


def clean_and_parse_json(raw_text: str) -> dict[str, Any]:
    if not raw_text:
        raise ValueError("Empty JSON input")
    cleaned = re.sub(r"```(?:json)?", "", raw_text, flags=re.IGNORECASE).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        fixed = re.sub(r",\s*([}\]])", r"\1", cleaned)
        parsed = json.loads(fixed)
    if not isinstance(parsed, dict):
        raise ValueError("Playbook JSON root must be an object")
    return parsed


def normalize_condition_metric(metric: Any, canonical_symbol: str) -> str:
    """Normalize candle metrics to canonical `<SYM>_M15_CANDLE` / `SYMBOL_M15_CANDLE`."""
    canon = str(canonical_symbol or "").strip().upper()
    default_metric = f"{canon}_M15_CANDLE" if canon else "SYMBOL_M15_CANDLE"
    raw = str(metric or "").strip().upper()
    if not raw or raw == "SYMBOL_M15_CANDLE" or raw.endswith("_M15_CANDLE"):
        return default_metric if raw in ("", "SYMBOL_M15_CANDLE") else raw
    return raw


def normalize_condition_list(
    conds: Any,
    *,
    canonical_symbol: str = "",
    digits: int = 5,
) -> list[dict[str, Any]]:
    if not isinstance(conds, list):
        return []
    out: list[dict[str, Any]] = []
    for c in conds:
        if not isinstance(c, dict):
            continue
        raw_t = c.get("target_value") if c.get("target_value") is not None else c.get("value", 0.0)
        try:
            t_dec = to_decimal(raw_t, field_name="target_value")
        except Exception:
            continue
        if t_dec <= Decimal("0"):
            continue
        out.append(
            {
                "metric": normalize_condition_metric(c.get("metric"), canonical_symbol),
                "operator": str(c.get("operator", "WICK_REJECTION_AT_ZONE")).upper().strip(),
                "target_value": float(round_price(t_dec, digits)),
            }
        )
    return out


def normalize_scenario_dict(
    sc_key: str,
    sc: Mapping[str, Any],
    root_conf: int = 75,
    *,
    canonical_symbol: str = "",
    digits: int = 5,
) -> dict[str, Any]:
    norm = dict(sc)
    if norm.get("confidence_score") is None:
        norm["confidence_score"] = int(root_conf)
    if not norm.get("name") and not norm.get("scenario_name"):
        norm["name"] = (
            "Primary Trend Strategy"
            if "a" in str(sc_key).lower()
            else "Liquidity Sweep Counter-Move"
        )
    norm["execution_conditions"] = normalize_condition_list(
        norm.get("execution_conditions") or [],
        canonical_symbol=canonical_symbol,
        digits=digits,
    )
    norm["invalidation_conditions"] = normalize_condition_list(
        norm.get("invalidation_conditions") or [],
        canonical_symbol=canonical_symbol,
        digits=digits,
    )
    return norm


def infer_order_type(sc: Mapping[str, Any], spot: float) -> str:
    ot = str(sc.get("order_type", "")).upper().strip()
    dir_hint = str(sc.get("direction", "")).upper().strip()
    entry = float(sc.get("entry_price") or 0.0)
    sl = float(sc.get("stop_loss") or 0.0)
    tp = float(sc.get("take_profit_1") or sc.get("take_profit") or 0.0)
    if dir_hint in ("BUY", "LONG"):
        is_buy = True
    elif dir_hint in ("SELL", "SHORT"):
        is_buy = False
    else:
        is_buy = (tp > entry) if (tp > 0 and entry > 0) else (sl < entry)

    if ot in ("BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"):
        if is_buy and "SELL" in ot:
            return "BUY_LIMIT" if (spot <= 0 or entry <= spot) else "BUY_STOP"
        if (not is_buy) and "BUY" in ot:
            return "SELL_LIMIT" if (spot <= 0 or entry >= spot) else "SELL_STOP"
        return ot

    if is_buy:
        return "BUY_LIMIT" if (spot <= 0 or entry <= spot) else "BUY_STOP"
    return "SELL_LIMIT" if (spot <= 0 or entry >= spot) else "SELL_STOP"


def enforce_local_poc_vwap_and_rr_gate(
    symbol: str,
    sc_key: str,
    sc: Mapping[str, Any],
    poc: float,
    vwap: float,
    risk_pct: float = 2.0,
    lot_override: float = 0.0,
) -> tuple[bool, dict[str, Any], str, float]:
    """Fail-closed FX geometry, spread/ATR, sizing['accepted'], and R:R gate."""
    registry = get_instrument_registry()
    try:
        cfg = registry.resolve_tradable(symbol)
    except InstrumentRegistryError as exc:
        return False, dict(sc), f"Invalid or non-tradable symbol '{symbol}': {exc}", 0.0

    broker_symbol = cfg.broker_symbol
    digits = cfg.digits
    pip_size = float(cfg.pip_size)

    spot = 0.0
    if mt5 is not None:
        initialize_isolated_mt5()
        info = mt5.symbol_info(broker_symbol)
        if info is not None:
            digits = int(getattr(info, "digits", digits))
            bid = getattr(info, "bid", 0.0) or 0.0
            ask = getattr(info, "ask", 0.0) or 0.0
            if bid > 0 and ask > 0:
                spot = float(round_price((Decimal(str(bid)) + Decimal(str(ask))) / Decimal("2"), digits))

    st = get_effective_bot_state()
    sc_norm = normalize_scenario_dict(
        sc_key,
        sc,
        int(float(sc.get("confidence_score") or 75)),
        canonical_symbol=cfg.canonical,
        digits=digits,
    )
    conf = int(float(sc_norm.get("confidence_score") or 75))
    if conf < MIN_CONFIDENCE_TO_ARM:
        return False, sc_norm, f"Confidence {conf} < {MIN_CONFIDENCE_TO_ARM} (Sit on Hands)", 0.0

    raw_entry_f = float(sc_norm.get("entry_price") or 0.0)
    raw_sl_f = float(sc_norm.get("stop_loss") or sc_norm.get("raw_sl") or 0.0)
    tp1_f = float(sc_norm.get("take_profit_1") or sc_norm.get("take_profit") or 0.0)
    tp2_f = float(sc_norm.get("take_profit_2") or tp1_f)

    if raw_entry_f <= 0 or raw_sl_f <= 0 or tp1_f <= 0:
        return False, sc_norm, "Invalid zero price coordinates", 0.0

    raw_entry = float(round_price(raw_entry_f, digits))
    raw_sl = float(round_price(raw_sl_f, digits))
    tp1 = float(round_price(tp1_f, digits))
    tp2 = float(round_price(tp2_f, digits)) if tp2_f > 0 else tp1

    ot = infer_order_type(sc_norm, spot)
    is_buy = "BUY" in ot
    is_stop_order = "STOP" in ot

    if is_buy and not (raw_sl < raw_entry < tp1):
        return (
            False,
            sc_norm,
            f"Invalid BUY geometry (SL:{format_fx_price(raw_sl, digits)}, "
            f"Entry:{format_fx_price(raw_entry, digits)}, TP:{format_fx_price(tp1, digits)})",
            0.0,
        )
    if (not is_buy) and not (raw_sl > raw_entry > tp1):
        return (
            False,
            sc_norm,
            f"Invalid SELL geometry (SL:{format_fx_price(raw_sl, digits)}, "
            f"Entry:{format_fx_price(raw_entry, digits)}, TP:{format_fx_price(tp1, digits)})",
            0.0,
        )

    if spot > 0:
        if is_buy:
            if (not is_stop_order) and spot <= raw_sl:
                return False, sc_norm, f"Spot ({format_fx_price(spot, digits)}) already below BUY_LIMIT SL ({format_fx_price(raw_sl, digits)})", 0.0
            if is_stop_order and spot >= tp1:
                return False, sc_norm, f"Spot ({format_fx_price(spot, digits)}) already above BUY_STOP TP1 ({format_fx_price(tp1, digits)})", 0.0
        else:
            if (not is_stop_order) and spot >= raw_sl:
                return False, sc_norm, f"Spot ({format_fx_price(spot, digits)}) already above SELL_LIMIT SL ({format_fx_price(raw_sl, digits)})", 0.0
            if is_stop_order and spot <= tp1:
                return False, sc_norm, f"Spot ({format_fx_price(spot, digits)}) already below SELL_STOP TP1 ({format_fx_price(tp1, digits)})", 0.0

    exec_conds = list(sc_norm.get("execution_conditions") or [])
    is_primary_trend = ("a" in str(sc_key).lower()) or ("trend" in str(sc_norm.get("name", "")).lower())
    if is_primary_trend and poc > 0 and vwap > 0 and spot > 0:
        upper_wall = float(round_price(max(poc, vwap), digits))
        lower_wall = float(round_price(min(poc, vwap), digits))
        wall_tol = pip_size * 2.0
        if is_buy and spot < upper_wall and raw_entry >= lower_wall:
            has_reclaim = any(
                c.get("operator") == "CLOSES_ABOVE_ZONE"
                and float(c.get("target_value", 0)) >= lower_wall - wall_tol
                for c in exec_conds
                if isinstance(c, dict)
            )
            if not has_reclaim and ot == "BUY_STOP":
                exec_conds.append(
                    {
                        "metric": f"{cfg.canonical}_M15_CANDLE",
                        "operator": "CLOSES_ABOVE_ZONE",
                        "target_value": upper_wall,
                    }
                )
        elif (not is_buy) and spot > lower_wall and raw_entry <= upper_wall:
            has_breakdown = any(
                c.get("operator") == "CLOSES_BELOW_ZONE"
                and float(c.get("target_value", 0)) <= upper_wall + wall_tol
                for c in exec_conds
                if isinstance(c, dict)
            )
            if not has_breakdown and ot == "SELL_STOP":
                exec_conds.append(
                    {
                        "metric": f"{cfg.canonical}_M15_CANDLE",
                        "operator": "CLOSES_BELOW_ZONE",
                        "target_value": lower_wall,
                    }
                )

    adj_entry_raw, _ = adjust_entry_for_spread(broker_symbol, raw_entry, ot)
    adj_entry = float(round_price(adj_entry_raw, digits))

    sc_name_u = str(sc_norm.get("name", sc_norm.get("scenario_name", ""))).upper()
    sc_src_u = str(sc_norm.get("source", "")).upper()
    sc_magic_i = int(sc_norm.get("magic", 0) or 0)
    is_auto_swarm = (
        (7700000 <= sc_magic_i <= 7799999)
        or sc_name_u.startswith("AUTO_")
        or ("AUTO" in sc_src_u)
    )

    sizing = calculate_dynamic_position_size(
        symbol=broker_symbol,
        entry_price=adj_entry,
        raw_sl=raw_sl,
        is_buy=is_buy,
        risk_pct=risk_pct,
        confidence_score=conf,
        lot_override=lot_override,
        is_auto_swarm=is_auto_swarm,
    )

    if sizing.get("accepted") is not True:
        reason = str(sizing.get("reject_reason") or "SIZING_REJECTED")
        return False, sc_norm, f"Sizing gate rejected ({reason})", 0.0

    spread_ratio = sizing.get("spread_to_atr_ratio")
    if spread_ratio is not None and float(spread_ratio) > float(registry.max_spread_to_atr_ratio):
        return (
            False,
            sc_norm,
            f"SPREAD_COMPRESSED: spread/ATR ratio {float(spread_ratio):.3f} > {float(registry.max_spread_to_atr_ratio):.2f}",
            0.0,
        )

    lot_size = float(sizing.get("lot_size") or 0.0)
    if lot_size <= 0.0:
        return False, sc_norm, "Sizing gate returned zero lot size", 0.0

    buffered_sl = float(round_price(sizing["buffered_sl"], digits))
    eff_risk = float(sizing.get("effective_risk_pct", risk_pct))
    pad_price = float(round_price(sizing.get("pad_price", sizing.get("pad_usd", 0.0)), digits))

    risk_dist = abs(adj_entry - buffered_sl)
    if risk_dist <= (pip_size * 0.1):
        return False, sc_norm, "Zero risk distance after SL pad", 0.0

    tp_pref = str(st.get("tp_preference", "TP2_DIRECT")).upper()
    rr1 = round(abs(tp1 - adj_entry) / risk_dist, 2)
    rr2 = round(abs(tp2 - adj_entry) / risk_dist, 2) if tp2 > 0 else rr1

    if tp_pref == "TP2_DIRECT" and tp2 > 0 and rr2 >= TP2_MIN_RR_FLOOR:
        chosen_tp = tp2
        rr = rr2
    else:
        if rr1 >= MIN_REWARD_TO_RISK_RATIO:
            chosen_tp = tp1
            rr = rr1
        elif tp2 > 0 and rr2 >= MIN_REWARD_TO_RISK_RATIO:
            chosen_tp = tp2
            rr = rr2
        else:
            chosen_tp = tp1
            rr = rr1

    if rr < MIN_REWARD_TO_RISK_RATIO:
        return (
            False,
            sc_norm,
            f"R:R {rr} < {MIN_REWARD_TO_RISK_RATIO} after SL pad ({format_fx_price(pad_price, digits)})",
            rr,
        )

    armed = dict(sc_norm)
    armed.update(
        {
            "symbol": broker_symbol,
            "canonical_symbol": cfg.canonical,
            "digits": digits,
            "scenario_key": sc_key,
            "scenario_name": str(sc_norm.get("name", sc_norm.get("scenario_name", sc_key))),
            "order_type": ot,
            "raw_entry": raw_entry,
            "entry_price": adj_entry,
            "raw_sl": raw_sl,
            "stop_loss": buffered_sl,
            "take_profit_1": tp1,
            "take_profit_2": tp2,
            "take_profit": chosen_tp,
            "chosen_tp": chosen_tp,
            "lot_size": lot_size,
            "confidence_score": conf,
            "effective_risk_pct": eff_risk,
            "rr_ratio": rr,
            "pad_price": pad_price,
            "spread_to_atr_ratio": spread_ratio,
            "execution_conditions": exec_conds,
            "invalidation_conditions": list(sc_norm.get("invalidation_conditions") or []),
            "created_at": sc_norm.get("created_at", time.time()),
            "created_at_mt5_bar_ts": int(
                sc_norm.get("created_at_mt5_bar_ts", get_last_closed_m15_bar_ts(broker_symbol))
            ),
        }
    )
    return (
        True,
        armed,
        (
            f"Accepted ({cfg.canonical} R:R={rr}, TP={format_fx_price(chosen_tp, digits)}, "
            f"Pad={format_fx_price(pad_price, digits)}, Entry={format_fx_price(adj_entry, digits)}, Lot={lot_size})"
        ),
        rr,
    )


def recalculate_existing_traps_on_settings_change() -> None:
    """Recalculate armed traps per-symbol when risk/TP settings change."""
    st = get_effective_bot_state()
    registry = get_instrument_registry()
    tp_pref = str(st.get("tp_preference", "TP2_DIRECT")).upper()

    for filepath, is_auto in ((AUTO_TRAPS_FILE, True), (VIRTUAL_TRAPS_FILE, False)):
        if not os.path.exists(filepath):
            continue
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                traps = json.load(f)
            if not isinstance(traps, list) or not traps:
                continue

            base_risk = float(st.get("auto_swarm_risk_pct" if is_auto else "risk_pct", 2.0))
            updated_traps: list[dict[str, Any]] = []
            for t in traps:
                if not isinstance(t, dict):
                    continue
                t_sym = str(t.get("symbol") or t.get("canonical_symbol") or "").strip()
                if not t_sym:
                    updated_traps.append(t)
                    continue
                try:
                    cfg = registry.resolve_tradable(t_sym)
                except InstrumentRegistryError:
                    updated_traps.append(t)
                    continue

                digits = cfg.digits
                ot = str(t.get("order_type", "BUY_LIMIT")).upper()
                is_buy = "BUY" in ot
                entry = float(round_price(t.get("entry_price", 0.0), digits))
                raw_sl = float(round_price(t.get("raw_sl", t.get("stop_loss", 0.0)), digits))
                conf = int(t.get("confidence_score", 75))

                sizing = calculate_dynamic_position_size(
                    symbol=cfg.broker_symbol,
                    entry_price=entry,
                    raw_sl=raw_sl,
                    is_buy=is_buy,
                    risk_pct=base_risk,
                    confidence_score=conf,
                    is_auto_swarm=is_auto,
                )
                if sizing.get("accepted") is True and float(sizing.get("lot_size") or 0.0) > 0:
                    t["lot_size"] = float(sizing["lot_size"])
                    t["stop_loss"] = float(round_price(sizing["buffered_sl"], digits))
                    t["effective_risk_pct"] = float(sizing["effective_risk_pct"])

                tp1 = float(round_price(t.get("take_profit_1", t.get("take_profit", 0.0)), digits))
                tp2 = float(round_price(t.get("take_profit_2", tp1), digits))
                chosen = tp2 if (tp_pref == "TP2_DIRECT" and tp2 > 0) else tp1
                t["take_profit"] = chosen
                t["chosen_tp"] = chosen

                risk_d = abs(entry - float(t.get("stop_loss", 0.0)))
                if risk_d > (float(cfg.pip_size) * 0.1) and chosen > 0:
                    t["rr_ratio"] = round(abs(chosen - entry) / risk_d, 2)

                updated_traps.append(t)

            atomic_write_json(filepath, updated_traps)
        except Exception as exc:
            log_warning(f"[NEXUS] Recalculate traps notice ({filepath}): {exc}")


# ---------------------------------------------------------------------------
# 4. Trailing Overrides & FX Breakeven Helpers
# ---------------------------------------------------------------------------


def get_mql5_override_filepath() -> str:
    if mt5 is None:
        return "trailing_overrides.csv"
    initialize_isolated_mt5()
    t_info = mt5.terminal_info()
    if not t_info:
        return "trailing_overrides.csv"
    files_dir = os.path.join(t_info.data_path, "MQL5", "Files")
    os.makedirs(files_dir, exist_ok=True)
    return os.path.join(files_dir, "trailing_overrides.csv")


def upsert_trailing_override(ticket: int, mode: str, value: float) -> None:
    filepath = get_mql5_override_filepath()
    existing: dict[int, tuple[str, str]] = {}
    if os.path.exists(filepath):
        try:
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                for row in csv.reader(f):
                    if len(row) >= 3 and row[0].strip().isdigit():
                        existing[int(row[0].strip())] = (
                            row[1].strip().upper(),
                            row[2].strip(),
                        )
        except Exception:
            pass

    norm_mode = mode.upper().strip()
    if norm_mode in ("CLEAR", "CLEAR_TRAIL") or value <= 0:
        existing.pop(int(ticket), None)
    else:
        csv_mode = "ATR" if norm_mode in ("ATR", "TRAIL_ATR") else (
            "PIPS" if norm_mode in ("PIPS", "TRAIL_PIPS") else norm_mode
        )
        val_dec = to_decimal(value, field_name="trailing_value").normalize()
        existing[int(ticket)] = (csv_mode, format(val_dec, "f"))

    tmp = f"{filepath}.tmp.{os.getpid()}"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        for t_id, (m_str, val_str) in existing.items():
            writer.writerow([t_id, m_str, val_str])
    os.replace(tmp, filepath)


def compute_fx_breakeven_sl(
    symbol: str,
    price_open: float,
    is_buy: bool,
    *,
    spread_price: float = 0.0,
    digits_override: int | None = None,
) -> tuple[float, int, float]:
    """Compute exact broker-digit FX breakeven SL using `instrument_registry` (zero $0.25)."""
    registry = get_instrument_registry()
    try:
        cfg = registry.resolve(symbol)
        digits = int(digits_override) if digits_override is not None else cfg.digits
        pip_dec = cfg.pip_size
    except UnknownInstrumentError:
        digits = int(digits_override) if digits_override is not None else 5
        pip_dec = Decimal("0.01") if digits <= 3 else Decimal("0.0001")

    spread_dec = to_decimal(max(0.0, float(spread_price)), field_name="spread_price")
    # Lock at least 1.0 pip (or current spread if wider) to cover commission/spread drag
    offset_dec = max(pip_dec, spread_dec)
    open_dec = to_decimal(price_open, field_name="price_open")
    be_dec = (
        round_price(open_dec + offset_dec, digits)
        if is_buy
        else round_price(open_dec - offset_dec, digits)
    )
    return float(be_dec), digits, float(round_price(offset_dec, digits))


# ---------------------------------------------------------------------------
# 5. Portfolio Currency Bucket, Open Risk % & Multi-Symbol Telemetry
# ---------------------------------------------------------------------------


def compute_portfolio_risk_and_buckets(
    positions: list[dict[str, Any]],
    traps: list[dict[str, Any]],
    safe_equity: float,
) -> dict[str, Any]:
    """Compute Currency Bucket directional exposure & Portfolio Open Risk % vs 6.0% cap."""
    registry = get_instrument_registry()
    max_bucket = int(registry.defaults.get("max_same_direction_per_currency", 1))
    max_open_risk_pct = float(registry.defaults.get("max_portfolio_open_risk_pct", 6.0))

    buckets: dict[str, dict[str, int]] = {}

    def _add_leg(sym_str: str, is_buy: bool) -> None:
        try:
            cfg = registry.resolve(sym_str)
        except UnknownInstrumentError:
            return
        dir_mult = 1 if is_buy else -1
        for ccy, sign in cfg.currency_signs.items():
            eff = sign * dir_mult
            if eff == 0:
                continue
            c_key = ccy.upper()
            if c_key not in buckets:
                buckets[c_key] = {"long": 0, "short": 0}
            if eff > 0:
                buckets[c_key]["long"] += 1
            else:
                buckets[c_key]["short"] += 1

    open_risk_usd = Decimal("0")
    unprotected_manual: list[dict[str, Any]] = []

    for p in positions:
        p_sym = str(p.get("symbol", ""))
        p_is_buy = str(p.get("type", "BUY")).upper() == "BUY"
        _add_leg(p_sym, p_is_buy)

        sl_val = float(p.get("sl") or 0.0)
        magic = int(p.get("magic") or 0)
        if sl_val <= 0.0:
            if magic == 0:
                unprotected_manual.append(
                    {
                        "ticket": int(p.get("ticket", 0)),
                        "symbol": p_sym,
                        "volume": float(p.get("volume", 0.0)),
                    }
                )
            continue

        open_p = to_decimal(p.get("price_open", 0.0), field_name="price_open")
        sl_dec = to_decimal(sl_val, field_name="sl")
        vol_dec = to_decimal(p.get("volume", 0.0), field_name="volume")
        if vol_dec <= Decimal("0"):
            continue

        usd_per_unit = Decimal("0")
        if mt5 is not None:
            try:
                s_info = mt5.symbol_info(p_sym)
                if s_info is not None:
                    tick_sz = to_decimal(s_info.trade_tick_size, field_name="trade_tick_size")
                    tick_val = select_conservative_tick_value(
                        getattr(s_info, "trade_tick_value_loss", 0),
                        s_info.trade_tick_value,
                    )
                    if tick_sz > Decimal("0"):
                        usd_per_unit = tick_val / tick_sz
            except Exception:
                usd_per_unit = Decimal("0")

        if usd_per_unit <= Decimal("0"):
            # Offline fallback estimate: standard 100k contract (~$10/pip)
            try:
                cfg = registry.resolve(p_sym)
                usd_per_unit = Decimal("10") / cfg.pip_size
            except UnknownInstrumentError:
                usd_per_unit = Decimal("100000")

        if p_is_buy and sl_dec < open_p:
            open_risk_usd += (open_p - sl_dec) * vol_dec * usd_per_unit
        elif (not p_is_buy) and sl_dec > open_p:
            open_risk_usd += (sl_dec - open_p) * vol_dec * usd_per_unit

    for t in traps:
        t_sym = str(t.get("symbol") or t.get("canonical_symbol") or "").strip()
        if not t_sym:
            continue
        t_ot = str(t.get("order_type", "BUY_LIMIT")).upper()
        _add_leg(t_sym, "BUY" in t_ot)

    safe_eq_dec = to_decimal(max(0.0, float(safe_equity)), field_name="safe_equity")
    open_risk_pct = (
        round(float((open_risk_usd / safe_eq_dec) * Decimal("100")), 2)
        if safe_eq_dec > Decimal("0")
        else 0.0
    )
    breached_buckets = [
        ccy
        for ccy, counts in buckets.items()
        if counts["long"] > max_bucket or counts["short"] > max_bucket
    ]

    return {
        "currency_buckets": buckets,
        "max_same_direction_per_currency": max_bucket,
        "breached_buckets": breached_buckets,
        "open_risk_usd": round(float(open_risk_usd), 2),
        "open_risk_pct": open_risk_pct,
        "max_portfolio_open_risk_pct": max_open_risk_pct,
        "open_risk_cap_exceeded": open_risk_pct > max_open_risk_pct,
        "unprotected_manual_positions": unprotected_manual,
        "has_unprotected_manual": len(unprotected_manual) > 0,
    }


def _load_traps_file(filepath: str) -> list[dict[str, Any]]:
    if not os.path.exists(filepath):
        return []
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def get_consolidated_telemetry_and_tables() -> dict[str, Any]:
    """Assemble multi-symbol FX telemetry, Currency Buckets, Two-Tier CB, and HTML rows."""
    registry = get_instrument_registry()
    enabled_cfgs: list[InstrumentConfig] = registry.get_enabled_instruments()
    st = get_effective_bot_state()
    ws = read_watcher_state_readonly()
    today_gst = get_now_gst().strftime("%Y-%m-%d")

    cache: dict[str, Any] = {}
    cache_fresh = False
    if os.path.exists(LIVE_POSITIONS_CACHE_FILE):
        try:
            with open(LIVE_POSITIONS_CACHE_FILE, "r", encoding="utf-8") as f:
                cache = json.load(f)
            if (time.time() - float(cache.get("updated_at", 0.0))) < 6.0:
                cache_fresh = True
        except Exception:
            pass

    symbols_telemetry: dict[str, dict[str, Any]] = {}
    positions: list[dict[str, Any]] = []
    balance = 0.0
    equity = 0.0
    safe_eq = 0.0
    ndx_chg = 0.0
    vix_price = 0.0
    vix_chg = 0.0
    counts: dict[str, Any] = {}

    if cache_fresh and isinstance(cache.get("symbols"), dict):
        balance = round(float(cache.get("balance", 0.0)), 2)
        equity = round(float(cache.get("equity", 0.0)), 2)
        safe_eq = round(float(cache.get("safe_equity", 0.0)), 2)
        ndx_chg = float(cache.get("ndx_chg_pct", 0.0))
        vix_price = float(cache.get("vix_price", 0.0))
        vix_chg = float(cache.get("vix_chg_pct", 0.0))
        counts = dict(cache.get("channel_counts") or {})
        positions = list(cache.get("positions") or [])
        cached_syms = cache.get("symbols") or {}
        for cfg in enabled_cfgs:
            snap = dict(cached_syms.get(cfg.broker_symbol) or {})
            digits = int(snap.get("digits", cfg.digits))
            m15_atr = float(round_price(snap.get("m15_atr", 0.0), digits)) if snap.get("m15_atr") else 0.0
            spot = float(round_price(snap.get("spot", 0.0), digits)) if snap.get("spot") else 0.0
            poc = float(round_price(snap.get("poc", 0.0), digits)) if snap.get("poc") else 0.0
            vwap = float(round_price(snap.get("vwap", 0.0), digits)) if snap.get("vwap") else 0.0
            symbols_telemetry[cfg.broker_symbol] = {
                "canonical": cfg.canonical,
                "alias": cfg.alias,
                "broker_symbol": cfg.broker_symbol,
                "digits": digits,
                "pip_size": float(cfg.pip_size),
                "style_bias": cfg.style_bias,
                "spot": spot,
                "spot_formatted": format_fx_price(spot, digits) if spot > 0 else f"{0:.{digits}f}",
                "spread_pips": round(float(snap.get("spread_pips", 0.0)), 1),
                "poc": poc,
                "poc_formatted": format_fx_price(poc, digits) if poc > 0 else f"{0:.{digits}f}",
                "vwap": vwap,
                "vwap_formatted": format_fx_price(vwap, digits) if vwap > 0 else f"{0:.{digits}f}",
                "m15_atr": m15_atr,
                "m15_atr_formatted": format_fx_price(m15_atr, digits),
                "atr_075": float(round_price(m15_atr * 0.75, digits)) if m15_atr > 0 else 0.0,
                "atr_150": float(round_price(m15_atr * 1.50, digits)) if m15_atr > 0 else 0.0,
                "channel_counts": snap.get("channel_counts", {}),
            }
    else:
        if mt5 is not None:
            initialize_isolated_mt5()
            acc = mt5.account_info()
            balance = round(float(acc.balance), 2) if acc else 0.0
            equity = round(float(acc.equity), 2) if acc else 0.0
            safe_eq = round(float(calculate_resulting_equity()), 2)

            for p in mt5.positions_get() or []:
                try:
                    p_cfg = registry.resolve(p.symbol)
                    p_digits = p_cfg.digits
                except UnknownInstrumentError:
                    s_info = mt5.symbol_info(p.symbol)
                    p_digits = int(s_info.digits) if s_info else 5
                positions.append(
                    {
                        "ticket": int(p.ticket),
                        "symbol": p.symbol,
                        "digits": p_digits,
                        "type": "BUY" if p.type == mt5.POSITION_TYPE_BUY else "SELL",
                        "volume": float(p.volume),
                        "price_open": float(round_price(p.price_open, p_digits)),
                        "price_current": float(round_price(p.price_current, p_digits)),
                        "sl": float(round_price(p.sl, p_digits)) if float(p.sl) > 0 else 0.0,
                        "tp": float(round_price(p.tp, p_digits)) if float(p.tp) > 0 else 0.0,
                        "profit": round(float(p.profit), 2),
                        "magic": int(p.magic),
                        "progress_pct": 0.0,
                        "status_text": "Live MT5 Sync",
                    }
                )

            auto_b, auto_s, auto_t = get_namespace_directional_counts("", 77)
            dash_b, dash_s, dash_t = get_namespace_directional_counts("", 13)
            manual_t = sum(1 for p in positions if int(p.get("magic", 0)) == 0)
            counts = {
                "auto_buys": auto_b,
                "auto_sells": auto_s,
                "auto_total": auto_t,
                "dash_buys": dash_b,
                "dash_sells": dash_s,
                "dash_total": dash_t,
                "manual_total": manual_t,
            }
            try:
                ndx_snap = get_intermarket_snapshot("NDX")
                vix_snap = get_intermarket_snapshot("VIX")
                ndx_chg = float(ndx_snap.get("chg_pct", 0.0))
                vix_price = float(vix_snap.get("price", 0.0))
                vix_chg = float(vix_snap.get("chg_pct", 0.0))
            except Exception:
                pass

        for cfg in enabled_cfgs:
            digits = cfg.digits
            spot = 0.0
            spread_pips = 0.0
            poc = 0.0
            vwap = 0.0
            m15_atr = 0.0
            sym_counts: dict[str, int] = {}
            if mt5 is not None:
                try:
                    hyd = registry.hydrate(cfg.broker_symbol, mt5_client=mt5)
                    digits = hyd.digits
                    spot = float(round_price((hyd.bid + hyd.ask) / Decimal("2"), digits))
                    spread_pips = round(float(hyd.spread_pips), 1)
                    poc, vwap = get_intraday_poc_and_vwap(hyd.broker_symbol)
                    try:
                        m15_atr = get_m15_atr(hyd.broker_symbol, 14)
                    except Exception:
                        m15_atr = 0.0
                    ab, as_, at = get_namespace_directional_counts(hyd.broker_symbol, 77)
                    db, ds, dt = get_namespace_directional_counts(hyd.broker_symbol, 13)
                    sym_counts = {
                        "auto_buys": ab,
                        "auto_sells": as_,
                        "auto_total": at,
                        "dash_buys": db,
                        "dash_sells": ds,
                        "dash_total": dt,
                    }
                except Exception as exc:
                    log_warning(f"[NEXUS] Live telemetry hydration notice ({cfg.broker_symbol}): {exc}")

            symbols_telemetry[cfg.broker_symbol] = {
                "canonical": cfg.canonical,
                "alias": cfg.alias,
                "broker_symbol": cfg.broker_symbol,
                "digits": digits,
                "pip_size": float(cfg.pip_size),
                "style_bias": cfg.style_bias,
                "spot": spot,
                "spot_formatted": format_fx_price(spot, digits) if spot > 0 else f"{0:.{digits}f}",
                "spread_pips": spread_pips,
                "poc": poc,
                "poc_formatted": format_fx_price(poc, digits) if poc > 0 else f"{0:.{digits}f}",
                "vwap": vwap,
                "vwap_formatted": format_fx_price(vwap, digits) if vwap > 0 else f"{0:.{digits}f}",
                "m15_atr": m15_atr,
                "m15_atr_formatted": format_fx_price(m15_atr, digits),
                "atr_075": float(round_price(m15_atr * 0.75, digits)) if m15_atr > 0 else 0.0,
                "atr_150": float(round_price(m15_atr * 1.50, digits)) if m15_atr > 0 else 0.0,
                "channel_counts": sym_counts,
            }

    # Attach read-only Two-Tier CB status per symbol
    symbol_cb_map = ws.get("symbol_cb") or {}
    daily_cb = ws.get("daily_portfolio_cb") or {}
    global_cb_tripped = bool(daily_cb.get("tripped")) and (
        not daily_cb.get("date_gst") or str(daily_cb.get("date_gst")) == today_gst
    )
    for b_sym, s_data in symbols_telemetry.items():
        canon = s_data["canonical"]
        entry = symbol_cb_map.get(canon) or symbol_cb_map.get(b_sym) or {}
        paused_today = bool(entry.get("paused")) and (
            not entry.get("date_gst") or str(entry.get("date_gst")) == today_gst
        )
        s_data["cb_paused"] = bool(paused_today or global_cb_tripped)
        s_data["cb_consecutive_losses"] = int(entry.get("consecutive_losses", 0))
        s_data["cb_reason"] = (
            str(daily_cb.get("trip_reason") or "Global daily portfolio CB tripped")
            if global_cb_tripped
            else str(entry.get("pause_reason") or "")
        )

    v_traps = _load_traps_file(VIRTUAL_TRAPS_FILE)
    a_traps = _load_traps_file(AUTO_TRAPS_FILE)
    portfolio_risk = compute_portfolio_risk_and_buckets(
        positions=positions,
        traps=a_traps + v_traps,
        safe_equity=safe_eq if safe_eq > 0 else equity,
    )

    pos_rows_html = render_positions_rows(positions, symbols_telemetry)
    trap_rows_html = render_traps_rows(a_traps, v_traps)

    return {
        "version": VERSION_TAG,
        "timestamp_utc": get_now_utc().isoformat(),
        "timestamp_gst": get_now_gst().strftime("%Y-%m-%d %H:%M:%S GST"),
        "enabled_symbols": [c.broker_symbol for c in enabled_cfgs],
        "symbols": symbols_telemetry,
        "balance": balance,
        "equity": equity,
        "safe_eq": safe_eq,
        "ndx_chg": ndx_chg,
        "vix_price": vix_price,
        "vix_chg": vix_chg,
        "counts": counts,
        "positions": positions,
        "portfolio_risk": portfolio_risk,
        "circuit_breaker": {
            "symbol_cb": symbol_cb_map,
            "daily_portfolio_cb": daily_cb,
            "global_tripped": global_cb_tripped,
        },
        "safety_flags": {
            "trading_enabled": bool(st["trading_enabled"]),
            "outbound_copy_enabled": bool(st["outbound_copy_enabled"]),
            "kill_switch": bool(st.get("kill_switch", False)),
        },
        "model_config": {
            "MACRO_MODEL": st["MACRO_MODEL"],
            "SWARM_MODEL": st["SWARM_MODEL"],
            "HIGH_CONVICTION_MODEL": st["HIGH_CONVICTION_MODEL"],
            "MACRO_THINKING_LEVEL": st["MACRO_THINKING_LEVEL"],
            "SWARM_THINKING_LEVEL": st["SWARM_THINKING_LEVEL"],
        },
        "cloud_brain": _get_brain_url_status(),
        "pos_rows_html": pos_rows_html,
        "trap_rows_html": trap_rows_html,
        "banner": LAST_DEPLOY_BANNER,
    }


# ---------------------------------------------------------------------------
# 6. FastAPI Endpoints (Single-Node Master Only)
# ---------------------------------------------------------------------------


async def _parse_request_payload(request: Request) -> dict[str, Any]:
    """Parse either JSON body or HTML form body into a plain dict."""
    ctype = str(request.headers.get("content-type", "")).lower()
    if "application/json" in ctype:
        data = await request.json()
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="JSON body must be an object")
        return dict(data)
    form = await request.form()
    return {k: v for k, v in form.items()}


@app.get("/api/live_state")
def api_live_state(request: Request, token: str = ""):
    verify_request_auth(request, token)
    data = get_consolidated_telemetry_and_tables()
    return JSONResponse(data)


@app.post("/api/set_trailing")
async def api_set_trailing(request: Request):
    global LAST_DEPLOY_BANNER
    payload = await _parse_request_payload(request)
    verify_request_auth(request, str(payload.get("token", "")))

    mode_u = str(payload.get("mode", "")).upper().strip()
    valid_modes = {"LOCK_BE", "TRAIL_ATR", "ATR", "TRAIL_PIPS", "PIPS", "CLEAR_TRAIL", "CLEAR"}
    if mode_u not in valid_modes:
        return JSONResponse(
            {"status": "error", "detail": f"Unsupported trailing mode '{mode_u}'"},
            status_code=400,
        )

    raw_ticket = payload.get("ticket", 0)
    try:
        ticket = int(raw_ticket or 0)
    except Exception:
        return JSONResponse({"status": "error", "detail": "Invalid ticket"}, status_code=400)

    raw_val = payload.get("value", 0.0)
    try:
        value = float(raw_val or 0.0)
    except Exception:
        return JSONResponse({"status": "error", "detail": "Invalid trailing value"}, status_code=400)

    raw_symbol = str(payload.get("symbol", "")).strip()
    registry = get_instrument_registry()
    target_broker_symbol: str | None = None
    if raw_symbol and raw_symbol.lower() != "all":
        try:
            target_broker_symbol = registry.resolve(raw_symbol).broker_symbol
        except UnknownInstrumentError as exc:
            return JSONResponse({"status": "error", "detail": str(exc)}, status_code=400)

    if mt5 is not None:
        initialize_isolated_mt5()

    open_positions: list[Any] = []
    if mt5 is not None:
        if ticket > 0:
            open_positions = list(mt5.positions_get(ticket=ticket) or [])
        else:
            all_pos = list(mt5.positions_get() or [])
            if target_broker_symbol:
                open_positions = [p for p in all_pos if str(p.symbol) == target_broker_symbol]
            else:
                open_positions = all_pos

    if mode_u == "LOCK_BE":
        if not open_positions:
            return JSONResponse(
                {"status": "no_positions", "updated": [], "detail": "No matching open positions found"},
                status_code=200,
            )
        updated: list[dict[str, Any]] = []
        errors: list[str] = []
        for p in open_positions:
            s_info = mt5.symbol_info(p.symbol) if mt5 is not None else None
            digits_ov = int(s_info.digits) if s_info is not None else None
            spread_px = (
                max(0.0, float(s_info.ask) - float(s_info.bid))
                if (s_info is not None and getattr(s_info, "ask", 0) and getattr(s_info, "bid", 0))
                else 0.0
            )
            is_buy = p.type == mt5.POSITION_TYPE_BUY
            be_sl, digits, offset_px = compute_fx_breakeven_sl(
                p.symbol,
                float(p.price_open),
                is_buy,
                spread_price=spread_px,
                digits_override=digits_ov,
            )
            res = mt5.order_send(
                {
                    "action": mt5.TRADE_ACTION_SLTP,
                    "position": int(p.ticket),
                    "symbol": p.symbol,
                    "sl": be_sl,
                    "tp": float(p.tp),
                }
            )
            if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                updated.append(
                    {
                        "ticket": int(p.ticket),
                        "symbol": p.symbol,
                        "be_sl": be_sl,
                        "be_sl_formatted": format_fx_price(be_sl, digits),
                        "offset": offset_px,
                        "digits": digits,
                    }
                )
            else:
                errors.append(f"#{p.ticket} ({p.symbol}) SLTP failed")

        if updated:
            summary = ", ".join(f"#{u['ticket']} {u['symbol']} @ {u['be_sl_formatted']}" for u in updated)
            LAST_DEPLOY_BANNER = f"[NEXUS] Locked FX Breakeven: {summary}"
            send_telegram_alert(f"[NEXUS] LOCKED BREAKEVEN: {summary}")
        else:
            LAST_DEPLOY_BANNER = f"[NEXUS] Could not lock BE: {'; '.join(errors)}"

        return JSONResponse(
            {
                "status": "ok" if updated else "failed",
                "mode": "LOCK_BE",
                "updated": updated,
                "errors": errors,
                "banner": LAST_DEPLOY_BANNER,
            }
        )

    # TRAIL_ATR / TRAIL_PIPS / CLEAR_TRAIL
    target_tickets: list[int] = []
    if ticket > 0:
        target_tickets = [ticket]
    elif open_positions:
        target_tickets = [int(p.ticket) for p in open_positions]
    else:
        return JSONResponse(
            {"status": "no_positions", "updated_tickets": [], "detail": "No matching open positions"},
            status_code=200,
        )

    if mode_u in ("TRAIL_ATR", "ATR", "TRAIL_PIPS", "PIPS") and value <= 0:
        return JSONResponse(
            {"status": "error", "detail": "Trailing value must be > 0"},
            status_code=400,
        )

    for t_id in target_tickets:
        upsert_trailing_override(t_id, mode_u, value)

    if mode_u in ("CLEAR", "CLEAR_TRAIL"):
        LAST_DEPLOY_BANNER = f"[NEXUS] Cleared Trailing Override on {len(target_tickets)} ticket(s)"
    else:
        LAST_DEPLOY_BANNER = f"[NEXUS] Trailing Override Armed ({mode_u}={value}) on {len(target_tickets)} ticket(s)"
        send_telegram_alert(f"[NEXUS] TRAILING OVERRIDE SET ({mode_u}={value}) on tickets {target_tickets}")

    return JSONResponse(
        {
            "status": "ok",
            "mode": mode_u,
            "value": value,
            "updated_tickets": target_tickets,
            "banner": LAST_DEPLOY_BANNER,
        }
    )


@app.post("/api/position_action")
async def api_position_action(request: Request):
    global LAST_DEPLOY_BANNER
    payload = await _parse_request_payload(request)
    verify_request_auth(request, str(payload.get("token", "")))

    try:
        ticket = int(payload.get("ticket", 0) or 0)
    except Exception:
        return JSONResponse({"status": "error", "detail": "Invalid ticket"}, status_code=400)
    action_type = str(payload.get("action_type", "")).upper().strip()
    if action_type not in ("CLOSE_50", "CLOSE_FULL"):
        return JSONResponse({"status": "error", "detail": "Invalid action_type"}, status_code=400)

    if mt5 is None:
        return JSONResponse({"status": "error", "detail": "MT5 unavailable offline"}, status_code=503)

    initialize_isolated_mt5()
    positions = mt5.positions_get(ticket=ticket)
    if not positions:
        LAST_DEPLOY_BANNER = f"[NEXUS] Ticket #{ticket} not found"
        return JSONResponse({"status": "not_found", "banner": LAST_DEPLOY_BANNER}, status_code=404)

    p = positions[0]
    s_info = mt5.symbol_info(p.symbol)
    tick = mt5.symbol_info_tick(p.symbol)
    if not s_info or not tick:
        return JSONResponse({"status": "error", "detail": "Missing symbol/tick info"}, status_code=500)

    is_buy = p.type == mt5.POSITION_TYPE_BUY
    vol = float(p.volume)
    if action_type == "CLOSE_50":
        step = float(s_info.volume_step) if s_info.volume_step > 0 else 0.01
        vol = max(float(s_info.volume_min), round(int((vol * 0.5) / step) * step, 2))

    for fill_mode in (
        get_supported_filling_mode(p.symbol),
        mt5.ORDER_FILLING_IOC,
        mt5.ORDER_FILLING_FOK,
        mt5.ORDER_FILLING_RETURN,
    ):
        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": p.symbol,
            "volume": vol,
            "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
            "position": int(p.ticket),
            "price": tick.bid if is_buy else tick.ask,
            "deviation": 25,
            "magic": int(p.magic),
            "comment": "NEXUS Dash Close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": fill_mode,
        }
        res = mt5.order_send(req)
        if res and res.retcode == mt5.TRADE_RETCODE_DONE:
            LAST_DEPLOY_BANNER = f"[NEXUS] Executed {action_type} ({vol} lots) on #{ticket} ({p.symbol})"
            send_telegram_alert(f"[NEXUS] DASHBOARD {action_type}: Closed {vol} lots on #{ticket} ({p.symbol})")
            return JSONResponse({"status": "ok", "ticket": ticket, "volume": vol, "banner": LAST_DEPLOY_BANNER})

    return JSONResponse({"status": "failed", "detail": f"Order close rejected for #{ticket}"}, status_code=500)


@app.post("/api/update_settings")
async def api_update_settings(request: Request):
    global LAST_DEPLOY_BANNER
    payload = await _parse_request_payload(request)
    verify_request_auth(request, str(payload.get("token", "")))

    updates: dict[str, Any] = {}
    errors: list[str] = []

    # 1. Strict boolean flags (never allow bool("false") == True)
    for bool_key in ("trading_enabled", "outbound_copy_enabled"):
        if bool_key in payload:
            try:
                updates[bool_key] = parse_strict_bool(payload[bool_key], fail_closed=False)
            except ValueError as exc:
                errors.append(f"{bool_key}: {exc}")

    # 2. Dynamic Model Switcher strings
    for model_key in ("MACRO_MODEL", "SWARM_MODEL", "HIGH_CONVICTION_MODEL"):
        if model_key in payload:
            try:
                updates[model_key] = validate_model_name(payload[model_key], model_key)
            except ValueError as exc:
                errors.append(str(exc))

    # 3. Validated Thinking Levels
    for think_key in ("MACRO_THINKING_LEVEL", "SWARM_THINKING_LEVEL"):
        if think_key in payload:
            try:
                updates[think_key] = validate_thinking_level(payload[think_key], think_key)
            except ValueError as exc:
                errors.append(str(exc))

    # 4. Risk, TP & Circuit Breaker parameters
    if "tp_preference" in payload:
        tp_val = str(payload["tp_preference"]).strip().upper()
        if tp_val not in ("TP1_FIRST", "TP2_DIRECT"):
            errors.append(f"Invalid tp_preference='{tp_val}'")
        else:
            updates["tp_preference"] = tp_val

    if "circuit_breaker_scope" in payload:
        scope_val = str(payload["circuit_breaker_scope"]).strip().upper()
        if scope_val not in ("AUTO_ONLY_77XX", "ALL_TRADES"):
            errors.append(f"Invalid circuit_breaker_scope='{scope_val}'")
        else:
            updates["circuit_breaker_scope"] = scope_val

    for float_key, lo, hi in (
        ("risk_pct", 0.1, 30.0),
        ("auto_swarm_risk_pct", 0.1, 30.0),
        ("manual_max_loss_pct", 5.0, 50.0),
    ):
        if float_key in payload and str(payload[float_key]).strip() != "":
            try:
                val = round(float(payload[float_key]), 2)
                if not (lo <= val <= hi):
                    errors.append(f"{float_key} must be between {lo} and {hi}")
                else:
                    updates[float_key] = val
            except Exception:
                errors.append(f"Invalid numeric value for {float_key}")

    for int_key, lo, hi in (
        ("max_consecutive_losses", 1, 20),
        ("max_daily_losses", 1, 30),
    ):
        if int_key in payload and str(payload[int_key]).strip() != "":
            try:
                val = int(payload[int_key])
                if not (lo <= val <= hi):
                    errors.append(f"{int_key} must be between {lo} and {hi}")
                else:
                    updates[int_key] = val
            except Exception:
                errors.append(f"Invalid integer value for {int_key}")

    if errors:
        return JSONResponse(
            {"status": "rejected", "errors": errors, "detail": "; ".join(errors)},
            status_code=400,
        )

    saved = atomic_update_bot_state(updates)
    recalculate_existing_traps_on_settings_change()

    t_status = "LIVE" if saved["trading_enabled"] else "PAUSED"
    c_status = "ON" if saved["outbound_copy_enabled"] else "OFF"
    LAST_DEPLOY_BANNER = (
        f"[NEXUS] Settings Saved | Trading: {t_status} | Outbound Copy: {c_status} | "
        f"Macro: {saved['MACRO_MODEL']} ({saved['MACRO_THINKING_LEVEL']}) | "
        f"Swarm: {saved['SWARM_MODEL']} ({saved['SWARM_THINKING_LEVEL']}) | "
        f"HighConv: {saved['HIGH_CONVICTION_MODEL']}"
    )
    send_telegram_alert(LAST_DEPLOY_BANNER)

    return JSONResponse(
        {
            "status": "ok",
            "banner": LAST_DEPLOY_BANNER,
            "settings": {
                "trading_enabled": saved["trading_enabled"],
                "outbound_copy_enabled": saved["outbound_copy_enabled"],
                "MACRO_MODEL": saved["MACRO_MODEL"],
                "SWARM_MODEL": saved["SWARM_MODEL"],
                "HIGH_CONVICTION_MODEL": saved["HIGH_CONVICTION_MODEL"],
                "MACRO_THINKING_LEVEL": saved["MACRO_THINKING_LEVEL"],
                "SWARM_THINKING_LEVEL": saved["SWARM_THINKING_LEVEL"],
                "risk_pct": saved.get("risk_pct", 2.0),
                "auto_swarm_risk_pct": saved.get("auto_swarm_risk_pct", 2.0),
                "tp_preference": saved.get("tp_preference", "TP2_DIRECT"),
                "circuit_breaker_scope": saved.get("circuit_breaker_scope", "AUTO_ONLY_77XX"),
                "max_consecutive_losses": saved.get("max_consecutive_losses", 3),
                "max_daily_losses": saved.get("max_daily_losses", 5),
                "manual_max_loss_pct": saved.get("manual_max_loss_pct", 30.0),
            },
        }
    )


@app.get("/toggle_kill")
def toggle_kill(request: Request, token: str = ""):
    global LAST_DEPLOY_BANNER
    verify_request_auth(request, token)
    current = get_effective_bot_state()
    new_kill = not bool(current.get("kill_switch", False))
    updates: dict[str, Any] = {"kill_switch": new_kill}
    if new_kill:
        updates["trading_enabled"] = False
    else:
        updates["circuit_reset_ts"] = get_latest_mt5_deal_timestamp()
    atomic_update_bot_state(updates)

    if new_kill:
        atomic_write_json(VIRTUAL_TRAPS_FILE, [])
        atomic_write_json(AUTO_TRAPS_FILE, [])
        for cfg in get_instrument_registry().get_enabled_instruments():
            cleanup_expired_or_all_mt5_pending_orders(cfg.broker_symbol, force_all=True)
        LAST_DEPLOY_BANNER = "[NEXUS] KILL SWITCH ENGAGED — Trading Paused & Pending Traps Purged"
        send_telegram_alert(LAST_DEPLOY_BANNER)
    else:
        LAST_DEPLOY_BANNER = "[NEXUS] KILL SWITCH RELEASED — Trading remains paused until explicitly enabled"
        send_telegram_alert(LAST_DEPLOY_BANNER)

    if "application/json" in str(request.headers.get("accept", "")).lower():
        return JSONResponse({"status": "ok", "kill_switch": new_kill, "banner": LAST_DEPLOY_BANNER})
    return RedirectResponse(url="/", status_code=303)


@app.get("/unlock_circuit")
def unlock_circuit(request: Request, token: str = ""):
    global LAST_DEPLOY_BANNER
    verify_request_auth(request, token)
    atomic_update_bot_state(
        {
            "kill_switch": False,
            "circuit_reset_ts": get_latest_mt5_deal_timestamp(),
        }
    )
    if os.path.exists(CIRCUIT_STATE_FILE):
        try:
            with open(CIRCUIT_STATE_FILE, "r", encoding="utf-8") as f:
                c_state = json.load(f)
            c_state["manual_review_lock"] = False
            c_state["hibernating_today"] = False
            c_state["consecutive_losses"] = 0
            c_state["daily_losses"] = 0
            c_state["freeze_reason"] = ""
            atomic_write_json(CIRCUIT_STATE_FILE, c_state)
        except Exception:
            pass
    LAST_DEPLOY_BANNER = "[NEXUS] Circuit Reset Timestamp Updated (watcher_state.json remains read-only)"
    send_telegram_alert(LAST_DEPLOY_BANNER)

    if "application/json" in str(request.headers.get("accept", "")).lower():
        return JSONResponse({"status": "ok", "banner": LAST_DEPLOY_BANNER})
    return RedirectResponse(url="/", status_code=303)


@app.get("/purge_traps/{source_type}")
def purge_traps(request: Request, source_type: str, token: str = ""):
    global LAST_DEPLOY_BANNER
    verify_request_auth(request, token)
    enabled_cfgs = get_instrument_registry().get_enabled_instruments()
    if source_type == "manual":
        atomic_write_json(VIRTUAL_TRAPS_FILE, [])
        for cfg in enabled_cfgs:
            purge_stale_unfilled_batches(cfg.broker_symbol, 13)
        LAST_DEPLOY_BANNER = "[NEXUS] Purged all 13XXXXX Playbook Traps & Working Orders."
    elif source_type == "auto":
        atomic_write_json(AUTO_TRAPS_FILE, [])
        for cfg in enabled_cfgs:
            purge_stale_unfilled_batches(cfg.broker_symbol, 77)
        LAST_DEPLOY_BANNER = "[NEXUS] Purged all 77XXXXX Auto-Swarm Traps & Working Orders."
    else:
        atomic_write_json(VIRTUAL_TRAPS_FILE, [])
        atomic_write_json(AUTO_TRAPS_FILE, [])
        for cfg in enabled_cfgs:
            cleanup_expired_or_all_mt5_pending_orders(cfg.broker_symbol, force_all=True)
        LAST_DEPLOY_BANNER = "[NEXUS] Purged ALL Pending Traps & MT5 Working Orders."

    if "application/json" in str(request.headers.get("accept", "")).lower():
        return JSONResponse({"status": "ok", "banner": LAST_DEPLOY_BANNER})
    return RedirectResponse(url="/", status_code=303)


@app.get("/cancel_single_trap/{source_file}/{idx}")
def cancel_single_trap(request: Request, source_file: str, idx: int, token: str = ""):
    global LAST_DEPLOY_BANNER
    verify_request_auth(request, token)
    target = AUTO_TRAPS_FILE if source_file == "auto" else VIRTUAL_TRAPS_FILE
    if os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                traps = json.load(f)
            if isinstance(traps, list) and 0 <= idx < len(traps):
                removed = traps.pop(idx)
                atomic_write_json(target, traps)
                LAST_DEPLOY_BANNER = f"[NEXUS] Cancelled Trap: {removed.get('scenario_name', 'Setup')}"
        except Exception:
            pass

    if "application/json" in str(request.headers.get("accept", "")).lower():
        return JSONResponse({"status": "ok", "banner": LAST_DEPLOY_BANNER})
    return RedirectResponse(url="/", status_code=303)


@app.get("/export_ledger")
def export_ledger_route(request: Request, token: str = ""):
    verify_request_auth(request, token)
    if os.path.exists(LEDGER_FILE):
        return FileResponse(LEDGER_FILE, filename="nexus_swarm_ledger.csv", media_type="text/csv")
    return JSONResponse({"status": "No swarm_ledger.csv found yet"}, status_code=404)


@app.post("/deploy_playbook")
async def deploy_playbook(request: Request):
    """Validate explicit FX symbol + sizing['accepted'] and arm 13XXXXX virtual traps."""
    global LAST_DEPLOY_BANNER
    payload = await _parse_request_payload(request)
    verify_request_auth(request, str(payload.get("token", "")))

    playbook_raw = str(payload.get("playbook_json", "")).strip()
    if not playbook_raw:
        return JSONResponse(
            {"status": "rejected", "error": "playbook_json is required"},
            status_code=400,
        )

    try:
        parsed = clean_and_parse_json(playbook_raw)
    except Exception as exc:
        LAST_DEPLOY_BANNER = f"[NEXUS] JSON Parse Error: {exc}"
        return JSONResponse(
            {"status": "rejected", "error": f"JSON Parse Error: {exc}"},
            status_code=400,
        )

    # Require explicit valid tradable symbol (never silently default to symbol #1)
    explicit_symbol = str(payload.get("symbol") or parsed.get("symbol") or "").strip()
    if not explicit_symbol:
        LAST_DEPLOY_BANNER = "[NEXUS] Rejected Playbook: Explicit symbol is required"
        return JSONResponse(
            {"status": "rejected", "error": "Explicit symbol is required (no silent default)"},
            status_code=400,
        )

    registry = get_instrument_registry()
    try:
        cfg = registry.resolve_tradable(explicit_symbol)
    except InstrumentRegistryError as exc:
        LAST_DEPLOY_BANNER = f"[NEXUS] Rejected Playbook Symbol '{explicit_symbol}': {exc}"
        return JSONResponse(
            {"status": "rejected", "error": str(exc)},
            status_code=400,
        )

    try:
        risk_pct = float(payload.get("risk_pct", 2.0) or 2.0)
        lot_override = float(payload.get("lot_override", 0.0) or 0.0)
    except Exception:
        return JSONResponse(
            {"status": "rejected", "error": "Invalid risk_pct or lot_override"},
            status_code=400,
        )

    broker_symbol = cfg.broker_symbol
    poc, vwap = 0.0, 0.0
    if mt5 is not None:
        try:
            poc, vwap = get_intraday_poc_and_vwap(broker_symbol)
        except Exception:
            poc, vwap = 0.0, 0.0

    batch_magic = generate_batch_magic(13)
    root_conf = int(float(parsed.get("confidence_score") or 75))
    scenarios = parsed.get("scenarios", parsed.get("playbook", {}))
    if not isinstance(scenarios, dict) or not scenarios:
        scenarios = {
            k: v
            for k, v in parsed.items()
            if isinstance(v, dict) and ("entry_price" in v or "stop_loss" in v)
        }

    if not scenarios:
        LAST_DEPLOY_BANNER = "[NEXUS] 0 scenarios found in submitted playbook JSON."
        return JSONResponse(
            {"status": "rejected", "error": "0 scenarios found in playbook JSON"},
            status_code=400,
        )

    armed_list: list[dict[str, Any]] = []
    verdicts: list[str] = []
    for sc_key, sc in scenarios.items():
        if not isinstance(sc, dict):
            continue
        sc_input = dict(sc)
        if sc_input.get("confidence_score") is None:
            sc_input["confidence_score"] = root_conf
        ok, armed_sc, msg, rr = enforce_local_poc_vwap_and_rr_gate(
            symbol=broker_symbol,
            sc_key=sc_key,
            sc=sc_input,
            poc=poc,
            vwap=vwap,
            risk_pct=risk_pct,
            lot_override=lot_override,
        )
        verdicts.append(f"{sc_key}: {msg}")
        if ok:
            armed_sc["magic"] = batch_magic
            armed_sc["source"] = "TELEGRAM_DASHBOARD"
            armed_list.append(armed_sc)
            log_ledger_entry(
                source="TELEGRAM_DASHBOARD",
                event_type="PYTHON_ACCEPTED",
                scenario_name=armed_sc["scenario_name"],
                symbol=broker_symbol,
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
                trigger_reason="MANUAL_DASHBOARD",
                digits=armed_sc["digits"],
            )
        else:
            log_ledger_entry(
                source="TELEGRAM_DASHBOARD",
                event_type="PYTHON_REJECTED",
                scenario_name=str(armed_sc.get("name", sc_key)),
                symbol=broker_symbol,
                order_type=str(armed_sc.get("order_type", "")),
                entry=float(armed_sc.get("entry_price") or 0.0),
                sl=float(armed_sc.get("stop_loss") or 0.0),
                tp=float(armed_sc.get("take_profit_1") or 0.0),
                confidence=int(armed_sc.get("confidence_score") or 0),
                rr_ratio=rr,
                reason=msg,
                magic=batch_magic,
                trigger_reason="MANUAL_DASHBOARD",
                digits=cfg.digits,
            )

    log_decision_context(
        magic_id=batch_magic,
        source="TELEGRAM_DASHBOARD",
        trigger_reason="MANUAL_DASHBOARD_UPLOAD",
        market_context={"symbol": broker_symbol, "canonical": cfg.canonical, "poc": poc, "vwap": vwap},
        raw_ai_response=parsed,
        python_gate_verdicts=verdicts,
    )

    st = get_effective_bot_state()
    trading_note = "" if st["trading_enabled"] else " (Trading PAUSED — dispatch held until enabled)"

    if armed_list:
        existing_traps = [
            t for t in _load_traps_file(VIRTUAL_TRAPS_FILE)
            if str(t.get("symbol", "")) != broker_symbol
        ]
        atomic_write_json(VIRTUAL_TRAPS_FILE, existing_traps + armed_list)
        LAST_DEPLOY_BANNER = (
            f"[NEXUS] Armed {len(armed_list)} {cfg.canonical} Trap(s) (Batch #{batch_magic}){trading_note}"
        )
        return JSONResponse(
            {
                "status": "armed",
                "symbol": broker_symbol,
                "canonical": cfg.canonical,
                "digits": cfg.digits,
                "trading_enabled": bool(st["trading_enabled"]),
                "armed_count": len(armed_list),
                "traps": armed_list,
                "verdicts": verdicts,
                "banner": LAST_DEPLOY_BANNER,
            }
        )

    LAST_DEPLOY_BANNER = f"[NEXUS] 0 Scenarios Passed Gate ({cfg.canonical}): {' ; '.join(verdicts)}"
    return JSONResponse(
        {
            "status": "rejected",
            "symbol": broker_symbol,
            "canonical": cfg.canonical,
            "armed_count": 0,
            "verdicts": verdicts,
            "error": LAST_DEPLOY_BANNER,
        },
        status_code=400,
    )


@app.get("/", response_class=HTMLResponse)
def render_command_center(request: Request, token: str = ""):
    matched_tok = verify_request_auth(request, token)
    st = get_effective_bot_state()
    live = get_consolidated_telemetry_and_tables()
    vault_data = get_latest_vault_debate()
    enabled_instruments = get_instrument_registry().get_enabled_instruments()
    html = render_full_dashboard_html(
        st=st,
        live=live,
        vault_data=vault_data,
        banner=LAST_DEPLOY_BANNER,
        enabled_instruments=enabled_instruments,
    )
    resp = HTMLResponse(content=html)
    if matched_tok:
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=_session_digest_for_token(matched_tok),
            httponly=True,
            samesite="lax",
            path="/",
        )
    return resp


if __name__ == "__main__":
    initialize_isolated_mt5()
    port = int(os.getenv("PORT", "8022"))
    log_success(f"[NEXUS] Command Center ({VERSION_TAG}) Starting on Port {port}")
    uvicorn.run(app, host="0.0.0.0", port=port)
