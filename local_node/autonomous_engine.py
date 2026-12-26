import os
import sys
import time
import json
import datetime
import threading
import requests
import MetaTrader5 as mt5
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.executors.pool import ThreadPoolExecutor

from risk_manager import (
    initialize_isolated_mt5,
    load_bot_state,
    save_bot_state,
    resolve_active_symbol,
    get_intraday_poc_and_vwap,
    get_m15_atr,
    CIRCUIT_STATE_FILE
)
from execution import (
    AUTO_TRAPS_FILE,
    MAX_SPREAD_POINTS_DEFAULT,
    WEBHOOK_SECRET_TOKEN,
    atomic_write_json,
    generate_batch_magic,
    is_auto_magic,
    are_all_conditions_met,
    is_invalidation_met,
    check_trap_invalidation,
    get_namespace_directional_counts,
    check_channel_position_limits,
    dispatch_scenario_order,
    enforce_isolated_oco,
    replicate_traps_to_receiver_async,
    send_telegram_alert,
    SEP
)
from telegram_bridge import build_headless_telemetry, CALENDAR_CACHE_FILE
from server import enforce_local_poc_vwap_and_rr_gate
from bookkeeper import log_ledger_entry, log_decision_context
from logger import log_info, log_success, log_warning, log_error

VERSION_TAG = "v10.4"
HTTPS = "https" + "://"
DEFAULT_BRAIN_URL = f"{HTTPS}mt5-sniper-brain-456794560741.me-central1.run.app/analyze_market"
CLOUD_BRAIN_URL = os.getenv("CLOUD_BRAIN_URL", DEFAULT_BRAIN_URL).strip()

SWARM_EXECUTION_LOCK = threading.Lock()
RETRIGGER_COOLDOWN_SECONDS = 90
LAST_RETRIGGER_TS = 0.0
ACTIVE_77_TICKETS_CACHE = set()
SCHEDULED_NEWS_IDS = set()
DEBATE_DEDUP_FILE = "last_swarm_debate_ts.txt"
DEBATE_DEDUP_SECONDS = 1800


def _v106_check_time_and_calendar_block(start_hour: int, start_min: int) -> tuple[bool, str]:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_gst = now_utc + datetime.timedelta(hours=4)
    if now_gst.hour > start_hour or (now_gst.hour == start_hour and now_gst.minute >= start_min) or now_gst.hour < 11:
        return True, f"Session Blackout ({now_gst.strftime('%H:%M GST')})"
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


def get_now_gst() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=4)


def is_weekend_or_pre_monday_8am_gst() -> tuple[bool, str]:
    now_gst = get_now_gst()
    wd = now_gst.weekday()
    if wd == 5:
        return True, "Saturday Weekend Market Closed"
    if wd == 6:
        return True, "Sunday Weekend Market Closed"
    if wd == 0 and now_gst.hour < 8:
        return True, f"Monday Pre-08:00 AM Dubai Gate Active ({now_gst.strftime('%H:%M GST')})"
    return False, "OK"


def is_circuit_breaker_locked() -> tuple[bool, str]:
    st = load_bot_state()
    if st.get("kill_switch", False):
        return True, "Kill Switch is active in bot_state.json"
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


def check_auto_position_closure_instantly(symbol: str) -> bool:
    global ACTIVE_77_TICKETS_CACHE
    initialize_isolated_mt5()
    positions = mt5.positions_get()
    current_77 = {int(p.ticket) for p in (positions or []) if is_auto_magic(p.magic)}

    closed_detected = False
    if ACTIVE_77_TICKETS_CACHE and len(current_77) < len(ACTIVE_77_TICKETS_CACHE):
        closed_detected = True

    ACTIVE_77_TICKETS_CACHE = current_77
    return closed_detected


def trigger_reanalysis_with_cooldown(reason_label: str):
    global LAST_RETRIGGER_TS
    now = time.time()
    if (now - LAST_RETRIGGER_TS) < RETRIGGER_COOLDOWN_SECONDS:
        return
    LAST_RETRIGGER_TS = now
    log_info(f"🔄 [AUTO-SWARM v10.4] Spawning immediate re-analysis ({reason_label})...")
    threading.Thread(target=run_swarm_analysis, args=(reason_label, False), daemon=True).start()


def call_cloud_brain(trigger_reason: str, symbol: str, telemetry: str, spot_price: float) -> dict:
    headers = {
        "Authorization": f"Bearer {WEBHOOK_SECRET_TOKEN}",
        "Content-Type": "application/json"
    }
    payload = {
        "trigger_reason": trigger_reason,
        "symbol": symbol,
        "telemetry": telemetry,
        "spot_price": spot_price
    }
    try:
        log_info(f"🧠 [AUTO-SWARM v10.4] Dispatching telemetry to Cloud Brain ({CLOUD_BRAIN_URL})...")
        r = requests.post(CLOUD_BRAIN_URL, json=payload, headers=headers, timeout=110)
        if r.status_code == 200:
            return r.json()
        log_error(f"Cloud Brain HTTP {r.status_code}: {r.text[:300]}")
    except Exception as e:
        log_error(f"Cloud Brain request exception: {e}")
    return {}


def call_cloud_swarm_with_retry(trigger_reason: str, symbol: str, telemetry: str, spot: float) -> dict:
    res = call_cloud_brain(trigger_reason, symbol, telemetry, spot)
    if res and "playbook" in res:
        return res
    time.sleep(3)
    return call_cloud_brain(trigger_reason, symbol, telemetry, spot)


def run_swarm_analysis(trigger_reason: str = "2H_SCHEDULED_SYNC", dry_run: bool = False):
    if not SWARM_EXECUTION_LOCK.acquire(blocking=False):
        log_info("⏳ [AUTO-SWARM] Analysis already in progress; skipping overlapping trigger.")
        return

    try:
        st = load_bot_state()
        if "RECEIVER" in str(st.get("node_role", "")).upper():
            return

        if not dry_run:
            wk_block, wk_reason = is_weekend_or_pre_monday_8am_gst()
            if wk_block:
                log_info(f"⏸️ [AUTO-SWARM SKIPPED] {wk_reason}")
                return
            cb_block, cb_reason = is_circuit_breaker_locked()
            if cb_block:
                log_warning(f"⏸️ [AUTO-SWARM LOCKED] {cb_reason}")
                return

        if not dry_run and "MANUAL" not in str(trigger_reason).upper():
            db_blk, db_rsn = _v106_check_time_and_calendar_block(20, 0)
            if db_blk:
                log_info(f"[AUTO-SWARM PAUSED] {db_rsn}")
                return
            if os.path.exists(DEBATE_DEDUP_FILE):
                try:
                    with open(DEBATE_DEDUP_FILE, "r", encoding="utf-8") as df:
                        last_ts = float(df.read().strip() or 0.0)
                    if (time.time() - last_ts) < DEBATE_DEDUP_SECONDS:
                        log_info("[AUTO-SWARM DEDUP] Skipping debate (< 30m since last run).")
                        return
                except Exception:
                    pass

        initialize_isolated_mt5()
        symbol = resolve_active_symbol()

        buys, sells, total_77 = get_namespace_directional_counts(symbol, 77)
        if not dry_run and total_77 >= 3:
            log_info(f"⏸️ [AUTO-SWARM] 77XXXXX channel already at max capacity ({total_77}/3 open: {buys}L/{sells}S).")
            return

        info = mt5.symbol_info(symbol)
        spot = round((info.bid + info.ask) / 2.0, 2) if info else 0.0
        poc, vwap = get_intraday_poc_and_vwap(symbol)
        m15_atr = get_m15_atr(symbol, 14)

        force_macro = ("POST_TIER1" in trigger_reason) or ("MANUAL" in trigger_reason)
        telemetry = build_headless_telemetry(trigger_reason, symbol, force_macro_refresh=force_macro)
        try:
            with open(DEBATE_DEDUP_FILE, "w", encoding="utf-8") as df:
                df.write(str(time.time()))
        except Exception:
            pass
        brain_resp = call_cloud_swarm_with_retry(trigger_reason, symbol, telemetry, spot)
        if not brain_resp or "playbook" not in brain_resp:
            return

        playbook = brain_resp["playbook"]
        transcript = brain_resp.get("raw_debate_transcript", [])
        batch_magic = generate_batch_magic(77)

        macro_sum = playbook.get("macro_summary", {})
        m_bias = macro_sum.get("bias", "NEUTRAL")
        m_score = macro_sum.get("macro_score", macro_sum.get("score", 50))
        m_floor = macro_sum.get("sovereign_floor", "STRONG_PHYSICAL_BID")

        scenarios = playbook.get("scenarios", {})
        risk_pct = float(st.get("auto_swarm_risk_pct", 2.0))

        armed_traps = []
        gate_verdicts = []

        log_ledger_entry(
            source="AUTO_SWARM", event_type="SWARM_GENERATED",
            scenario_name="Swarm_Debate_Complete", symbol=symbol,
            reason=f"Generated {len(scenarios)} scenarios ({trigger_reason})",
            magic=batch_magic, trigger_reason=trigger_reason
        )

        for sc_key, sc in scenarios.items():
            if not isinstance(sc, dict):
                continue
            sc_copy = dict(sc)
            sc_copy["name"] = f"AUTO_{sc.get('name', sc_key)}"
            ok, armed_sc, msg, rr = enforce_local_poc_vwap_and_rr_gate(
                symbol=symbol, sc_key=sc_key, sc=sc_copy,
                poc=poc, vwap=vwap, risk_pct=risk_pct
            )
            gate_verdicts.append(f"{sc_key}: {msg}")
            if ok:
                armed_sc["magic"] = batch_magic
                armed_sc["source"] = "AUTO_SWARM"
                armed_traps.append(armed_sc)
                log_ledger_entry(
                    source="AUTO_SWARM", event_type="PYTHON_ACCEPTED",
                    scenario_name=armed_sc["scenario_name"], symbol=symbol,
                    order_type=armed_sc["order_type"], entry=armed_sc["entry_price"],
                    sl=armed_sc["stop_loss"], tp=armed_sc["chosen_tp"],
                    lot_size=armed_sc["lot_size"], confidence=armed_sc["confidence_score"],
                    risk_pct=armed_sc["effective_risk_pct"], rr_ratio=rr,
                    reason=msg, magic=batch_magic, trigger_reason=trigger_reason
                )
            else:
                log_ledger_entry(
                    source="AUTO_SWARM", event_type="PYTHON_REJECTED",
                    scenario_name=sc_copy["name"], symbol=symbol,
                    order_type=str(sc.get("order_type", "")), entry=float(sc.get("entry_price") or 0.0),
                    sl=float(sc.get("stop_loss") or 0.0), tp=float(sc.get("take_profit_1") or 0.0),
                    confidence=int(sc.get("confidence_score") or 0), rr_ratio=rr,
                    reason=msg, magic=batch_magic, trigger_reason=trigger_reason
                )

        log_decision_context(
            magic_id=batch_magic,
            source="AUTO_SWARM",
            trigger_reason=trigger_reason,
            market_context={"symbol": symbol, "spot": spot, "poc": poc, "vwap": vwap, "m15_atr": m15_atr, "telemetry": telemetry},
            raw_ai_response=transcript,
            python_gate_verdicts=gate_verdicts
        )

        if not armed_traps:
            log_warning(f"🛡️ [AUTO-SWARM v10.4] All scenarios rejected by Python Gate ({' ; '.join(gate_verdicts)}). Sleeping until next scheduled trigger.")
            return

        if dry_run:
            log_success(f"🧪 [DRY-RUN COMPLETE] {len(armed_traps)} trap(s) passed all gates.")
            return

        atomic_write_json(AUTO_TRAPS_FILE, armed_traps)
        log_success(f"🤖 [AUTO-SWARM v10.4] Armed {len(armed_traps)} Virtual Trap(s) (Batch #{batch_magic}).")

        trap_lines = []
        for t in armed_traps:
            rat = str(t.get("rationale", "")).strip()
            rat_line = f"\n    ↳ {rat[:140]}" if rat else ""
            trap_lines.append(
                f"  • {t['scenario_name']} ({t['order_type']}) @ ${t['entry_price']} | "
                f"SL:${t['stop_loss']} | TP:${t['chosen_tp']} | R:R:{t['rr_ratio']} | "
                f"Lot:{t['lot_size']} ({t['effective_risk_pct']}%){rat_line}"
            )

        send_telegram_alert(
            f"🤖 [AUTO-SWARM v10.4 TRAPS ARMED{SEP}{trigger_reason}]\n"
            f"• Batch: #{batch_magic} | Spot: ${spot} | POC: ${poc} | VWAP: ${vwap}\n"
            f"• Macro Verdict: {m_bias} (Score: {m_score}/100 | Floor: {m_floor})\n"
            + "\n".join(trap_lines)
        )
        replicate_traps_to_receiver_async(armed_traps, source_tag="AUTO_SWARM")
    finally:
        SWARM_EXECUTION_LOCK.release()


def manage_autonomous_state_and_traps():
    st = load_bot_state()
    if "RECEIVER" in str(st.get("node_role", "")).upper():
        return

    cb_block, _ = is_circuit_breaker_locked()
    if cb_block:
        return

    initialize_isolated_mt5()
    symbol = resolve_active_symbol()
    enforce_isolated_oco(symbol)

    if check_auto_position_closure_instantly(symbol):
        trigger_reanalysis_with_cooldown("INSTANT_POST_CLOSE_RETRIGGER")

    if not os.path.exists(AUTO_TRAPS_FILE):
        return
    try:
        with open(AUTO_TRAPS_FILE, "r", encoding="utf-8") as f:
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

        name = trap.get("scenario_name", "AUTO_Trap")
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

        if (now - float(trap.get("created_at", now))) > 21600:
            log_warning(f"🚨 [{name}] Purged 77XXXXX Trap: 6-Hour TTL Expired.")
            changed = True
            continue

        invalidated, reason = check_trap_invalidation(symbol, trap)
        if invalidated:
            log_warning(f"🚨 [{name}] Purged 77XXXXX Trap: {reason}")
            log_ledger_entry(
                source="AUTO_SWARM", event_type="TRAP_INVALIDATED", scenario_name=name,
                symbol=symbol, order_type=ot, entry=entry, sl=sl, tp=tp, lot_size=lot,
                confidence=conf, risk_pct=risk, rr_ratio=rr, reason=reason, magic=magic
            )
            changed = True
            continue

        if is_invalidation_met(symbol, trap.get("invalidation_conditions", []), is_sell, trap):
            log_warning(f"🚨 [{name}] JSON Invalidation Met! Purging 77XXXXX trap.")
            log_ledger_entry(
                source="AUTO_SWARM", event_type="TRAP_INVALIDATED", scenario_name=name,
                symbol=symbol, order_type=ot, entry=entry, sl=sl, tp=tp, lot_size=lot,
                confidence=conf, risk_pct=risk, rr_ratio=rr, reason="JSON Invalidation Condition Met", magic=magic
            )
            changed = True
            continue

        if are_all_conditions_met(symbol, trap.get("execution_conditions", []), is_sell, trap):
            blk_77, _ = _v106_check_time_and_calendar_block(19, 45)
            if blk_77:
                remaining.append(trap)
                continue
            limits_ok, _ = check_channel_position_limits(symbol, magic, is_buy)
            if not limits_ok:
                remaining.append(trap)
                continue

            ok, msg = dispatch_scenario_order(
                symbol=symbol, order_type_str=ot, entry=entry, sl=sl, tp=tp,
                lot=lot, magic=magic, max_spread_pts=MAX_SPREAD_POINTS_DEFAULT,
                scenario_name=name, confidence=conf, risk_pct=risk,
                source_label="AUTO_SWARM", raw_sl=raw_sl
            )
            changed = True
            if ok:
                fired_magic = magic
                remaining = [t for t in remaining if int(t.get("magic", 0)) != magic]
                break
        else:
            remaining.append(trap)

    if changed:
        atomic_write_json(AUTO_TRAPS_FILE, remaining)


def sync_tier1_news_triggers(scheduler: BlockingScheduler):
    global SCHEDULED_NEWS_IDS
    if not os.path.exists(CALENDAR_CACHE_FILE):
        return
    try:
        with open(CALENDAR_CACHE_FILE, "r", encoding="utf-8") as f:
            events = json.load(f)
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        for ev in events:
            if ev.get("country") == "USD" and ev.get("impact") == "High":
                dt = datetime.datetime.fromisoformat(ev.get("date"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                title = ev.get("title", "USD_News")
                pre_dt = dt - datetime.timedelta(minutes=60)
                post_dt = dt + datetime.timedelta(minutes=15)

                pre_id = f"PRE_{int(dt.timestamp())}"
                if pre_dt > now_utc and pre_id not in SCHEDULED_NEWS_IDS:
                    scheduler.add_job(run_swarm_analysis, "date", run_date=pre_dt, args=[f"PRE_TIER1_60M_{title}", False], id=pre_id)
                    SCHEDULED_NEWS_IDS.add(pre_id)

                post_id = f"POST_{int(dt.timestamp())}"
                if post_dt > now_utc and post_id not in SCHEDULED_NEWS_IDS:
                    scheduler.add_job(run_swarm_analysis, "date", run_date=post_dt, args=[f"POST_TIER1_15M_{title}", False], id=post_id)
                    SCHEDULED_NEWS_IDS.add(post_id)
    except Exception:
        pass


def start_engine():
    initialize_isolated_mt5()
    st = load_bot_state()
    if "RECEIVER" in str(st.get("node_role", "")).upper():
        log_warning("⏸️ [AUTONOMOUS ENGINE v10.4] Disabled on RECEIVER_SLAVE node (watcher.py handles replicated traps).")
        return

    symbol = resolve_active_symbol()
    positions = mt5.positions_get()
    for p in (positions or []):
        if is_auto_magic(p.magic):
            ACTIVE_77_TICKETS_CACHE.add(int(p.ticket))

    scheduler = BlockingScheduler(
        executors={"default": ThreadPoolExecutor(6)},
        timezone=datetime.timezone(datetime.timedelta(hours=4))
    )

    scheduler.add_job(
        run_swarm_analysis,
        "cron",
        day_of_week="mon-fri",
        hour="8,10,12,14,16,18,20,22",
        minute=5,
        args=["2H_SCHEDULED_SYNC", False],
        id="cron_2h_swarm"
    )
    scheduler.add_job(manage_autonomous_state_and_traps, "interval", seconds=2, id="fast_2s_monitor")
    scheduler.add_job(sync_tier1_news_triggers, "interval", minutes=30, args=[scheduler], id="news_sync")

    sync_tier1_news_triggers(scheduler)
    log_success("🚀 Autonomous Swarm Engine v10.4 Online (2H Cron + Tier-1 News + POC/VWAP High-Win-Rate Gate)...")

    _, _, total_77 = get_namespace_directional_counts(symbol, 77)
    traps_empty = True
    if os.path.exists(AUTO_TRAPS_FILE):
        try:
            with open(AUTO_TRAPS_FILE, "r", encoding="utf-8") as f:
                traps_empty = (len(json.load(f)) == 0)
        except Exception:
            pass
    if traps_empty and total_77 < 3:
        threading.Thread(target=run_swarm_analysis, args=("STARTUP_EMPTY_QUEUE_SYNC", False), daemon=True).start()

    scheduler.start()


if __name__ == "__main__":
    if "--unlock" in sys.argv:
        if os.path.exists(CIRCUIT_STATE_FILE):
            os.remove(CIRCUIT_STATE_FILE)
        st = load_bot_state()
        st["kill_switch"] = False
        save_bot_state(st)
        log_success("🔓 Unlocked all circuit breakers and kill switches.")
    elif "--dry-run" in sys.argv:
        run_swarm_analysis("MANUAL_DRY_RUN", dry_run=True)
    elif "--live-once" in sys.argv:
        run_swarm_analysis("MANUAL_LIVE_ONCE", dry_run=False)
    else:
        start_engine()
