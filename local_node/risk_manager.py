import os
import time
import json
import math
import datetime
import MetaTrader5 as mt5
from logger import log_info, log_warning, log_error

BOT_STATE_FILE = "bot_state.json"
CIRCUIT_STATE_FILE = "auto_circuit_state.json"

# v10.5 Smart Calibrated Hybrid Stop-Loss Shield & Small-Account Drawdown Throttle
ADDITIONAL_SL_BUFFER_USD = 1.80       # Calibrated structural floor ($1.80 + 3x Spread) for tight raw wicks
ATR_SL_BUFFER_MULTIPLIER = 0.35       # 35% of M15_ATR(14) for raw wicks (< 1.15x ATR)
PRE_PADDED_ATR_THRESHOLD = 1.15       # If |Entry - Raw_SL| >= 1.15x M15_ATR, apply 2x Spread only (no double-pad)
MANUAL_MAX_RISK_CAP_PCT = 30.0        # Initial balance % cap ONLY for unprotected manual trades (SL == 0)
MAX_COPIER_RISK_CEILING_PCT = 18.0    # Safety clamp for Receiver LOT_MULTIPLIER mode when balance is low
SMALL_ACCOUNT_EQUITY_THRESHOLD = 120.0
SMALL_ACCOUNT_MAX_LOT = 0.20          # Caps Master micro lots at 0.20 while Safe Equity < $120


class SizingResult(dict):
    def __iter__(self):
        yield self.get("lot_size", 0.01)
        yield self.get("buffered_sl", 0.0)


def load_bot_state() -> dict:
    default_state = {
        "version": "v10.5",
        "node_role": os.getenv("NODE_ROLE", "SENDER_MASTER"),
        "terminal_exe_path": os.getenv("MT5_PATH", r"C:\Program Files\MetaTrader 5\terminal64.exe"),
        "configured_symbol": "AUTO",
        "kill_switch": False,
        "circuit_reset_ts": 0.0,
        "last_processed_deal_ticket": 0,
        "risk_pct": 2.0,
        "auto_swarm_risk_pct": 2.0,
        "tp_preference": "TP2_DIRECT",
        "receiver_sizing_mode": "DYNAMIC_RISK_PCT",
        "receiver_lot_multiplier": 3.0,
        "max_copier_risk_pct": MAX_COPIER_RISK_CEILING_PCT,
        "receiver_execution_mode": "REPLICATE_TRAPS",
        "replicate_to_receiver": True,
        "circuit_breaker_scope": "AUTO_ONLY_77XX",
        "max_consecutive_losses": 3,
        "max_daily_losses": 5,
        "max_daily_loss_pct": 10.0,
        "max_drawdown_pct": 20.0,
        "manual_max_loss_pct": 30.0
    }
    if os.path.exists(BOT_STATE_FILE):
        for _ in range(3):
            try:
                with open(BOT_STATE_FILE, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                if isinstance(saved, dict):
                    default_state.update(saved)
                break
            except Exception:
                time.sleep(0.03)
    return default_state


def save_bot_state(state: dict):
    tmp = f"{BOT_STATE_FILE}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        for _ in range(5):
            try:
                os.replace(tmp, BOT_STATE_FILE)
                return
            except PermissionError:
                time.sleep(0.05)
        with open(BOT_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception as e:
        log_warning(f"save_bot_state notice: {e}")
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass


def initialize_isolated_mt5(explicit_path: str = "") -> bool:
    state = load_bot_state()
    target_path = (explicit_path or os.getenv("MT5_PATH") or state.get("terminal_exe_path") or "").strip()
    if not target_path or not os.path.exists(target_path):
        log_error(f"[MT5 ISOLATION BLOCKED] Missing or invalid terminal_exe_path: '{target_path}'")
        return False
    ok = mt5.initialize(path=target_path)
    if not ok:
        log_error(f"[MT5 INIT FAILED] Path={target_path} | Error={mt5.last_error()}")
    return ok


def resolve_active_symbol(preferred: str = "") -> str:
    initialize_isolated_mt5()
    state = load_bot_state()
    cfg = (preferred or state.get("configured_symbol") or "AUTO").strip()

    open_pos = mt5.positions_get()
    if open_pos:
        for p in open_pos:
            if "XAU" in p.symbol.upper() or "GOLD" in p.symbol.upper():
                mt5.symbol_select(p.symbol, True)
                return p.symbol

    candidates = ["XAUUSD.micro", "XAUUSD", "XAUUSDm", "GOLD", "GOLD.micro"]
    if cfg != "AUTO" and cfg:
        candidates.insert(0, cfg)

    for sym in candidates:
        info = mt5.symbol_info(sym)
        if info is not None:
            mt5.symbol_select(sym, True)
            return sym

    all_syms = mt5.symbols_get()
    if all_syms:
        for s in all_syms:
            if "XAUUSD" in s.name.upper() or "GOLD" in s.name.upper():
                mt5.symbol_select(s.name, True)
                return s.name
    return "XAUUSD.micro"


def get_usd_per_dollar_move_per_lot(symbol: str = "") -> float:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)
    if info:
        if info.trade_tick_value > 0 and info.trade_tick_size > 0:
            val = float(info.trade_tick_value) / float(info.trade_tick_size)
            if val > 0:
                return round(val, 4)
        if info.trade_contract_size > 0:
            return float(info.trade_contract_size)
    return 1.0 if "MICRO" in str(sym).upper() else 100.0


def get_contract_size(symbol: str = "") -> float:
    return get_usd_per_dollar_move_per_lot(symbol)


def get_m15_atr(symbol: str, period: int = 14) -> float:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M15, 1, period + 1)
    if rates is None or len(rates) < period + 1:
        return 6.0
    trs = []
    for i in range(1, len(rates)):
        h = float(rates[i]["high"])
        l = float(rates[i]["low"])
        pc = float(rates[i - 1]["close"])
        tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
    return round(sum(trs) / len(trs), 2) if trs else 6.0


def get_intraday_poc_and_vwap(symbol: str) -> tuple[float, float]:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M15, 0, 96)
    if rates is None or len(rates) == 0:
        info = mt5.symbol_info(sym)
        mid = round((info.bid + info.ask) / 2.0, 2) if info else 0.0
        return mid, mid

    now_gst = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=4)
    today_date = now_gst.date()

    today_bars = []
    for r in rates:
        bar_gst = datetime.datetime.fromtimestamp(int(r["time"]), datetime.timezone.utc) + datetime.timedelta(hours=4)
        if bar_gst.date() == today_date:
            today_bars.append(r)

    if len(today_bars) < 4:
        today_bars = list(rates[-32:])

    pv_sum = 0.0
    vol_sum = 0.0
    buckets = {}
    bucket_size = 0.50

    for r in today_bars:
        typical = (float(r["high"]) + float(r["low"]) + float(r["close"])) / 3.0
        v = float(r["tick_volume"]) if float(r["tick_volume"]) > 0 else 1.0
        pv_sum += typical * v
        vol_sum += v
        b_key = round(round(typical / bucket_size) * bucket_size, 2)
        buckets[b_key] = buckets.get(b_key, 0.0) + v

    vwap = round(pv_sum / vol_sum, 2) if vol_sum > 0 else round(float(today_bars[-1]["close"]), 2)
    poc = max(buckets.items(), key=lambda x: x[1])[0] if buckets else vwap
    return round(poc, 2), round(vwap, 2)


def compute_adaptive_sl_pad(
    symbol: str,
    additional_buffer_usd: float = ADDITIONAL_SL_BUFFER_USD,
    raw_risk_dist: float = 0.0,
    is_auto_swarm: bool = False
) -> tuple[float, float, float]:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)
    live_spread = round(info.ask - info.bid, 2) if (info and info.ask > info.bid) else 0.35
    m15_atr = get_m15_atr(sym, 14)

    if is_auto_swarm:
        # v10.6 Auto-Swarm (77XXXXX) Wider Wick-Sweep Shield
        if raw_risk_dist > 0 and raw_risk_dist >= (1.50 * m15_atr):
            sweep_floor = max(1.50, round(0.25 * m15_atr, 2))
            total_pad = round((2.0 * live_spread) + sweep_floor, 2)
            return total_pad, live_spread, m15_atr
        structural_sweep_buffer = max(max(2.50, float(additional_buffer_usd)), round(0.50 * m15_atr, 2))
        total_pad = round((3.0 * live_spread) + structural_sweep_buffer, 2)
        return total_pad, live_spread, m15_atr

    if raw_risk_dist > 0 and raw_risk_dist >= (PRE_PADDED_ATR_THRESHOLD * m15_atr):
        total_pad = round(max(2.0 * live_spread, 0.60), 2)
        return total_pad, live_spread, m15_atr

    structural_sweep_buffer = max(float(additional_buffer_usd), round(ATR_SL_BUFFER_MULTIPLIER * m15_atr, 2))
    total_pad = round((3.0 * live_spread) + structural_sweep_buffer, 2)
    return total_pad, live_spread, m15_atr


def adjust_entry_for_spread(symbol: str, raw_entry, order_type=None) -> tuple[float, float]:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)
    spread = round(info.ask - info.bid, 2) if (info and info.ask > info.bid) else 0.35

    if isinstance(raw_entry, str) and not isinstance(order_type, str):
        raw_entry, order_type = order_type, raw_entry

    try:
        entry_val = float(raw_entry)
    except Exception:
        entry_val = 0.0

    ot = str(order_type or "").upper().strip()
    if ot in ["BUY_LIMIT", "BUY_STOP"]:
        return round(entry_val + spread, 2), spread
    elif ot in ["SELL_LIMIT", "SELL_STOP"]:
        return round(entry_val - spread, 2), spread
    return round(entry_val, 2), spread


def calculate_resulting_equity(symbol: str = "") -> float:
    initialize_isolated_mt5()
    acc = mt5.account_info()
    if not acc:
        return 0.0
    balance = float(acc.balance)
    equity = float(acc.equity)

    positions = mt5.positions_get()
    if not positions:
        return round(min(balance, equity), 2)

    risk_from_current_equity = 0.0
    net_sl_pnl_vs_balance = 0.0

    for p in positions:
        contract_sz = get_usd_per_dollar_move_per_lot(p.symbol)
        vol = float(p.volume)
        open_p = float(p.price_open)
        cur_p = float(p.price_current)
        sl_p = float(p.sl)
        is_buy = (p.type == mt5.POSITION_TYPE_BUY)

        if sl_p > 0:
            if is_buy:
                dist_from_cur = max(0.0, cur_p - sl_p)
                risk_from_current_equity += dist_from_cur * vol * contract_sz
                net_sl_pnl_vs_balance += (sl_p - open_p) * vol * contract_sz
            else:
                dist_from_cur = max(0.0, sl_p - cur_p)
                risk_from_current_equity += dist_from_cur * vol * contract_sz
                net_sl_pnl_vs_balance += (open_p - sl_p) * vol * contract_sz
        else:
            fallback_risk = 5.0 * vol * contract_sz
            risk_from_current_equity += fallback_risk
            net_sl_pnl_vs_balance -= fallback_risk

    eq_after_sl = equity - risk_from_current_equity
    bal_after_sl = balance + net_sl_pnl_vs_balance

    safe_eq = min(eq_after_sl, bal_after_sl)
    return round(max(0.0, safe_eq), 2)


def calculate_dynamic_position_size(
    symbol: str,
    entry_price: float,
    raw_sl: float,
    is_buy: bool = True,
    risk_pct: float = 2.0,
    confidence_score: int = 75,
    atr_multiplier: float = 0.0,
    lot_override: float = 0.0,
    additional_buffer_usd: float = ADDITIONAL_SL_BUFFER_USD,
    base_risk_pct: float = None,
    sender_contract_size: float = 0.0,
    is_auto_swarm: bool = False
) -> SizingResult:
    initialize_isolated_mt5()
    state = load_bot_state()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)

    active_risk_pct = float(base_risk_pct) if base_risk_pct is not None else float(risk_pct)

    if not info:
        return SizingResult({
            "lot_size": 0.01,
            "buffered_sl": round(float(raw_sl), 2),
            "effective_risk_pct": round(active_risk_pct, 2),
            "pad_usd": ADDITIONAL_SL_BUFFER_USD
        })

    raw_risk_dist = abs(float(entry_price) - float(raw_sl))
    pad, _, m15_atr = compute_adaptive_sl_pad(sym, additional_buffer_usd, raw_risk_dist=raw_risk_dist, is_auto_swarm=is_auto_swarm)
    if atr_multiplier and float(atr_multiplier) > 0:
        pad = max(pad, round(float(atr_multiplier) * m15_atr, 2))

    buffered_sl = round(float(raw_sl) - pad, 2) if is_buy else round(float(raw_sl) + pad, 2)
    sl_distance = abs(float(entry_price) - buffered_sl)
    if sl_distance <= 0.05:
        sl_distance = max(pad, 2.00)
        buffered_sl = round(float(entry_price) - sl_distance, 2) if is_buy else round(float(entry_price) + sl_distance, 2)

    vol_min = info.volume_min if info.volume_min > 0 else 0.01
    vol_max = info.volume_max if info.volume_max > 0 else 100.0
    vol_step = info.volume_step if info.volume_step > 0 else 0.01
    step_precision = max(0, int(round(-math.log10(vol_step)))) if vol_step < 1 else 0

    local_contract_size = get_usd_per_dollar_move_per_lot(sym)
    is_receiver = "RECEIVER" in str(state.get("node_role", "")).upper()
    sizing_mode = str(state.get("receiver_sizing_mode", "DYNAMIC_RISK_PCT")).upper()

    if is_receiver and sizing_mode == "LOT_MULTIPLIER" and lot_override and float(lot_override) > 0:
        mult = float(state.get("receiver_lot_multiplier", 3.0))
        norm_ratio = (
            (float(sender_contract_size) / local_contract_size)
            if (sender_contract_size and sender_contract_size > 0 and local_contract_size > 0)
            else 1.0
        )
        target_lots = float(lot_override) * mult * norm_ratio

        safe_eq = calculate_resulting_equity(sym)
        max_copier_pct = float(state.get("max_copier_risk_pct", MAX_COPIER_RISK_CEILING_PCT))
        if safe_eq > 0 and sl_distance > 0 and local_contract_size > 0:
            max_safe_lots = (safe_eq * (max_copier_pct / 100.0)) / (sl_distance * local_contract_size)
            if target_lots > max_safe_lots:
                log_warning(
                    f"🛡️ [RECEIVER EQUITY CLAMP] Clamped {round(target_lots, 2)} lots -> {round(max_safe_lots, 2)} lots "
                    f"(Max {max_copier_pct}% of Safe Equity ${safe_eq})"
                )
                target_lots = max_safe_lots

        stepped = math.floor(target_lots / vol_step) * vol_step
        final_lots = round(max(vol_min, min(stepped, vol_max)), step_precision)
        return SizingResult({
            "lot_size": final_lots,
            "buffered_sl": buffered_sl,
            "effective_risk_pct": round(active_risk_pct, 2),
            "pad_usd": pad
        })

    if (not is_receiver) and lot_override and float(lot_override) > 0:
        stepped = math.floor(float(lot_override) / vol_step) * vol_step
        final_lots = round(max(vol_min, min(stepped, vol_max)), step_precision)
        return SizingResult({
            "lot_size": final_lots,
            "buffered_sl": buffered_sl,
            "effective_risk_pct": round(active_risk_pct, 2),
            "pad_usd": pad
        })

    eff_risk_pct = round(active_risk_pct * 0.5, 2) if int(confidence_score) < 60 else round(active_risk_pct, 2)

    safe_equity = calculate_resulting_equity(sym)
    risk_dollars = safe_equity * (eff_risk_pct / 100.0)

    raw_lots = risk_dollars / (sl_distance * local_contract_size) if (sl_distance * local_contract_size) > 0 else vol_min

    # v10.5 Small-Account Drawdown Throttle: cap Master micro lots at 0.20 while Safe Equity < $120
    if (not is_receiver) and ("MICRO" in str(sym).upper()) and safe_equity < SMALL_ACCOUNT_EQUITY_THRESHOLD:
        if raw_lots > SMALL_ACCOUNT_MAX_LOT:
            log_info(
                f"🛡️ [SMALL-ACCOUNT LOT CAP v10.5] Clamped {round(raw_lots, 2)} -> {SMALL_ACCOUNT_MAX_LOT} lots "
                f"(Safe Equity ${safe_equity} < ${SMALL_ACCOUNT_EQUITY_THRESHOLD})"
            )
            raw_lots = SMALL_ACCOUNT_MAX_LOT

    stepped_lots = math.floor(raw_lots / vol_step) * vol_step
    final_lots = round(max(vol_min, min(stepped_lots, vol_max)), step_precision)
    return SizingResult({
        "lot_size": final_lots,
        "buffered_sl": buffered_sl,
        "effective_risk_pct": eff_risk_pct,
        "pad_usd": pad
    })


def enforce_manual_30pct_loss_cap(symbol: str = "", max_loss_pct: float = MANUAL_MAX_RISK_CAP_PCT) -> list:
    """
    v10.5 Option A Manual SL Governance:
    - Anchors strictly to fixed Account Balance (NEVER shrinking live Equity).
    - If a manual trade (Magic == 0) ALREADY has a Stop-Loss (p.sl > 0), 100% RESPECT IT:
      never overwrite the user's SL and never force-close the trade at market.
    - Only injects an emergency SL if p.sl == 0 (unprotected manual trade).
    """
    initialize_isolated_mt5()
    state = load_bot_state()
    cap_pct = float(state.get("manual_max_loss_pct", max_loss_pct or MANUAL_MAX_RISK_CAP_PCT))
    acc = mt5.account_info()
    if not acc or acc.balance <= 0:
        return []

    base_cap_eq = float(acc.balance)
    max_risk_usd = base_cap_eq * (cap_pct / 100.0)
    positions = mt5.positions_get()
    actions = []

    for p in (positions or []):
        if int(p.magic) != 0:
            continue
        if p.sl and float(p.sl) > 0:
            continue

        s_info = mt5.symbol_info(p.symbol)
        if not s_info:
            continue
        contract_sz = get_usd_per_dollar_move_per_lot(p.symbol)
        denom = float(p.volume) * contract_sz
        if denom <= 0:
            continue

        max_sl_dist = max_risk_usd / denom
        is_buy = (p.type == mt5.POSITION_TYPE_BUY)
        emergency_sl = round(p.price_open - max_sl_dist, s_info.digits) if is_buy else round(p.price_open + max_sl_dist, s_info.digits)

        mod_req = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": p.ticket,
            "symbol": p.symbol,
            "sl": emergency_sl,
            "tp": p.tp
        }
        res = mt5.order_send(mod_req)
        if res and res.retcode == mt5.TRADE_RETCODE_DONE:
            msg = f"Injected initial {cap_pct}% balance-anchored SL (${emergency_sl}) on unprotected Manual Ticket #{p.ticket}"
            log_info(f"🛡️ [MANUAL AUTO-ARMOR v10.5] {msg}")
            actions.append(msg)

    return actions