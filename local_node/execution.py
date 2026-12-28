"""[NEXUS] Symbol-agnostic FX execution engine with fail-closed safety gates.

Enforces strict `trading_enabled is True`, spread-to-ATR <= 0.22, Python-side
stops_level==0 SL floor, 2.5x Free-Margin pre-dispatch guard, dynamic IOC-first
filling-mode bitmask, closed-candle rates[-2] wick triggers, broker-first
intermarket feeds from `config/instruments.json`, and dormant outbound copy shims.
"""

from __future__ import annotations

import datetime
from decimal import Decimal
import json
import os
import random
import threading
import time
from typing import Any
from urllib.parse import quote as url_quote

try:
    import requests
except ImportError:
    requests = None  # type: ignore[assignment]

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None  # type: ignore[assignment]

try:
    from local_node.bookkeeper import log_ledger_entry
    from local_node.instrument_registry import (
        HydratedInstrument,
        UnknownInstrumentError,
        compute_pending_to_market_band,
        compute_proximity_gate,
        compute_wick_thresholds,
        round_price,
        to_decimal,
        validate_sl_and_spread_guard,
        validate_spread_to_atr,
    )
    from local_node.logger import log_error, log_info, log_success, log_warning
    from local_node.risk_manager import (
        get_instrument_registry,
        get_intraday_poc_and_vwap,
        get_m15_atr,
        get_m15_atr_decimal,
        load_bot_state,
        resolve_active_symbol,
    )
except ImportError:
    from bookkeeper import log_ledger_entry  # type: ignore[no-redef]
    from instrument_registry import (  # type: ignore[no-redef]
        HydratedInstrument,
        UnknownInstrumentError,
        compute_pending_to_market_band,
        compute_proximity_gate,
        compute_wick_thresholds,
        round_price,
        to_decimal,
        validate_sl_and_spread_guard,
        validate_spread_to_atr,
    )
    from logger import log_error, log_info, log_success, log_warning  # type: ignore[no-redef]
    from risk_manager import (  # type: ignore[no-redef]
        get_instrument_registry,
        get_intraday_poc_and_vwap,
        get_m15_atr,
        get_m15_atr_decimal,
        load_bot_state,
        resolve_active_symbol,
    )


VERSION_TAG = "nexus-v1"
SEP = " | "
HTTPS = "https://"
HTTP = "http://"

VIRTUAL_TRAPS_FILE = "virtual_traps.json"
AUTO_TRAPS_FILE = "auto_traps.json"
LIVE_POSITIONS_CACHE_FILE = "live_positions_cache.json"

# 0.0 signals "enforce config/instruments.json max_spread_pips + max_spread_to_atr_ratio".
MAX_SPREAD_POINTS_DEFAULT = 0.0

MAX_CHANNEL_SAME_DIRECTION = 2
MAX_CHANNEL_TOTAL_POSITIONS = 3

_INTERMARKET_TTL_SEC = 120.0
_INTERMARKET_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _clean_env_secret(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val or val.upper().startswith("<REDACTED"):
        return ""
    return val


def _get_telegram_bot_token() -> str:
    return _clean_env_secret("TELEGRAM_BOT_TOKEN")


def _get_telegram_chat_id() -> str:
    return _clean_env_secret("TELEGRAM_CHAT_ID") or _clean_env_secret("ALLOWED_CHAT_ID")


def _get_webhook_secret_token() -> str:
    return _clean_env_secret("WEBHOOK_SECRET_TOKEN") or _clean_env_secret("SECRET_TOKEN")


# Compat exports for untouched Phase 2/3 modules (fail-closed: empty when unset).
TELEGRAM_BOT_TOKEN = _get_telegram_bot_token()
TELEGRAM_CHAT_ID = _get_telegram_chat_id()
ALLOWED_CHAT_ID = TELEGRAM_CHAT_ID
WEBHOOK_SECRET_TOKEN = _get_webhook_secret_token()


def atomic_write_json(filepath: str, data: Any) -> None:
    """Windows lock-safe atomic JSON writer (BOM-free UTF-8, LF)."""
    tmp_path = f"{filepath}.tmp.{os.getpid()}.{random.randint(100, 999)}"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        for _ in range(5):
            try:
                os.replace(tmp_path, filepath)
                return
            except PermissionError:
                time.sleep(0.04)
        with open(filepath, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
    except Exception as exc:
        log_error(f"[NEXUS] Atomic JSON write failed for {filepath}: {exc}")
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def is_auto_magic(magic: int) -> bool:
    return 7700000 <= int(magic) <= 7799999


def is_dashboard_magic(magic: int) -> bool:
    return 1300000 <= int(magic) <= 1399999


def get_node_tag() -> str:
    return "[NEXUS]"


def send_telegram_alert(text: str) -> None:
    """Send plain-text [NEXUS] alert to configured Telegram chat (fail-closed if unset)."""
    token = _get_telegram_bot_token()
    chat_id = _get_telegram_chat_id()
    if not token or not chat_id:
        log_warning("[NEXUS] Telegram alert skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID unset")
        return
    if requests is None:
        log_warning("[NEXUS] Telegram alert skipped: requests package unavailable")
        return
    url = f"{HTTPS}api.telegram.org/bot{token}/sendMessage"
    tagged_text = text if text.startswith("[NEXUS]") else f"{get_node_tag()} {text}"

    def _fire() -> None:
        try:
            requests.post(
                url,
                json={"chat_id": chat_id, "text": tagged_text[:4000]},
                timeout=15,
            )
        except Exception as exc:
            log_warning(f"[NEXUS] Telegram alert dispatch warning: {exc}")

    threading.Thread(target=_fire, daemon=True).start()


def generate_batch_magic(prefix: int = 13) -> int:
    now_ts = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    suffix = now_ts % 100000
    if suffix < 10000:
        suffix += 10000
    return int(f"{prefix}{suffix}")


def _hydrate_symbol(symbol: str = "") -> HydratedInstrument:
    if mt5 is None:
        raise RuntimeError("[NEXUS] MetaTrader5 client is unavailable")
    resolved = resolve_active_symbol(symbol)
    return get_instrument_registry().hydrate(resolved, mt5_client=mt5)


def _format_price(value: Any, digits: int) -> str:
    return f"{round_price(value, digits):.{digits}f}"


def get_last_closed_m15_bar_ts(symbol: str = "") -> int:
    hydrated = _hydrate_symbol(symbol)
    rates = mt5.copy_rates_from_pos(hydrated.broker_symbol, mt5.TIMEFRAME_M15, 0, 3)
    if rates is not None and len(rates) >= 2:
        return int(rates[-2]["time"])
    return 0


def _try_mt5_intermarket_quote(broker_symbol: str) -> dict[str, Any] | None:
    if mt5 is None or not broker_symbol:
        return None
    try:
        info = mt5.symbol_info(broker_symbol)
        if info is None or not getattr(info, "visible", True):
            if hasattr(mt5, "symbol_select"):
                mt5.symbol_select(broker_symbol, True)
            info = mt5.symbol_info(broker_symbol)
        if info is None:
            return None

        bid = float(getattr(info, "bid", 0.0) or 0.0)
        ask = float(getattr(info, "ask", 0.0) or 0.0)
        if bid > 0 and ask > 0 and ask >= bid:
            price = (bid + ask) / 2.0
        elif bid > 0:
            price = bid
        elif ask > 0:
            price = ask
        else:
            return None

        digits = max(0, int(getattr(info, "digits", 3)))
        day_high = price
        day_low = price
        chg_pct = 0.0
        try:
            rates = mt5.copy_rates_from_pos(broker_symbol, mt5.TIMEFRAME_M15, 0, 32)
            if rates is not None and len(rates) >= 2:
                day_high = max(float(r["high"]) for r in rates)
                day_low = min(float(r["low"]) for r in rates)
                prev = float(rates[0]["open"])
                if prev > 0:
                    chg_pct = round(((price - prev) / prev) * 100.0, 2)
        except Exception:
            pass

        return {
            "price": float(round_price(price, digits)),
            "chg_pct": chg_pct,
            "high": float(round_price(day_high, digits)),
            "low": float(round_price(day_low, digits)),
            "source": "MT5",
            "stale": False,
        }
    except Exception:
        return None


def _try_yahoo_intermarket_quote(yahoo_symbol: str, *, is_fallback: bool, stale_on_fallback: bool) -> dict[str, Any] | None:
    if not yahoo_symbol or requests is None:
        return None
    encoded = url_quote(yahoo_symbol, safe="")
    url = f"{HTTPS}query1.finance.yahoo.com/v8/finance/chart/{encoded}?interval=15m&range=2d"
    try:
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=4.0)
        if resp.status_code != 200:
            return None
        res_block = resp.json().get("chart", {}).get("result", [])
        if not res_block:
            return None
        meta = res_block[0].get("meta", {})
        price = float(meta.get("regularMarketPrice") or 0.0)
        if price <= 0:
            return None
        prev_close = float(meta.get("chartPreviousClose") or meta.get("previousClose") or price)
        quotes = res_block[0].get("indicators", {}).get("quote", [{}])[0]
        highs = [float(x) for x in (quotes.get("high") or []) if x is not None]
        lows = [float(x) for x in (quotes.get("low") or []) if x is not None]
        day_high = round(max(highs[-32:]), 3) if highs else round(price, 3)
        day_low = round(min(lows[-32:]), 3) if lows else round(price, 3)
        chg_pct = round(((price - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
        return {
            "price": round(price, 3),
            "chg_pct": chg_pct,
            "high": day_high,
            "low": day_low,
            "source": "YAHOO_FALLBACK" if is_fallback else "YAHOO",
            "stale": bool(stale_on_fallback) if is_fallback else False,
        }
    except Exception:
        return None


def get_intermarket_snapshot(ticker_key: str) -> dict[str, Any]:
    """Config-driven broker-first intermarket fetcher with Yahoo v8 fallback."""
    now = time.time()
    key = str(ticker_key or "").strip().upper()
    cached = _INTERMARKET_CACHE.get(key)
    if cached and (now - cached[0]) < _INTERMARKET_TTL_SEC:
        return dict(cached[1])

    try:
        feed = get_instrument_registry().get_intermarket_feed(key)
    except UnknownInstrumentError:
        return {
            "price": 0.0,
            "chg_pct": 0.0,
            "high": 0.0,
            "low": 0.0,
            "source": "UNKNOWN",
            "stale": True,
        }

    default_snap = (
        dict(cached[1])
        if cached
        else {
            "price": 0.0,
            "chg_pct": 0.0,
            "high": 0.0,
            "low": 0.0,
            "source": feed.source_priority[0] if feed.source_priority else "NONE",
            "stale": True,
        }
    )

    had_higher_priority = False
    for source in feed.source_priority:
        if source == "MT5":
            if feed.broker_symbol is not None:
                snap = _try_mt5_intermarket_quote(feed.broker_symbol)
                if snap is not None:
                    _INTERMARKET_CACHE[key] = (now, snap)
                    return dict(snap)
                had_higher_priority = True
        elif source == "YAHOO":
            if feed.yahoo_symbol is not None:
                snap = _try_yahoo_intermarket_quote(
                    feed.yahoo_symbol,
                    is_fallback=had_higher_priority,
                    stale_on_fallback=feed.stale_on_fallback,
                )
                if snap is not None:
                    _INTERMARKET_CACHE[key] = (now, snap)
                    return dict(snap)
                had_higher_priority = True
        elif source == "SEARCH_MACRO_LENS":
            stale_snap = dict(default_snap)
            stale_snap["source"] = "SEARCH_MACRO_LENS"
            stale_snap["stale"] = True
            return stale_snap

    default_snap["stale"] = True
    return default_snap


def get_intermarket_price(ticker_key: str) -> float:
    return float(get_intermarket_snapshot(ticker_key).get("price", 0.0))


def get_rsi_14(symbol: str, timeframe: int | None = None) -> float:
    hydrated = _hydrate_symbol(symbol)
    tf = mt5.TIMEFRAME_M15 if timeframe is None else timeframe
    rates = mt5.copy_rates_from_pos(hydrated.broker_symbol, tf, 0, 25)
    if rates is None or len(rates) < 15:
        return 50.0
    gains: list[float] = []
    losses: list[float] = []
    for i in range(len(rates) - 14, len(rates)):
        diff = float(rates[i]["close"]) - float(rates[i - 1]["close"])
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains) / 14.0
    avg_loss = sum(losses) / 14.0
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def get_supported_filling_mode(symbol: str) -> int:
    """Resolve broker filling mode bitmask dynamically (IOC -> FOK -> RETURN)."""
    hydrated = _hydrate_symbol(symbol)
    return hydrated.filling_mode


def check_spread_and_atr(
    symbol: str,
    max_spread_pts: float = MAX_SPREAD_POINTS_DEFAULT,
) -> tuple[bool, str, float, float | None]:
    """Fail-closed spread ceiling + spread-to-ATR <= 0.22 compression check."""
    registry = get_instrument_registry()
    hydrated = _hydrate_symbol(symbol)
    spread_pips_f = float(hydrated.spread_pips)

    try:
        atr_dec = get_m15_atr_decimal(hydrated.broker_symbol)
    except ValueError as exc:
        reason = "INVALID_ATR" if "INVALID_ATR" in str(exc) else "INSUFFICIENT_BARS"
        return False, reason, spread_pips_f, None

    ratio_ok, ratio_reason, ratio = validate_spread_to_atr(
        hydrated.spread_price,
        atr_dec,
        max_ratio=registry.max_spread_to_atr_ratio,
    )
    ratio_f = float(ratio) if ratio is not None else None
    if not ratio_ok:
        return False, ratio_reason, spread_pips_f, ratio_f

    if max_spread_pts and float(max_spread_pts) > 0:
        live_pts = hydrated.spread_price / hydrated.point
        limit_pts = to_decimal(max_spread_pts, field_name="max_spread_pts")
        if live_pts > limit_pts:
            return False, "SPREAD_EXCEEDS_MAX_POINTS", spread_pips_f, ratio_f
    elif hydrated.spread_pips > hydrated.config.max_spread_pips:
        return False, "SPREAD_EXCEEDS_MAX_PIPS", spread_pips_f, ratio_f

    return True, "OK", spread_pips_f, ratio_f


def check_spread(
    symbol: str,
    max_spread_pts: float = MAX_SPREAD_POINTS_DEFAULT,
) -> tuple[bool, float]:
    """Compat wrapper returning `(passed, spread_in_pips)` without fixed 100x scaling."""
    ok, _reason, spread_pips, _ratio = check_spread_and_atr(symbol, max_spread_pts)
    return ok, spread_pips


def evaluate_single_condition(
    symbol: str,
    cond: dict[str, Any],
    is_sell: bool = False,
    trap: dict[str, Any] | None = None,
) -> bool:
    """Forward-only condition evaluator using closed bar rates[-2] and ATR wick sizing."""
    if not cond or not isinstance(cond, dict):
        return True
    metric = str(cond.get("metric", "")).upper().strip()
    operator = str(cond.get("operator", "")).upper().strip()
    raw_t = cond.get("target_value") if cond.get("target_value") is not None else cond.get("value")
    try:
        target_dec = to_decimal(raw_t, field_name="condition.target_value")
    except ValueError:
        return False
    if target_dec <= Decimal("0"):
        return False

    registry = get_instrument_registry()
    hydrated = _hydrate_symbol(symbol)
    spot_dec = round_price((hydrated.bid + hydrated.ask) / Decimal("2"), hydrated.digits)

    if metric in registry.get_all_intermarket_feeds():
        val = to_decimal(get_intermarket_price(metric), field_name=metric)
        if val <= Decimal("0"):
            return True
        if operator == "GREATER_THAN":
            return val > target_dec
        if operator == "LESS_THAN":
            return val < target_dec
        return True

    if metric == "RSI_14":
        rsi = to_decimal(get_rsi_14(hydrated.broker_symbol, mt5.TIMEFRAME_M15), field_name="RSI_14")
        if operator == "GREATER_THAN":
            return rsi > target_dec
        if operator == "LESS_THAN":
            return rsi < target_dec
        return True

    tf = mt5.TIMEFRAME_H1 if "H1" in metric else mt5.TIMEFRAME_M15
    rates = mt5.copy_rates_from_pos(hydrated.broker_symbol, tf, 0, 3)
    if rates is None or len(rates) < 2:
        return False

    closed_bar = rates[-2]
    closed_bar_ts = int(closed_bar["time"])
    trap_bar_ts = int((trap or {}).get("created_at_mt5_bar_ts", 0)) if isinstance(trap, dict) else 0
    is_new_closed_bar = (trap_bar_ts <= 0) or (closed_bar_ts > trap_bar_ts)

    c_close = to_decimal(closed_bar["close"], field_name="closed_bar.close")
    c_high = to_decimal(closed_bar["high"], field_name="closed_bar.high")
    c_low = to_decimal(closed_bar["low"], field_name="closed_bar.low")

    if operator == "CLOSES_ABOVE_ZONE":
        return is_new_closed_bar and (c_close > target_dec)
    if operator == "CLOSES_BELOW_ZONE":
        return is_new_closed_bar and (c_close < target_dec)
    if operator == "GREATER_THAN":
        return spot_dec > target_dec
    if operator == "LESS_THAN":
        return spot_dec < target_dec
    if operator == "WICK_REJECTION_AT_ZONE":
        if not is_new_closed_bar:
            return False
        try:
            atr_dec = get_m15_atr_decimal(hydrated.broker_symbol)
        except ValueError:
            return False
        wicks = compute_wick_thresholds(hydrated, atr_dec, defaults=registry.defaults)
        zone_tol = wicks["zone_tol"]
        min_wick = wicks["min_wick_size"]
        close_buf = wicks["close_buffer"]
        if is_sell:
            return (
                (c_high >= target_dec - zone_tol)
                and ((c_high - c_close) >= min_wick)
                and (c_close <= target_dec + close_buf)
            )
        return (
            (c_low <= target_dec + zone_tol)
            and ((c_close - c_low) >= min_wick)
            and (c_close >= target_dec - close_buf)
        )
    return True


def are_all_conditions_met(
    symbol: str,
    conditions: list[dict[str, Any]],
    is_sell: bool = False,
    trap: dict[str, Any] | None = None,
) -> bool:
    """Keep traps virtual until live spot enters the ATR-normalized proximity gate."""
    registry = get_instrument_registry()
    hydrated = _hydrate_symbol(symbol)
    spot_dec = round_price((hydrated.bid + hydrated.ask) / Decimal("2"), hydrated.digits)

    if isinstance(trap, dict) and spot_dec > Decimal("0"):
        raw_entry = trap.get("entry_price", 0)
        entry_dec = to_decimal(raw_entry, field_name="trap.entry_price") if raw_entry else Decimal("0")
        ot = str(trap.get("order_type", "BUY_LIMIT")).upper()
        if entry_dec > Decimal("0"):
            try:
                atr_dec = get_m15_atr_decimal(hydrated.broker_symbol)
            except ValueError:
                return False
            prox_gate = compute_proximity_gate(hydrated, atr_dec, defaults=registry.defaults)
            if ot == "BUY_LIMIT" and spot_dec > (entry_dec + prox_gate):
                return False
            if ot == "SELL_LIMIT" and spot_dec < (entry_dec - prox_gate):
                return False
            if ot == "BUY_STOP" and spot_dec < (entry_dec - prox_gate):
                return False
            if ot == "SELL_STOP" and spot_dec > (entry_dec + prox_gate):
                return False

    if not conditions or not isinstance(conditions, list):
        return True
    return all(evaluate_single_condition(hydrated.broker_symbol, c, is_sell, trap) for c in conditions)


def is_invalidation_met(
    symbol: str,
    conditions: list[dict[str, Any]],
    is_sell: bool = False,
    trap: dict[str, Any] | None = None,
) -> bool:
    if not conditions or not isinstance(conditions, list):
        return False
    for cond in conditions:
        if not isinstance(cond, dict):
            continue
        raw_t = cond.get("target_value") if cond.get("target_value") is not None else cond.get("value")
        try:
            if to_decimal(raw_t, field_name="invalidation.target_value") <= Decimal("0"):
                continue
        except ValueError:
            continue
        if evaluate_single_condition(symbol, cond, is_sell, trap):
            return True
    return False


def check_trap_invalidation(symbol: str, trap: dict[str, Any]) -> tuple[bool, str]:
    """Order-type-aware pre-trigger trap invalidation formatted to exact broker digits."""
    hydrated = _hydrate_symbol(symbol)
    spot_dec = round_price((hydrated.bid + hydrated.ask) / Decimal("2"), hydrated.digits)
    ot = str(trap.get("order_type", "BUY_LIMIT")).upper()
    is_buy = "BUY" in ot
    is_stop_order = "STOP" in ot
    sl_raw = trap.get("stop_loss", 0)
    tp_raw = trap.get("chosen_tp", trap.get("take_profit", trap.get("take_profit_1", 0)))
    sl_dec = to_decimal(sl_raw, field_name="trap.stop_loss") if sl_raw else Decimal("0")
    tp_dec = to_decimal(tp_raw, field_name="trap.take_profit") if tp_raw else Decimal("0")
    d = hydrated.digits

    if is_buy:
        if (not is_stop_order) and sl_dec > Decimal("0") and spot_dec <= sl_dec:
            return True, f"Spot ({_format_price(spot_dec, d)}) breached BUY_LIMIT SL ({_format_price(sl_dec, d)}) before trigger"
        if is_stop_order and tp_dec > Decimal("0") and spot_dec >= tp_dec:
            return True, f"Spot ({_format_price(spot_dec, d)}) already reached BUY_STOP TP ({_format_price(tp_dec, d)}) before trigger"
    else:
        if (not is_stop_order) and sl_dec > Decimal("0") and spot_dec >= sl_dec:
            return True, f"Spot ({_format_price(spot_dec, d)}) breached SELL_LIMIT SL ({_format_price(sl_dec, d)}) before trigger"
        if is_stop_order and tp_dec > Decimal("0") and spot_dec <= tp_dec:
            return True, f"Spot ({_format_price(spot_dec, d)}) already reached SELL_STOP TP ({_format_price(tp_dec, d)}) before trigger"
    return False, ""


def get_namespace_directional_counts(symbol: str = "", magic_prefix: int = 13) -> tuple[int, int, int]:
    if mt5 is None:
        return 0, 0, 0
    sym = resolve_active_symbol(symbol) if symbol else ""
    positions = mt5.positions_get(symbol=sym) if sym else mt5.positions_get()
    buys, sells = 0, 0
    for pos in positions or []:
        m = int(pos.magic)
        if magic_prefix == 77 and is_auto_magic(m):
            if pos.type == mt5.POSITION_TYPE_BUY:
                buys += 1
            elif pos.type == mt5.POSITION_TYPE_SELL:
                sells += 1
        elif magic_prefix == 13 and is_dashboard_magic(m):
            if pos.type == mt5.POSITION_TYPE_BUY:
                buys += 1
            elif pos.type == mt5.POSITION_TYPE_SELL:
                sells += 1
    return buys, sells, (buys + sells)


def get_bot_directional_counts(symbol: str = "", magic: int = 1300000) -> tuple[int, int]:
    prefix = 77 if str(magic).startswith("77") else 13
    buys, sells, _ = get_namespace_directional_counts(symbol, prefix)
    return buys, sells


def check_channel_position_limits(symbol: str, magic: int, is_buy: bool) -> tuple[bool, str]:
    m = int(magic)
    if m == 0:
        return True, "Manual trade (Unlimited)"
    prefix = 77 if is_auto_magic(m) else (13 if is_dashboard_magic(m) else 0)
    if prefix == 0:
        return True, "Custom magic (Unlimited)"

    channel_label = "Auto-Swarm (77XXXX)" if prefix == 77 else "Telegram/Dashboard (13XXXX)"
    buys, sells, total = get_namespace_directional_counts(symbol, prefix)
    same_dir_limit = 1 if prefix == 77 else MAX_CHANNEL_SAME_DIRECTION
    if total >= MAX_CHANNEL_TOTAL_POSITIONS:
        return False, f"{channel_label} at max {MAX_CHANNEL_TOTAL_POSITIONS} total open positions ({buys}L/{sells}S)"
    if is_buy and buys >= same_dir_limit:
        return False, f"{channel_label} at max {same_dir_limit} concurrent Long position(s)"
    if (not is_buy) and sells >= same_dir_limit:
        return False, f"{channel_label} at max {same_dir_limit} concurrent Short position(s)"
    return True, f"OK ({channel_label}: {buys}L/{sells}S, Total {total}/{MAX_CHANNEL_TOTAL_POSITIONS})"


def purge_stale_unfilled_batches(symbol: str = "", magic_prefix: int = 13) -> None:
    if mt5 is None:
        return
    sym = resolve_active_symbol(symbol) if symbol else ""
    orders = mt5.orders_get(symbol=sym) if sym else mt5.orders_get()
    for order in orders or []:
        if str(order.magic).startswith(str(magic_prefix)):
            mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": order.ticket})


def cleanup_expired_or_all_mt5_pending_orders(
    symbol: str = "",
    force_all: bool = False,
    max_age_sec: int = 21600,
) -> None:
    if mt5 is None:
        return
    sym = resolve_active_symbol(symbol) if symbol else ""
    orders = mt5.orders_get(symbol=sym) if sym else mt5.orders_get()
    if not orders:
        return
    now_ts = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    for order in orders:
        m = int(order.magic)
        setup_ts = int(getattr(order, "time_setup", 0) or 0)
        is_expired = (m > 0) and (setup_ts > 0) and ((now_ts - setup_ts) > max_age_sec)
        if force_all or is_expired:
            res = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": order.ticket})
            if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                reason_str = "Weekend/Kill Liquidation" if force_all else "6-Hour TTL Expired"
                log_info(f"[NEXUS] [MT5 WORKING ORDER REMOVED] Order #{order.ticket} (Magic #{m}) -> {reason_str}")


def enforce_isolated_oco(symbol: str = "") -> None:
    if mt5 is None:
        return
    sym = resolve_active_symbol(symbol) if symbol else ""
    positions = mt5.positions_get(symbol=sym) if sym else mt5.positions_get()
    active_magics = {int(p.magic) for p in (positions or []) if int(p.magic) > 0}
    if not active_magics:
        return

    orders = mt5.orders_get(symbol=sym) if sym else mt5.orders_get()
    for order in orders or []:
        if int(order.magic) in active_magics:
            mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": order.ticket})

    for trap_file in (VIRTUAL_TRAPS_FILE, AUTO_TRAPS_FILE):
        if os.path.exists(trap_file):
            try:
                with open(trap_file, "r", encoding="utf-8") as f:
                    traps = json.load(f)
                if isinstance(traps, list):
                    filtered = [t for t in traps if int(t.get("magic", 0)) not in active_magics]
                    if len(filtered) != len(traps):
                        atomic_write_json(trap_file, filtered)
            except Exception:
                pass


def sync_mt5_terminal_state(symbol: str = "") -> None:
    if mt5 is None:
        return
    try:
        sym = resolve_active_symbol(symbol)
    except UnknownInstrumentError:
        log_warning("[NEXUS] sync_mt5_terminal_state skipped: missing/unknown symbol")
        return
    t_info = mt5.terminal_info()
    if not t_info:
        return
    files_dir = os.path.join(t_info.data_path, "MQL5", "Files")
    os.makedirs(files_dir, exist_ok=True)
    hud_file = os.path.join(files_dir, "bot_hud_state.txt")

    st = load_bot_state()
    poc, vwap = get_intraday_poc_and_vwap(sym)
    try:
        m15_atr = get_m15_atr(sym, 14)
    except ValueError:
        m15_atr = 0.0

    v_count, a_count = 0, 0
    for path, is_auto in ((VIRTUAL_TRAPS_FILE, False), (AUTO_TRAPS_FILE, True)):
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    if is_auto:
                        a_count = len(data)
                    else:
                        v_count = len(data)
            except Exception:
                pass

    status_str = "KILLED" if st.get("kill_switch") else f"ACTIVE (13X:{v_count} | 77X:{a_count})"
    try:
        with open(hud_file, "w", encoding="utf-8", newline="\n") as f:
            f.write(f"{status_str},{poc},{vwap},{m15_atr},{st.get('node_role', 'NEXUS_MASTER')}\n")
    except Exception:
        pass


def send_mt5_order(
    symbol: str,
    order_type_str: str,
    lot: float,
    entry: float,
    sl: float,
    tp: float,
    magic: int,
    comment: str = "NexusV1",
) -> tuple[bool, str, float]:
    """Fail-closed MT5 order sender with strict `trading_enabled is True` and IOC-first filling."""
    if load_bot_state().get("trading_enabled") is not True:
        return False, "[NEXUS] Blocked: trading_enabled is not True", 0.0

    try:
        lot_dec = to_decimal(lot, field_name="lot")
    except ValueError:
        return False, f"[NEXUS] Blocked: invalid lot {lot!r}", 0.0
    if lot_dec <= Decimal("0"):
        return False, "[NEXUS] Blocked: lot must be > 0", 0.0

    hydrated = _hydrate_symbol(symbol)
    ot = str(order_type_str).upper().strip()
    is_pending = ot in ("BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP")

    entry_dec = to_decimal(entry, field_name="entry")
    sl_dec = to_decimal(sl, field_name="sl")
    tp_dec = to_decimal(tp, field_name="tp")

    if is_pending:
        try:
            atr_dec = get_m15_atr_decimal(hydrated.broker_symbol)
        except ValueError as exc:
            return False, f"[NEXUS] Blocked: ATR unavailable ({exc})", 0.0
        band = compute_pending_to_market_band(
            hydrated,
            atr_dec,
            defaults=get_instrument_registry().defaults,
        )
        if ot == "SELL_LIMIT" and (entry_dec - band) <= hydrated.bid <= (entry_dec + band):
            is_pending = False
            ot = "SELL"
        elif ot == "BUY_LIMIT" and (entry_dec - band) <= hydrated.ask <= (entry_dec + band):
            is_pending = False
            ot = "BUY"
        elif ot == "SELL_STOP" and (entry_dec - band) <= hydrated.bid <= entry_dec:
            is_pending = False
            ot = "SELL"
        elif ot == "BUY_STOP" and entry_dec <= hydrated.ask <= (entry_dec + band):
            is_pending = False
            ot = "BUY"

    type_map = {
        "BUY": mt5.ORDER_TYPE_BUY,
        "SELL": mt5.ORDER_TYPE_SELL,
        "BUY_LIMIT": mt5.ORDER_TYPE_BUY_LIMIT,
        "SELL_LIMIT": mt5.ORDER_TYPE_SELL_LIMIT,
        "BUY_STOP": mt5.ORDER_TYPE_BUY_STOP,
        "SELL_STOP": mt5.ORDER_TYPE_SELL_STOP,
    }
    if ot not in type_map:
        return False, f"[NEXUS] Blocked: unsupported order type '{ot}'", 0.0

    mt5_type = type_map[ot]
    action = mt5.TRADE_ACTION_PENDING if is_pending else mt5.TRADE_ACTION_DEAL
    exec_price_dec = (
        round_price(entry_dec, hydrated.digits)
        if is_pending
        else round_price(hydrated.ask if "BUY" in ot else hydrated.bid, hydrated.digits)
    )
    sl_q = float(round_price(sl_dec, hydrated.digits)) if sl_dec > Decimal("0") else 0.0
    tp_q = float(round_price(tp_dec, hydrated.digits)) if tp_dec > Decimal("0") else 0.0

    filling_candidates = [
        hydrated.filling_mode,
        mt5.ORDER_FILLING_IOC,
        mt5.ORDER_FILLING_FOK,
        mt5.ORDER_FILLING_RETURN,
    ]
    seen_modes: list[int] = []
    for mode in filling_candidates:
        if mode not in seen_modes:
            seen_modes.append(mode)

    last_retcode = -1
    last_comment = ""
    for fill_mode in seen_modes:
        req = {
            "action": action,
            "symbol": hydrated.broker_symbol,
            "volume": float(lot_dec),
            "type": mt5_type,
            "price": float(exec_price_dec),
            "sl": sl_q,
            "tp": tp_q,
            "deviation": 25,
            "magic": int(magic),
            "comment": str(comment)[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": fill_mode,
        }
        res = mt5.order_send(req)
        if res is not None and res.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED):
            fill_p = float(res.price) if res.price and res.price > 0 else float(exec_price_dec)
            return True, f"Ticket #{res.order}", fill_p
        if res is not None:
            last_retcode = res.retcode
            last_comment = res.comment
            if res.retcode == mt5.TRADE_RETCODE_INVALID_FILL:
                continue
            break

    return False, f"Retcode {last_retcode} ({last_comment})", 0.0


def replicate_traps_to_receiver_async(traps: list[dict[str, Any]], source_tag: str = "AUTO_SWARM") -> None:
    """Dormant outbound copy shim gated behind `outbound_copy_enabled: true` (Phase 2)."""
    if load_bot_state().get("outbound_copy_enabled") is not True:
        return
    if not traps:
        return
    log_info(
        f"[NEXUS] Outbound trap copy hook dormant ({source_tag}, {len(traps)} trap(s)); "
        "outbound_broadcaster.py lands in Phase 2"
    )


def replicate_deal_to_receiver_async(
    symbol: str,
    order_type_str: str,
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
) -> None:
    """Dormant outbound deal copy shim gated behind `outbound_copy_enabled: true` (Phase 2)."""
    del order_type_str, fill_price, sl, tp, raw_sl, sender_lot, magic, confidence, risk_pct
    if load_bot_state().get("outbound_copy_enabled") is not True:
        return
    log_info(
        f"[NEXUS] Outbound deal copy hook dormant ({symbol} {scenario_name} / {source_label}); "
        "outbound_broadcaster.py lands in Phase 2"
    )


def dispatch_scenario_order(
    symbol: str,
    order_type_str: str,
    entry: float,
    sl: float,
    tp: float,
    lot: float,
    magic: int,
    max_spread_pts: float = MAX_SPREAD_POINTS_DEFAULT,
    scenario_name: str = "Nexus_Trap",
    confidence: int = 75,
    risk_pct: float = 2.0,
    source_label: str = "TELEGRAM_DASHBOARD",
    raw_sl: float = 0.0,
) -> tuple[bool, str]:
    """Full fail-closed pre-dispatch pipeline for FX orders."""
    if load_bot_state().get("trading_enabled") is not True:
        return False, "[NEXUS] Blocked: trading_enabled is not True"

    try:
        lot_dec = to_decimal(lot, field_name="lot")
    except ValueError:
        return False, f"[NEXUS] Blocked: invalid lot {lot!r}"
    if lot_dec <= Decimal("0"):
        return False, "[NEXUS] Blocked: lot must be > 0"

    registry = get_instrument_registry()
    hydrated = _hydrate_symbol(symbol)

    spread_ok, spread_reason, live_sprd_pips, spread_ratio = check_spread_and_atr(
        hydrated.broker_symbol,
        max_spread_pts,
    )
    if not spread_ok:
        ratio_txt = f" (spread/ATR={spread_ratio:.4f})" if spread_ratio is not None else ""
        return False, f"[NEXUS] {spread_reason}: spread={live_sprd_pips:.2f}p{ratio_txt}"

    sl_dec = to_decimal(sl, field_name="sl")
    if sl_dec > Decimal("0"):
        atr_dec = get_m15_atr_decimal(hydrated.broker_symbol)
        guard = validate_sl_and_spread_guard(
            hydrated,
            entry,
            sl_dec,
            m15_atr=atr_dec,
            max_spread_to_atr_ratio=registry.max_spread_to_atr_ratio,
            min_sl_atr_multiplier=registry.min_sl_atr_multiplier,
        )
        if not guard.passed:
            return False, f"[NEXUS] Guard rejected ({guard.reason}) for {hydrated.broker_symbol}"

    is_buy = "BUY" in str(order_type_str).upper()
    limits_ok, limit_reason = check_channel_position_limits(hydrated.broker_symbol, magic, is_buy)
    if not limits_ok:
        return False, limit_reason

    # 2.5x Free-Margin Pre-Dispatch Guard (Retcode 10019 Shield)
    acc_m = mt5.account_info()
    if acc_m is not None:
        m_type = mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL
        req_margin = mt5.order_calc_margin(m_type, hydrated.broker_symbol, float(lot_dec), float(entry))
        if req_margin is not None and req_margin > 0:
            if float(acc_m.margin_free) < (2.5 * float(req_margin)):
                return (
                    False,
                    f"[NEXUS] Insufficient free margin (${acc_m.margin_free:.2f} < 2.5x req ${req_margin:.2f}) [10019 Shield]",
                )

    ok, msg, fill_price = send_mt5_order(
        symbol=hydrated.broker_symbol,
        order_type_str=order_type_str,
        lot=float(lot_dec),
        entry=entry,
        sl=sl,
        tp=tp,
        magic=magic,
        comment=f"{scenario_name[:18]}#{magic}",
    )
    actual_entry = fill_price if fill_price > 0 else entry
    risk_dist = abs(to_decimal(actual_entry, field_name="actual_entry") - sl_dec)
    rr = (
        round(float(abs(to_decimal(tp, field_name="tp") - to_decimal(actual_entry, field_name="actual_entry")) / risk_dist), 2)
        if risk_dist > Decimal("0")
        else 0.0
    )
    d = hydrated.digits

    if ok:
        log_ledger_entry(
            source=source_label,
            event_type="ORDER_EXECUTED",
            scenario_name=scenario_name,
            symbol=hydrated.broker_symbol,
            order_type=order_type_str,
            entry=float(round_price(actual_entry, d)),
            sl=float(round_price(sl, d)) if sl_dec > Decimal("0") else 0.0,
            tp=float(round_price(tp, d)) if to_decimal(tp, field_name="tp") > Decimal("0") else 0.0,
            lot_size=float(lot_dec),
            confidence=confidence,
            risk_pct=risk_pct,
            rr_ratio=rr,
            reason=f"Executed on MT5 ({msg})",
            magic=magic,
            trigger_reason="TRAP_CONDITION_MET",
        )
        send_telegram_alert(
            f"[NEXUS] ORDER EXECUTED [{source_label}]\n"
            f"- Pair: {hydrated.broker_symbol} | Setup: {scenario_name} ({order_type_str})\n"
            f"- Fill: {_format_price(actual_entry, d)} | Lot: {float(lot_dec)} ({risk_pct}%)\n"
            f"- SL: {_format_price(sl, d)} | TP: {_format_price(tp, d)} (R:R {rr})\n"
            f"- Magic: #{magic} | {msg}"
        )
        replicate_deal_to_receiver_async(
            symbol=hydrated.broker_symbol,
            order_type_str="BUY" if is_buy else "SELL",
            fill_price=actual_entry,
            sl=sl,
            tp=tp,
            raw_sl=raw_sl if raw_sl > 0 else sl,
            sender_lot=float(lot_dec),
            magic=magic,
            scenario_name=scenario_name,
            confidence=confidence,
            risk_pct=risk_pct,
            source_label=source_label,
        )
        return True, msg

    log_ledger_entry(
        source=source_label,
        event_type="DISPATCH_FAILED",
        scenario_name=scenario_name,
        symbol=hydrated.broker_symbol,
        order_type=order_type_str,
        entry=float(round_price(entry, d)),
        sl=float(round_price(sl, d)) if sl_dec > Decimal("0") else 0.0,
        tp=float(round_price(tp, d)) if to_decimal(tp, field_name="tp") > Decimal("0") else 0.0,
        lot_size=float(lot_dec),
        confidence=confidence,
        risk_pct=risk_pct,
        rr_ratio=rr,
        reason=f"MT5 Reject: {msg}",
        magic=magic,
        trigger_reason="MT5_ORDER_REJECT",
    )
    return False, msg
