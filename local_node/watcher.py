"""[NEXUS] Multi-symbol FX watcher, isolated `watcher_state.json`, Two-Tier CB & Fill-Variance Journal.

Single-node MVP (`:8022` Master VPS only):
- Dual-layout imports (`local_node.*` in 01-Repo, bare fallback in flattened `02-Live\\`).
- Lazy/optional `MetaTrader5` import for offline pytest compatibility.
- Stdlib `GST_TZ = timezone(timedelta(hours=4))` + UTC timestamps (zero `tzdata`).
- Volatile cursors & Two-Tier Circuit Breaker state stored strictly in atomic
  `watcher_state.json` (zero writes to `bot_state.json` on normal ticks; atomic
  kill-switch trip preserves concurrent dashboard edits).
- Option A Manual Auto-Armor (`Magic == 0`): 100% preserves manual `SL > 0`;
  computes ATR/balance-capped FX SL via `instrument_registry` when `SL <= 0`.
- Closed-deal Planned-vs-Actual fill-variance journaling into `bookkeeper.py`.
"""

from __future__ import annotations

import csv
import datetime
from decimal import Decimal
import json
import os
import time
from typing import Any, Mapping, Sequence

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None  # type: ignore[assignment]

try:
    from local_node.bookkeeper import (
        format_fx_price,
        link_closed_trade_to_vault,
        log_ledger_entry,
    )
    from local_node.execution import (
        AUTO_TRAPS_FILE,
        LIVE_POSITIONS_CACHE_FILE,
        MAX_SPREAD_POINTS_DEFAULT,
        VIRTUAL_TRAPS_FILE,
        are_all_conditions_met,
        atomic_write_json,
        check_channel_position_limits,
        check_trap_invalidation,
        cleanup_expired_or_all_mt5_pending_orders,
        dispatch_scenario_order,
        enforce_isolated_oco,
        get_intermarket_snapshot,
        get_namespace_directional_counts,
        is_invalidation_met,
        send_telegram_alert,
        sync_mt5_terminal_state,
    )
    from local_node.instrument_registry import (
        HydratedInstrument,
        InstrumentConfig,
        UnknownInstrumentError,
        round_price,
        select_conservative_tick_value,
        to_decimal,
    )
    from local_node.logger import log_error, log_info, log_success, log_warning
    from local_node.outbound_broadcaster import (
        broadcast_deal,
        broadcast_position_close,
    )
    from local_node.risk_manager import (
        calculate_resulting_equity,
        enforce_manual_30pct_loss_cap,
        get_instrument_registry,
        get_intraday_poc_and_vwap,
        get_m15_atr,
        get_m15_atr_decimal,
        initialize_isolated_mt5,
        load_bot_state,
        save_bot_state,
    )
except ImportError:
    from bookkeeper import (  # type: ignore[no-redef]
        format_fx_price,
        link_closed_trade_to_vault,
        log_ledger_entry,
    )
    from execution import (  # type: ignore[no-redef]
        AUTO_TRAPS_FILE,
        LIVE_POSITIONS_CACHE_FILE,
        MAX_SPREAD_POINTS_DEFAULT,
        VIRTUAL_TRAPS_FILE,
        are_all_conditions_met,
        atomic_write_json,
        check_channel_position_limits,
        check_trap_invalidation,
        cleanup_expired_or_all_mt5_pending_orders,
        dispatch_scenario_order,
        enforce_isolated_oco,
        get_intermarket_snapshot,
        get_namespace_directional_counts,
        is_invalidation_met,
        send_telegram_alert,
        sync_mt5_terminal_state,
    )
    from instrument_registry import (  # type: ignore[no-redef]
        HydratedInstrument,
        InstrumentConfig,
        UnknownInstrumentError,
        round_price,
        select_conservative_tick_value,
        to_decimal,
    )
    from logger import log_error, log_info, log_success, log_warning  # type: ignore[no-redef]
    from outbound_broadcaster import (  # type: ignore[no-redef]
        broadcast_deal,
        broadcast_position_close,
    )
    from risk_manager import (  # type: ignore[no-redef]
        calculate_resulting_equity,
        enforce_manual_30pct_loss_cap,
        get_instrument_registry,
        get_intraday_poc_and_vwap,
        get_m15_atr,
        get_m15_atr_decimal,
        initialize_isolated_mt5,
        load_bot_state,
        save_bot_state,
    )


VERSION_TAG = "nexus-v1"
GST_OFFSET = datetime.timedelta(hours=4)
GST_TZ = datetime.timezone(GST_OFFSET)

CALENDAR_CACHE_FILE = "ff_calendar_cache.json"
WATCHER_STATE_FILE = "watcher_state.json"

MAX_SEEN_OPEN_HISTORY = 500


# ---------------------------------------------------------------------------
# 1. Timezone, Isolated `watcher_state.json` & Safety Helpers
# ---------------------------------------------------------------------------


def get_now_utc() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def get_now_gst() -> datetime.datetime:
    return get_now_utc().astimezone(GST_TZ)


def default_watcher_state() -> dict[str, Any]:
    return {
        "version": VERSION_TAG,
        "last_processed_deal_ticket": 0,
        "seen_open_positions": [],
        "last_cb_alert_key": "",
        "symbol_cb": {},
        "daily_portfolio_cb": {
            "date_gst": "",
            "daily_losses": 0,
            "daily_realized_pnl_usd": 0.0,
            "tripped": False,
            "trip_reason": "",
        },
    }


def load_watcher_state() -> dict[str, Any]:
    """Load volatile watcher cursors & Two-Tier CB state from `watcher_state.json`."""
    state = default_watcher_state()
    if os.path.exists(WATCHER_STATE_FILE):
        for _ in range(3):
            try:
                with open(WATCHER_STATE_FILE, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                if isinstance(saved, dict):
                    state.update(saved)
                break
            except Exception:
                time.sleep(0.03)
    if not isinstance(state.get("seen_open_positions"), list):
        state["seen_open_positions"] = []
    if not isinstance(state.get("symbol_cb"), dict):
        state["symbol_cb"] = {}
    if not isinstance(state.get("daily_portfolio_cb"), dict):
        state["daily_portfolio_cb"] = default_watcher_state()["daily_portfolio_cb"]
    return state


def save_watcher_state(state: Mapping[str, Any]) -> None:
    """Persist `watcher_state.json` atomically without touching `bot_state.json`."""
    atomic_write_json(WATCHER_STATE_FILE, dict(state))


def is_trading_enabled(state: Mapping[str, Any] | None = None) -> bool:
    """Strict boolean gate: returns True ONLY when `trading_enabled is True`."""
    st = state if isinstance(state, Mapping) else load_bot_state()
    flag = st.get("trading_enabled")
    return isinstance(flag, bool) and flag is True


def is_kill_switch_active(state: Mapping[str, Any] | None = None) -> bool:
    st = state if isinstance(state, Mapping) else load_bot_state()
    return bool(st.get("kill_switch", False))


def _trip_global_kill_switch_atomic(reason: str) -> None:
    """Atomically set kill-switch & halt trading in `bot_state.json`, preserving all other keys."""
    fresh = load_bot_state()
    fresh["kill_switch"] = True
    fresh["trading_enabled"] = False
    save_bot_state(fresh)
    log_warning(f"[NEXUS] [GLOBAL KILL SWITCH ENGAGED] {reason}")


def is_symbol_cb_paused(
    symbol: str,
    w_state: Mapping[str, Any] | None = None,
) -> tuple[bool, str]:
    """Read-only Two-Tier CB check for a specific symbol (per-symbol pause + global cap)."""
    ws = w_state if isinstance(w_state, Mapping) else load_watcher_state()
    today_str = get_now_gst().strftime("%Y-%m-%d")

    global_cb = ws.get("daily_portfolio_cb") or {}
    if bool(global_cb.get("tripped")) and str(global_cb.get("date_gst", "")) == today_str:
        return True, str(global_cb.get("trip_reason") or "Global daily portfolio CB tripped")

    try:
        canonical = get_instrument_registry().resolve(symbol).canonical
    except UnknownInstrumentError:
        canonical = str(symbol or "").strip().upper()

    sym_entry = (ws.get("symbol_cb") or {}).get(canonical) or {}
    if bool(sym_entry.get("paused")) and str(sym_entry.get("date_gst", "")) == today_str:
        return True, str(
            sym_entry.get("pause_reason")
            or f"{canonical} paused by per-symbol consecutive-loss CB"
        )
    return False, "OK"


# ---------------------------------------------------------------------------
# 2. BE-Scratch-Immune Classifier & Per-Symbol Calendar Blackouts
# ---------------------------------------------------------------------------


def classify_cb_deal_outcome(deal: Any, st: Mapping[str, Any]) -> str:
    """BE-scratch-immune classifier: `[-0.20R, +0.25R]` floored at `[-$0.35, +$0.50]` = SCRATCH."""
    net = float(deal.profit) + float(deal.swap) + float(deal.commission)
    acc = mt5.account_info() if mt5 else None
    bal = float(acc.balance) if acc else 100.0
    risk_pct = float(st.get("auto_swarm_risk_pct", st.get("risk_pct", 2.0)))
    one_r = max(1.0, bal * (risk_pct / 100.0))
    neg_band = -max(0.35, 0.20 * one_r)
    pos_band = max(0.50, 0.25 * one_r)
    if neg_band <= net <= pos_band:
        return "SCRATCH"
    return "WIN" if net > pos_band else "LOSS"


def _parse_hhmm(hhmm: str, default_hour: int, default_min: int) -> tuple[int, int]:
    try:
        parts = str(hhmm).strip().split(":")
        return int(parts[0]), int(parts[1])
    except Exception:
        return default_hour, default_min


def is_in_tier1_no_trade_zone(currencies: Sequence[str]) -> tuple[bool, str]:
    """High-impact calendar blackout `[-30m, +60m]` filtered to the instrument's currencies."""
    ccy_set = {str(c).strip().upper() for c in currencies if str(c).strip()}
    if not ccy_set or not os.path.exists(CALENDAR_CACHE_FILE):
        return False, "OK"
    try:
        with open(CALENDAR_CACHE_FILE, "r", encoding="utf-8") as f:
            events = json.load(f)
        now_utc = get_now_utc()
        for ev in events:
            ev_ccy = str(ev.get("country", "")).strip().upper()
            if ev_ccy in ccy_set and str(ev.get("impact", "")).strip() == "High":
                dt = datetime.datetime.fromisoformat(str(ev.get("date")))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                diff_mins = (dt - now_utc).total_seconds() / 60.0
                if -30.0 <= diff_mins <= 60.0:
                    return True, f"{ev_ccy} High News ({ev.get('title', 'Event')})"
    except Exception:
        pass
    return False, "OK"


def is_77_entry_blackout(cfg: InstrumentConfig) -> tuple[bool, str]:
    """77XXXXX entry blackout using instrument session window + `calendar_currencies` news/holidays."""
    now_utc = get_now_utc()
    now_gst = now_utc.astimezone(GST_TZ)

    win = cfg.session_window_gst or {}
    start_h, start_m = _parse_hhmm(win.get("start", "11:00"), 11, 0)
    end_h, end_m = _parse_hhmm(win.get("end", "20:00"), 20, 0)
    cur_mins = now_gst.hour * 60 + now_gst.minute
    start_mins = start_h * 60 + start_m
    # Cut off new 77XXXXX entries 15m before session end
    cutoff_mins = (end_h * 60 + end_m) - 15
    if cur_mins < start_mins or cur_mins >= cutoff_mins:
        return True, f"77XXXXX Session Blackout ({cfg.canonical} @ {now_gst.strftime('%H:%M GST')})"

    ccy_set = {c.upper() for c in cfg.calendar_currencies}
    if ccy_set and os.path.exists(CALENDAR_CACHE_FILE):
        try:
            with open(CALENDAR_CACHE_FILE, "r", encoding="utf-8") as f:
                events = json.load(f)
            today_str = now_gst.strftime("%Y-%m-%d")
            yest_str = (now_gst - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
            yest_usd_holiday = False
            for ev in events:
                ev_ccy = str(ev.get("country", "")).strip().upper()
                if ev_ccy not in ccy_set:
                    continue
                impact = str(ev.get("impact", "")).strip()
                title = str(ev.get("title", "")).strip()
                dt = datetime.datetime.fromisoformat(str(ev.get("date")))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                ev_gst = dt.astimezone(GST_TZ)
                ev_date = ev_gst.strftime("%Y-%m-%d")
                is_hol = (impact.lower() == "holiday") or ("bank holiday" in title.lower())
                if is_hol and ev_date == today_str:
                    return True, f"{ev_ccy} Bank Holiday ({title})"
                if is_hol and ev_ccy == "USD" and ev_date == yest_str:
                    yest_usd_holiday = True
                if impact in ("High", "Medium"):
                    diff_mins = (dt - now_utc).total_seconds() / 60.0
                    if -30.0 <= diff_mins <= 30.0:
                        return True, f"{ev_ccy} {impact} News +/-30m ({title})"
            if "USD" in ccy_set and now_gst.weekday() == 4 and yest_usd_holiday and now_gst.hour >= 17:
                return True, "US Half-Day Cutoff (>= 17:00 GST)"
        except Exception:
            pass
    return False, "OK"


# ---------------------------------------------------------------------------
# 3. Friday Liquidation & Option A Manual Auto-Armor (FX-Normalized)
# ---------------------------------------------------------------------------


def enforce_friday_weekend_liquidation(enabled_instruments: Sequence[InstrumentConfig]) -> None:
    if mt5 is None:
        return
    now_utc = get_now_utc()
    if now_utc.weekday() == 4 and now_utc.hour >= 21:
        initialize_isolated_mt5()
        positions = mt5.positions_get()
        for p in positions or []:
            if int(p.magic) > 0:
                is_buy = p.type == mt5.POSITION_TYPE_BUY
                tick = mt5.symbol_info_tick(p.symbol)
                if tick:
                    for fill_mode in (
                        mt5.ORDER_FILLING_IOC,
                        mt5.ORDER_FILLING_FOK,
                        mt5.ORDER_FILLING_RETURN,
                    ):
                        req = {
                            "action": mt5.TRADE_ACTION_DEAL,
                            "symbol": p.symbol,
                            "volume": p.volume,
                            "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
                            "position": p.ticket,
                            "price": tick.bid if is_buy else tick.ask,
                            "deviation": 25,
                            "magic": p.magic,
                            "comment": "Nexus Friday Close",
                            "type_time": mt5.ORDER_TIME_GTC,
                            "type_filling": fill_mode,
                        }
                        res = mt5.order_send(req)
                        if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                            send_telegram_alert(
                                f"[NEXUS] [FRIDAY LIQUIDATION] Closed Ticket #{p.ticket} ({p.symbol}) before weekend."
                            )
                            break
        for cfg in enabled_instruments:
            cleanup_expired_or_all_mt5_pending_orders(cfg.broker_symbol, force_all=True)
        atomic_write_json(VIRTUAL_TRAPS_FILE, [])
        atomic_write_json(AUTO_TRAPS_FILE, [])


def audit_and_armor_manual_mt5_positions(w_state: dict[str, Any] | None = None) -> bool:
    """Option A Manual Auto-Armor (`Magic == 0`) with exact FX digits & zero Gold math.

    - When manual `SL > 0`: 100% untouched (never overwritten).
    - When manual `SL <= 0`: computes ATR-normalized breathing room + fixed
      `ACCOUNT_BALANCE` cap via `trade_tick_value_loss / trade_tick_size`.
    Returns True if `watcher_state.json` was updated.
    """
    if mt5 is None:
        return False
    initialize_isolated_mt5()
    positions = mt5.positions_get()
    ws = w_state if w_state is not None else load_watcher_state()
    seen_set = {int(t) for t in ws.get("seen_open_positions", [])}
    ws_dirty = False

    if not seen_set and positions:
        for p in positions:
            if int(p.magic) != 0 or (float(p.sl) > 0 and float(p.tp) > 0):
                seen_set.add(int(p.ticket))
                ws_dirty = True

    st = load_bot_state()
    cap_pct = to_decimal(st.get("manual_max_loss_pct", 30.0), field_name="manual_max_loss_pct")
    acc = mt5.account_info()
    base_cap_eq = to_decimal(acc.balance if acc else 100.0, field_name="account.balance")
    max_risk_usd = base_cap_eq * (cap_pct / Decimal("100"))
    registry = get_instrument_registry()

    for p in positions or []:
        ticket = int(p.ticket)
        if ticket in seen_set:
            continue
        seen_set.add(ticket)
        ws_dirty = True

        if int(p.magic) != 0:
            continue

        is_buy = p.type == mt5.POSITION_TYPE_BUY
        ot_str = "BUY" if is_buy else "SELL"
        open_dec = to_decimal(p.price_open, field_name="price_open")
        sl_dec = to_decimal(p.sl, field_name="sl")
        tp_dec = to_decimal(p.tp, field_name="tp")
        vol_dec = to_decimal(p.volume, field_name="volume")

        try:
            hydrated = registry.hydrate(p.symbol, mt5_client=mt5)
            d = hydrated.digits
            live_spread = hydrated.spread_price
            usd_per_unit = hydrated.usd_per_price_unit_per_lot
            pip_size = hydrated.pip_size
        except Exception:
            s_info = mt5.symbol_info(p.symbol)
            if not s_info:
                continue
            d = int(s_info.digits)
            bid_d = to_decimal(s_info.bid, field_name="bid")
            ask_d = to_decimal(s_info.ask, field_name="ask")
            live_spread = max(Decimal("0"), ask_d - bid_d)
            tick_sz = to_decimal(s_info.trade_tick_size, field_name="tick_size")
            tick_val = select_conservative_tick_value(
                getattr(s_info, "trade_tick_value_loss", 0),
                s_info.trade_tick_value,
            )
            usd_per_unit = tick_val / tick_sz
            point_d = to_decimal(s_info.point, field_name="point")
            pip_size = point_d * Decimal("10") if d in (3, 5) else point_d

        try:
            atr_dec = get_m15_atr_decimal(p.symbol, 14)
        except Exception:
            atr_dec = pip_size * Decimal("15")

        try:
            poc_f, _ = get_intraday_poc_and_vwap(p.symbol)
            poc_dec = to_decimal(poc_f, field_name="poc")
        except Exception:
            poc_dec = Decimal("0")

        min_breath = round_price(atr_dec * Decimal("1.0"), d)
        denom = vol_dec * usd_per_unit
        max_cap_dist = (max_risk_usd / denom) if denom > Decimal("0") else (atr_dec * Decimal("3"))
        modified = False

        # Option A: inject SL ONLY when manual SL == 0 (never touch manual SL > 0)
        if sl_dec <= Decimal("0"):
            rates = mt5.copy_rates_from_pos(p.symbol, mt5.TIMEFRAME_M15, 0, 16)
            if rates is not None and len(rates) > 0:
                if is_buy:
                    day_low = min(to_decimal(r["low"], field_name="low") for r in rates)
                    cands = [lvl for lvl in (poc_dec, day_low) if Decimal("0") < lvl <= (open_dec - min_breath)]
                    raw_sl = max(cands) if cands else (open_dec - max(min_breath, round_price(atr_dec * Decimal("1.25"), d)))
                    sl_dec = round_price(raw_sl - (Decimal("2") * live_spread), d)
                    if (open_dec - sl_dec) > max_cap_dist:
                        sl_dec = round_price(open_dec - max_cap_dist, d)
                else:
                    day_high = max(to_decimal(r["high"], field_name="high") for r in rates)
                    cands = [lvl for lvl in (poc_dec, day_high) if lvl >= (open_dec + min_breath)]
                    raw_sl = min(cands) if cands else (open_dec + max(min_breath, round_price(atr_dec * Decimal("1.25"), d)))
                    sl_dec = round_price(raw_sl + (Decimal("2") * live_spread), d)
                    if (sl_dec - open_dec) > max_cap_dist:
                        sl_dec = round_price(open_dec + max_cap_dist, d)
            else:
                fallback_d = min(max(min_breath, atr_dec * Decimal("1.25")), max_cap_dist)
                sl_dec = round_price(open_dec - fallback_d, d) if is_buy else round_price(open_dec + fallback_d, d)
            modified = True

        if tp_dec <= Decimal("0") and sl_dec > Decimal("0"):
            risk_dist = abs(open_dec - sl_dec)
            tp_dist = max(risk_dist * Decimal("1.80"), atr_dec * Decimal("1.50"))
            tp_dec = round_price(open_dec + tp_dist, d) if is_buy else round_price(open_dec - tp_dist, d)
            modified = True

        if modified:
            mt5.order_send(
                {
                    "action": mt5.TRADE_ACTION_SLTP,
                    "position": p.ticket,
                    "symbol": p.symbol,
                    "sl": float(sl_dec),
                    "tp": float(tp_dec),
                }
            )
            log_info(
                f"[NEXUS] [MANUAL AUTO-ARMOR] Ticket #{p.ticket} ({p.symbol}): "
                f"SL={format_fx_price(sl_dec, d)} | TP={format_fx_price(tp_dec, d)} "
                f"(Min Breath={format_fx_price(min_breath, d)})"
            )

        risk_dist_f = abs(float(open_dec - sl_dec))
        rr_val = round(abs(float(tp_dec - open_dec)) / risk_dist_f, 2) if risk_dist_f > 0 else 0.0
        log_ledger_entry(
            source="MANUAL_MT5",
            event_type="ORDER_EXECUTED",
            scenario_name=f"Manual_Position_#{p.ticket}",
            symbol=p.symbol,
            order_type=ot_str,
            entry=float(open_dec),
            sl=float(sl_dec),
            tp=float(tp_dec),
            lot_size=float(vol_dec),
            confidence=100,
            risk_pct=0.0,
            rr_ratio=rr_val,
            reason="Direct Manual Trade opened on MT5 Terminal",
            magic=0,
            trigger_reason="MANUAL_MT5_CLICK",
            digits=d,
        )
        send_telegram_alert(
            f"[NEXUS] MANUAL POSITION ARMORED (#{p.ticket})\n"
            f"- {p.symbol} {ot_str} {float(vol_dec)} lots @ {format_fx_price(open_dec, d)}\n"
            f"- SL: {format_fx_price(sl_dec, d)} | Ratchet TP: {format_fx_price(tp_dec, d)}"
        )
        broadcast_deal(
            symbol=p.symbol,
            order_type=ot_str,
            fill_price=float(open_dec),
            sl=float(sl_dec),
            tp=float(tp_dec),
            raw_sl=float(sl_dec),
            sender_lot=float(vol_dec),
            magic=0,
            scenario_name=f"Manual_#{p.ticket}",
            confidence=100,
            risk_pct=float(st.get("risk_pct", 2.0)),
            source_label="MANUAL_MT5",
            state=st,
        )

    if ws_dirty:
        ws["seen_open_positions"] = sorted(seen_set)[-MAX_SEEN_OPEN_HISTORY:]
        if w_state is None:
            save_watcher_state(ws)
    return ws_dirty


# ---------------------------------------------------------------------------
# 4. Closed-Deal Fill-Variance Journaling & Two-Tier Circuit Breaker
# ---------------------------------------------------------------------------


def resolve_deal_parent_magic(deal: Any) -> int:
    m = int(deal.magic)
    if m > 0:
        return m
    pos_id = int(getattr(deal, "position_id", 0) or 0)
    if pos_id <= 0 or mt5 is None:
        return 0
    try:
        pos_deals = mt5.history_deals_get(position=pos_id)
        for pd_item in pos_deals or []:
            pm = int(pd_item.magic)
            if pm > 0:
                return pm
    except Exception:
        pass
    return 0


def infer_exit_reason(deal: Any) -> str:
    """Classify deal close reason strictly into `SL | TP | RATCHET | MANUAL`."""
    comment = str(getattr(deal, "comment", "") or "").lower()
    if "ratchet" in comment or "stage" in comment or "trail" in comment:
        return "RATCHET"
    raw_reason = getattr(deal, "reason", None)
    if mt5 is not None:
        if raw_reason == getattr(mt5, "DEAL_REASON_SL", 4):
            return "SL"
        if raw_reason == getattr(mt5, "DEAL_REASON_TP", 5):
            return "TP"
    if "[sl" in comment or "stop loss" in comment or comment.startswith("sl"):
        return "SL"
    if "[tp" in comment or "take profit" in comment or comment.startswith("tp"):
        return "TP"
    return "MANUAL"


def _compute_deal_fill_variance(deal: Any, px_digits: int, point_dec: Decimal) -> tuple[float, float, float, float]:
    """Return `(planned_entry, actual_fill_price, slippage_pts, spread_comm_drag_usd)`."""
    exit_px = float(round_price(deal.price, px_digits))
    planned_entry = exit_px
    actual_entry = exit_px
    pos_id = int(getattr(deal, "position_id", 0) or 0)
    if pos_id > 0 and mt5 is not None:
        try:
            pos_deals = mt5.history_deals_get(position=pos_id) or []
            in_deals = [d for d in pos_deals if getattr(d, "entry", -1) == getattr(mt5, "DEAL_ENTRY_IN", 0)]
            if in_deals:
                actual_entry = float(round_price(in_deals[0].price, px_digits))
                planned_entry = float(
                    round_price(getattr(in_deals[0], "price_order", in_deals[0].price) or in_deals[0].price, px_digits)
                )
        except Exception:
            pass

    slippage_pts = 0.0
    if point_dec > Decimal("0"):
        diff = abs(to_decimal(actual_entry, field_name="actual") - to_decimal(planned_entry, field_name="planned"))
        slippage_pts = round(float(diff / point_dec), 2)

    drag_usd = round(abs(float(getattr(deal, "commission", 0.0) or 0.0)) + abs(float(getattr(deal, "swap", 0.0) or 0.0)), 2)
    return planned_entry, exit_px, slippage_pts, drag_usd


def monitor_closed_deals_and_circuit_breaker(w_state: dict[str, Any] | None = None) -> bool:
    """Journal closed deals with fill variance and enforce Two-Tier CB in `watcher_state.json`."""
    if mt5 is None:
        return False
    initialize_isolated_mt5()
    now_utc = get_now_utc() + datetime.timedelta(days=1)
    deals = mt5.history_deals_get(now_utc - datetime.timedelta(days=2), now_utc)
    if not deals:
        return False

    deal_out_const = getattr(mt5, "DEAL_ENTRY_OUT", 1)
    out_deals = sorted(
        [d for d in deals if d.entry == deal_out_const],
        key=lambda d: int(d.ticket),
    )
    st = load_bot_state()
    ws = w_state if w_state is not None else load_watcher_state()
    ws_dirty = False
    last_saved_ticket = int(ws.get("last_processed_deal_ticket", 0))
    registry = get_instrument_registry()

    if last_saved_ticket == 0 and out_deals:
        # First-run cursor bootstrap: record highest ticket without replaying old history
        ws["last_processed_deal_ticket"] = max(int(d.ticket) for d in out_deals)
        ws_dirty = True
        last_saved_ticket = ws["last_processed_deal_ticket"]

    for d in out_deals:
        d_ticket = int(d.ticket)
        if d_ticket <= last_saved_ticket:
            continue
        last_saved_ticket = d_ticket
        ws["last_processed_deal_ticket"] = last_saved_ticket
        ws_dirty = True

        net_pnl = round(float(d.profit) + float(d.swap) + float(d.commission), 2)
        magic = resolve_deal_parent_magic(d)
        src = (
            "AUTO_SWARM"
            if (7700000 <= magic <= 7799999)
            else ("TELEGRAM_DASHBOARD" if (1300000 <= magic <= 1399999) else "MANUAL_MT5")
        )
        dir_str = "CLOSE_LONG" if d.type == mt5.DEAL_TYPE_SELL else "CLOSE_SHORT"
        win_tag = "WIN" if net_pnl >= 0 else "LOSS"

        try:
            cfg = registry.resolve(d.symbol)
            px_digits = cfg.digits
            point_dec = cfg.pip_size / Decimal("10")
        except UnknownInstrumentError:
            s_info = mt5.symbol_info(d.symbol)
            px_digits = int(s_info.digits) if s_info else 5
            point_dec = to_decimal(getattr(s_info, "point", 0.00001), field_name="point") if s_info else Decimal("0.00001")

        planned_entry, actual_fill_px, slippage_pts, drag_usd = _compute_deal_fill_variance(d, px_digits, point_dec)
        exit_reason = infer_exit_reason(d)

        log_ledger_entry(
            source=src,
            event_type="TRADE_CLOSED",
            scenario_name=f"Closed_{dir_str}_#{d.position_id}",
            symbol=d.symbol,
            order_type=dir_str,
            entry=planned_entry,
            lot_size=float(d.volume),
            realized_pnl_usd=net_pnl,
            reason=f"{win_tag} (${net_pnl:+.2f}) @ {format_fx_price(actual_fill_px, px_digits)} [{exit_reason}]",
            magic=magic,
            trigger_reason="MT5_DEAL_OUT",
            actual_fill_price=actual_fill_px,
            slippage_pts=slippage_pts,
            spread_comm_drag_usd=drag_usd,
            exit_reason=exit_reason,
            digits=px_digits,
        )
        try:
            link_closed_trade_to_vault(
                magic=magic,
                ticket=int(d.position_id),
                realized_pnl=net_pnl,
                exit_price=actual_fill_px,
                symbol=d.symbol,
                digits=px_digits,
                actual_fill_price=actual_fill_px,
                slippage_pts=slippage_pts,
                spread_comm_drag_usd=drag_usd,
                exit_reason=exit_reason,
            )
        except Exception:
            pass

        broadcast_position_close(
            symbol=d.symbol,
            ticket=int(d.position_id),
            magic=magic,
            close_price=actual_fill_px,
            volume=float(d.volume),
            realized_pnl_usd=net_pnl,
            exit_reason=exit_reason,
            state=st,
        )
        send_telegram_alert(
            f"[NEXUS] POSITION CLOSED — {win_tag} ({src} | {exit_reason})\n"
            f"- Pair: {d.symbol} | Ticket: #{d.position_id} (Magic #{magic})\n"
            f"- Exit: {format_fx_price(actual_fill_px, px_digits)} | Vol: {d.volume} | Slip: {slippage_pts} pts\n"
            f"- Net Realized PnL: ${net_pnl:+.2f} (Drag: ${drag_usd:.2f})"
        )

    # --- Two-Tier Circuit Breaker Evaluation (Stored Strictly in watcher_state.json) ---
    now_gst = get_now_gst()
    today_date = now_gst.date()
    today_str = today_date.strftime("%Y-%m-%d")
    reset_ts = float(st.get("circuit_reset_ts", 0.0))
    scope = str(st.get("circuit_breaker_scope", "AUTO_ONLY_77XX")).upper()
    max_consec = int(st.get("max_consecutive_losses", 3))
    max_daily = int(st.get("max_daily_losses", 5))
    max_daily_loss_pct = float(st.get("max_daily_loss_pct", 10.0))

    today_deals: list[Any] = []
    for d in out_deals:
        if reset_ts > 0 and float(d.time) <= reset_ts:
            continue
        dt_gst = datetime.datetime.fromtimestamp(int(d.time), datetime.timezone.utc).astimezone(GST_TZ)
        if dt_gst.date() != today_date:
            continue
        eff_magic = resolve_deal_parent_magic(d)
        if eff_magic == 0:
            continue
        if scope == "AUTO_ONLY_77XX" and not (7700000 <= eff_magic <= 7799999):
            continue
        today_deals.append(d)

    per_sym_stats: dict[str, dict[str, Any]] = {}
    total_daily_losses = 0
    total_daily_pnl_usd = 0.0

    for d in today_deals:
        try:
            canon = registry.resolve(d.symbol).canonical
        except UnknownInstrumentError:
            canon = str(d.symbol).strip().upper()
        entry = per_sym_stats.setdefault(
            canon,
            {"date_gst": today_str, "consecutive_losses": 0, "daily_losses": 0, "paused": False, "pause_reason": ""},
        )
        outcome = classify_cb_deal_outcome(d, st)
        net_d = float(d.profit) + float(d.swap) + float(d.commission)
        total_daily_pnl_usd += net_d

        if outcome == "LOSS":
            entry["consecutive_losses"] += 1
            entry["daily_losses"] += 1
            total_daily_losses += 1
        elif outcome == "WIN":
            entry["consecutive_losses"] = 0
        # SCRATCH is neutral (neither increments nor resets consecutive_losses)

    # Tier 1: Per-symbol consecutive-loss pause
    for canon, entry in per_sym_stats.items():
        if entry["consecutive_losses"] >= max_consec:
            entry["paused"] = True
            entry["pause_reason"] = (
                f"{canon} paused: {entry['consecutive_losses']}/{max_consec} consecutive losses ({today_str})"
            )
            prev_paused = bool((ws.get("symbol_cb") or {}).get(canon, {}).get("paused", False))
            if not prev_paused:
                send_telegram_alert(
                    f"[NEXUS] TIER-1 SYMBOL CIRCUIT BREAKER PAUSED: {canon}\n"
                    f"- Consecutive Losses: {entry['consecutive_losses']}/{max_consec} (healthy pairs remain active)"
                )

    if per_sym_stats != ws.get("symbol_cb"):
        ws["symbol_cb"] = per_sym_stats
        ws_dirty = True

    # Tier 2: Global daily portfolio loss cap
    acc = mt5.account_info()
    bal = float(acc.balance) if acc and float(acc.balance) > 0 else 100.0
    max_daily_loss_usd = bal * (max_daily_loss_pct / 100.0)
    daily_dd_tripped = total_daily_pnl_usd <= -max_daily_loss_usd
    daily_count_tripped = total_daily_losses >= max_daily

    global_cb = {
        "date_gst": today_str,
        "daily_losses": total_daily_losses,
        "daily_realized_pnl_usd": round(total_daily_pnl_usd, 2),
        "tripped": bool(daily_count_tripped or daily_dd_tripped),
        "trip_reason": "",
    }
    if daily_count_tripped or daily_dd_tripped:
        reason_bits = []
        if daily_count_tripped:
            reason_bits.append(f"Daily Losses {total_daily_losses}/{max_daily}")
        if daily_dd_tripped:
            reason_bits.append(f"Daily Realized PnL ${total_daily_pnl_usd:+.2f} <= -${max_daily_loss_usd:.2f}")
        global_cb["trip_reason"] = " | ".join(reason_bits)

        newest_ticket = int(today_deals[-1].ticket) if today_deals else 0
        alert_key = f"{today_str}_{newest_ticket}_{total_daily_losses}_{round(total_daily_pnl_usd, 2)}"
        if not st.get("kill_switch"):
            _trip_global_kill_switch_atomic(global_cb["trip_reason"])
            atomic_write_json(VIRTUAL_TRAPS_FILE, [])
            atomic_write_json(AUTO_TRAPS_FILE, [])
            if ws.get("last_cb_alert_key") != alert_key:
                ws["last_cb_alert_key"] = alert_key
                send_telegram_alert(
                    f"[NEXUS] TIER-2 GLOBAL CIRCUIT BREAKER TRIGGERED ({scope})\n"
                    f"- {global_cb['trip_reason']}\n"
                    f"- Global Kill Switch engaged, trading_enabled set to False, and pending traps purged."
                )

    if global_cb != ws.get("daily_portfolio_cb"):
        ws["daily_portfolio_cb"] = global_cb
        ws_dirty = True

    if ws_dirty and w_state is None:
        save_watcher_state(ws)
    return ws_dirty


# ---------------------------------------------------------------------------
# 5. Multi-Symbol Trap Evaluation (Normalized Metrics + Closed-Candle Discipline)
# ---------------------------------------------------------------------------


def normalize_trap_condition_metrics(trap: Mapping[str, Any], canonical_symbol: str) -> dict[str, Any]:
    """Normalize both canonical `SYMBOL_M15_CANDLE`/`SYMBOL_H1_CANDLE` and `<SYM>_*_CANDLE`."""
    canon = str(canonical_symbol or "").strip().upper()
    out = dict(trap)
    for field in ("execution_conditions", "invalidation_conditions"):
        conds = out.get(field)
        if not isinstance(conds, list):
            continue
        norm_list = []
        for c in conds:
            if not isinstance(c, dict):
                continue
            c_copy = dict(c)
            metric = str(c_copy.get("metric", "")).strip().upper()
            if metric in ("SYMBOL_M15_CANDLE", f"{canon}_M15_CANDLE", "M15_CANDLE"):
                c_copy["metric"] = f"{canon}_M15_CANDLE"
            elif metric in ("SYMBOL_H1_CANDLE", f"{canon}_H1_CANDLE", "H1_CANDLE"):
                c_copy["metric"] = f"{canon}_H1_CANDLE"
            norm_list.append(c_copy)
        out[field] = norm_list
    return out


def process_trap_file(
    filepath: str,
    default_source: str = "TELEGRAM_DASHBOARD",
    w_state: Mapping[str, Any] | None = None,
) -> None:
    """Process multi-symbol traps partitioned by each trap's own symbol."""
    st = load_bot_state()
    if is_kill_switch_active(st) or not os.path.exists(filepath):
        return
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            traps = json.load(f)
    except Exception:
        return
    if not traps or not isinstance(traps, list):
        return

    registry = get_instrument_registry()
    remaining: list[dict[str, Any]] = []
    changed = False
    fired_magics: set[int] = set()
    now = time.time()
    trading_on = is_trading_enabled(st)

    for raw_trap in traps:
        if not isinstance(raw_trap, dict):
            changed = True
            continue
        magic = int(raw_trap.get("magic", 0))
        if magic > 0 and magic in fired_magics:
            changed = True
            continue

        raw_sym = str(raw_trap.get("symbol") or "").strip()
        if not raw_sym:
            log_warning(f"[NEXUS] Purged trap without explicit symbol in {filepath}")
            changed = True
            continue
        try:
            cfg = registry.resolve_tradable(raw_sym)
        except Exception as exc:
            log_warning(f"[NEXUS] Skipping non-tradable trap symbol '{raw_sym}': {exc}")
            remaining.append(raw_trap)
            continue

        trap = normalize_trap_condition_metrics(raw_trap, cfg.canonical)
        sym = cfg.broker_symbol
        name = str(trap.get("scenario_name", trap.get("name", "Nexus_Trap")))
        ot = str(trap.get("order_type", "BUY_LIMIT")).upper()
        is_sell = "SELL" in ot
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
        src = str(trap.get("source", default_source))

        # Tier-1 calendar blackout per instrument's calendar_currencies
        t1_blk, _ = is_in_tier1_no_trade_zone(cfg.calendar_currencies)
        if t1_blk:
            remaining.append(raw_trap)
            continue

        if (now - float(trap.get("created_at", now))) > 21600:
            log_warning(f"[NEXUS] [{name}] Purged Trap ({sym}): 6-Hour TTL Expired.")
            log_ledger_entry(
                source=src,
                event_type="TRAP_INVALIDATED",
                scenario_name=name,
                symbol=sym,
                order_type=ot,
                entry=entry,
                sl=sl,
                tp=tp,
                lot_size=lot,
                confidence=conf,
                risk_pct=risk,
                rr_ratio=rr,
                reason="6-Hour TTL Expired",
                magic=magic,
                digits=cfg.digits,
            )
            changed = True
            continue

        invalidated, reason = check_trap_invalidation(sym, trap)
        if invalidated:
            log_warning(f"[NEXUS] [{name}] Purged Trap ({sym}): {reason}")
            log_ledger_entry(
                source=src,
                event_type="TRAP_INVALIDATED",
                scenario_name=name,
                symbol=sym,
                order_type=ot,
                entry=entry,
                sl=sl,
                tp=tp,
                lot_size=lot,
                confidence=conf,
                risk_pct=risk,
                rr_ratio=rr,
                reason=reason,
                magic=magic,
                digits=cfg.digits,
            )
            changed = True
            continue

        inv_conds = trap.get("invalidation_conditions", [])
        if is_invalidation_met(sym, inv_conds, is_sell, trap):
            log_warning(f"[NEXUS] [{name}] Invalidation Condition Met ({sym})! Purging trap.")
            log_ledger_entry(
                source=src,
                event_type="TRAP_INVALIDATED",
                scenario_name=name,
                symbol=sym,
                order_type=ot,
                entry=entry,
                sl=sl,
                tp=tp,
                lot_size=lot,
                confidence=conf,
                risk_pct=risk,
                rr_ratio=rr,
                reason="JSON Invalidation Condition Met",
                magic=magic,
                digits=cfg.digits,
            )
            changed = True
            continue

        exec_conds = trap.get("execution_conditions", [])
        if are_all_conditions_met(sym, exec_conds, is_sell, trap):
            # Fail-closed gate: never dispatch new automated traps unless trading_enabled is strictly True
            if not trading_on:
                remaining.append(raw_trap)
                continue

            # Tier-1 per-symbol CB check
            sym_paused, _pause_rsn = is_symbol_cb_paused(cfg.canonical, w_state)
            if sym_paused:
                remaining.append(raw_trap)
                continue

            if 7700000 <= magic <= 7799999:
                blk, _blk_rsn = is_77_entry_blackout(cfg)
                if blk:
                    remaining.append(raw_trap)
                    continue

            limits_ok, _ = check_channel_position_limits(sym, magic, is_buy)
            if not limits_ok:
                remaining.append(raw_trap)
                continue

            log_info(f"[NEXUS] [{name}] Conditions & ATR Proximity Met ({sym})! Dispatching to MT5...")
            ok, msg = dispatch_scenario_order(
                symbol=sym,
                order_type_str=ot,
                entry=entry,
                sl=sl,
                tp=tp,
                lot=lot,
                magic=magic,
                max_spread_pts=max_sprd,
                scenario_name=name,
                confidence=conf,
                risk_pct=risk,
                source_label=src,
                raw_sl=raw_sl,
            )
            changed = True
            if ok:
                fired_magics.add(magic)
                remaining = [t for t in remaining if int(t.get("magic", 0)) != magic]
            else:
                log_error(f"[NEXUS] [{name}] Order execution failed ({sym}): {msg}")
        else:
            remaining.append(raw_trap)

    if changed:
        atomic_write_json(filepath, remaining)


# ---------------------------------------------------------------------------
# 6. MQL5 Override Sync & Multi-Symbol `live_positions_cache.json`
# ---------------------------------------------------------------------------


def prune_closed_trailing_overrides(open_tickets: set[int]) -> None:
    if mt5 is None:
        return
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
            tmp = f"{override_file}.tmp.{os.getpid()}"
            with open(tmp, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f, lineterminator="\n")
                for r in kept_rows:
                    writer.writerow(r)
            os.replace(tmp, override_file)
    except Exception:
        pass


def read_mql5_ratchet_and_override_states() -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
    ratchet_map: dict[int, dict[str, Any]] = {}
    override_map: dict[int, dict[str, Any]] = {}
    if mt5 is None:
        return ratchet_map, override_map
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
                            "status_text": row[2].strip(),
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
                            "value": float(row[2].strip()),
                        }
        except Exception:
            pass

    return ratchet_map, override_map


def update_live_positions_cache(enabled_instruments: Sequence[InstrumentConfig]) -> dict[str, Any]:
    """Write multi-symbol FX `live_positions_cache.json` with exact broker digits & pip spreads."""
    if mt5 is None:
        return {}
    initialize_isolated_mt5()
    registry = get_instrument_registry()
    acc = mt5.account_info()
    safe_eq = calculate_resulting_equity()

    positions = mt5.positions_get() or []
    open_ticket_set = {int(p.ticket) for p in positions}
    prune_closed_trailing_overrides(open_ticket_set)
    ratchet_map, override_map = read_mql5_ratchet_and_override_states()

    symbols_map: dict[str, dict[str, Any]] = {}
    for cfg in enabled_instruments:
        try:
            hyd = registry.hydrate(cfg.broker_symbol, mt5_client=mt5)
            d = hyd.digits
            spot_dec = round_price((hyd.bid + hyd.ask) / Decimal("2"), d)
            poc, vwap = get_intraday_poc_and_vwap(hyd.broker_symbol)
            try:
                m15_atr = get_m15_atr(hyd.broker_symbol, 14)
            except Exception:
                m15_atr = 0.0
            auto_b, auto_s, auto_tot = get_namespace_directional_counts(hyd.broker_symbol, 77)
            dash_b, dash_s, dash_tot = get_namespace_directional_counts(hyd.broker_symbol, 13)
            symbols_map[hyd.broker_symbol] = {
                "canonical": cfg.canonical,
                "alias": cfg.alias,
                "broker_symbol": hyd.broker_symbol,
                "digits": d,
                "pip_size": float(hyd.pip_size),
                "spot": float(spot_dec),
                "spot_formatted": format_fx_price(spot_dec, d),
                "spread_pips": round(float(hyd.spread_pips), 1),
                "poc": poc,
                "vwap": vwap,
                "m15_atr": m15_atr,
                "channel_counts": {
                    "auto_buys": auto_b,
                    "auto_sells": auto_s,
                    "auto_total": auto_tot,
                    "dash_buys": dash_b,
                    "dash_sells": dash_s,
                    "dash_total": dash_tot,
                },
            }
        except Exception as exc:
            log_warning(f"[NEXUS] Live cache hydration notice for {cfg.broker_symbol}: {exc}")

    pos_list: list[dict[str, Any]] = []
    manual_count = 0

    for p in positions:
        t_id = int(p.ticket)
        magic = int(p.magic)
        if magic == 0:
            manual_count += 1

        try:
            cfg_p = registry.resolve(p.symbol)
            d = cfg_p.digits
            pip_size = float(cfg_p.pip_size)
        except UnknownInstrumentError:
            s_info = mt5.symbol_info(p.symbol)
            d = int(s_info.digits) if s_info else 5
            pip_size = float(s_info.point) * 10.0 if (s_info and d in (3, 5)) else 0.0001

        is_buy = p.type == mt5.POSITION_TYPE_BUY
        open_p = float(round_price(p.price_open, d))
        cur_p = float(round_price(p.price_current, d))
        tp_p = float(round_price(p.tp, d)) if float(p.tp) > 0 else 0.0
        sl_p = float(round_price(p.sl, d)) if float(p.sl) > 0 else 0.0

        progress_pct = 0.0
        if tp_p > 0 and abs(tp_p - open_p) > pip_size:
            prof_dist = (cur_p - open_p) if is_buy else (open_p - cur_p)
            progress_pct = round((prof_dist / abs(tp_p - open_p)) * 100.0, 1)

        r_state = ratchet_map.get(t_id, {})
        ov_state = override_map.get(t_id)
        sym_atr = float((symbols_map.get(p.symbol) or {}).get("m15_atr", 0.0))

        if ov_state:
            if ov_state["mode"] == "ATR":
                trail_dist = float(round_price(sym_atr * ov_state["value"], d))
            else:
                trail_dist = float(round_price(ov_state["value"] * pip_size, d))
            status_label = f"Trail Override: {ov_state['mode']} {ov_state['value']} ({format_fx_price(trail_dist, d)})"
        elif (
            r_state.get("status_text")
            and int(r_state.get("stage_code", 0)) != 9
            and "override trail" not in str(r_state.get("status_text", "")).lower()
        ):
            status_label = r_state["status_text"]
        else:
            if progress_pct >= 90:
                status_label = "Stage 4: Free-Runner (+75% Floor)"
            elif progress_pct >= 75:
                status_label = "Stage 2: +50% Locked (75% Hit)"
            elif progress_pct >= 50:
                status_label = "Stage 1: +25% Locked (50% Hit)"
            else:
                status_label = "Stage 0: Initial Armor"

        pos_list.append(
            {
                "ticket": t_id,
                "symbol": p.symbol,
                "digits": d,
                "type": "BUY" if is_buy else "SELL",
                "volume": float(p.volume),
                "price_open": open_p,
                "price_current": cur_p,
                "sl": sl_p,
                "tp": tp_p,
                "profit": round(float(p.profit), 2),
                "magic": magic,
                "comment": p.comment,
                "progress_pct": progress_pct,
                "status_text": status_label,
                "override": ov_state,
            }
        )

    auto_b_all, auto_s_all, auto_tot_all = get_namespace_directional_counts("", 77)
    dash_b_all, dash_s_all, dash_tot_all = get_namespace_directional_counts("", 13)
    ndx_snap = get_intermarket_snapshot("NDX")
    vix_snap = get_intermarket_snapshot("VIX")

    primary_snap = next(iter(symbols_map.values()), {})
    cache = {
        "version": VERSION_TAG,
        "updated_at": time.time(),
        "symbols": symbols_map,
        "symbol": primary_snap.get("broker_symbol", ""),
        "spot": primary_snap.get("spot", 0.0),
        "spread_pips": primary_snap.get("spread_pips", 0.0),
        "poc": primary_snap.get("poc", 0.0),
        "vwap": primary_snap.get("vwap", 0.0),
        "m15_atr": primary_snap.get("m15_atr", 0.0),
        "balance": round(float(acc.balance), 2) if acc else 0.0,
        "equity": round(float(acc.equity), 2) if acc else 0.0,
        "safe_equity": safe_eq,
        "ndx_chg_pct": ndx_snap.get("chg_pct", 0.0),
        "vix_price": vix_snap.get("price", 0.0),
        "vix_chg_pct": vix_snap.get("chg_pct", 0.0),
        "channel_counts": {
            "auto_buys": auto_b_all,
            "auto_sells": auto_s_all,
            "auto_total": auto_tot_all,
            "dash_buys": dash_b_all,
            "dash_sells": dash_s_all,
            "dash_total": dash_tot_all,
            "manual_total": manual_count,
        },
        "positions": pos_list,
    }
    atomic_write_json(LIVE_POSITIONS_CACHE_FILE, cache)
    return cache


def run_watcher_tick() -> None:
    """Execute one complete multi-symbol watcher tick without writing `bot_state.json`."""
    registry = get_instrument_registry()
    enabled = registry.get_enabled_instruments()
    ws = load_watcher_state()

    enforce_friday_weekend_liquidation(enabled)
    for cfg in enabled:
        cleanup_expired_or_all_mt5_pending_orders(cfg.broker_symbol, force_all=False, max_age_sec=21600)
        enforce_isolated_oco(cfg.broker_symbol)

    dirty_armor = audit_and_armor_manual_mt5_positions(ws)
    enforce_manual_30pct_loss_cap()
    dirty_deals = monitor_closed_deals_and_circuit_breaker(ws)
    if dirty_armor or dirty_deals:
        save_watcher_state(ws)

    process_trap_file(VIRTUAL_TRAPS_FILE, "TELEGRAM_DASHBOARD", w_state=ws)
    process_trap_file(AUTO_TRAPS_FILE, "AUTO_SWARM", w_state=ws)

    if enabled:
        sync_mt5_terminal_state(enabled[0].broker_symbol)
    update_live_positions_cache(enabled)


def main_loop() -> None:
    initialize_isolated_mt5()
    st = load_bot_state()
    role = str(st.get("node_role", "NEXUS_MASTER")).upper()
    enabled_names = [c.broker_symbol for c in get_instrument_registry().get_enabled_instruments()]
    log_success(
        f"[NEXUS] Watcher ({VERSION_TAG}) Online | Role: {role} | "
        f"Active Pairs: {', '.join(enabled_names)} | Terminal: {st.get('terminal_exe_path')}"
    )

    while True:
        try:
            run_watcher_tick()
        except Exception as exc:
            log_error(f"[NEXUS] Watcher loop error: {exc}")
        time.sleep(2)


if __name__ == "__main__":
    main_loop()
