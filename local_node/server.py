import os
import re
import csv
import time
import json
import datetime
import uvicorn
import MetaTrader5 as mt5
from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse, JSONResponse

from risk_manager import (
    initialize_isolated_mt5,
    load_bot_state,
    save_bot_state,
    resolve_active_symbol,
    get_intraday_poc_and_vwap,
    get_m15_atr,
    adjust_entry_for_spread,
    calculate_resulting_equity,
    calculate_dynamic_position_size,
    ADDITIONAL_SL_BUFFER_USD,
    CIRCUIT_STATE_FILE
)
from execution import (
    VIRTUAL_TRAPS_FILE,
    AUTO_TRAPS_FILE,
    LIVE_POSITIONS_CACHE_FILE,
    atomic_write_json,
    generate_batch_magic,
    get_last_closed_m15_bar_ts,
    get_supported_filling_mode,
    purge_stale_unfilled_batches,
    cleanup_expired_or_all_mt5_pending_orders,
    dispatch_scenario_order,
    replicate_traps_to_receiver_async,
    send_telegram_alert
)
from bookkeeper import (
    LEDGER_FILE,
    log_ledger_entry,
    log_decision_context,
    get_latest_vault_debate
)
from dashboard_ui import (
    render_positions_rows,
    render_traps_rows,
    render_full_dashboard_html
)
from logger import log_info, log_success, log_warning, log_error

app = FastAPI(title="MT5 Unified Sniper v10.5 Modular Command Center", version="10.5.0")

VALID_TOKENS = {
    t for t in [
        os.getenv("DASHBOARD_PASSPHRASE", "").strip(),
        os.getenv("SECRET_TOKEN", "").strip(),
    ]
    if t and "<REDACTED" not in t
}

MIN_CONFIDENCE_TO_ARM = 55
MIN_REWARD_TO_RISK_RATIO = 1.00
V106_MASTER_MIN_RR = 1.50
V106_RECEIVER_MIN_RR = 1.25
EXECUTED_COPY_MAGICS = set()
LAST_DEPLOY_BANNER = "🟢 System Ready (v10.5 Strong-Trend Regime Gate, Min Conf 55 & Small-Account Throttle)"


def verify_token(token: str):
    if not VALID_TOKENS or not token or str(token).strip() not in VALID_TOKENS:
        raise HTTPException(status_code=401, detail="Unauthorized: Invalid or missing passphrase token")


def get_latest_mt5_deal_timestamp() -> float:
    initialize_isolated_mt5()
    now_u = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
    deals = mt5.history_deals_get(now_u - datetime.timedelta(days=2), now_u)
    if deals and len(deals) > 0:
        return float(max(int(d.time) for d in deals))
    return float(time.time() + 14400)


def clean_and_parse_json(raw_text: str) -> dict:
    if not raw_text:
        raise ValueError("Empty JSON input")
    cleaned = re.sub(r"```(?:json)?", "", raw_text, flags=re.IGNORECASE).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start:end + 1]
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        fixed = re.sub(r",\s*([}\]])", r"\1", cleaned)
        return json.loads(fixed)


def normalize_condition_list(conds: list) -> list:
    if not isinstance(conds, list):
        return []
    out = []
    for c in conds:
        if not isinstance(c, dict):
            continue
        raw_t = c.get("target_value") if c.get("target_value") is not None else c.get("value", 0.0)
        try:
            t_val = float(raw_t or 0.0)
        except Exception:
            t_val = 0.0
        if t_val <= 0:
            continue
        out.append({
            "metric": str(c.get("metric", "XAUUSD_M15_CANDLE")).upper().strip(),
            "operator": str(c.get("operator", "WICK_REJECTION_AT_ZONE")).upper().strip(),
            "target_value": round(t_val, 3)
        })
    return out


def normalize_scenario_dict(sc_key: str, sc: dict, root_conf: int = 75) -> dict:
    norm = dict(sc)
    if norm.get("confidence_score") is None:
        norm["confidence_score"] = int(root_conf)
    if not norm.get("name") and not norm.get("scenario_name"):
        norm["name"] = "Primary Trend Strategy" if "a" in str(sc_key).lower() else "Liquidity Sweep Counter-Move"
    norm["execution_conditions"] = normalize_condition_list(norm.get("execution_conditions") or [])
    norm["invalidation_conditions"] = normalize_condition_list(norm.get("invalidation_conditions") or [])
    return norm


def infer_order_type(sc: dict, spot: float) -> str:
    ot = str(sc.get("order_type", "")).upper().strip()
    dir_hint = str(sc.get("direction", "")).upper().strip()
    entry = float(sc.get("entry_price") or 0.0)
    sl = float(sc.get("stop_loss") or 0.0)
    tp = float(sc.get("take_profit_1") or sc.get("take_profit") or 0.0)
    if dir_hint in ["BUY", "LONG"]:
        is_buy = True
    elif dir_hint in ["SELL", "SHORT"]:
        is_buy = False
    else:
        is_buy = (tp > entry) if (tp > 0 and entry > 0) else (sl < entry)

    if ot in ["BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"]:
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
    sc: dict,
    poc: float,
    vwap: float,
    risk_pct: float = 2.0,
    lot_override: float = 0.0,
    sender_contract_size: float = 0.0,
    is_replicated: bool = False
) -> tuple[bool, dict, str, float]:
    initialize_isolated_mt5()
    st = load_bot_state()
    info = mt5.symbol_info(symbol)
    spot = round((info.bid + info.ask) / 2.0, 2) if info else 0.0

    sc = normalize_scenario_dict(sc_key, sc, int(float(sc.get("confidence_score") or 75)))
    conf = int(float(sc.get("confidence_score") or 75))
    if conf < MIN_CONFIDENCE_TO_ARM:
        return False, sc, f"Confidence {conf} < {MIN_CONFIDENCE_TO_ARM} (Sit on Hands)", 0.0

    raw_entry = float(sc.get("entry_price") or 0.0)
    raw_sl = float(sc.get("stop_loss") or sc.get("raw_sl") or 0.0)
    tp1 = float(sc.get("take_profit_1") or sc.get("take_profit") or 0.0)
    tp2 = float(sc.get("take_profit_2") or tp1)

    if raw_entry <= 0 or raw_sl <= 0 or tp1 <= 0:
        return False, sc, "Invalid zero price coordinates", 0.0

    ot = infer_order_type(sc, spot)
    is_buy = "BUY" in ot
    is_stop_order = "STOP" in ot

    if is_buy and not (raw_sl < raw_entry < tp1):
        return False, sc, f"Invalid BUY geometry (SL:{raw_sl}, Entry:{raw_entry}, TP:{tp1})", 0.0
    if (not is_buy) and not (raw_sl > raw_entry > tp1):
        return False, sc, f"Invalid SELL geometry (SL:{raw_sl}, Entry:{raw_entry}, TP:{tp1})", 0.0

    if spot > 0:
        if is_buy:
            if (not is_stop_order) and spot <= raw_sl:
                return False, sc, f"Spot (${spot}) already below BUY_LIMIT SL (${raw_sl})", 0.0
            if is_stop_order and spot >= tp1:
                return False, sc, f"Spot (${spot}) already above BUY_STOP TP1 (${tp1})", 0.0
        else:
            if (not is_stop_order) and spot >= raw_sl:
                return False, sc, f"Spot (${spot}) already above SELL_LIMIT SL (${raw_sl})", 0.0
            if is_stop_order and spot <= tp1:
                return False, sc, f"Spot (${spot}) already below SELL_STOP TP1 (${tp1})", 0.0

    exec_conds = list(sc.get("execution_conditions") or [])
    is_primary_trend = ("a" in str(sc_key).lower()) or ("trend" in str(sc.get("name", "")).lower())
    if is_primary_trend and poc > 0 and vwap > 0 and spot > 0:
        upper_wall = round(max(poc, vwap), 2)
        lower_wall = round(min(poc, vwap), 2)
        if is_buy and spot < upper_wall and raw_entry >= lower_wall:
            has_reclaim = any(
                c.get("operator") == "CLOSES_ABOVE_ZONE" and float(c.get("target_value", 0)) >= lower_wall - 0.50
                for c in exec_conds if isinstance(c, dict)
            )
            if not has_reclaim and ot == "BUY_STOP":
                exec_conds.append({
                    "metric": "XAUUSD_M15_CANDLE",
                    "operator": "CLOSES_ABOVE_ZONE",
                    "target_value": upper_wall
                })
        elif (not is_buy) and spot > lower_wall and raw_entry <= upper_wall:
            has_breakdown = any(
                c.get("operator") == "CLOSES_BELOW_ZONE" and float(c.get("target_value", 0)) <= upper_wall + 0.50
                for c in exec_conds if isinstance(c, dict)
            )
            if not has_breakdown and ot == "SELL_STOP":
                exec_conds.append({
                    "metric": "XAUUSD_M15_CANDLE",
                    "operator": "CLOSES_BELOW_ZONE",
                    "target_value": lower_wall
                })

    adj_entry, _ = adjust_entry_for_spread(symbol, raw_entry, ot)

    _sc_name_u = str(sc.get("name", sc.get("scenario_name", ""))).upper()
    _sc_src_u = str(sc.get("source", "")).upper()
    _sc_magic_i = int(sc.get("magic", 0) or 0)
    _is_auto_swarm = (
        (7700000 <= _sc_magic_i <= 7799999)
        or _sc_name_u.startswith("AUTO_")
        or ("AUTO" in _sc_src_u)
    )
    sizing = calculate_dynamic_position_size(
        symbol=symbol,
        entry_price=adj_entry,
        raw_sl=raw_sl,
        is_buy=is_buy,
        risk_pct=risk_pct,
        confidence_score=conf,
        lot_override=lot_override,
        additional_buffer_usd=ADDITIONAL_SL_BUFFER_USD,
        sender_contract_size=sender_contract_size,
        is_auto_swarm=_is_auto_swarm
    )
    lot_size = sizing["lot_size"]
    buffered_sl = sizing["buffered_sl"]
    eff_risk = sizing["effective_risk_pct"]
    pad_usd = sizing["pad_usd"]

    risk_dist = abs(adj_entry - buffered_sl)
    if risk_dist <= 0.05:
        return False, sc, "Zero risk distance after SL pad", 0.0

    tp_pref = str(st.get("tp_preference", "TP2_DIRECT")).upper()
    rr1 = round(abs(tp1 - adj_entry) / risk_dist, 2)
    rr2 = round(abs(tp2 - adj_entry) / risk_dist, 2) if tp2 > 0 else rr1

    min_rr_floor = V106_RECEIVER_MIN_RR if is_replicated else V106_MASTER_MIN_RR

    if tp_pref == "TP2_DIRECT" and tp2 > 0 and rr2 >= MIN_REWARD_TO_RISK_RATIO:
        chosen_tp = tp2
        rr = rr2
    else:
        if rr1 >= min_rr_floor:
            chosen_tp = tp1
            rr = rr1
        elif tp2 > 0 and rr2 >= min_rr_floor:
            chosen_tp = tp2
            rr = rr2
        else:
            chosen_tp = tp1
            rr = rr1

    if rr < min_rr_floor:
        return False, sc, f"R:R {rr} < {min_rr_floor} after Smart SL Pad (${pad_usd})", rr

    armed = dict(sc)
    armed.update({
        "scenario_key": sc_key,
        "scenario_name": str(sc.get("name", sc.get("scenario_name", sc_key))),
        "order_type": ot,
        "raw_entry": raw_entry,
        "entry_price": adj_entry,
        "raw_sl": raw_sl,
        "stop_loss": buffered_sl,
        "take_profit_1": tp1,
        "take_profit_2": tp2 if tp2 > 0 else tp1,
        "take_profit": chosen_tp,
        "chosen_tp": chosen_tp,
        "lot_size": lot_size,
        "sender_lot": float(sc.get("sender_lot", lot_override if lot_override > 0 else lot_size)),
        "sender_contract_size": float(sender_contract_size),
        "confidence_score": conf,
        "effective_risk_pct": eff_risk,
        "rr_ratio": rr,
        "pad_usd": pad_usd,
        "execution_conditions": exec_conds,
        "invalidation_conditions": list(sc.get("invalidation_conditions") or []),
        "created_at": sc.get("created_at", time.time()),
        "created_at_mt5_bar_ts": int(sc.get("created_at_mt5_bar_ts", get_last_closed_m15_bar_ts(symbol)))
    })
    return True, armed, f"Accepted (R:R={rr}, TP=${chosen_tp}, Pad=${pad_usd}, Entry=${adj_entry}, Lot={lot_size})", rr


def recalculate_existing_traps_on_settings_change():
    st = load_bot_state()
    symbol = resolve_active_symbol()
    is_receiver = "RECEIVER" in str(st.get("node_role", "")).upper()
    sizing_mode = str(st.get("receiver_sizing_mode", "DYNAMIC_RISK_PCT")).upper()
    tp_pref = str(st.get("tp_preference", "TP2_DIRECT")).upper()

    for filepath, is_auto in [(AUTO_TRAPS_FILE, True), (VIRTUAL_TRAPS_FILE, False)]:
        if not os.path.exists(filepath):
            continue
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                traps = json.load(f)
            if not isinstance(traps, list) or not traps:
                continue

            base_risk = float(st.get("auto_swarm_risk_pct" if is_auto else "risk_pct", 2.0))
            if is_receiver:
                base_risk = float(st.get("risk_pct", 2.0))

            updated_traps = []
            for t in traps:
                ot = str(t.get("order_type", "BUY_LIMIT")).upper()
                is_buy = "BUY" in ot
                entry = float(t.get("entry_price", 0.0))
                raw_sl = float(t.get("raw_sl", t.get("stop_loss", 0.0)))
                conf = int(t.get("confidence_score", 75))
                sender_lot = float(t.get("sender_lot", t.get("lot_size", 0.01)))
                sender_cs = float(t.get("sender_contract_size", 0.0))

                lot_ov = sender_lot if (is_receiver and sizing_mode == "LOT_MULTIPLIER") else 0.0
                sizing = calculate_dynamic_position_size(
                    symbol=symbol,
                    entry_price=entry,
                    raw_sl=raw_sl,
                    is_buy=is_buy,
                    risk_pct=base_risk,
                    confidence_score=conf,
                    lot_override=lot_ov,
                    sender_contract_size=sender_cs,
                    is_auto_swarm=is_auto
                )
                t["lot_size"] = sizing["lot_size"]
                t["stop_loss"] = sizing["buffered_sl"]
                t["effective_risk_pct"] = sizing["effective_risk_pct"]

                tp1 = float(t.get("take_profit_1", t.get("take_profit", 0.0)))
                tp2 = float(t.get("take_profit_2", tp1))
                chosen = tp2 if (tp_pref == "TP2_DIRECT" and tp2 > 0) else tp1
                t["take_profit"] = chosen
                t["chosen_tp"] = chosen

                risk_d = abs(entry - sizing["buffered_sl"])
                if risk_d > 0.05 and chosen > 0:
                    t["rr_ratio"] = round(abs(chosen - entry) / risk_d, 2)

                updated_traps.append(t)

            atomic_write_json(filepath, updated_traps)
        except Exception as e:
            log_warning(f"Recalculate traps notice ({filepath}): {e}")


def get_mql5_override_filepath() -> str:
    initialize_isolated_mt5()
    t_info = mt5.terminal_info()
    if not t_info:
        return "trailing_overrides.csv"
    files_dir = os.path.join(t_info.data_path, "MQL5", "Files")
    os.makedirs(files_dir, exist_ok=True)
    return os.path.join(files_dir, "trailing_overrides.csv")


def upsert_trailing_override(ticket: int, mode: str, value: float):
    filepath = get_mql5_override_filepath()
    existing = {}
    if os.path.exists(filepath):
        try:
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                for row in csv.reader(f):
                    if len(row) >= 3 and row[0].strip().isdigit():
                        existing[int(row[0].strip())] = (row[1].strip().upper(), float(row[2].strip()))
        except Exception:
            pass

    if mode == "CLEAR" or value <= 0:
        existing.pop(int(ticket), None)
    else:
        existing[int(ticket)] = (mode.upper().strip(), round(float(value), 2))

    tmp = f"{filepath}.tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        for t_id, (m_str, val) in existing.items():
            writer.writerow([t_id, m_str, val])
    os.replace(tmp, filepath)


def get_consolidated_telemetry_and_tables(token: str) -> dict:
    cache = {}
    cache_fresh = False
    if os.path.exists(LIVE_POSITIONS_CACHE_FILE):
        try:
            with open(LIVE_POSITIONS_CACHE_FILE, "r", encoding="utf-8") as f:
                cache = json.load(f)
            if (time.time() - float(cache.get("updated_at", 0.0))) < 6.0:
                cache_fresh = True
        except Exception:
            pass

    if not cache_fresh:
        initialize_isolated_mt5()
        sym = resolve_active_symbol()
        acc = mt5.account_info()
        info = mt5.symbol_info(sym)
        poc, vwap = get_intraday_poc_and_vwap(sym)
        m15_atr = get_m15_atr(sym, 14)
        safe_eq = calculate_resulting_equity(sym)
        balance = round(float(acc.balance), 2) if acc else 0.0
        equity = round(float(acc.equity), 2) if acc else 0.0
        spot = round((info.bid + info.ask) / 2.0, 2) if info else 0.0
        spread_pts = round((info.ask - info.bid) * 100.0, 1) if info else 0.0
        positions = []
        for p in (mt5.positions_get() or []):
            positions.append({
                "ticket": int(p.ticket),
                "symbol": p.symbol,
                "type": "BUY" if p.type == mt5.POSITION_TYPE_BUY else "SELL",
                "volume": float(p.volume),
                "price_open": round(float(p.price_open), 2),
                "price_current": round(float(p.price_current), 2),
                "sl": round(float(p.sl), 2),
                "tp": round(float(p.tp), 2),
                "profit": round(float(p.profit), 2),
                "magic": int(p.magic),
                "progress_pct": 0.0,
                "status_text": "⏳ Live MT5 Sync"
            })
        counts = cache.get("channel_counts", {})
        ndx_chg = cache.get("ndx_chg_pct", 0.0)
        vix_price = cache.get("vix_price", 0.0)
        vix_chg = cache.get("vix_chg_pct", 0.0)
    else:
        sym = cache.get("symbol") or resolve_active_symbol()
        spot = cache.get("spot", 0.0)
        spread_pts = cache.get("spread_pts", 0.0)
        poc = cache.get("poc", 0.0)
        vwap = cache.get("vwap", 0.0)
        m15_atr = cache.get("m15_atr", 6.0)
        balance = cache.get("balance", 0.0)
        equity = cache.get("equity", 0.0)
        safe_eq = calculate_resulting_equity(sym)
        ndx_chg = cache.get("ndx_chg_pct", 0.0)
        vix_price = cache.get("vix_price", 0.0)
        vix_chg = cache.get("vix_chg_pct", 0.0)
        counts = cache.get("channel_counts", {})
        positions = cache.get("positions", [])

    v_traps, a_traps = [], []
    if os.path.exists(VIRTUAL_TRAPS_FILE):
        try:
            with open(VIRTUAL_TRAPS_FILE, "r", encoding="utf-8") as f:
                v_traps = json.load(f)
        except Exception:
            pass
    if os.path.exists(AUTO_TRAPS_FILE):
        try:
            with open(AUTO_TRAPS_FILE, "r", encoding="utf-8") as f:
                a_traps = json.load(f)
        except Exception:
            pass

    pos_rows_html = render_positions_rows(positions, m15_atr, token)
    trap_rows_html = render_traps_rows(a_traps, v_traps, token)

    return {
        "sym": sym,
        "spot": spot,
        "spread_pts": spread_pts,
        "poc": poc,
        "vwap": vwap,
        "m15_atr": m15_atr,
        "atr_075": round(m15_atr * 0.75, 2),
        "atr_150": round(m15_atr * 1.50, 2),
        "balance": balance,
        "equity": equity,
        "safe_eq": safe_eq,
        "ndx_chg": ndx_chg,
        "vix_price": vix_price,
        "vix_chg": vix_chg,
        "counts": counts,
        "pos_rows_html": pos_rows_html,
        "trap_rows_html": trap_rows_html,
        "banner": LAST_DEPLOY_BANNER
    }


@app.get("/api/live_state")
def api_live_state(token: str = ""):
    verify_token(token)
    data = get_consolidated_telemetry_and_tables(token)
    return JSONResponse(data)


@app.post("/api/set_trailing")
async def api_set_trailing(
    ticket: int = Form(...),
    mode: str = Form(...),
    value: float = Form(0.0),
    token: str = Form("")
):
    global LAST_DEPLOY_BANNER
    verify_token(token)
    mode_u = mode.upper().strip()

    if mode_u == "LOCK_BE":
        initialize_isolated_mt5()
        positions = mt5.positions_get(ticket=int(ticket))
        if positions and len(positions) > 0:
            p = positions[0]
            s_info = mt5.symbol_info(p.symbol)
            digits = s_info.digits if s_info else 2
            is_buy = (p.type == mt5.POSITION_TYPE_BUY)
            be_sl = round(p.price_open + 0.25, digits) if is_buy else round(p.price_open - 0.25, digits)
            res = mt5.order_send({
                "action": mt5.TRADE_ACTION_SLTP,
                "position": p.ticket,
                "symbol": p.symbol,
                "sl": be_sl,
                "tp": p.tp
            })
            if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                LAST_DEPLOY_BANNER = f"🛡️ Locked Breakeven (+$0.25) on Ticket #{ticket} @ ${be_sl}"
                send_telegram_alert(f"🛡️ LOCKED BREAKEVEN on Ticket #{ticket} -> SL moved to ${be_sl}")
            else:
                LAST_DEPLOY_BANNER = f"⚠️ Could not lock BE on #{ticket} (Position must be in profit by >$0.25 first)"
        return RedirectResponse(url=f"/?token={token}", status_code=303)

    upsert_trailing_override(int(ticket), mode_u, float(value))
    if mode_u == "CLEAR":
        LAST_DEPLOY_BANNER = f"🔄 Cleared Trailing Override on Ticket #{ticket} (Reverted to 4-Stage Ratchet)"
    else:
        LAST_DEPLOY_BANNER = f"🔥 Trailing Stop Armed on Ticket #{ticket}: {mode_u} = {value}"
        send_telegram_alert(f"🔥 TRAILING OVERRIDE SET on Ticket #{ticket}: {mode_u} {value}")
    return RedirectResponse(url=f"/?token={token}", status_code=303)


@app.post("/api/position_action")
async def api_position_action(
    ticket: int = Form(...),
    action_type: str = Form(...),
    token: str = Form("")
):
    global LAST_DEPLOY_BANNER
    verify_token(token)
    initialize_isolated_mt5()
    positions = mt5.positions_get(ticket=int(ticket))
    if not positions:
        LAST_DEPLOY_BANNER = f"⚠️ Ticket #{ticket} not found"
        return RedirectResponse(url=f"/?token={token}", status_code=303)

    p = positions[0]
    s_info = mt5.symbol_info(p.symbol)
    tick = mt5.symbol_info_tick(p.symbol)
    if not s_info or not tick:
        return RedirectResponse(url=f"/?token={token}", status_code=303)

    is_buy = (p.type == mt5.POSITION_TYPE_BUY)
    vol = float(p.volume)
    if action_type == "CLOSE_50":
        step = s_info.volume_step if s_info.volume_step > 0 else 0.01
        vol = max(s_info.volume_min, round(int((vol * 0.5) / step) * step, 2))

    for fill_mode in [get_supported_filling_mode(p.symbol), mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]:
        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": p.symbol,
            "volume": vol,
            "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
            "position": p.ticket,
            "price": tick.bid if is_buy else tick.ask,
            "deviation": 25,
            "magic": p.magic,
            "comment": "Dashv10.5 Close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": fill_mode
        }
        res = mt5.order_send(req)
        if res and res.retcode == mt5.TRADE_RETCODE_DONE:
            LAST_DEPLOY_BANNER = f"✅ Executed {action_type} ({vol} lots) on Ticket #{ticket}"
            send_telegram_alert(f"✂️ DASHBOARD {action_type}: Closed {vol} lots on Ticket #{ticket}")
            break
    return RedirectResponse(url=f"/?token={token}", status_code=303)


@app.post("/api/update_settings")
async def api_update_settings(
    configured_symbol: str = Form("AUTO"),
    tp_preference: str = Form("TP2_DIRECT"),
    risk_pct: float = Form(2.0),
    auto_swarm_risk_pct: float = Form(2.0),
    receiver_execution_mode: str = Form("REPLICATE_TRAPS"),
    receiver_sizing_mode: str = Form("DYNAMIC_RISK_PCT"),
    receiver_lot_multiplier: float = Form(3.0),
    replicate_to_receiver: str = Form("false"),
    circuit_breaker_scope: str = Form("AUTO_ONLY_77XX"),
    max_consecutive_losses: int = Form(3),
    max_daily_losses: int = Form(5),
    manual_max_loss_pct: float = Form(30.0),
    token: str = Form("")
):
    global LAST_DEPLOY_BANNER
    verify_token(token)
    st = load_bot_state()
    is_receiver = "RECEIVER" in str(st.get("node_role", "")).upper()

    st["configured_symbol"] = configured_symbol.strip()
    st["tp_preference"] = tp_preference.strip().upper()
    st["risk_pct"] = round(float(risk_pct), 2)
    st["auto_swarm_risk_pct"] = round(float(auto_swarm_risk_pct), 2)
    st["receiver_execution_mode"] = receiver_execution_mode.strip().upper()
    st["receiver_sizing_mode"] = receiver_sizing_mode.strip().upper()
    st["receiver_lot_multiplier"] = round(float(receiver_lot_multiplier), 2)
    if not is_receiver:
        st["replicate_to_receiver"] = (replicate_to_receiver.lower() == "true")
    st["circuit_breaker_scope"] = circuit_breaker_scope.strip().upper()
    st["max_consecutive_losses"] = int(max_consecutive_losses)
    st["max_daily_losses"] = int(max_daily_losses)
    st["manual_max_loss_pct"] = round(float(manual_max_loss_pct), 1)
    save_bot_state(st)

    recalculate_existing_traps_on_settings_change()

    if is_receiver:
        active_scale_desc = (
            f"Volume Multiplier = {st['receiver_lot_multiplier']:g}x of Master Lot"
            if st["receiver_sizing_mode"] == "LOT_MULTIPLIER"
            else f"Per-Position Safe Equity Risk = {st['risk_pct']:g}%"
        )
        LAST_DEPLOY_BANNER = (
            f"✅ RECEIVER SAVED! Copier Mode: [{st['receiver_execution_mode']}] | "
            f"Active Scaling: [{active_scale_desc}] | Target: [{st['tp_preference']}]"
        )
        send_telegram_alert(
            f"⚙️ RECEIVER COPIER UPDATED\n"
            f"• Copier Mode: {st['receiver_execution_mode']}\n"
            f"• Active Scaling: {active_scale_desc}\n"
            f"• Target Mode: {st['tp_preference']}"
        )
    else:
        bcast = "ON" if st.get("replicate_to_receiver", True) else "OFF"
        LAST_DEPLOY_BANNER = (
            f"✅ MASTER SAVED! 77XX Risk: [{st['auto_swarm_risk_pct']:g}%] | "
            f"13XX Risk: [{st['risk_pct']:g}%] | Target: [{st['tp_preference']}] | Broadcast to Receiver: [{bcast}]"
        )
        send_telegram_alert(
            f"⚙️ MASTER SETTINGS UPDATED\n"
            f"• 77XX Auto Risk: {st['auto_swarm_risk_pct']:g}% | 13XX Playbook Risk: {st['risk_pct']:g}%\n"
            f"• Target Mode: {st['tp_preference']} | Receiver Broadcast: {bcast}"
        )
    return RedirectResponse(url=f"/?token={token}", status_code=303)


@app.get("/toggle_kill")
def toggle_kill(token: str = ""):
    global LAST_DEPLOY_BANNER
    verify_token(token)
    st = load_bot_state()
    st["kill_switch"] = not st.get("kill_switch", False)
    if not st["kill_switch"]:
        st["circuit_reset_ts"] = get_latest_mt5_deal_timestamp()
    save_bot_state(st)
    if st["kill_switch"]:
        atomic_write_json(VIRTUAL_TRAPS_FILE, [])
        atomic_write_json(AUTO_TRAPS_FILE, [])
        sym = resolve_active_symbol()
        cleanup_expired_or_all_mt5_pending_orders(sym, force_all=True)
        LAST_DEPLOY_BANNER = "🛑 KILL SWITCH ENGAGED — All Pending Traps & MT5 Working Orders Purged"
        send_telegram_alert("🛑 KILL SWITCH ENGAGED via Dashboard — Pending Traps & Working Orders Purged.")
    else:
        LAST_DEPLOY_BANNER = "🟢 KILL SWITCH RELEASED — System Active & Loss Counter Reset"
        send_telegram_alert("🟢 KILL SWITCH RELEASED via Dashboard — System Active.")
    return RedirectResponse(url=f"/?token={token}", status_code=303)


@app.get("/unlock_circuit")
def unlock_circuit(token: str = ""):
    global LAST_DEPLOY_BANNER
    verify_token(token)
    st = load_bot_state()
    st["kill_switch"] = False
    st["circuit_reset_ts"] = get_latest_mt5_deal_timestamp()
    save_bot_state(st)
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
    LAST_DEPLOY_BANNER = "🔓 Circuit Breaker & Daily Loss Counter Reset to 0! System Armed."
    send_telegram_alert("🔓 Circuit Breaker & Daily Loss Counter reset to 0 via Dashboard.")
    return RedirectResponse(url=f"/?token={token}", status_code=303)


@app.get("/purge_traps/{source_type}")
def purge_traps(source_type: str, token: str = ""):
    global LAST_DEPLOY_BANNER
    verify_token(token)
    sym = resolve_active_symbol()
    if source_type == "manual":
        atomic_write_json(VIRTUAL_TRAPS_FILE, [])
        purge_stale_unfilled_batches(sym, 13)
        LAST_DEPLOY_BANNER = "🗑️ Purged all 13XXXXX Playbook Traps & Working Orders."
    elif source_type == "auto":
        atomic_write_json(AUTO_TRAPS_FILE, [])
        purge_stale_unfilled_batches(sym, 77)
        LAST_DEPLOY_BANNER = "🗑️ Purged all 77XXXXX Auto-Swarm Traps & Working Orders."
    else:
        atomic_write_json(VIRTUAL_TRAPS_FILE, [])
        atomic_write_json(AUTO_TRAPS_FILE, [])
        cleanup_expired_or_all_mt5_pending_orders(sym, force_all=True)
        LAST_DEPLOY_BANNER = "🧹 Purged ALL Pending Traps & MT5 Working Orders."
    return RedirectResponse(url=f"/?token={token}", status_code=303)


@app.get("/cancel_single_trap/{source_file}/{idx}")
def cancel_single_trap(source_file: str, idx: int, token: str = ""):
    global LAST_DEPLOY_BANNER
    verify_token(token)
    target = AUTO_TRAPS_FILE if source_file == "auto" else VIRTUAL_TRAPS_FILE
    if os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                traps = json.load(f)
            if isinstance(traps, list) and 0 <= idx < len(traps):
                removed = traps.pop(idx)
                atomic_write_json(target, traps)
                LAST_DEPLOY_BANNER = f"🗑️ Cancelled Trap: {removed.get('scenario_name', 'Setup')}"
        except Exception:
            pass
    return RedirectResponse(url=f"/?token={token}", status_code=303)


@app.get("/export_ledger")
def export_ledger_route(token: str = ""):
    verify_token(token)
    if os.path.exists(LEDGER_FILE):
        return FileResponse(LEDGER_FILE, filename="swarm_ledger_v10_5.csv", media_type="text/csv")
    return JSONResponse({"status": "No swarm_ledger.csv found yet"}, status_code=404)


@app.post("/deploy_playbook")
async def deploy_playbook(
    playbook_json: str = Form(...),
    risk_pct: float = Form(2.0),
    lot_override: float = Form(0.0),
    replicate_flag: str = Form("true"),
    token: str = Form("")
):
    global LAST_DEPLOY_BANNER
    verify_token(token)
    symbol = resolve_active_symbol()
    poc, vwap = get_intraday_poc_and_vwap(symbol)
    batch_magic = generate_batch_magic(13)

    try:
        parsed = clean_and_parse_json(playbook_json)
    except Exception as e:
        LAST_DEPLOY_BANNER = f"❌ JSON Parse Error: {e}"
        return RedirectResponse(url=f"/?token={token}", status_code=303)

    root_conf = int(float(parsed.get("confidence_score") or 75))
    scenarios = parsed.get("scenarios", parsed.get("playbook", {}))
    if not isinstance(scenarios, dict) or not scenarios:
        scenarios = {k: v for k, v in parsed.items() if isinstance(v, dict) and ("entry_price" in v or "stop_loss" in v)}

    if not scenarios:
        LAST_DEPLOY_BANNER = "⚠️ 0 scenarios found in pasted JSON."
        return RedirectResponse(url=f"/?token={token}", status_code=303)

    armed_list = []
    verdicts = []
    for sc_key, sc in scenarios.items():
        if not isinstance(sc, dict):
            continue
        sc_norm = normalize_scenario_dict(sc_key, sc, root_conf)
        ok, armed_sc, msg, rr = enforce_local_poc_vwap_and_rr_gate(
            symbol=symbol, sc_key=sc_key, sc=sc_norm, poc=poc, vwap=vwap,
            risk_pct=float(risk_pct), lot_override=float(lot_override)
        )
        verdicts.append(f"{sc_key}: {msg}")
        if ok:
            armed_sc["magic"] = batch_magic
            armed_sc["source"] = "TELEGRAM_DASHBOARD"
            armed_list.append(armed_sc)
            log_ledger_entry(
                source="TELEGRAM_DASHBOARD", event_type="PYTHON_ACCEPTED",
                scenario_name=armed_sc["scenario_name"], symbol=symbol,
                order_type=armed_sc["order_type"], entry=armed_sc["entry_price"],
                sl=armed_sc["stop_loss"], tp=armed_sc["chosen_tp"],
                lot_size=armed_sc["lot_size"], confidence=armed_sc["confidence_score"],
                risk_pct=armed_sc["effective_risk_pct"], rr_ratio=rr,
                reason=msg, magic=batch_magic, trigger_reason="MANUAL_DASHBOARD"
            )
        else:
            log_ledger_entry(
                source="TELEGRAM_DASHBOARD", event_type="PYTHON_REJECTED",
                scenario_name=str(sc_norm.get("name", sc_key)), symbol=symbol,
                order_type=str(sc_norm.get("order_type", "")), entry=float(sc_norm.get("entry_price") or 0.0),
                sl=float(sc_norm.get("stop_loss") or 0.0), tp=float(sc_norm.get("take_profit_1") or 0.0),
                confidence=int(sc_norm.get("confidence_score") or 0), rr_ratio=rr,
                reason=msg, magic=batch_magic, trigger_reason="MANUAL_DASHBOARD"
            )

    log_decision_context(
        magic_id=batch_magic,
        source="TELEGRAM_DASHBOARD",
        trigger_reason="MANUAL_DASHBOARD_UPLOAD",
        market_context={"symbol": symbol, "poc": poc, "vwap": vwap},
        raw_ai_response=parsed,
        python_gate_verdicts=verdicts
    )

    if armed_list:
        atomic_write_json(VIRTUAL_TRAPS_FILE, armed_list)
        LAST_DEPLOY_BANNER = f"🚀 Armed {len(armed_list)} Playbook Trap(s) (Batch #{batch_magic}) | {' ; '.join(verdicts)}"
        if replicate_flag.lower() == "true":
            replicate_traps_to_receiver_async(armed_list, source_tag="TELEGRAM_DASHBOARD")
    else:
        LAST_DEPLOY_BANNER = f"🛡️ 0 Scenarios Passed Gate: {' ; '.join(verdicts)}"

    return RedirectResponse(url=f"/?token={token}", status_code=303)


@app.post("/api/replicate_traps")
async def api_replicate_traps(request: Request):
    global LAST_DEPLOY_BANNER
    st = load_bot_state()
    if "RECEIVER" not in str(st.get("node_role", "")).upper():
        return {"status": "ignored", "reason": "Node is not configured as RECEIVER_SLAVE"}

    exec_mode = str(st.get("receiver_execution_mode", "REPLICATE_TRAPS")).upper()
    if exec_mode != "REPLICATE_TRAPS":
        return {"status": f"skipped_{exec_mode.lower()}", "armed_count": 0}

    data = await request.json()
    token = str(data.get("secret_token", "")).strip()
    if token not in VALID_TOKENS:
        raise HTTPException(status_code=401, detail="Invalid secret_token")

    incoming_traps = data.get("traps", [])
    source_tag = str(data.get("source_tag", "AUTO_SWARM")).upper()
    sender_contract_size = float(data.get("sender_contract_size", 0.0))

    symbol = resolve_active_symbol()
    poc, vwap = get_intraday_poc_and_vwap(symbol)
    base_risk = float(st.get("risk_pct", 2.0))
    sizing_mode = str(st.get("receiver_sizing_mode", "DYNAMIC_RISK_PCT")).upper()

    initialize_isolated_mt5()
    open_pos_magics = {int(p.magic) for p in (mt5.positions_get() or []) if int(p.magic) > 0}
    seen_rep_keys = set()
    armed_receiver_traps = []
    for idx, t in enumerate(incoming_traps):
        inc_magic = int(t.get("magic", 0) or 0)
        rep_key = (
            inc_magic,
            str(t.get("scenario_name", t.get("name", ""))).strip(),
            str(t.get("order_type", "")).upper().strip(),
            round(float(t.get("raw_entry", t.get("entry_price", 0.0)) or 0.0), 1)
        )
        if (inc_magic > 0 and inc_magic in open_pos_magics) or (rep_key in seen_rep_keys):
            log_warning(f"[RECEIVER DEDUP] Skipped duplicate/active trap Magic #{inc_magic} ({rep_key[1]})")
            continue
        seen_rep_keys.add(rep_key)
        sender_lot = float(t.get("lot_size", 0.01))
        lot_ov = sender_lot if sizing_mode == "LOT_MULTIPLIER" else 0.0

        sc_input = {
            "name": t.get("scenario_name", t.get("name", f"Replicated_{idx+1}")),
            "order_type": t.get("order_type", "BUY_LIMIT"),
            "entry_price": t.get("raw_entry", t.get("entry_price", 0.0)),
            "stop_loss": t.get("raw_sl", t.get("stop_loss", 0.0)),
            "take_profit_1": t.get("take_profit_1", t.get("take_profit", 0.0)),
            "take_profit_2": t.get("take_profit_2", t.get("take_profit_1", 0.0)),
            "confidence_score": t.get("confidence_score", 75),
            "sender_lot": sender_lot,
            "execution_conditions": t.get("execution_conditions", []),
            "invalidation_conditions": t.get("invalidation_conditions", []),
            "magic": int(t.get("magic", 0) or 0),
            "source": f"REPLICATED_{source_tag}",
            "created_at_mt5_bar_ts": t.get("created_at_mt5_bar_ts", get_last_closed_m15_bar_ts(symbol))
        }
        ok, local_trap, msg, rr = enforce_local_poc_vwap_and_rr_gate(
            symbol=symbol,
            sc_key=t.get("scenario_key", f"rep_{idx+1}"),
            sc=sc_input,
            poc=poc,
            vwap=vwap,
            risk_pct=base_risk,
            lot_override=lot_ov,
            sender_contract_size=sender_contract_size,
            is_replicated=True
        )
        if not ok:
            log_warning(f"⚠️ [RECEIVER REPLICATION GATE REJECTED] {sc_input['name']}: {msg}")
        else:
            local_trap["magic"] = int(t.get("magic", generate_batch_magic(77 if "AUTO" in source_tag else 13)))
            local_trap["source"] = f"REPLICATED_{source_tag}"
            armed_receiver_traps.append(local_trap)
            log_info(
                f"✅ [RECEIVER REPLICATED TRAP ARMED] {local_trap['scenario_name']} ({local_trap['order_type']}) "
                f"@ ${local_trap['entry_price']} | Lot: {local_trap['lot_size']}"
            )

    target_file = AUTO_TRAPS_FILE if "AUTO" in source_tag else VIRTUAL_TRAPS_FILE
    if armed_receiver_traps:
        atomic_write_json(target_file, armed_receiver_traps)
        LAST_DEPLOY_BANNER = f"📡 Replicated {len(armed_receiver_traps)} Trap(s) from Master ({source_tag})"
        send_telegram_alert(
            f"📡 REPLICATED {len(armed_receiver_traps)} TRAP(S) FROM MASTER ({source_tag})\n"
            f"• Mode: {exec_mode} | Scaling: {sizing_mode}\n"
            + "\n".join(
                f"  - {x['scenario_name']} ({x['order_type']}) @ ${x['entry_price']} | SL:${x['stop_loss']} | TP:${x['chosen_tp']} | Lot:{x['lot_size']}"
                for x in armed_receiver_traps
            )
        )
    return {"status": "replicated", "armed_count": len(armed_receiver_traps)}


@app.post("/api/copy_deal")
async def api_copy_deal(request: Request):
    global LAST_DEPLOY_BANNER
    st = load_bot_state()
    if "RECEIVER" not in str(st.get("node_role", "")).upper():
        return {"status": "ignored"}

    exec_mode = str(st.get("receiver_execution_mode", "REPLICATE_TRAPS")).upper()
    if exec_mode != "INSTANT_DEAL_COPY" or st.get("kill_switch", False):
        return {"status": "skipped", "reason": f"Receiver mode is {exec_mode}"}

    data = await request.json()
    if str(data.get("secret_token", "")).strip() not in VALID_TOKENS:
        raise HTTPException(status_code=401, detail="Invalid secret_token")

    symbol = resolve_active_symbol()
    ot = str(data.get("order_type", "BUY")).upper()
    is_buy = "BUY" in ot
    fill_price = float(data.get("fill_price", 0.0))
    master_sl = float(data.get("stop_loss", 0.0) or 0.0)
    raw_sl = float(data.get("raw_sl", master_sl) or master_sl)
    tp = float(data.get("take_profit", 0.0))
    sender_lot = float(data.get("sender_lot", 0.01))
    sender_contract_size = float(data.get("sender_contract_size", 0.0))
    magic = int(data.get("magic", 7700001))
    conf = int(data.get("confidence_score", 75))
    scen_name = str(data.get("scenario_name", "Instant_Deal_Copy"))

    initialize_isolated_mt5()
    open_pos_magics = {int(p.magic) for p in (mt5.positions_get() or []) if int(p.magic) > 0}
    if magic > 0 and (magic in open_pos_magics or magic in EXECUTED_COPY_MAGICS):
        log_warning(f"[RECEIVER COPY DEDUP] Skipped already-open/executed Magic #{magic} ({scen_name})")
        return {"status": "skipped", "detail": f"Duplicate Magic #{magic}"}

    sizing_mode = str(st.get("receiver_sizing_mode", "DYNAMIC_RISK_PCT")).upper()
    base_risk = float(st.get("risk_pct", 2.0))
    lot_ov = sender_lot if sizing_mode == "LOT_MULTIPLIER" else 0.0

    _is_auto_copy = (
        (7700000 <= magic <= 7799999)
        or ("AUTO" in str(data.get("source_tag", "")).upper())
        or str(scen_name).upper().startswith("AUTO_")
    )
    sizing = calculate_dynamic_position_size(
        symbol=symbol, entry_price=fill_price, raw_sl=raw_sl, is_buy=is_buy,
        risk_pct=base_risk, confidence_score=conf, lot_override=lot_ov,
        sender_contract_size=sender_contract_size,
        is_auto_swarm=_is_auto_copy
    )

    final_sl = sizing["buffered_sl"]
    if master_sl > 0 and fill_price > 0:
        if (is_buy and master_sl < fill_price) or ((not is_buy) and master_sl > fill_price):
            final_sl = round(master_sl, 2)

    ok, msg = dispatch_scenario_order(
        symbol=symbol, order_type_str="BUY" if is_buy else "SELL",
        entry=fill_price, sl=final_sl, tp=tp,
        lot=sizing["lot_size"], magic=magic, scenario_name=f"COPY_{scen_name}",
        confidence=conf, risk_pct=sizing["effective_risk_pct"],
        source_label="INSTANT_DEAL_COPY"
    )
    LAST_DEPLOY_BANNER = f"⚡ Instant Deal Copy ({scen_name}): {msg} (Lot: {sizing['lot_size']})"
    if ok and magic > 0:
        EXECUTED_COPY_MAGICS.add(magic)
    return {"status": "executed" if ok else "failed", "detail": msg}


@app.get("/", response_class=HTMLResponse)
def render_command_center(token: str = ""):
    verify_token(token)
    st = load_bot_state()
    live = get_consolidated_telemetry_and_tables(token)
    vault_data = get_latest_vault_debate()
    html = render_full_dashboard_html(st=st, live=live, vault_data=vault_data, banner=LAST_DEPLOY_BANNER, token=token)
    return HTMLResponse(content=html)


if __name__ == "__main__":
    initialize_isolated_mt5()
    st = load_bot_state()
    role = str(st.get("node_role", "SENDER_MASTER")).upper()
    default_port = 8013 if "RECEIVER" in role else 8022
    port = int(os.getenv("PORT", default_port))
    log_success(f"🌐 Sniper Modular Command Center v10.5 Starting on Port {port} | Role: {role}")
    uvicorn.run(app, host="0.0.0.0", port=port)