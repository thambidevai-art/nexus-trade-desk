import os
import csv
import time
import json
import datetime
import MetaTrader5 as mt5
from risk_manager import (
    initialize_isolated_mt5,
    load_bot_state,
    save_bot_state,
    resolve_active_symbol,
    get_intraday_poc_and_vwap,
    get_m15_atr,
    calculate_resulting_equity,
    compute_adaptive_sl_pad,
    get_usd_per_dollar_move_per_lot,
    ADDITIONAL_SL_BUFFER_USD,
    enforce_manual_30pct_loss_cap
)
from execution import (
    VIRTUAL_TRAPS_FILE,
    AUTO_TRAPS_FILE,
    LIVE_POSITIONS_CACHE_FILE,
    MAX_SPREAD_POINTS_DEFAULT,
    atomic_write_json,
    are_all_conditions_met,
    is_invalidation_met,
    check_trap_invalidation,
    check_channel_position_limits,
    get_namespace_directional_counts,
    get_intermarket_snapshot,
    dispatch_scenario_order,
    replicate_deal_to_receiver_async,
    enforce_isolated_oco,
    cleanup_expired_or_all_mt5_pending_orders,
    sync_mt5_terminal_state,
    send_telegram_alert
)
from bookkeeper import log_ledger_entry, link_closed_trade_to_vault
from logger import log_info, log_success, log_warning, log_error

CALENDAR_CACHE_FILE = "ff_calendar_cache.json"

SEEN_OPEN_POSITIONS = set()
SEEN_CLOSED_DEALS = set()
LAST_CB_ALERT_KEY = ""


def is_kill_switch_active() -> bool:
    st = load_bot_state()
    return bool(st.get("kill_switch", False))


def _v106_classify_cb_deal_outcome(deal, st: dict) -> str:
    """BE-scratch-immune classifier: [-0.20R, +0.25R] floored at [-$0.35, +$0.50] = SCRATCH."""
    net = float(deal.profit) + float(deal.swap) + float(deal.commission)
    acc = mt5.account_info()
    bal = float(acc.balance) if acc else 100.0
    risk_pct = float(st.get("auto_swarm_risk_pct", st.get("risk_pct", 2.0)))
    one_r = max(1.0, bal * (risk_pct / 100.0))
    neg_band = -max(0.35, 0.20 * one_r)
    pos_band = max(0.50, 0.25 * one_r)
    if neg_band <= net <= pos_band:
        return "SCRATCH"
    return "WIN" if net > pos_band else "LOSS"


def _v106_is_77_entry_blackout() -> tuple[bool, str]:
    """77XXXXX-only blackout: 19:45-11:00 GST, USD Bank Holidays, 17:00 GST US Half-Days, +/-30m High/Med USD news."""
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_gst = now_utc + datetime.timedelta(hours=4)
    if now_gst.hour > 19 or (now_gst.hour == 19 and now_gst.minute >= 45) or now_gst.hour < 11:
        return True, f"77XXXXX Session Blackout ({now_gst.strftime('%H:%M GST')})"

    if os.path.exists(CALENDAR_CACHE_FILE):
        try:
            with open(CALENDAR_CACHE_FILE, "r", encoding="utf-8") as f:
                events = json.load(f)
            today_str = now_gst.strftime("%Y-%m-%d")
            yest_str = (now_gst - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
            yest_usd_holiday = False
            for ev in events:
                if ev.get("country") != "USD":
                    continue
                impact = str(ev.get("impact", "")).strip()
                title = str(ev.get("title", "")).strip()
                dt = datetime.datetime.fromisoformat(ev.get("date"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                ev_gst = dt + datetime.timedelta(hours=4)
                ev_date = ev_gst.strftime("%Y-%m-%d")
                is_hol = (impact.lower() == "holiday") or ("bank holiday" in title.lower())
                if is_hol and ev_date == today_str:
                    return True, f"USD Bank Holiday ({title})"
                if is_hol and ev_date == yest_str:
                    yest_usd_holiday = True
                if impact in ("High", "Medium"):
                    diff_mins = (dt - now_utc).total_seconds() / 60.0
                    if -30.0 <= diff_mins <= 30.0:
                        return True, f"USD {impact} News +/-30m ({title})"
            if now_gst.weekday() == 4 and yest_usd_holiday and now_gst.hour >= 17:
                return True, "US Half-Day Cutoff (>= 17:00 GST)"
        except Exception:
            pass
    return False, "OK"


def is_in_tier1_no_trade_zone() -> bool:
    if not os.path.exists(CALENDAR_CACHE_FILE):
        return False
    try:
        with open(CALENDAR_CACHE_FILE, "r", encoding="utf-8") as f:
            events = json.load(f)
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        for ev in events:
            if ev.get("country") == "USD" and ev.get("impact") == "High":
                dt = datetime.datetime.fromisoformat(ev.get("date"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                diff_mins = (dt - now_utc).total_seconds() / 60.0
                if -30.0 <= diff_mins <= 60.0:
                    return True
    except Exception:
        pass
    return False


def enforce_friday_weekend_liquidation(symbol: str):
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    if now_utc.weekday() == 4 and now_utc.hour >= 21:
        initialize_isolated_mt5()
        positions = mt5.positions_get()
        for p in (positions or []):
            if int(p.magic) > 0:
                is_buy = (p.type == mt5.POSITION_TYPE_BUY)
                tick = mt5.symbol_info_tick(p.symbol)
                if tick:
                    for fill_mode in [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]:
                        req = {
                            "action": mt5.TRADE_ACTION_DEAL,
                            "symbol": p.symbol,
                            "volume": p.volume,
                            "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
                            "position": p.ticket,
                            "price": tick.bid if is_buy else tick.ask,
                            "deviation": 25,
                            "magic": p.magic,
                            "comment": "Friday Weekend Close",
                            "type_time": mt5.ORDER_TIME_GTC,
                            "type_filling": fill_mode
                        }
                        res = mt5.order_send(req)
                        if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                            send_telegram_alert(f"🛑 [FRIDAY LIQUIDATION] Closed Ticket #{p.ticket} before weekend close.")
                            break
        cleanup_expired_or_all_mt5_pending_orders(symbol, force_all=True)
        atomic_write_json(VIRTUAL_TRAPS_FILE, [])
        atomic_write_json(AUTO_TRAPS_FILE, [])


def audit_and_armor_manual_mt5_positions(symbol: str):
    """
    v10.4 Institutional Manual Auto-Armor:
    1. Enforces minimum 0.85x M15_ATR ($5.00 min) SL breathing room so manual entries near Daily_POC
       are never choked out by a $1.50-$2.80 stop.
    2. Automatically injects a 1.8R Take-Profit if tp == 0.0 so the MQL5 4-Stage Profit Ratchet
       (50% -> +25%, 75% -> +50%, 90% -> 50% partial close + Free-Runner) works automatically on manual clicks!
    """
    global SEEN_OPEN_POSITIONS
    initialize_isolated_mt5()
    positions = mt5.positions_get()
    if not SEEN_OPEN_POSITIONS and positions:
        for p in positions:
            if int(p.magic) != 0 or (float(p.sl) > 0 and float(p.tp) > 0):
                SEEN_OPEN_POSITIONS.add(int(p.ticket))

    st = load_bot_state()
    cap_pct = float(st.get("manual_max_loss_pct", 30.0))
    acc = mt5.account_info()
    base_cap_eq = float(acc.balance) if acc else 100.0
    max_risk_usd = base_cap_eq * (cap_pct / 100.0)

    for p in (positions or []):
        ticket = int(p.ticket)
        if ticket in SEEN_OPEN_POSITIONS:
            continue
        SEEN_OPEN_POSITIONS.add(ticket)

        if int(p.magic) == 0:
            is_buy = (p.type == mt5.POSITION_TYPE_BUY)
            ot_str = "BUY" if is_buy else "SELL"
            sl_val = float(p.sl)
            tp_val = float(p.tp)
            modified = False

            s_info = mt5.symbol_info(p.symbol)
            digits = s_info.digits if s_info else 2
            poc, _ = get_intraday_poc_and_vwap(p.symbol)
            rates = mt5.copy_rates_from_pos(p.symbol, mt5.TIMEFRAME_M15, 0, 16)
            pad, live_spread, m15_atr = compute_adaptive_sl_pad(p.symbol, ADDITIONAL_SL_BUFFER_USD)
            min_breath = max(5.00, round(0.85 * m15_atr, 2))

            contract_sz = get_usd_per_dollar_move_per_lot(p.symbol)
            denom = float(p.volume) * contract_sz
            max_cap_dist = (max_risk_usd / denom) if denom > 0 else 15.0

            if sl_val <= 0:
                if rates is not None and len(rates) > 0:
                    if is_buy:
                        day_low = min(float(r["low"]) for r in rates)
                        valid_cands = [lvl for lvl in [poc, day_low] if 0 < lvl <= (p.price_open - min_breath)]
                        raw_sl = max(valid_cands) if valid_cands else (p.price_open - max(min_breath, round(1.10 * m15_atr, 2)))
                        sl_val = round(raw_sl - (2.0 * live_spread), digits)
                        if (p.price_open - sl_val) > max_cap_dist:
                            sl_val = round(p.price_open - max_cap_dist, digits)
                    else:
                        day_high = max(float(r["high"]) for r in rates)
                        valid_cands = [lvl for lvl in [poc, day_high] if lvl >= (p.price_open + min_breath)]
                        raw_sl = min(valid_cands) if valid_cands else (p.price_open + max(min_breath, round(1.10 * m15_atr, 2)))
                        sl_val = round(raw_sl + (2.0 * live_spread), digits)
                        if (sl_val - p.price_open) > max_cap_dist:
                            sl_val = round(p.price_open + max_cap_dist, digits)
                else:
                    fallback_d = min(max(min_breath, 6.50), max_cap_dist)
                    sl_val = round(p.price_open - fallback_d, digits) if is_buy else round(p.price_open + fallback_d, digits)
                modified = True

            if tp_val <= 0 and sl_val > 0:
                risk_dist = abs(float(p.price_open) - sl_val)
                tp_dist = max(round(risk_dist * 1.80, 2), round(1.50 * m15_atr, 2))
                tp_val = round(float(p.price_open) + tp_dist, digits) if is_buy else round(float(p.price_open) - tp_dist, digits)
                modified = True

            if modified:
                mt5.order_send({
                    "action": mt5.TRADE_ACTION_SLTP,
                    "position": p.ticket,
                    "symbol": p.symbol,
                    "sl": sl_val,
                    "tp": tp_val
                })
                log_info(
                    f"🛡️ [MANUAL AUTO-ARMOR v10.4] Ticket #{p.ticket}: SL=${sl_val} | "
                    f"Ratchet TP=${tp_val} (Min Breath=${min_breath})"
                )

            log_ledger_entry(
                source="MANUAL_MT5",
                event_type="ORDER_EXECUTED",
                scenario_name=f"Manual_Position_#{p.ticket}",
                symbol=p.symbol,
                order_type=ot_str,
                entry=float(p.price_open),
                sl=sl_val,
                tp=tp_val,
                lot_size=float(p.volume),
                confidence=100,
                risk_pct=0.0,
                rr_ratio=round(abs(tp_val - p.price_open) / abs(p.price_open - sl_val), 2) if abs(p.price_open - sl_val) > 0 else 0.0,
                reason="Direct Manual Trade opened on MT5 Terminal",
                magic=0,
                trigger_reason="MANUAL_MT5_CLICK"
            )
            send_telegram_alert(
                f"🖐️ MANUAL POSITION ARMORED (#{p.ticket})\n"
                f"• {p.symbol} {ot_str} {p.volume} lots @ ${round(p.price_open, 2)}\n"
                f"• SL: ${round(sl_val, 2)} | 4-Stage Ratchet TP: ${round(tp_val, 2)}"
            )

            if "RECEIVER" not in str(st.get("node_role", "")).upper():
                replicate_deal_to_receiver_async(
                    symbol=p.symbol,
                    order_type_str=ot_str,
                    fill_price=float(p.price_open),
                    sl=sl_val,
                    tp=tp_val,
                    raw_sl=sl_val,
                    sender_lot=float(p.volume),
                    magic=0,
                    scenario_name=f"Manual_#{p.ticket}",
                    confidence=100,
                    risk_pct=float(st.get("risk_pct", 2.0)),
                    source_label="MANUAL_MT5"
                )


def resolve_deal_parent_magic(deal) -> int:
    """Traces an outbound deal with magic == 0 (e.g. MQL5 Stage 3 partial close) back to its parent position magic."""
    m = int(deal.magic)
    if m > 0:
        return m
    pos_id = int(getattr(deal, "position_id", 0) or 0)
    if pos_id <= 0:
        return 0
    try:
        pos_deals = mt5.history_deals_get(position=pos_id)
        for pd_item in (pos_deals or []):
            pm = int(pd_item.magic)
            if pm > 0:
                return pm
    except Exception:
        pass
    return 0


def monitor_closed_deals_and_circuit_breaker(symbol: str):
    global SEEN_CLOSED_DEALS, LAST_CB_ALERT_KEY
    initialize_isolated_mt5()
    now_utc = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
    deals = mt5.history_deals_get(now_utc - datetime.timedelta(days=2), now_utc)
    if not deals:
        return

    out_deals = [d for d in deals if d.entry == mt5.DEAL_ENTRY_OUT]
    st = load_bot_state()
    last_saved_ticket = int(st.get("last_processed_deal_ticket", 0))

    if not SEEN_CLOSED_DEALS:
        if last_saved_ticket > 0:
            for d in out_deals:
                if int(d.ticket) <= last_saved_ticket:
                    SEEN_CLOSED_DEALS.add(int(d.ticket))
            if not SEEN_CLOSED_DEALS:
                SEEN_CLOSED_DEALS.add(last_saved_ticket)
        else:
            for d in out_deals:
                SEEN_CLOSED_DEALS.add(int(d.ticket))
            if out_deals:
                newest_init = max(int(d.ticket) for d in out_deals)
                st["last_processed_deal_ticket"] = newest_init
                save_bot_state(st)

    scope = str(st.get("circuit_breaker_scope", "AUTO_ONLY_77XX")).upper()
    state_updated = False

    for d in out_deals:
        d_ticket = int(d.ticket)
        if d_ticket in SEEN_CLOSED_DEALS or d_ticket <= last_saved_ticket:
            SEEN_CLOSED_DEALS.add(d_ticket)
            continue
        SEEN_CLOSED_DEALS.add(d_ticket)
        if d_ticket > last_saved_ticket:
            last_saved_ticket = d_ticket
            st["last_processed_deal_ticket"] = last_saved_ticket
            state_updated = True

        net_pnl = round(float(d.profit) + float(d.swap) + float(d.commission), 2)
        magic = resolve_deal_parent_magic(d)
        src = (
            "AUTO_SWARM" if (7700000 <= magic <= 7799999)
            else ("TELEGRAM_DASHBOARD" if (1300000 <= magic <= 1399999) else "MANUAL_MT5")
        )
        dir_str = "CLOSE_LONG" if d.type == mt5.DEAL_TYPE_SELL else "CLOSE_SHORT"
        win_tag = "WIN" if net_pnl >= 0 else "LOSS"

        log_ledger_entry(
            source=src,
            event_type="TRADE_CLOSED",
            scenario_name=f"Closed_{dir_str}_#{d.position_id}",
            symbol=d.symbol,
            order_type=dir_str,
            entry=float(d.price),
            lot_size=float(d.volume),
            realized_pnl_usd=net_pnl,
            reason=f"{win_tag} (${net_pnl}) @ ${round(float(d.price), 2)}",
            magic=magic,
            trigger_reason="MT5_DEAL_OUT"
        )

        try:
            link_closed_trade_to_vault(magic=magic, ticket=int(d.position_id), realized_pnl=net_pnl, exit_price=float(d.price))
        except Exception:
            pass

        send_telegram_alert(
            f"💰 POSITION CLOSED — {win_tag} ({src})\n"
            f"• Ticket: #{d.position_id} (Magic #{magic})\n"
            f"• Exit Price: ${round(float(d.price), 2)} | Volume: {d.volume}\n"
            f"• Net Realized PnL: ${net_pnl}"
        )

    if state_updated:
        save_bot_state(st)

    now_gst = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=4)
    today_date = now_gst.date()
    reset_ts = float(st.get("circuit_reset_ts", 0.0))

    today_deals = []
    for d in out_deals:
        if reset_ts > 0 and float(d.time) <= reset_ts:
            continue
        dt_gst = datetime.datetime.fromtimestamp(int(d.time), datetime.timezone.utc) + datetime.timedelta(hours=4)
        if dt_gst.date() == today_date:
            eff_magic = resolve_deal_parent_magic(d)
            # Manual Magic 0 trades never trip the AI Swarm / Playbook Circuit Breaker
            if eff_magic == 0:
                continue
            if scope == "AUTO_ONLY_77XX" and not (7700000 <= eff_magic <= 7799999):
                continue
            today_deals.append(d)

    if today_deals:
        consec_losses = 0
        total_losses = 0
        for d in today_deals:
            outcome = _v106_classify_cb_deal_outcome(d, st)
            if outcome == "LOSS":
                consec_losses += 1
                total_losses += 1
            elif outcome == "WIN":
                consec_losses = 0

        max_consec = int(st.get("max_consecutive_losses", 3))
        max_daily = int(st.get("max_daily_losses", 5))
        newest_deal_ticket = int(today_deals[-1].ticket)
        alert_key = f"{today_date}_{newest_deal_ticket}_{consec_losses}_{total_losses}"

        if (consec_losses >= max_consec or total_losses >= max_daily) and not st.get("kill_switch"):
            st["kill_switch"] = True
            save_bot_state(st)
            atomic_write_json(VIRTUAL_TRAPS_FILE, [])
            atomic_write_json(AUTO_TRAPS_FILE, [])
            if LAST_CB_ALERT_KEY != alert_key:
                LAST_CB_ALERT_KEY = alert_key
                send_telegram_alert(
                    f"🚨 DAILY CIRCUIT BREAKER TRIGGERED ({scope})\n"
                    f"• Consecutive Losses: {consec_losses}/{max_consec} | Daily Losses: {total_losses}/{max_daily}\n"
                    f"• Kill Switch engaged and pending traps purged."
                )


def process_trap_file(symbol: str, filepath: str, default_source: str = "TELEGRAM_DASHBOARD"):
    if is_kill_switch_active() or is_in_tier1_no_trade_zone() or not os.path.exists(filepath):
        return
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            traps = json.load(f)
    except Exception:
        return
    if not traps or not isinstance(traps, list):
        return

    remaining = []
    changed = False
    fired_magic = None
    now = time.time()

    for trap in traps:
        magic = int(trap.get("magic", 0))
        if fired_magic is not None and magic == fired_magic:
            changed = True
            continue

        name = trap.get("scenario_name", trap.get("name", "Sniper_Trap"))
        ot = trap.get("order_type", "BUY_LIMIT")
        is_sell = "SELL" in str(ot).upper()
        is_buy = not is_sell
        entry = float(trap.get("entry_price", 0.0))
        sl = float(trap.get("stop_loss", 0.0))
        raw_sl = float(trap.get("raw_sl", sl))
        tp = float(trap.get("chosen_tp", trap.get("take_profit", trap.get("take_profit_1", 0.0))))
        lot = float(trap.get("lot_size", 0.01))
        conf = int(trap.get("confidence_score", 75))
        risk = float(trap.get("effective_risk_pct", 2.0))
        rr = float(trap.get("rr_ratio", 0.0))
        max_sprd = float(trap.get("max_spread_pts", MAX_SPREAD_POINTS_DEFAULT))
        src = trap.get("source", default_source)

        if (now - float(trap.get("created_at", now))) > 21600:
            log_warning(f"🚨 [{name}] Purged Trap ({filepath}): 6-Hour TTL Expired.")
            log_ledger_entry(
                source=src, event_type="TRAP_INVALIDATED", scenario_name=name, symbol=symbol,
                order_type=ot, entry=entry, sl=sl, tp=tp, lot_size=lot, confidence=conf,
                risk_pct=risk, rr_ratio=rr, reason="6-Hour TTL Expired", magic=magic
            )
            changed = True
            continue

        invalidated, reason = check_trap_invalidation(symbol, trap)
        if invalidated:
            log_warning(f"🚨 [{name}] Purged Trap ({filepath}): {reason}")
            log_ledger_entry(
                source=src, event_type="TRAP_INVALIDATED", scenario_name=name, symbol=symbol,
                order_type=ot, entry=entry, sl=sl, tp=tp, lot_size=lot, confidence=conf,
                risk_pct=risk, rr_ratio=rr, reason=reason, magic=magic
            )
            changed = True
            continue

        inv_conds = trap.get("invalidation_conditions", [])
        if is_invalidation_met(symbol, inv_conds, is_sell, trap):
            log_warning(f"🚨 [{name}] Invalidation Condition Met ({filepath})! Purging trap.")
            log_ledger_entry(
                source=src, event_type="TRAP_INVALIDATED", scenario_name=name, symbol=symbol,
                order_type=ot, entry=entry, sl=sl, tp=tp, lot_size=lot, confidence=conf,
                risk_pct=risk, rr_ratio=rr, reason="JSON Invalidation Condition Met", magic=magic
            )
            changed = True
            continue

        exec_conds = trap.get("execution_conditions", [])
        if are_all_conditions_met(symbol, exec_conds, is_sell, trap):
            if 7700000 <= magic <= 7799999:
                blk, blk_rsn = _v106_is_77_entry_blackout()
                if blk:
                    remaining.append(trap)
                    continue
            limits_ok, _ = check_channel_position_limits(symbol, magic, is_buy)
            if not limits_ok:
                remaining.append(trap)
                continue

            log_info(f"⚡ [{name}] All Conditions & $2.00 Proximity Met ({filepath})! Dispatching to MT5...")
            ok, msg = dispatch_scenario_order(
                symbol=symbol, order_type_str=ot, entry=entry, sl=sl, tp=tp,
                lot=lot, magic=magic, max_spread_pts=max_sprd,
                scenario_name=name, confidence=conf, risk_pct=risk,
                source_label=src, raw_sl=raw_sl
            )
            changed = True
            if ok:
                fired_magic = magic
                remaining = [t for t in remaining if int(t.get("magic", 0)) != magic]
                break
            else:
                log_error(f"❌ [{name}] Order execution failed: {msg}")
        else:
            remaining.append(trap)

    if changed:
        atomic_write_json(filepath, remaining)


def prune_closed_trailing_overrides(open_tickets: set):
    """Automatically prunes closed ticket IDs from trailing_overrides.csv so the EA HUD stays clean."""
    t_info = mt5.terminal_info()
    if not t_info:
        return
    override_file = os.path.join(t_info.data_path, "MQL5", "Files", "trailing_overrides.csv")
    if not os.path.exists(override_file):
        return
    try:
        kept_rows = []
        changed = False
        with open(override_file, "r", encoding="utf-8", errors="ignore") as f:
            for row in csv.reader(f):
                if len(row) >= 3 and row[0].strip().isdigit():
                    t_id = int(row[0].strip())
                    if t_id in open_tickets:
                        kept_rows.append(row)
                    else:
                        changed = True
        if changed:
            tmp = f"{override_file}.tmp"
            with open(tmp, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                for r in kept_rows:
                    writer.writerow(r)
            os.replace(tmp, override_file)
    except Exception:
        pass


def read_mql5_ratchet_and_override_states() -> tuple[dict, dict]:
    ratchet_map = {}
    override_map = {}
    t_info = mt5.terminal_info()
    if not t_info:
        return ratchet_map, override_map

    files_dir = os.path.join(t_info.data_path, "MQL5", "Files")
    ratchet_file = os.path.join(files_dir, "ratchet_state.csv")
    override_file = os.path.join(files_dir, "trailing_overrides.csv")

    if os.path.exists(ratchet_file):
        try:
            with open(ratchet_file, "r", encoding="utf-8", errors="ignore") as f:
                for row in csv.reader(f):
                    if len(row) >= 3 and row[0].strip().isdigit():
                        ratchet_map[int(row[0].strip())] = {
                            "stage_code": int(row[1].strip()) if row[1].strip().lstrip("-").isdigit() else 0,
                            "status_text": row[2].strip()
                        }
        except Exception:
            pass

    if os.path.exists(override_file):
        try:
            with open(override_file, "r", encoding="utf-8", errors="ignore") as f:
                for row in csv.reader(f):
                    if len(row) >= 3 and row[0].strip().isdigit():
                        override_map[int(row[0].strip())] = {
                            "mode": row[1].strip().upper(),
                            "value": float(row[2].strip())
                        }
        except Exception:
            pass

    return ratchet_map, override_map


def update_live_positions_cache(symbol: str):
    initialize_isolated_mt5()
    acc = mt5.account_info()
    info = mt5.symbol_info(symbol)
    poc, vwap = get_intraday_poc_and_vwap(symbol)
    m15_atr = get_m15_atr(symbol, 14)
    safe_eq = calculate_resulting_equity(symbol)

    positions = mt5.positions_get()
    open_ticket_set = {int(p.ticket) for p in (positions or [])}
    prune_closed_trailing_overrides(open_ticket_set)

    ratchet_map, override_map = read_mql5_ratchet_and_override_states()
    pos_list = []
    manual_count = 0

    for p in (positions or []):
        t_id = int(p.ticket)
        magic = int(p.magic)
        if magic == 0:
            manual_count += 1

        is_buy = (p.type == mt5.POSITION_TYPE_BUY)
        open_p = float(p.price_open)
        cur_p = float(p.price_current)
        tp_p = float(p.tp)
        sl_p = float(p.sl)

        progress_pct = 0.0
        if tp_p > 0 and abs(tp_p - open_p) > 0.05:
            prof_dist = (cur_p - open_p) if is_buy else (open_p - cur_p)
            progress_pct = round((prof_dist / abs(tp_p - open_p)) * 100.0, 1)

        r_state = ratchet_map.get(t_id, {})
        ov_state = override_map.get(t_id)

        if ov_state:
            trail_dist = round(m15_atr * ov_state["value"], 2) if ov_state["mode"] == "ATR" else round(ov_state["value"] * 0.10, 2)
            status_label = f"🔥 Trail Override: {ov_state['mode']} {ov_state['value']} (${trail_dist})"
        elif (
            r_state.get("status_text")
            and int(r_state.get("stage_code", 0)) != 9
            and "override trail" not in str(r_state.get("status_text", "")).lower()
        ):
            status_label = r_state["status_text"]
        else:
            if progress_pct >= 90:
                status_label = "🚀 Stage 4: Free-Runner (+75% Floor)"
            elif progress_pct >= 75:
                status_label = "🔒 Stage 2: +50% Locked (75% Hit)"
            elif progress_pct >= 50:
                status_label = "🔒 Stage 1: +25% Locked (50% Hit)"
            else:
                status_label = "⏳ Stage 0: Initial Armor"

        pos_list.append({
            "ticket": t_id,
            "symbol": p.symbol,
            "type": "BUY" if is_buy else "SELL",
            "volume": float(p.volume),
            "price_open": round(open_p, 2),
            "price_current": round(cur_p, 2),
            "sl": round(sl_p, 2),
            "tp": round(tp_p, 2),
            "profit": round(float(p.profit), 2),
            "magic": magic,
            "comment": p.comment,
            "progress_pct": progress_pct,
            "status_text": status_label,
            "override": ov_state
        })

    auto_b, auto_s, auto_tot = get_namespace_directional_counts(symbol, 77)
    dash_b, dash_s, dash_tot = get_namespace_directional_counts(symbol, 13)
    ndx_snap = get_intermarket_snapshot("NDX")
    vix_snap = get_intermarket_snapshot("VIX")

    cache = {
        "version": "v10.4",
        "updated_at": time.time(),
        "symbol": symbol,
        "spot": round((info.bid + info.ask) / 2.0, 2) if info else 0.0,
        "spread_pts": round((info.ask - info.bid) * 100.0, 1) if info else 0.0,
        "poc": poc,
        "vwap": vwap,
        "m15_atr": m15_atr,
        "balance": round(float(acc.balance), 2) if acc else 0.0,
        "equity": round(float(acc.equity), 2) if acc else 0.0,
        "safe_equity": safe_eq,
        "ndx_chg_pct": ndx_snap.get("chg_pct", 0.0),
        "vix_price": vix_snap.get("price", 0.0),
        "vix_chg_pct": vix_snap.get("chg_pct", 0.0),
        "channel_counts": {
            "auto_buys": auto_b, "auto_sells": auto_s, "auto_total": auto_tot,
            "dash_buys": dash_b, "dash_sells": dash_s, "dash_total": dash_tot,
            "manual_total": manual_count
        },
        "positions": pos_list
    }
    atomic_write_json(LIVE_POSITIONS_CACHE_FILE, cache)


def main_loop():
    initialize_isolated_mt5()
    st = load_bot_state()
    role = str(st.get("node_role", "SENDER_MASTER")).upper()
    log_success(f"👁️ Sniper Watcher v10.4 Online | Role: {role} | Terminal: {st.get('terminal_exe_path')}")

    while True:
        try:
            symbol = resolve_active_symbol()
            state = load_bot_state()
            is_receiver = "RECEIVER" in str(state.get("node_role", "")).upper()
            exec_mode = str(state.get("receiver_execution_mode", "REPLICATE_TRAPS")).upper()

            enforce_friday_weekend_liquidation(symbol)
            cleanup_expired_or_all_mt5_pending_orders(symbol, force_all=False, max_age_sec=21600)
            enforce_isolated_oco(symbol)
            audit_and_armor_manual_mt5_positions(symbol)
            enforce_manual_30pct_loss_cap(symbol)
            monitor_closed_deals_and_circuit_breaker(symbol)

            if (not is_receiver) or (exec_mode == "REPLICATE_TRAPS"):
                process_trap_file(symbol, VIRTUAL_TRAPS_FILE, "TELEGRAM_DASHBOARD")

            if is_receiver and exec_mode == "REPLICATE_TRAPS":
                process_trap_file(symbol, AUTO_TRAPS_FILE, "REPLICATED_AUTO_SWARM")

            sync_mt5_terminal_state(symbol)
            update_live_positions_cache(symbol)
        except Exception as e:
            log_error(f"Watcher v10.4 loop error: {e}")

        time.sleep(2)


if __name__ == "__main__":
    main_loop()

