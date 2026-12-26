import os
import time
import json
import random
import datetime
import threading
import requests
import MetaTrader5 as mt5

from risk_manager import (
    initialize_isolated_mt5,
    load_bot_state,
    resolve_active_symbol,
    get_intraday_poc_and_vwap,
    get_m15_atr,
    get_usd_per_dollar_move_per_lot
)
from bookkeeper import log_ledger_entry
from logger import log_info, log_success, log_warning, log_error

VERSION_TAG = "v10.4"
SEP = " " + chr(124) + " "
HTTPS = "https" + "://"
HTTP = "http" + "://"

VIRTUAL_TRAPS_FILE = "virtual_traps.json"
AUTO_TRAPS_FILE = "auto_traps.json"
LIVE_POSITIONS_CACHE_FILE = "live_positions_cache.json"
MAX_SPREAD_POINTS_DEFAULT = 60.0
VIRTUAL_PROXIMITY_GATE_USD = 2.00

MAX_CHANNEL_SAME_DIRECTION = 2
MAX_CHANNEL_TOTAL_POSITIONS = 3

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "<REDACTED_TELEGRAM_BOT_TOKEN>").strip()
ALLOWED_CHAT_ID = os.getenv("ALLOWED_CHAT_ID", "8755398382").strip()

DEFAULT_RECEIVER_BASE = f"{HTTP}127.0.0.1:8013"
RECEIVER_WEBHOOK_URL = os.getenv("RECEIVER_WEBHOOK_URL", f"{DEFAULT_RECEIVER_BASE}/api/replicate_traps").strip()
RECEIVER_DEAL_COPY_URL = os.getenv("RECEIVER_DEAL_COPY_URL", f"{DEFAULT_RECEIVER_BASE}/api/copy_deal").strip()
WEBHOOK_SECRET_TOKEN = os.getenv("SECRET_TOKEN", "<REDACTED_WEBHOOK_SECRET_TOKEN>").strip()

_INTERMARKET_CACHE = {
    "DXY": (0.0, {"price": 104.25, "chg_pct": 0.0, "high": 104.50, "low": 104.00}),
    "US10Y": (0.0, {"price": 4.35, "chg_pct": 0.0, "high": 4.40, "low": 4.30}),
    "US02Y": (0.0, {"price": 4.18, "chg_pct": 0.0, "high": 4.22, "low": 4.15}),
    "XAGUSD": (0.0, {"price": 32.50, "chg_pct": 0.0, "high": 32.80, "low": 32.10}),
    "NDX": (0.0, {"price": 20500.0, "chg_pct": 0.0, "high": 20600.0, "low": 20400.0}),
    "VIX": (0.0, {"price": 18.50, "chg_pct": 0.0, "high": 19.20, "low": 17.80})
}


def atomic_write_json(filepath: str, data):
    """Windows lock-safe atomic JSON writer (.tmp + 5x retry + direct write fallback)."""
    tmp_path = f"{filepath}.tmp.{os.getpid()}.{random.randint(100, 999)}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        for _ in range(5):
            try:
                os.replace(tmp_path, filepath)
                return
            except PermissionError:
                time.sleep(0.04)
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        log_error(f"Atomic JSON write failed for {filepath}: {e}")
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
    st = load_bot_state()
    role = str(st.get("node_role", "SENDER_MASTER")).upper()
    return "[RECEIVER_SLAVE v10.4]" if "RECEIVER" in role else "[SENDER_MASTER v10.4]"


def send_telegram_alert(text: str):
    if not TELEGRAM_BOT_TOKEN or not ALLOWED_CHAT_ID:
        return
    url = f"{HTTPS}api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    tagged_text = f"🏷️ {get_node_tag()} {text}" if not text.startswith("🏷️") else text

    def _fire():
        try:
            requests.post(url, json={"chat_id": ALLOWED_CHAT_ID, "text": tagged_text[:4000]}, timeout=12)
        except Exception as e:
            log_warning(f"Telegram alert dispatch warning: {e}")

    threading.Thread(target=_fire, daemon=True).start()


def generate_batch_magic(prefix: int = 13) -> int:
    suffix = int(time.time()) % 100000
    if suffix < 10000:
        suffix += 10000
    return int(f"{prefix}{suffix}")


def get_last_closed_m15_bar_ts(symbol: str = "") -> int:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M15, 0, 3)
    if rates is not None and len(rates) >= 2:
        return int(rates[-2]["time"])
    return 0


def get_intermarket_snapshot(ticker_key: str) -> dict:
    """Zero-dependency Yahoo Finance v8 JSON API fetcher via `requests`."""
    now = time.time()
    key = ticker_key.upper().strip()
    cached = _INTERMARKET_CACHE.get(key)
    if cached and (now - cached[0]) < 120:
        return cached[1]

    default_snap = cached[1] if cached else {"price": 0.0, "chg_pct": 0.0, "high": 0.0, "low": 0.0}

    yf_map = {
        "DXY": "DX-Y.NYB",
        "US10Y": "%5ETNX",
        "US02Y": "%5EIRX",
        "XAGUSD": "SI=F",
        "NDX": "%5ENDX",
        "VIX": "%5EVIX"
    }
    yf_sym = yf_map.get(key, key)

    try:
        url = f"{HTTPS}query1.finance.yahoo.com/v8/finance/chart/{yf_sym}?interval=15m&range=2d"
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=4.0)
        if r.status_code == 200:
            res_block = r.json().get("chart", {}).get("result", [])
            if res_block:
                meta = res_block[0].get("meta", {})
                price = float(meta.get("regularMarketPrice") or 0.0)
                prev_close = float(meta.get("chartPreviousClose") or meta.get("previousClose") or price)
                quotes = res_block[0].get("indicators", {}).get("quote", [{}])[0]
                highs = [float(x) for x in (quotes.get("high") or []) if x is not None]
                lows = [float(x) for x in (quotes.get("low") or []) if x is not None]
                day_high = round(max(highs[-32:]), 3) if highs else round(price, 3)
                day_low = round(min(lows[-32:]), 3) if lows else round(price, 3)
                chg_pct = round(((price - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

                if price > 0:
                    snap = {
                        "price": round(price, 3),
                        "chg_pct": chg_pct,
                        "high": day_high,
                        "low": day_low,
                        "stale": False
                    }
                    _INTERMARKET_CACHE[key] = (now, snap)
                    return snap
    except Exception:
        pass

    stale_snap = dict(default_snap)
    stale_snap["stale"] = True
    return stale_snap


def get_intermarket_price(ticker_key: str) -> float:
    snap = get_intermarket_snapshot(ticker_key)
    return float(snap.get("price", 0.0))


def get_rsi_14(symbol: str, timeframe: int = mt5.TIMEFRAME_M15) -> float:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    rates = mt5.copy_rates_from_pos(sym, timeframe, 0, 25)
    if rates is None or len(rates) < 15:
        return 50.0
    gains, losses = [], []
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
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)
    if not info:
        return mt5.ORDER_FILLING_IOC
    filling = info.filling_mode
    if filling & 1:
        return mt5.ORDER_FILLING_FOK
    if filling & 2:
        return mt5.ORDER_FILLING_IOC
    return mt5.ORDER_FILLING_RETURN


def check_spread(symbol: str, max_spread_pts: float = MAX_SPREAD_POINTS_DEFAULT) -> tuple[bool, float]:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)
    if not info:
        return False, 999.0
    spread_pts = round((info.ask - info.bid) * 100.0, 1)
    limit_pts = float(max_spread_pts) if max_spread_pts and float(max_spread_pts) > 0 else MAX_SPREAD_POINTS_DEFAULT
    return (spread_pts <= limit_pts), spread_pts


def evaluate_single_condition(symbol: str, cond: dict, is_sell: bool = False, trap: dict = None) -> bool:
    """
    v10.4 Forward-Only Condition Evaluator:
    - Accepts both 'target_value' and 'value' keys (prevents 0.0 schema mismatch purges).
    - Compares closed_bar['time'] against trap['created_at_mt5_bar_ts'] so historical candles
      that closed prior to trap creation never trigger premature orders.
    """
    if not cond or not isinstance(cond, dict):
        return True
    metric = str(cond.get("metric", "")).upper().strip()
    operator = str(cond.get("operator", "")).upper().strip()
    try:
        raw_t = cond.get("target_value") if cond.get("target_value") is not None else cond.get("value", 0.0)
        target = float(raw_t or 0.0)
    except Exception:
        return False
    if target <= 0:
        return False

    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)
    spot = round((info.bid + info.ask) / 2.0, 2) if info else 0.0

    if metric in ["DXY", "US10Y", "US02Y", "XAGUSD", "NDX", "VIX"]:
        val = get_intermarket_price(metric)
        if val <= 0:
            return True
        if operator == "GREATER_THAN":
            return val > target
        if operator == "LESS_THAN":
            return val < target
        return True

    if metric == "RSI_14":
        rsi = get_rsi_14(sym, mt5.TIMEFRAME_M15)
        if operator == "GREATER_THAN":
            return rsi > target
        if operator == "LESS_THAN":
            return rsi < target
        return True

    tf = mt5.TIMEFRAME_H1 if "H1" in metric else mt5.TIMEFRAME_M15
    rates = mt5.copy_rates_from_pos(sym, tf, 0, 3)
    if rates is None or len(rates) < 2:
        return False

    closed_bar = rates[-2]
    live_bar = rates[-1]
    closed_bar_ts = int(closed_bar["time"])
    trap_bar_ts = int((trap or {}).get("created_at_mt5_bar_ts", 0)) if isinstance(trap, dict) else 0
    is_new_closed_bar = (trap_bar_ts <= 0) or (closed_bar_ts > trap_bar_ts)

    c_open = float(closed_bar["open"])
    c_close = float(closed_bar["close"])
    c_high = float(closed_bar["high"])
    c_low = float(closed_bar["low"])

    l_open = float(live_bar["open"])
    l_close = float(live_bar["close"])
    l_high = float(live_bar["high"])
    l_low = float(live_bar["low"])

    if operator == "CLOSES_ABOVE_ZONE":
        return is_new_closed_bar and (c_close > target)
    if operator == "CLOSES_BELOW_ZONE":
        return is_new_closed_bar and (c_close < target)
    if operator == "GREATER_THAN":
        return spot > target
    if operator == "LESS_THAN":
        return spot < target
    if operator == "WICK_REJECTION_AT_ZONE":
        zone_tol = 1.80
        if is_sell:
            closed_wick = is_new_closed_bar and (c_high >= target - zone_tol) and ((c_high - c_close) >= 0.85) and (c_close <= target + 0.50)
            return closed_wick
        else:
            closed_wick = is_new_closed_bar and (c_low <= target + zone_tol) and ((c_close - c_low) >= 0.85) and (c_close >= target - 0.50)
            return closed_wick
    return True


def are_all_conditions_met(symbol: str, conditions: list, is_sell: bool = False, trap: dict = None) -> bool:
    """
    v10.4 Virtual Trap Proximity Gate:
    Keeps traps virtual inside JSON until live Spot reaches within $2.00 of entry_price
    (eliminating premature broker-side pending orders when Spot is $5-$35 away).
    """
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)
    spot = round((info.bid + info.ask) / 2.0, 2) if info else 0.0

    if isinstance(trap, dict) and spot > 0:
        entry = float(trap.get("entry_price", 0.0))
        ot = str(trap.get("order_type", "BUY_LIMIT")).upper()
        if entry > 0:
            if ot == "BUY_LIMIT" and spot > (entry + VIRTUAL_PROXIMITY_GATE_USD):
                return False
            if ot == "SELL_LIMIT" and spot < (entry - VIRTUAL_PROXIMITY_GATE_USD):
                return False
            if ot == "BUY_STOP" and spot < (entry - VIRTUAL_PROXIMITY_GATE_USD):
                return False
            if ot == "SELL_STOP" and spot > (entry + VIRTUAL_PROXIMITY_GATE_USD):
                return False

    if not conditions or not isinstance(conditions, list):
        return True
    return all(evaluate_single_condition(sym, c, is_sell, trap) for c in conditions)


def is_invalidation_met(symbol: str, conditions: list, is_sell: bool = False, trap: dict = None) -> bool:
    if not conditions or not isinstance(conditions, list):
        return False
    for c in conditions:
        if not isinstance(c, dict):
            continue
        raw_t = c.get("target_value") if c.get("target_value") is not None else c.get("value", 0.0)
        try:
            if float(raw_t or 0.0) <= 0:
                continue
        except Exception:
            continue
        if evaluate_single_condition(symbol, c, is_sell, trap):
            return True
    return False


def check_trap_invalidation(symbol: str, trap: dict) -> tuple[bool, str]:
    """
    v10.4 Order-Type-Aware Trap Invalidation:
    - Limit orders (BUY_LIMIT / SELL_LIMIT): Invalidate pre-trigger ONLY if Spot breaches SL.
    - Stop orders (BUY_STOP / SELL_STOP): Invalidate pre-trigger ONLY if Spot already reached TP.
    """
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)
    if not info:
        return False, ""
    spot = round((info.bid + info.ask) / 2.0, 2)
    ot = str(trap.get("order_type", "BUY_LIMIT")).upper()
    is_buy = "BUY" in ot
    is_stop_order = "STOP" in ot
    sl = float(trap.get("stop_loss", 0.0))
    tp = float(trap.get("chosen_tp", trap.get("take_profit", trap.get("take_profit_1", 0.0))))

    if is_buy:
        if (not is_stop_order) and sl > 0 and spot <= sl:
            return True, f"Spot (${spot}) breached BUY_LIMIT SL (${sl}) before trigger"
        if is_stop_order and tp > 0 and spot >= tp:
            return True, f"Spot (${spot}) already reached BUY_STOP TP (${tp}) before trigger"
    else:
        if (not is_stop_order) and sl > 0 and spot >= sl:
            return True, f"Spot (${spot}) breached SELL_LIMIT SL (${sl}) before trigger"
        if is_stop_order and tp > 0 and spot <= tp:
            return True, f"Spot (${spot}) already reached SELL_STOP TP (${tp}) before trigger"
    return False, ""


def get_namespace_directional_counts(symbol: str = "", magic_prefix: int = 13) -> tuple[int, int, int]:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    positions = mt5.positions_get(symbol=sym) if sym else mt5.positions_get()
    buys, sells = 0, 0
    for p in (positions or []):
        m = int(p.magic)
        if magic_prefix == 77 and is_auto_magic(m):
            if p.type == mt5.POSITION_TYPE_BUY:
                buys += 1
            elif p.type == mt5.POSITION_TYPE_SELL:
                sells += 1
        elif magic_prefix == 13 and is_dashboard_magic(m):
            if p.type == mt5.POSITION_TYPE_BUY:
                buys += 1
            elif p.type == mt5.POSITION_TYPE_SELL:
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


def purge_stale_unfilled_batches(symbol: str = "", magic_prefix: int = 13):
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    orders = mt5.orders_get(symbol=sym) if sym else mt5.orders_get()
    for o in (orders or []):
        if str(o.magic).startswith(str(magic_prefix)):
            mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})


def cleanup_expired_or_all_mt5_pending_orders(symbol: str = "", force_all: bool = False, max_age_sec: int = 21600):
    """
    v10.4 Working Order Sweeper:
    Removes any broker-side pending order if force_all=True (Friday weekend close / Kill Switch)
    or if an automated pending order (magic > 0) has exceeded the 6-hour TTL.
    """
    initialize_isolated_mt5()
    orders = mt5.orders_get()
    if not orders:
        return
    now_ts = int(time.time())
    for o in orders:
        m = int(o.magic)
        setup_ts = int(getattr(o, "time_setup", 0) or 0)
        is_expired = (m > 0) and (setup_ts > 0) and ((now_ts - setup_ts) > max_age_sec)
        if force_all or is_expired:
            res = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
            if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                reason_str = "Friday/Kill Liquidation" if force_all else "6-Hour TTL Expired"
                log_info(f"🧹 [MT5 WORKING ORDER REMOVED] Order #{o.ticket} (Magic #{m}) -> {reason_str}")


def enforce_isolated_oco(symbol: str = ""):
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    positions = mt5.positions_get(symbol=sym) if sym else mt5.positions_get()
    active_magics = {int(p.magic) for p in (positions or []) if int(p.magic) > 0}
    if not active_magics:
        return

    orders = mt5.orders_get(symbol=sym) if sym else mt5.orders_get()
    for o in (orders or []):
        if int(o.magic) in active_magics:
            mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})

    for trap_file in [VIRTUAL_TRAPS_FILE, AUTO_TRAPS_FILE]:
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


def sync_mt5_terminal_state(symbol: str = ""):
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    t_info = mt5.terminal_info()
    if not t_info:
        return
    files_dir = os.path.join(t_info.data_path, "MQL5", "Files")
    os.makedirs(files_dir, exist_ok=True)
    hud_file = os.path.join(files_dir, "bot_hud_state.txt")

    st = load_bot_state()
    poc, vwap = get_intraday_poc_and_vwap(sym)
    m15_atr = get_m15_atr(sym, 14)

    v_count, a_count = 0, 0
    if os.path.exists(VIRTUAL_TRAPS_FILE):
        try:
            with open(VIRTUAL_TRAPS_FILE, "r", encoding="utf-8") as f:
                v_count = len(json.load(f))
        except Exception:
            pass
    if os.path.exists(AUTO_TRAPS_FILE):
        try:
            with open(AUTO_TRAPS_FILE, "r", encoding="utf-8") as f:
                a_count = len(json.load(f))
        except Exception:
            pass

    status_str = "KILLED" if st.get("kill_switch") else f"ACTIVE (13X:{v_count} | 77X:{a_count})"
    try:
        with open(hud_file, "w", encoding="utf-8") as f:
            f.write(f"{status_str},{poc},{vwap},{m15_atr},{st.get('node_role', 'MASTER')}")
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
    comment: str = "SniperV10.4"
) -> tuple[bool, str, float]:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)
    if not info:
        return False, f"Symbol {sym} not found", 0.0

    ot = str(order_type_str).upper().strip()
    is_pending = ot in ["BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"]

    if is_pending:
        if ot == "SELL_LIMIT" and (entry - 1.20) <= info.bid <= (entry + 1.50):
            is_pending = False
            ot = "SELL"
        elif ot == "BUY_LIMIT" and (entry - 1.50) <= info.ask <= (entry + 1.20):
            is_pending = False
            ot = "BUY"
        elif ot == "SELL_STOP" and (entry - 1.50) <= info.bid <= entry:
            is_pending = False
            ot = "SELL"
        elif ot == "BUY_STOP" and entry <= info.ask <= (entry + 1.50):
            is_pending = False
            ot = "BUY"

    type_map = {
        "BUY": mt5.ORDER_TYPE_BUY,
        "SELL": mt5.ORDER_TYPE_SELL,
        "BUY_LIMIT": mt5.ORDER_TYPE_BUY_LIMIT,
        "SELL_LIMIT": mt5.ORDER_TYPE_SELL_LIMIT,
        "BUY_STOP": mt5.ORDER_TYPE_BUY_STOP,
        "SELL_STOP": mt5.ORDER_TYPE_SELL_STOP
    }
    mt5_type = type_map.get(ot, mt5.ORDER_TYPE_BUY)
    action = mt5.TRADE_ACTION_PENDING if is_pending else mt5.TRADE_ACTION_DEAL

    exec_price = round(float(entry), info.digits)
    if not is_pending:
        exec_price = info.ask if "BUY" in ot else info.bid

    filling_modes = [
        get_supported_filling_mode(sym),
        mt5.ORDER_FILLING_FOK,
        mt5.ORDER_FILLING_IOC,
        mt5.ORDER_FILLING_RETURN
    ]
    seen_modes = []
    for m in filling_modes:
        if m not in seen_modes:
            seen_modes.append(m)

    last_retcode = -1
    last_comment = ""
    for fill_mode in seen_modes:
        req = {
            "action": action,
            "symbol": sym,
            "volume": float(lot),
            "type": mt5_type,
            "price": float(exec_price),
            "sl": round(float(sl), info.digits) if sl > 0 else 0.0,
            "tp": round(float(tp), info.digits) if tp > 0 else 0.0,
            "deviation": 25,
            "magic": int(magic),
            "comment": str(comment)[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": fill_mode
        }
        res = mt5.order_send(req)
        if res is not None and res.retcode in [mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED]:
            fill_p = float(res.price) if res.price > 0 else float(exec_price)
            return True, f"Ticket #{res.order}", fill_p
        if res is not None:
            last_retcode = res.retcode
            last_comment = res.comment
            if res.retcode == mt5.TRADE_RETCODE_INVALID_FILL:
                continue
            break

    return False, f"Retcode {last_retcode} ({last_comment})", 0.0


def replicate_traps_to_receiver_async(traps: list, source_tag: str = "AUTO_SWARM"):
    st = load_bot_state()
    role = str(st.get("node_role", "SENDER_MASTER")).upper()
    if "RECEIVER" in role or not st.get("replicate_to_receiver", True):
        return
    if not traps or not RECEIVER_WEBHOOK_URL:
        return

    sym = resolve_active_symbol()
    sender_contract_sz = get_usd_per_dollar_move_per_lot(sym)

    payload = {
        "secret_token": WEBHOOK_SECRET_TOKEN,
        "source_tag": source_tag,
        "sender_symbol": sym,
        "sender_contract_size": sender_contract_sz,
        "traps": traps,
        "timestamp": time.time()
    }

    def _send():
        try:
            r = requests.post(RECEIVER_WEBHOOK_URL, json=payload, timeout=10)
            if r.status_code == 200:
                resp_data = r.json()
                log_success(
                    f"📡 [v10.4 TRAP REPLICATION -> :8013] Sent {len(traps)} trap(s) ({source_tag}) "
                    f"-> Status: {resp_data.get('status')} (Armed: {resp_data.get('armed_count', 0)})"
                )
            else:
                log_warning(f"⚠️ [REPLICATION HTTP {r.status_code}]: {r.text}")
        except Exception as e:
            log_warning(f"⚠️ [REPLICATION ERROR -> {RECEIVER_WEBHOOK_URL}]: {e}")

    threading.Thread(target=_send, daemon=True).start()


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
    source_label: str
):
    st = load_bot_state()
    role = str(st.get("node_role", "SENDER_MASTER")).upper()
    if "RECEIVER" in role or not st.get("replicate_to_receiver", True):
        return
    if not RECEIVER_DEAL_COPY_URL:
        return

    sender_contract_sz = get_usd_per_dollar_move_per_lot(symbol)
    payload = {
        "secret_token": WEBHOOK_SECRET_TOKEN,
        "source_tag": source_label,
        "sender_symbol": symbol,
        "sender_contract_size": sender_contract_sz,
        "order_type": order_type_str,
        "fill_price": fill_price,
        "stop_loss": sl,
        "raw_sl": raw_sl if raw_sl > 0 else sl,
        "take_profit": tp,
        "sender_lot": sender_lot,
        "magic": int(magic),
        "scenario_name": scenario_name,
        "confidence_score": int(confidence),
        "risk_pct": float(risk_pct),
        "timestamp": time.time()
    }

    def _send_deal():
        try:
            r = requests.post(RECEIVER_DEAL_COPY_URL, json=payload, timeout=10)
            if r.status_code == 200:
                resp = r.json()
                if resp.get("status") == "executed":
                    log_success(f"⚡ [INSTANT DEAL COPIED -> :8013] {scenario_name} -> {resp.get('detail')}")
        except Exception as e:
            log_warning(f"Instant deal copy ping notice: {e}")

    threading.Thread(target=_send_deal, daemon=True).start()


def dispatch_scenario_order(
    symbol: str,
    order_type_str: str,
    entry: float,
    sl: float,
    tp: float,
    lot: float,
    magic: int,
    max_spread_pts: float = MAX_SPREAD_POINTS_DEFAULT,
    scenario_name: str = "Sniper_Trap",
    confidence: int = 75,
    risk_pct: float = 2.0,
    source_label: str = "TELEGRAM_DASHBOARD",
    raw_sl: float = 0.0
) -> tuple[bool, str]:
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    spread_ok, live_sprd = check_spread(sym, max_spread_pts)
    if not spread_ok:
        return False, f"Spread {live_sprd} pts > max {max_spread_pts} pts"

    is_buy = "BUY" in str(order_type_str).upper()
    limits_ok, limit_reason = check_channel_position_limits(sym, magic, is_buy)
    if not limits_ok:
        return False, limit_reason

    # v10.6 2.5x Free-Margin Pre-Dispatch Guard (Retcode 10019 Shield)
    initialize_isolated_mt5()
    acc_m = mt5.account_info()
    if acc_m is not None:
        m_type = mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL
        req_margin = mt5.order_calc_margin(m_type, sym, float(lot), float(entry))
        if req_margin is not None and req_margin > 0:
            if float(acc_m.margin_free) < (2.5 * float(req_margin)):
                return False, f"Insufficient free margin (${acc_m.margin_free:.2f} < 2.5x req ${req_margin:.2f}) [10019 Shield]"

    ok, msg, fill_price = send_mt5_order(
        symbol=sym,
        order_type_str=order_type_str,
        lot=lot,
        entry=entry,
        sl=sl,
        tp=tp,
        magic=magic,
        comment=f"{scenario_name[:18]}#{magic}"
    )
    actual_entry = fill_price if fill_price > 0 else entry
    risk_dist = abs(actual_entry - sl)
    rr = round(abs(tp - actual_entry) / risk_dist, 2) if risk_dist > 0 else 0.0

    if ok:
        log_ledger_entry(
            source=source_label,
            event_type="ORDER_EXECUTED",
            scenario_name=scenario_name,
            symbol=sym,
            order_type=order_type_str,
            entry=actual_entry,
            sl=sl,
            tp=tp,
            lot_size=lot,
            confidence=confidence,
            risk_pct=risk_pct,
            rr_ratio=rr,
            reason=f"Executed on MT5 ({msg})",
            magic=magic,
            trigger_reason="TRAP_CONDITION_MET"
        )
        send_telegram_alert(
            f"🚀 ORDER EXECUTED [{source_label}]\n"
            f"• Setup: {scenario_name} ({order_type_str})\n"
            f"• Fill: ${actual_entry} | Lot: {lot} ({risk_pct}%)\n"
            f"• SL: ${sl} | TP: ${tp} (R:R {rr})\n"
            f"• Magic: #{magic} | {msg}"
        )
        replicate_deal_to_receiver_async(
            symbol=sym,
            order_type_str="BUY" if is_buy else "SELL",
            fill_price=actual_entry,
            sl=sl,
            tp=tp,
            raw_sl=raw_sl if raw_sl > 0 else sl,
            sender_lot=lot,
            magic=magic,
            scenario_name=scenario_name,
            confidence=confidence,
            risk_pct=risk_pct,
            source_label=source_label
        )
        return True, msg
    else:
        log_ledger_entry(
            source=source_label,
            event_type="DISPATCH_FAILED",
            scenario_name=scenario_name,
            symbol=sym,
            order_type=order_type_str,
            entry=entry,
            sl=sl,
            tp=tp,
            lot_size=lot,
            confidence=confidence,
            risk_pct=risk_pct,
            rr_ratio=rr,
            reason=f"MT5 Reject: {msg}",
            magic=magic,
            trigger_reason="MT5_ORDER_REJECT"
        )
        return False, msg

