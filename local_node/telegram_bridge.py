import os
import csv
import time
import json
import math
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
    calculate_resulting_equity,
    compute_adaptive_sl_pad,
    ADDITIONAL_SL_BUFFER_USD
)
from execution import (
    TELEGRAM_BOT_TOKEN,
    ALLOWED_CHAT_ID,
    atomic_write_json,
    get_intermarket_snapshot,
    get_rsi_14,
    get_namespace_directional_counts,
    send_telegram_alert,
    HTTPS,
    SEP
)
from bookkeeper import LEDGER_FILE, get_latest_vault_debate, generate_telegram_report
from logger import log_info, log_success, log_warning, log_error

VERSION_TAG = "v10.5"

# Active Gemini API key locked to gemini-flash-latest (Flash-only retry, no Pro failover)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "<REDACTED_GEMINI_API_KEY>").strip()
GEMINI_MACRO_MODEL = os.getenv("GEMINI_MACRO_MODEL", "gemini-flash-latest").strip()

CALENDAR_CACHE_FILE = "ff_calendar_cache.json"
MACRO_DOSSIER_FILE = "macro_dossier.json"
MACRO_REFRESH_SECONDS = 14400  # 4-hour background refresh lifecycle


MACRO_DOSSIER_LOCK = threading.Lock()
MACRO_DEDUP_WINDOW_SECONDS = 60


def _v106_extract_compact_prior_memory(prev_summary: str, max_chars: int = 900) -> str:
    txt = str(prev_summary or "").strip()
    if not txt:
        return ""
    idx_1b = txt.find("### 1B")
    if idx_1b > 120:
        txt = txt[:idx_1b].strip()
    return txt[:max_chars].strip()


def _v106_safe_write_macro_dossier(dossier_obj: dict) -> bool:
    summary = str((dossier_obj or {}).get("summary", "")).strip()
    q_cnt = int((dossier_obj or {}).get("grounded_queries", 0) or 0)
    c_cnt = int((dossier_obj or {}).get("grounded_chunks", 0) or 0)
    has_start = ("1A" in summary) or ("1." in summary)
    has_end = ("### 6" in summary) or ("6." in summary) or ("Yield" in summary)
    if (q_cnt == 0 and c_cnt == 0) or len(summary) < 350 or "LIVE_TELEMETRY_ONLY" in summary or not (has_start and has_end):
        log_warning(
            f"[v10.6 DOSSIER GUARD] Blocked invalid/ungrounded write "
            f"(len={len(summary)}, queries={q_cnt}, chunks={c_cnt})."
        )
        return False
    atomic_write_json(MACRO_DOSSIER_FILE, dossier_obj)
    return True


def _v106_build_regime_guards_line(symbol: str, spot: float) -> str:
    try:
        h1_rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_H1, 0, 60)
        h1_ema50 = 0.0
        if h1_rates is not None and len(h1_rates) >= 50:
            closes = [float(r["close"]) for r in h1_rates]
            k = 2.0 / 51.0
            ema = sum(closes[:50]) / 50.0
            for c in closes[50:]:
                ema = (c - ema) * k + ema
            h1_ema50 = round(ema, 2)

        d1_rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_D1, 0, 15)
        today_chg = 0.0
        adr_pct = 0.0
        if d1_rates is not None and len(d1_rates) >= 2:
            d0 = d1_rates[-1]
            d_open = float(d0["open"])
            if d_open > 0:
                today_chg = round(((spot - d_open) / d_open) * 100.0, 2)
            prev_ranges = [float(r["high"]) - float(r["low"]) for r in d1_rates[:-1]]
            adr_14 = (sum(prev_ranges) / len(prev_ranges)) if prev_ranges else 45.0
            today_rng = float(d0["high"]) - float(d0["low"])
            adr_pct = round((today_rng / adr_14) * 100.0, 1) if adr_14 > 0 else 0.0

        xag_snap = get_intermarket_snapshot("XAGUSD")
        xag_chg = round(float(xag_snap.get("chg_pct", 0.0)), 2)
        adr_flag = "ADR_EXHAUSTED" if adr_pct >= 85.0 else "NORMAL"
        squeeze_flag = (
            "INTRADAY_SQUEEZE_OVERRIDE"
            if (h1_ema50 > 0 and spot > h1_ema50 and (today_chg >= 0.75 or xag_chg >= 1.50))
            else "NONE"
        )
        return (
            f"v10.6_Regime_Guards: H1_EMA50=${h1_ema50} | Today_Chg%={today_chg:+.2f}% | "
            f"XAGUSD_Chg%={xag_chg:+.2f}% | ADR_Used={adr_pct}% ({adr_flag}) | "
            f"Intraday_Squeeze_Override={squeeze_flag}"
        )
    except Exception:
        return "v10.6_Regime_Guards: UNAVAILABLE"


def _v106_background_dossier_watchdog():
    """Mon-Fri 08:00-22:00 GST background watchdog: auto-refreshes 4H Macro Dossier & pushes to Telegram."""
    time.sleep(15)
    while True:
        try:
            st = load_bot_state()
            if "RECEIVER" not in str(st.get("node_role", "")).upper():
                now_gst = get_now_gst()
                if now_gst.weekday() < 5 and (8 <= now_gst.hour <= 22):
                    needs_refresh = True
                    if os.path.exists(MACRO_DOSSIER_FILE):
                        try:
                            with open(MACRO_DOSSIER_FILE, "r", encoding="utf-8") as f:
                                cached = json.load(f)
                            ts = float(cached.get("epoch", cached.get("timestamp", 0.0)) or 0.0)
                            q_ok = (int(cached.get("grounded_queries", 0) or 0) > 0 or int(cached.get("grounded_chunks", 0) or 0) > 0)
                            if q_ok and (time.time() - ts) < MACRO_REFRESH_SECONDS and len(str(cached.get("summary", ""))) >= 350:
                                needs_refresh = False
                        except Exception:
                            needs_refresh = True
                    if needs_refresh:
                        log_info("[v10.6 4H WATCHDOG] Triggering scheduled 4-Hour Macro Dossier refresh...")
                        run_gemini_macro_agent(force=True, trigger_source="AUTO_4H_WATCHDOG", notify_telegram=True)
        except Exception as e:
            log_warning(f"[v10.6 4H WATCHDOG] notice: {e}")
        time.sleep(60)


def get_now_gst() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=4)


def send_telegram_text(chat_id: str, text: str):
    """Pure plain-text sender (no HTML/Markdown wrappers) for clean mobile copy-paste."""
    if not TELEGRAM_BOT_TOKEN or not chat_id:
        return
    url = f"{HTTPS}api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    chunk_size = 3900
    for i in range(0, len(text), chunk_size):
        part = text[i:i + chunk_size]
        try:
            requests.post(url, json={"chat_id": str(chat_id), "text": part}, timeout=15)
        except Exception as e:
            log_warning(f"send_telegram_text notice: {e}")


def send_telegram_media(chat_id: str, image_path: str, full_text: str):
    """
    Sends chart_sync.png as a native Telegram Photo (/sendPhoto) so you can directly
    tap 'Share' -> Gemini App on mobile without saving to gallery, followed by plain text.
    """
    if not TELEGRAM_BOT_TOKEN or not chat_id:
        return
    if image_path and os.path.exists(image_path):
        url_photo = f"{HTTPS}api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendPhoto"
        caption = full_text[:950] if len(full_text) <= 950 else full_text[:900] + "\n...(continued below)..."
        try:
            with open(image_path, "rb") as img_f:
                requests.post(
                    url_photo,
                    data={"chat_id": str(chat_id), "caption": caption},
                    files={"photo": img_f},
                    timeout=25
                )
        except Exception as e:
            log_warning(f"send_telegram_media photo error: {e}")
            send_telegram_text(chat_id, full_text)
            return

        if len(full_text) > 950:
            send_telegram_text(chat_id, full_text)
    else:
        send_telegram_text(chat_id, full_text)


def send_telegram_document(chat_id: str, filepath: str, caption: str = ""):
    if not TELEGRAM_BOT_TOKEN or not chat_id or not os.path.exists(filepath):
        return
    url_doc = f"{HTTPS}api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendDocument"
    try:
        with open(filepath, "rb") as doc_f:
            requests.post(
                url_doc,
                data={"chat_id": str(chat_id), "caption": caption[:900]},
                files={"document": doc_f},
                timeout=25
            )
    except Exception as e:
        log_warning(f"send_telegram_document notice: {e}")


def prepare_chart_and_capture(symbol: str, pdh: float, pdl: float, tier: str = "SNIPER", poc: float = 0.0) -> str:
    """Triggers PositionManager_V10.mq5 to draw Red PDH, Lime PDL, Gold POC and capture chart_sync.png."""
    initialize_isolated_mt5()
    t_info = mt5.terminal_info()
    if not t_info:
        return ""
    files_dir = os.path.join(t_info.data_path, "MQL5", "Files")
    os.makedirs(files_dir, exist_ok=True)
    cmd_file = os.path.join(files_dir, "cmd_screenshot.txt")
    img_file = os.path.join(files_dir, "chart_sync.png")

    if os.path.exists(img_file):
        try:
            os.remove(img_file)
        except Exception:
            pass

    try:
        with open(cmd_file, "w", encoding="utf-8") as f:
            f.write(f"{round(pdh, 2)},{round(pdl, 2)},{tier},{round(poc, 2)}")
    except Exception as e:
        log_warning(f"Could not write cmd_screenshot.txt: {e}")
        return ""

    for _ in range(30):
        time.sleep(0.25)
        if os.path.exists(img_file) and os.path.getsize(img_file) > 1024:
            time.sleep(0.15)
            return img_file
    return img_file if os.path.exists(img_file) else ""


def refresh_ff_calendar_cache() -> list:
    now = time.time()
    if os.path.exists(CALENDAR_CACHE_FILE):
        try:
            if (now - os.path.getmtime(CALENDAR_CACHE_FILE)) < 3600:
                with open(CALENDAR_CACHE_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception:
            pass

    urls = [
        f"{HTTPS}nfs.faireconomy.media/ff_calendar_thisweek.json",
        f"{HTTPS}cdn-nfs.faireconomy.media/ff_calendar_thisweek.json"
    ]
    for u in urls:
        try:
            r = requests.get(u, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, list):
                    atomic_write_json(CALENDAR_CACHE_FILE, data)
                    return data
        except Exception:
            pass

    if os.path.exists(CALENDAR_CACHE_FILE):
        try:
            with open(CALENDAR_CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return []


def get_weekly_usd_calendar(include_completed: bool = True) -> str:
    events = refresh_ff_calendar_cache()
    if not events:
        return (
            "WEEKLY USD ECONOMIC SCHEDULE (GST):\n"
            "  [A1. COMPLETED THIS WEEK]: Check Macro Dossier Section 1A below.\n"
            "  [A2. UPCOMING THIS WEEK]: No live calendar feed cached."
        )

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    completed_lines = []
    upcoming_lines = []

    for ev in events:
        if str(ev.get("country", "")).upper() != "USD":
            continue
        imp = str(ev.get("impact", ""))
        if imp not in ["High", "Medium"]:
            continue
        try:
            dt = datetime.datetime.fromisoformat(str(ev.get("date")))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            dt_gst = dt.astimezone(datetime.timezone(datetime.timedelta(hours=4)))
            day_str = dt_gst.strftime("%a %d/%m %H:%M GST")
            title = str(ev.get("title", "USD Event")).strip()
            fcst = str(ev.get("forecast") or "N/A").strip()
            prev = str(ev.get("previous") or "N/A").strip()
            actual = str(ev.get("actual") or "").strip()

            diff_mins = (dt - now_utc).total_seconds() / 60.0
            if diff_mins < -5:
                act_str = actual if actual else "See Verified Dossier Section 1A"
                completed_lines.append(
                    f"  - [COMPLETED | {day_str}] {title} (Impact: {imp}) | Actual: {act_str} | Fcst: {fcst} | Prev: {prev}"
                )
            else:
                hrs = round(diff_mins / 60.0, 1)
                tag = f"IN {int(diff_mins)}m" if diff_mins <= 120 else (f"TODAY (+{hrs}h)" if dt_gst.date() == get_now_gst().date() else "UPCOMING")
                upcoming_lines.append(
                    f"  - [{tag} | {day_str}] {title} (Impact: {imp}) | Fcst: {fcst} | Prev: {prev}"
                )
        except Exception:
            continue

    comp_block = "\n".join(completed_lines[-8:]) if completed_lines else "  - None completed yet this week."
    up_block = "\n".join(upcoming_lines[:8]) if upcoming_lines else "  - No remaining High/Medium USD releases this week."

    if not include_completed:
        return (
            "WEEKLY USD ECONOMIC SCHEDULE (GST):\n"
            "[A2. THIS WEEK'S UPCOMING USD RELEASES]:\n"
            f"{up_block}"
        )
    return (
        "WEEKLY USD ECONOMIC SCHEDULE (GST):\n"
        "[A1. THIS WEEK'S COMPLETED USD RELEASES]:\n"
        f"{comp_block}\n"
        "[A2. THIS WEEK'S UPCOMING USD RELEASES]:\n"
        f"{up_block}"
    )


def compute_zigzag_pivots(rates, depth: int = 3) -> list[str]:
    if rates is None or len(rates) < (depth * 2 + 1):
        return []
    pivots = []
    n = len(rates)
    for i in range(depth, n - depth):
        h = float(rates[i]["high"])
        l = float(rates[i]["low"])
        is_sh = all(h >= float(rates[j]["high"]) for j in range(i - depth, i + depth + 1) if j != i)
        is_sl = all(l <= float(rates[j]["low"]) for j in range(i - depth, i + depth + 1) if j != i)
        if is_sh:
            pivots.append(f"SH:${round(h, 2)}")
        elif is_sl:
            pivots.append(f"SL:${round(l, 2)}")
    dedup = []
    for p in pivots:
        if not dedup or dedup[-1][:2] != p[:2]:
            dedup.append(p)
        else:
            dedup[-1] = p
    return dedup[-6:]


def compute_ema(values: list[float], period: int) -> float:
    if not values:
        return 0.0
    if len(values) < period:
        return round(sum(values) / len(values), 2)
    k = 2.0 / (period + 1.0)
    ema = sum(values[:period]) / period
    for v in values[period:]:
        ema = (v * k) + (ema * (1.0 - k))
    return round(ema, 2)


def compute_h4_adx(h4_rates, period: int = 14) -> tuple[float, float, float]:
    """Computes Wilder's ADX(14), +DI, and -DI on H4 candles to detect Strong Trend vs Range."""
    if h4_rates is None or len(h4_rates) < (period * 2 + 2):
        return 20.0, 20.0, 20.0
    trs, pdms, mdms = [], [], []
    for i in range(1, len(h4_rates)):
        h = float(h4_rates[i]["high"])
        l = float(h4_rates[i]["low"])
        ph = float(h4_rates[i - 1]["high"])
        pl = float(h4_rates[i - 1]["low"])
        pc = float(h4_rates[i - 1]["close"])
        tr = max(h - l, abs(h - pc), abs(l - pc))
        up_move = h - ph
        dn_move = pl - l
        pdm = up_move if (up_move > dn_move and up_move > 0) else 0.0
        mdm = dn_move if (dn_move > up_move and dn_move > 0) else 0.0
        trs.append(tr)
        pdms.append(pdm)
        mdms.append(mdm)

    if len(trs) < period * 2:
        return 20.0, 20.0, 20.0

    tr_s = sum(trs[:period])
    p_s = sum(pdms[:period])
    m_s = sum(mdms[:period])
    dx_list = []
    last_pdi, last_mdi = 20.0, 20.0

    for i in range(period, len(trs)):
        tr_s = tr_s - (tr_s / period) + trs[i]
        p_s = p_s - (p_s / period) + pdms[i]
        m_s = m_s - (m_s / period) + mdms[i]
        if tr_s > 0:
            pdi = (p_s / tr_s) * 100.0
            mdi = (m_s / tr_s) * 100.0
            last_pdi, last_mdi = pdi, mdi
            denom = pdi + mdi
            dx = (abs(pdi - mdi) / denom) * 100.0 if denom > 0 else 0.0
            dx_list.append(dx)

    if not dx_list:
        return 20.0, round(last_pdi, 1), round(last_mdi, 1)

    adx = sum(dx_list[:period]) / min(period, len(dx_list))
    for dx in dx_list[period:]:
        adx = ((adx * (period - 1)) + dx) / period
    return round(adx, 1), round(last_pdi, 1), round(last_mdi, 1)


def get_htf_macro_structure_and_regime(symbol: str, spot: float, d1_rates, h4_rates) -> dict:
    """
    v10.5 Multi-Year HTF Structural Anchor & Trend Regime Engine:
    - Scans 250 D1 bars (~1 year), 104 W1 bars (2 years), and 36 MN1 bars (3 years).
    - Computes D1 EMA 20/50/200, H4 ADX(14), Consecutive D1 Closes, and Trend_Regime.
    - Extracts unbroken Weekly/Monthly Demand & Supply shelves + $50 Institutional Round Numbers
      & D1 Fib Extensions when Gold enters extreme multi-month lows/highs.
    """
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol

    d1_long = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_D1, 0, 250)
    w1_long = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_W1, 0, 104)
    mn_long = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_MN1, 0, 36)

    d1_closes = [float(r["close"]) for r in d1_long] if d1_long is not None else []
    ema20 = compute_ema(d1_closes, 20) if d1_closes else spot
    ema50 = compute_ema(d1_closes, 50) if d1_closes else spot
    ema200 = compute_ema(d1_closes, 200) if d1_closes else spot

    # Consecutive D1 directional closes (completed bars)
    consec_dir = "0 FLAT"
    if d1_long is not None and len(d1_long) >= 3:
        closed_d1 = d1_long[:-1]
        last_bear = float(closed_d1[-1]["close"]) < float(closed_d1[-1]["open"])
        cnt = 0
        for r in reversed(closed_d1[-10:]):
            is_b = float(r["close"]) < float(r["open"])
            if is_b == last_bear:
                cnt += 1
            else:
                break
        consec_dir = f"{cnt} RED (BEAR)" if last_bear else f"{cnt} GREEN (BULL)"

    adx14, pdi14, mdi14 = compute_h4_adx(h4_rates, 14)

    if adx14 >= 28.0 and spot < ema20 and mdi14 > pdi14:
        trend_regime = "STRONG_BEAR_TREND"
    elif adx14 >= 28.0 and spot > ema20 and pdi14 > mdi14:
        trend_regime = "STRONG_BULL_TREND"
    elif spot < ema20 and ema20 <= ema50:
        trend_regime = "TRENDING_BEAR"
    elif spot > ema20 and ema20 >= ema50:
        trend_regime = "TRENDING_BULL"
    else:
        trend_regime = "RANGE_BALANCED"

    # Extract multi-year Weekly (2Y) & Monthly (3Y) structural swing lows/highs
    htf_lows = set()
    htf_highs = set()

    for rates_arr, depth in [(w1_long, 2), (mn_long, 1)]:
        if rates_arr is None or len(rates_arr) < (depth * 2 + 1):
            continue
        for i in range(depth, len(rates_arr) - depth):
            l_val = round(float(rates_arr[i]["low"]), 2)
            h_val = round(float(rates_arr[i]["high"]), 2)
            if all(l_val <= float(rates_arr[j]["low"]) for j in range(i - depth, i + depth + 1) if j != i):
                htf_lows.add(l_val)
            if all(h_val >= float(rates_arr[j]["high"]) for j in range(i - depth, i + depth + 1) if j != i):
                htf_highs.add(h_val)

    # Filter distinct shelves spaced at least $8 apart
    def dedup_levels(lvls, reverse=False, min_gap=8.0, limit=4):
        ordered = sorted(lvls, reverse=reverse)
        kept = []
        for x in ordered:
            if not kept or abs(x - kept[-1]) >= min_gap:
                kept.append(x)
            if len(kept) >= limit:
                break
        return kept

    weekly_demand = dedup_levels([x for x in htf_lows if x < spot - 2.0], reverse=True, min_gap=10.0, limit=4)
    weekly_supply = dedup_levels([x for x in htf_highs if x > spot + 2.0], reverse=False, min_gap=10.0, limit=4)

    # Macro Air-Pocket Fallback: Institutional $50 Round Numbers + D1 Swing Fib Extensions
    round_dn = [float(math.floor((spot - 1.0) / 50.0) * 50.0 - (50.0 * k)) for k in range(3)]
    round_up = [float(math.ceil((spot + 1.0) / 50.0) * 50.0 + (50.0 * k)) for k in range(3)]

    fib_ext_str = "N/A"
    if d1_long is not None and len(d1_long) >= 20:
        recent_20 = d1_long[-20:]
        hi20 = round(max(float(r["high"]) for r in recent_20), 2)
        lo20 = round(min(float(r["low"]) for r in recent_20), 2)
        rng = hi20 - lo20
        if rng > 10.0:
            if spot < ema20:
                f127 = round(hi20 - (1.272 * rng), 2)
                f161 = round(hi20 - (1.618 * rng), 2)
                fib_ext_str = f"Bear Ext 1.272=${f127} | 1.618=${f161}"
            else:
                f127 = round(lo20 + (1.272 * rng), 2)
                f161 = round(lo20 + (1.618 * rng), 2)
                fib_ext_str = f"Bull Ext 1.272=${f127} | 1.618=${f161}"

    # 52-Week Extreme Check
    yr_high = round(max(float(r["high"]) for r in d1_long), 2) if d1_long is not None and len(d1_long) > 0 else spot
    yr_low = round(min(float(r["low"]) for r in d1_long), 2) if d1_long is not None and len(d1_long) > 0 else spot
    ext_zone_flag = "AT_52W_LOW_BREAKDOWN" if spot <= (yr_low + 15.0) else ("AT_52W_HIGH_BREAKOUT" if spot >= (yr_high - 15.0) else "WITHIN_52W_BAND")

    return {
        "ema20": ema20,
        "ema50": ema50,
        "ema200": ema200,
        "h4_adx": adx14,
        "h4_pdi": pdi14,
        "h4_mdi": mdi14,
        "consec_d1": consec_dir,
        "trend_regime": trend_regime,
        "weekly_demand": weekly_demand,
        "weekly_supply": weekly_supply,
        "round_dn": round_dn,
        "round_up": round_up,
        "fib_ext_str": fib_ext_str,
        "yr_high": yr_high,
        "yr_low": yr_low,
        "ext_zone_flag": ext_zone_flag
    }


def get_structural_extremes_and_ladders(symbol: str, spot: float) -> dict:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol

    d1_rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_D1, 0, 20)
    h4_rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_H4, 0, 50)
    m15_rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M15, 0, 96)
    w1_rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_W1, 0, 5)

    today_high, today_low = spot + 10.0, spot - 10.0
    pdh, pdl = spot + 25.0, spot - 25.0
    adr_14 = 85.0

    if d1_rates is not None and len(d1_rates) >= 2:
        today_bar = d1_rates[-1]
        prev_bar = d1_rates[-2]
        today_high = round(float(today_bar["high"]), 2)
        today_low = round(float(today_bar["low"]), 2)
        pdh = round(float(prev_bar["high"]), 2)
        pdl = round(float(prev_bar["low"]), 2)
        closed_d1 = d1_rates[:-1][-14:]
        if len(closed_d1) > 0:
            adr_14 = round(sum(float(r["high"]) - float(r["low"]) for r in closed_d1) / len(closed_d1), 2)

    pwh, pwl = pdh, pdl
    if w1_rates is not None and len(w1_rates) >= 2:
        pwh = round(float(w1_rates[-2]["high"]), 2)
        pwl = round(float(w1_rates[-2]["low"]), 2)

    htf = get_htf_macro_structure_and_regime(sym, spot, d1_rates, h4_rates)

    candidate_levels = {today_high, today_low, pdh, pdl, pwh, pwl}
    for x in htf["weekly_demand"]:
        candidate_levels.add(x)
    for x in htf["weekly_supply"]:
        candidate_levels.add(x)
    if h4_rates is not None:
        for r in h4_rates[-16:]:
            candidate_levels.add(round(float(r["high"]), 2))
            candidate_levels.add(round(float(r["low"]), 2))
    def _space_rungs(levels, reverse=False, min_gap=3.0, limit=4):
        ordered = sorted(levels, reverse=reverse)
        kept = []
        for lvl in ordered:
            if not kept or abs(lvl - kept[-1]) >= min_gap:
                kept.append(lvl)
            if len(kept) >= limit:
                break
        return kept

    upper_ladder = _space_rungs([lvl for lvl in candidate_levels if lvl > spot + 1.00], reverse=False, min_gap=3.0, limit=4)
    lower_ladder = _space_rungs([lvl for lvl in candidate_levels if lvl < spot - 1.00], reverse=True, min_gap=3.0, limit=4)

    # Air-Pocket Guarantee: If price is in uncharted territory (< 3 rungs), backfill with $50 Institutional Round Levels
    if len(lower_ladder) < 3:
        for rn in htf["round_dn"]:
            if rn < spot - 1.0 and rn not in lower_ladder:
                lower_ladder.append(rn)
        lower_ladder = sorted(lower_ladder, reverse=True)[:4]

    if len(upper_ladder) < 3:
        for rn in htf["round_up"]:
            if rn > spot + 1.0 and rn not in upper_ladder:
                upper_ladder.append(rn)
        upper_ladder = sorted(upper_ladder)[:4]

    d1_zz = compute_zigzag_pivots(d1_rates, depth=2) if d1_rates is not None else []
    h4_zz = compute_zigzag_pivots(h4_rates, depth=2) if h4_rates is not None else []

    today_range = round(max(0.1, today_high - today_low), 2)
    adr_pct = round((today_range / adr_14) * 100.0, 1) if adr_14 > 0 else 50.0

    return {
        "today_high": today_high,
        "today_low": today_low,
        "today_range": today_range,
        "adr_14": adr_14,
        "adr_pct": adr_pct,
        "pdh": pdh,
        "pdl": pdl,
        "pwh": pwh,
        "pwl": pwl,
        "upper_ladder": upper_ladder,
        "lower_ladder": lower_ladder,
        "d1_zz": d1_zz,
        "h4_zz": h4_zz,
        "htf": htf,
        "d1_rates": d1_rates,
        "h4_rates": h4_rates,
        "m15_rates": m15_rates
    }


def format_candle_arrays(d1_rates, h4_rates, m15_rates) -> str:
    lines = ["TIER-1 MACRO (D1 Candles):"]
    if d1_rates is not None:
        d1_slice = d1_rates[-5:]
        for idx, r in enumerate(d1_slice):
            dt = datetime.datetime.fromtimestamp(int(r["time"]), datetime.timezone.utc).strftime("%d/%m %H:%M")
            tag = " [FORMING]" if idx == len(d1_slice) - 1 else ""
            lines.append(f"[{dt}] O:{round(float(r['open']), 2)} H:{round(float(r['high']), 2)} L:{round(float(r['low']), 2)} C:{round(float(r['close']), 2)} V:{int(r['tick_volume'])}{tag}")

    lines.append("\nTIER-2 SWING (H4 Candles):")
    if h4_rates is not None:
        h4_slice = h4_rates[-8:]
        for idx, r in enumerate(h4_slice):
            dt = datetime.datetime.fromtimestamp(int(r["time"]), datetime.timezone.utc).strftime("%d/%m %H:%M")
            tag = " [FORMING]" if idx == len(h4_slice) - 1 else ""
            lines.append(f"[{dt}] O:{round(float(r['open']), 2)} H:{round(float(r['high']), 2)} L:{round(float(r['low']), 2)} C:{round(float(r['close']), 2)} V:{int(r['tick_volume'])}{tag}")

    lines.append("\nTIER-3 MICRO (M15 Candles):")
    if m15_rates is not None:
        m15_slice = m15_rates[-15:]
        for idx, r in enumerate(m15_slice):
            dt = datetime.datetime.fromtimestamp(int(r["time"]), datetime.timezone.utc).strftime("%H:%M")
            tag = " [FORMING]" if idx == len(m15_slice) - 1 else ""
            lines.append(f"[{dt}] O:{round(float(r['open']), 2)} H:{round(float(r['high']), 2)} L:{round(float(r['low']), 2)} C:{round(float(r['close']), 2)} V:{int(r['tick_volume'])}{tag}")

    return "\n".join(lines)


def get_past_three_closed_trades_summary() -> str:
    initialize_isolated_mt5()
    now_u = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
    deals = mt5.history_deals_get(now_u - datetime.timedelta(days=5), now_u)
    if not deals:
        return "  - No recent closed trades."
    out_deals = [d for d in deals if d.entry == mt5.DEAL_ENTRY_OUT][-3:]
    if not out_deals:
        return "  - No recent closed trades."
    lines = []
    for d in out_deals:
        pnl = round(float(d.profit) + float(d.swap) + float(d.commission), 2)
        tag = "WIN" if pnl >= 0 else "LOSS"
        lines.append(f"  - Ticket #{d.ticket} (Magic {d.magic}): {tag} (${pnl}) @ ${round(float(d.price), 2)}")
    return "\n".join(lines)


def get_active_session_label() -> str:
    now_gst = get_now_gst()
    h = now_gst.hour
    if 2 <= h < 11:
        return "Asian Session (Low Liquidity / Range-Bound — Apply Asian Confidence Cap <= 55 unless major breakout)"
    if 11 <= h < 16:
        return "London Session (High Liquidity European Expansion Window)"
    if 16 <= h < 21:
        return "London / New York Overlap (Peak Institutional Volatility & Equity Open Window)"
    return "Late New York Session (Tapering Liquidity)"


def is_tech_margin_call_stress(ndx: dict, vix: dict) -> bool:
    """Trigger margin-call risk ONLY when BOTH NDX is down (<= -1.0%) AND VIX is elevated (>= 20.0)."""
    ndx_chg = float((ndx or {}).get("chg_pct", 0.0) or 0.0)
    vix_lvl = float((vix or {}).get("price", 0.0) or 0.0)
    return (ndx_chg <= -1.0) and (vix_lvl >= 20.0)


def run_gemini_macro_agent(force: bool = False, news_note: str = "", trigger_source: str = "AUTO_4H", notify_telegram: bool = True) -> str:
    if news_note and str(news_note).strip():
        force = True
    """
    v10.5 Stateful 6-Pillar Macro Dossier Engine (Flash-Only Retry):
    - Carries forward the existing macro_dossier.json so verified prints are never overwritten with 'UNVERIFIED'.
    - Structures Section 1 into 1A (Weekly Completed/Upcoming), 1B (Same-Indicator 3-Print Trend), and 1C (Historical Reaction).
    - Locks Section 5 to live deterministic NDX/VIX Regime_Flag.
    """
    now = time.time()
    prev_summary = ""
    prev_updated_gst = "None"

    if os.path.exists(MACRO_DOSSIER_FILE):
        try:
            with open(MACRO_DOSSIER_FILE, "r", encoding="utf-8") as f:
                cached = json.load(f)
            prev_summary = str(cached.get("summary", "")).strip()
            prev_updated_gst = str(cached.get("updated_gst", "Recent"))
            age = now - float(cached.get("timestamp", cached.get("epoch", 0.0)))
            if (not force) and age < MACRO_REFRESH_SECONDS and len(prev_summary) > 120:
                return f"[BACKGROUND 6-PILLAR MACRO DOSSIER (Updated {prev_updated_gst})]\n{prev_summary}"
        except Exception:
            pass

    cal_text = get_weekly_usd_calendar()
    dxy = get_intermarket_snapshot("DXY")
    us10y = get_intermarket_snapshot("US10Y")
    us02y = get_intermarket_snapshot("US02Y")
    xag = get_intermarket_snapshot("XAGUSD")
    ndx = get_intermarket_snapshot("NDX")
    vix = get_intermarket_snapshot("VIX")

    live_regime_flag = "TECH_MARGIN_CALL_LIQUIDATION" if is_tech_margin_call_stress(ndx, vix) else "NORMAL"
    clean_note = str(news_note or "").strip()

    models_to_try = [GEMINI_MACRO_MODEL, "gemini-flash-latest"]
    seen = []
    for m in models_to_try:
        if m and m not in seen:
            seen.append(m)

    with MACRO_DOSSIER_LOCK:
        # Lock-safe re-read of macro_dossier.json to eliminate startup/manual race conditions
        disk_cached = {}
        if os.path.exists(MACRO_DOSSIER_FILE):
            try:
                with open(MACRO_DOSSIER_FILE, "r", encoding="utf-8") as cf:
                    disk_cached = json.load(cf)
            except Exception:
                disk_cached = {}

        if isinstance(disk_cached, dict) and disk_cached.get("summary"):
            prev_summary = str(disk_cached.get("summary", "")).strip()
            prev_updated_gst = str(disk_cached.get("updated_gst", prev_updated_gst))
            disk_ts = float(disk_cached.get("epoch", disk_cached.get("timestamp", 0.0)) or 0.0)
            disk_q = int(disk_cached.get("grounded_queries", 0) or 0)
            disk_c = int(disk_cached.get("grounded_chunks", 0) or 0)
            disk_model = str(disk_cached.get("model", GEMINI_MACRO_MODEL))
            disk_usage = str(disk_cached.get("usage", ""))
            disk_age = time.time() - disk_ts
            if (not clean_note) and (disk_q > 0 or disk_c > 0) and len(prev_summary) >= 350 and disk_age < MACRO_DEDUP_WINDOW_SECONDS:
                log_info(f"[v10.6 MACRO DEDUP] Reusing verified grounded dossier saved {int(disk_age)}s ago (queries={disk_q}, chunks={disk_c}).")
                return (
                    f"[BACKGROUND 6-PILLAR MACRO DOSSIER (Verified {prev_updated_gst} | {trigger_source} -> DEDUP)]\n"
                    f"Model: {disk_model} (search=True | queries={disk_q} | chunks={disk_c} | {disk_usage})\n\n"
                    f"{prev_summary}"
                )

        compact_prior = _v106_extract_compact_prior_memory(prev_summary, max_chars=900)
        prior_memory_block = (
            f"\n[PRIOR VERIFIED ACTUALS (Updated {prev_updated_gst} - Preserve verified numbers)]:\n{compact_prior}\n"
            if compact_prior else ""
        )
        breaking_news_block = (
            f"\n[URGENT MANUAL BREAKING NEWS ALERT - MUST VERIFY VIA GOOGLE SEARCH & SCORE XAUUSD IMPACT]:\n{clean_note}\n"
            if clean_note else ""
        )

        now_gst_dt = get_now_gst()
        prompt = (
            f"Current Date/Time: {now_gst_dt.strftime('%d-%m-%Y %H:%M GST')} ({now_gst_dt.strftime('%B %Y')}).\n"
            f"Live Intermarket Telemetry: DXY={dxy['price']} ({dxy['chg_pct']}%), US10Y={us10y['price']}%, "
            f"US02Y={us02y['price']}%, XAGUSD=${xag['price']} ({xag['chg_pct']}%), "
            f"NDX={ndx['price']} ({ndx['chg_pct']}%), VIX={vix['price']} ({vix['chg_pct']}%), "
            f"Live_Regime_Flag={live_regime_flag}.\n\n"
            f"{cal_text}\n"
            f"{prior_memory_block}"
            f"{breaking_news_block}\n"
            "You are an institutional XAUUSD Macro Strategist.\n"
            "MANDATORY GROUNDING RULE: You MUST invoke Google Search right now BEFORE writing your response to verify "
            "actual published figures for every completed US economic release this week, latest Fed speaker remarks, "
            "central bank gold flows, and any Breaking News alert. NEVER invent, estimate, or guess economic actuals from memory.\n"
            "STRICT DENSITY RULE: Keep the ENTIRE briefing crisp, factual, and <= 450 words total (1-3 tight bullets per section).\n"
            "Use these EXACT section headers:\n\n"
            "### 1A. This Week's USD Releases (Completed Actuals & Upcoming)\n"
            "- Completed USD events (verified Actual vs Forecast, Surprise Delta) and remaining High/Med upcoming releases.\n\n"
            "### 1B. Key Tier-1 Indicator 3-Print Trend (T-2 -> T-1 -> T-0)\n"
            "- Last 3 sequential prints of this week's primary Tier-1 driver + trajectory label (ACCELERATING / STICKY / COOLING).\n\n"
            "### 1C. Historical XAUUSD & DXY Reaction\n"
            "- Concise 2-bullet summary of prior vs latest release 15-60m impulse and 24-48h follow-through.\n\n"
            "### 2. Current Week Tier-1 & Fed Policy Synthesis\n"
            "- 2 sentences on FOMC pricing, Fed guidance, real-rate headwinds, and any Breaking News impact.\n\n"
            "### 3. Sovereign, BRICS & Physical Floor\n"
            "- PBoC/EM reserve buying + SGE premium; end with `Sovereign_Floor_Status: [STRONG_PHYSICAL_BID / NEUTRAL / ETF_OUTFLOW_DRAG]`.\n\n"
            "### 4. COT Institutional Bias\n"
            "- CFTC Managed Money net-long contracts, weekly delta, and squeeze/de-risked status.\n\n"
            "### 5. Cross-Asset Margin Call & Geopolitical Radar\n"
            f"- NDX ({ndx['price']}, {ndx['chg_pct']}%) & VIX ({vix['price']}) + geopolitical drivers. "
            f"MUST end with `Liquidation_vs_Haven_Regime: [{live_regime_flag}]`.\n\n"
            "### 6. Yield, DXY & Silver Regime + Verdict\n"
            "- US02Y/US10Y pressure, DXY, and Silver (XAGUSD) lead/lag confirmation.\n"
            "- End with one exact summary line: `Macro_Verdict: Bias=[BULLISH / BEARISH / NEUTRAL] | Macro_Score=[0-100]`."
        )

        fresh_text = ""
        fresh_model = ""
        fresh_queries = 0
        fresh_chunks = 0
        usage_str = ""

        for model_name in seen:
            for attempt in [1, 2]:
                url = f"{HTTPS}generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
                body = {
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "tools": [{"google_search": {}}],
                    "generationConfig": {
                        "temperature": 0.15,
                        "maxOutputTokens": 8192,
                        "thinkingConfig": {"thinkingLevel": "LOW"}
                    }
                }
                try:
                    r = requests.post(url, json=body, timeout=75)
                    if r.status_code != 200:
                        log_warning(f"Macro Agent HTTP {r.status_code} on {model_name}(attempt={attempt}): {r.text[:180]}")
                        time.sleep(3)
                        continue
                    data = r.json()
                    um = data.get("usageMetadata", {}) or {}
                    p_tok = um.get("promptTokenCount", 0)
                    c_tok = um.get("candidatesTokenCount", 0)
                    t_tok = um.get("thoughtsTokenCount", 0)
                    usage_str = f"in={p_tok} | out={c_tok} | think={t_tok}"

                    cands = data.get("candidates", [])
                    if not cands:
                        log_warning(f"Macro Agent returned 0 candidates on {model_name}(attempt={attempt})")
                        time.sleep(3)
                        continue

                    cand0 = cands[0]
                    finish_reason = str(cand0.get("finishReason", "STOP")).upper()
                    gm = cand0.get("groundingMetadata", {}) or {}
                    q_cnt = len(gm.get("webSearchQueries") or [])
                    ch_cnt = len(gm.get("groundingChunks") or [])

                    parts = cand0.get("content", {}).get("parts", [])
                    text_out = "\n".join(
                        p.get("text", "") for p in parts if ("text" in p and not p.get("thought", False))
                    ).strip()

                    log_info(
                        f"[v10.6 MACRO USAGE] {model_name} (attempt={attempt} | search=True | queries={q_cnt} | chunks={ch_cnt}) "
                        f"| finish={finish_reason} | {usage_str} | chars={len(text_out)}"
                    )

                    if finish_reason == "MAX_TOKENS":
                        log_warning(f"[v10.6 MACRO TRUNCATION BLOCKED] Hit MAX_TOKENS on {model_name}; retrying...")
                        time.sleep(3)
                        continue

                    if q_cnt == 0 and ch_cnt == 0:
                        log_warning(
                            f"[v10.6 UNGROUNDED BLOCKED] {model_name} attempt {attempt} skipped Google Search "
                            "(queries=0, chunks=0) - rejecting hallucination risk & retrying..."
                        )
                        time.sleep(3)
                        continue

                    if len(text_out) >= 350:
                        fresh_text = text_out
                        fresh_model = model_name
                        fresh_queries = q_cnt
                        fresh_chunks = ch_cnt
                        break
                    else:
                        log_warning(f"[v10.6 MACRO SHORT OUTPUT] Ignoring short response ({len(text_out)} chars) on {model_name}")
                except Exception as e:
                    log_warning(f"Macro Agent API exception on {model_name}(attempt={attempt}): {e}")
                    time.sleep(3)
            if fresh_text:
                break

        if fresh_text:
            upd_str = get_now_gst().strftime("%d-%m-%Y %H:%M GST")
            now_ts = time.time()
            dossier_obj = {
                "version": "v10.6",
                "model": fresh_model,
                "trigger_source": trigger_source,
                "updated_gst": upd_str,
                "timestamp": now_ts,
                "epoch": now_ts,
                "grounded_queries": fresh_queries,
                "grounded_chunks": fresh_chunks,
                "usage": usage_str,
                "summary": fresh_text
            }
            saved_ok = _v106_safe_write_macro_dossier(dossier_obj)
            if saved_ok:
                log_success(
                    f"[v10.6 MACRO DOSSIER] Verified 6-Pillar Briefing saved via {fresh_model} "
                    f"(queries={fresh_queries} | chunks={fresh_chunks} | {usage_str})"
                )
                note_tag = f" | Note: {clean_note[:80]}" if clean_note else ""
                meta_line = f"Model: {fresh_model} (search=True | queries={fresh_queries} | chunks={fresh_chunks} | {usage_str})"
                formatted = (
                    f"[BACKGROUND 6-PILLAR MACRO DOSSIER (Updated {upd_str} | {trigger_source}{note_tag})]\n"
                    f"{meta_line}\n\n"
                    f"{fresh_text}"
                )
                if notify_telegram and ALLOWED_CHAT_ID:
                    try:
                        tg_msg = (
                            f"[MACRO DOSSIER REFRESHED | {upd_str} | {trigger_source}{note_tag}]\n"
                            f"{meta_line}\n\n"
                            f"{fresh_text}"
                        )
                        send_telegram_text(ALLOWED_CHAT_ID, tg_msg)
                    except Exception as tg_e:
                        log_warning(f"Macro dossier Telegram push notice: {tg_e}")
                return formatted

    if prev_summary:
        return f"[BACKGROUND 6-PILLAR MACRO DOSSIER (Cached Verified {prev_updated_gst})]\n{prev_summary}"
    return "[BACKGROUND 6-PILLAR MACRO DOSSIER]\nMacro Dossier unavailable (search grounding required); rely on live Session State & Intermarket rates."


def build_headless_telemetry(trigger_reason: str = "MANUAL_SYNC", symbol: str = "", force_macro_refresh: bool = False) -> str:
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)
    spot = round((info.bid + info.ask) / 2.0, 2) if info else 0.0
    spread_pips = round((info.ask - info.bid) * 10.0, 1) if info else 3.5

    poc, vwap = get_intraday_poc_and_vwap(sym)
    m15_atr = get_m15_atr(sym, 14)
    ext = get_structural_extremes_and_ladders(sym, spot)
    htf = ext["htf"]

    m15_rsi14 = get_rsi_14(sym, mt5.TIMEFRAME_M15)
    m15_closes = [float(r["close"]) for r in ext["m15_rates"]] if ext.get("m15_rates") is not None else []
    m15_ema20 = compute_ema(m15_closes, 20) if m15_closes else spot
    m15_ema50 = compute_ema(m15_closes, 50) if m15_closes else spot
    regime_guards_line = _v106_build_regime_guards_line(sym, spot)

    auto_b, auto_s, auto_tot = get_namespace_directional_counts(sym, 77)
    dash_b, dash_s, dash_tot = get_namespace_directional_counts(sym, 13)

    dxy = get_intermarket_snapshot("DXY")
    us10y = get_intermarket_snapshot("US10Y")
    us02y = get_intermarket_snapshot("US02Y")
    xag = get_intermarket_snapshot("XAGUSD")
    ndx = get_intermarket_snapshot("NDX")
    vix = get_intermarket_snapshot("VIX")

    def _st(snap):
        return " [STALE]" if snap.get("stale", False) else ""

    regime_flag = "TECH_MARGIN_CALL_RISK" if is_tech_margin_call_stress(ndx, vix) else "NORMAL"
    up_str = ", ".join(f"${x}" for x in ext["upper_ladder"]) if ext["upper_ladder"] else f"${ext['pdh']}"
    dn_str = ", ".join(f"${x}" for x in ext["lower_ladder"]) if ext["lower_ladder"] else f"${ext['pdl']}"
    d1_zz_str = " -> ".join(ext["d1_zz"]) if ext["d1_zz"] else "N/A"
    h4_zz_str = " -> ".join(ext["h4_zz"]) if ext["h4_zz"] else "N/A"

    w_dem_str = ", ".join(f"${x}" for x in htf["weekly_demand"]) if htf["weekly_demand"] else "AIR_POCKET (Use $50 Round Levels)"
    w_sup_str = ", ".join(f"${x}" for x in htf["weekly_supply"]) if htf["weekly_supply"] else "AIR_POCKET (Use $50 Round Levels)"
    rnd_dn_str = ", ".join(f"${x:.0f}" for x in htf["round_dn"])

    session_state = (
        f"[SESSION_STATE v10.6.2]\n"
        f"Timestamp: {get_now_gst().strftime('%d-%m-%Y %H:%M GST')}\n"
        f"Trigger_Reason: {trigger_reason}\n"
        f"Active_Session: {get_active_session_label()}\n"
        f"Symbol: {sym} | Spot_Price: ${spot} (Spread: {spread_pips} pips) | Daily_POC: ${poc} | Session_VWAP: ${vwap}\n"
        f"Channel_Capacity: Auto_77XX={auto_tot}/3 ({auto_b}L/{auto_s}S) | Playbook_13XX={dash_tot}/3 ({dash_b}L/{dash_s}S)\n"
        f"Intraday_Extremes: Today_High=${ext['today_high']} | Today_Low=${ext['today_low']}\n"
        f"Intraday_Volatility: M15_ATR=${m15_atr} | Today_Range=${ext['today_range']} ({ext['adr_pct']}% of 14D_ADR=${ext['adr_14']})\n"
        f"Intraday_Momentum: M15_RSI(14)={m15_rsi14} | M15_EMA20=${m15_ema20} | M15_EMA50=${m15_ema50}\n"
        f"Key_Ceiling_PDH: ${ext['pdh']} | Key_Floor_PDL: ${ext['pdl']}\n"
        f"Weekly_Extremes: PWH: ${ext['pwh']} | PWL: ${ext['pwl']}\n"
        f"Upper_Resistance_Ladder: {up_str}\n"
        f"Lower_Support_Ladder: {dn_str}\n"
        f"D1_ZigZag_Pivots: {d1_zz_str}\n"
        f"H4_ZigZag_Pivots: {h4_zz_str}\n"
        f"[HTF_MACRO_STRUCTURE_&_REGIME]\n"
        f"{regime_guards_line}\n"
        f"Trend_Regime: {htf['trend_regime']} | H4_ADX(14): {htf['h4_adx']} (+DI:{htf['h4_pdi']} / -DI:{htf['h4_mdi']}) | D1_Streak: {htf['consec_d1']}\n"
        f"D1_Moving_Averages: EMA20=${htf['ema20']} | EMA50=${htf['ema50']} | EMA200=${htf['ema200']}\n"
        f"52W_Band: High=${htf['yr_high']} | Low=${htf['yr_low']} | Status={htf['ext_zone_flag']}\n"
        f"MultiYear_Weekly_Monthly_Demand_Shelves (2Y-3Y Below Spot): {w_dem_str}\n"
        f"MultiYear_Weekly_Monthly_Supply_Shelves (2Y-3Y Above Spot): {w_sup_str}\n"
        f"Institutional_Round_Numbers_Below: {rnd_dn_str} | {htf['fib_ext_str']}\n"
        f"Live_Intermarket_Rates_&_Bullion: DXY={dxy['price']} ({dxy['chg_pct']}%, H:{dxy['high']}/L:{dxy['low']}){_st(dxy)} | "
        f"US10Y={us10y['price']}% ({us10y['chg_pct']}%){_st(us10y)} | US02Y={us02y['price']}%{_st(us02y)} | "
        f"XAGUSD=${xag['price']} ({xag['chg_pct']}%, H:${xag['high']}/L:${xag['low']}){_st(xag)}\n"
        f"Cross_Asset_Equity_&_Margin_Radar: NDX={ndx['price']} ({ndx['chg_pct']}%){_st(ndx)} | VIX={vix['price']} ({vix['chg_pct']}%){_st(vix)} | Regime_Flag={regime_flag}\n"
        f"[/SESSION_STATE]"
    )

    macro_block = run_gemini_macro_agent(
        force=force_macro_refresh,
        trigger_source=trigger_reason,
        notify_telegram=(trigger_reason not in ("TELEGRAM_SNIPER_SYNC", "TELEGRAM_MACRO_SYNC"))
    )
    has_grounded_dossier = ("### 1A" in macro_block) and ("unavailable" not in macro_block.lower())
    cal_block = get_weekly_usd_calendar(include_completed=not has_grounded_dossier)
    candles_block = format_candle_arrays(ext["d1_rates"], ext["h4_rates"], ext["m15_rates"])

    return f"{session_state}\n\n{cal_block}\n\n{macro_block}\n\n{candles_block}"


def build_manual_trader_brief(symbol: str = "") -> tuple[str, str]:
    """
    v10.5 Instant Manual Trader HUD (/brief or /levels):
    Includes Trend_Regime, H4 ADX, D1 EMA 20/50/200, Multi-Year Demand Shelves,
    5-Row Key Levels Ladder, and Manual Auto-Armor SL/TP Preview.
    """
    initialize_isolated_mt5()
    sym = resolve_active_symbol(symbol) if not symbol else symbol
    info = mt5.symbol_info(sym)
    spot = round((info.bid + info.ask) / 2.0, 2) if info else 0.0
    spread_pips = round((info.ask - info.bid) * 10.0, 1) if info else 3.5
    live_spread = round(info.ask - info.bid, 2) if info else 0.35

    poc, vwap = get_intraday_poc_and_vwap(sym)
    m15_atr = get_m15_atr(sym, 14)
    ext = get_structural_extremes_and_ladders(sym, spot)
    htf = ext["htf"]
    img_path = prepare_chart_and_capture(sym, ext["pdh"], ext["pdl"], tier="SNIPER", poc=poc)

    vault = get_latest_vault_debate()
    macro_bias = "NEUTRAL"
    macro_score = "50"
    sov_floor = "STRONG_PHYSICAL_BID"
    if vault and isinstance(vault.get("raw_ai_response"), list) and len(vault["raw_ai_response"]) > 0:
        try:
            ag3 = json.loads(vault["raw_ai_response"][-1].get("content", "{}"))
            ms = ag3.get("macro_summary", {})
            macro_bias = ms.get("bias", macro_bias)
            macro_score = str(ms.get("macro_score", ms.get("score", macro_score)))
            sov_floor = ms.get("sovereign_floor", sov_floor)
        except Exception:
            pass

    upper_val = round(max(poc, vwap), 2)
    lower_val = round(min(poc, vwap), 2)
    if htf["trend_regime"] == "STRONG_BEAR_TREND":
        pos_state = f"STRONG BEAR TREND (H4 ADX {htf['h4_adx']} | Spot < D1 EMA20 ${htf['ema20']})"
        verdict = f"DO NOT KNIFE-CATCH LONGS — Sell rallies into ${lower_val}–${upper_val}; next HTF demand: {', '.join(f'${x}' for x in htf['weekly_demand'][:2]) or '$50 round levels'}"
    elif htf["trend_regime"] == "STRONG_BULL_TREND":
        pos_state = f"STRONG BULL TREND (H4 ADX {htf['h4_adx']} | Spot > D1 EMA20 ${htf['ema20']})"
        verdict = f"DO NOT FADE RALLIES — Buy pullbacks into ${lower_val}–${upper_val}; next HTF supply: {', '.join(f'${x}' for x in htf['weekly_supply'][:2]) or '$50 round levels'}"
    elif spot < lower_val:
        pos_state = f"BELOW VALUE (Spot ${spot} < POC ${poc} & VWAP ${vwap})"
        verdict = f"BEARISH CONTROL — Sell rallies into ${lower_val}–${upper_val} or fade sweeps at ${ext['today_low']} / ${ext['pdl']}"
    elif spot > upper_val:
        pos_state = f"ABOVE VALUE (Spot ${spot} > POC ${poc} & VWAP ${vwap})"
        verdict = f"BULLISH CONTROL — Buy pullbacks into ${lower_val}–${upper_val} or fade spikes at ${ext['today_high']} / ${ext['pdh']}"
    else:
        pos_state = f"INSIDE VALUE COIL (Between ${lower_val} and ${upper_val})"
        verdict = f"EQUILIBRIUM COIL — Wait for M15 close above ${upper_val} (Buy) or below ${lower_val} (Sell)"

    min_breath = max(5.00, round(0.85 * m15_atr, 2))
    buy_cands = [lvl for lvl in [poc, ext["today_low"]] if 0 < lvl <= (spot - min_breath)]
    raw_buy_sl = max(buy_cands) if buy_cands else round(spot - max(min_breath, round(1.10 * m15_atr, 2)), 2)
    armor_buy_sl = round(raw_buy_sl - (2.0 * live_spread), 2)
    buy_risk = round(abs(spot - armor_buy_sl), 2)
    armor_buy_tp = round(spot + max(round(buy_risk * 1.80, 2), round(1.50 * m15_atr, 2)), 2)

    sell_cands = [lvl for lvl in [poc, ext["today_high"]] if lvl >= (spot + min_breath)]
    raw_sell_sl = min(sell_cands) if sell_cands else round(spot + max(min_breath, round(1.10 * m15_atr, 2)), 2)
    armor_sell_sl = round(raw_sell_sl + (2.0 * live_spread), 2)
    sell_risk = round(abs(armor_sell_sl - spot), 2)
    armor_sell_tp = round(spot - max(round(sell_risk * 1.80, 2), round(1.50 * m15_atr, 2)), 2)

    up_str = " -> ".join(f"${x}" for x in ext["upper_ladder"]) if ext["upper_ladder"] else f"${ext['today_high']}"
    dn_str = " -> ".join(f"${x}" for x in ext["lower_ladder"]) if ext["lower_ladder"] else f"${ext['today_low']}"
    w_dem_str = ", ".join(f"${x}" for x in htf["weekly_demand"][:3]) if htf["weekly_demand"] else ", ".join(f"${x:.0f}" for x in htf["round_dn"])

    dxy = get_intermarket_snapshot("DXY")
    us10y = get_intermarket_snapshot("US10Y")
    xag = get_intermarket_snapshot("XAGUSD")
    ndx = get_intermarket_snapshot("NDX")
    vix = get_intermarket_snapshot("VIX")

    hud_text = (
        f"🎯 [MANUAL TRADER HUD v10.5 | {get_now_gst().strftime('%d-%m-%Y %H:%M GST')}]\n"
        f"• Spot: ${spot} (Spread: {spread_pips}p) | M15 ATR: ${m15_atr} | ADR: {ext['adr_pct']}% (${ext['today_range']}/${ext['adr_14']})\n"
        f"• HTF Regime: {htf['trend_regime']} | H4 ADX: {htf['h4_adx']} | D1 Streak: {htf['consec_d1']}\n"
        f"• D1 EMAs: 20=${htf['ema20']} | 50=${htf['ema50']} | 200=${htf['ema200']}\n\n"
        f"🧭 SIMPLE BIAS & EXECUTIVE VERDICT\n"
        f"• Macro Bias: {macro_bias} (Score: {macro_score}/100 | Floor: {sov_floor})\n"
        f"• Dominance: {pos_state}\n"
        f"• Verdict: {verdict}\n\n"
        f"🏛️ 5-ROW INSTITUTIONAL KEY LEVELS LADDER\n"
        f"1. HTF Ceiling (PDH / PWH) : ${ext['pdh']} (PDH) | ${ext['pwh']} (PWH)\n"
        f"2. Immediate Supply Ladder : {up_str} (Today High: ${ext['today_high']})\n"
        f"3. Value Axis (POC / VWAP) : ${poc} (Daily POC) | ${vwap} (Session VWAP)\n"
        f"4. Immediate Demand Ladder : {dn_str} (Today Low: ${ext['today_low']})\n"
        f"5. 2Y-3Y HTF Demand Shelves: {w_dem_str} | {htf['fib_ext_str']}\n\n"
        f"🛡️ MANUAL AUTO-ARMOR PREVIEW (Only applies if SL == 0)\n"
        f"• If Manual SELL @ ${spot} -> Auto SL: ${armor_sell_sl} (${sell_risk} risk) | 1.8R TP: ${armor_sell_tp}\n"
        f"• If Manual BUY  @ ${spot} -> Auto SL: ${armor_buy_sl} (${buy_risk} risk) | 1.8R TP: ${armor_buy_tp}\n"
        f"• Intermarket: DXY {dxy['price']} ({dxy['chg_pct']}%) | US10Y {us10y['price']}% | XAG ${xag['price']} | NDX {ndx['chg_pct']}% (VIX {vix['price']})"
    )
    return img_path, hud_text


def apply_telegram_trailing_to_all_open_positions(mode: str, val: float) -> str:
    initialize_isolated_mt5()
    positions = mt5.positions_get()
    if not positions:
        return "⚠️ No open MT5 positions to modify."

    t_info = mt5.terminal_info()
    if not t_info:
        return "⚠️ MT5 Terminal Info unavailable."
    override_file = os.path.join(t_info.data_path, "MQL5", "Files", "trailing_overrides.csv")

    if mode == "LOCK_BE":
        locked = []
        for p in positions:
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
                locked.append(f"#{p.ticket} -> ${be_sl}")
        return f"🛡️ Locked Breakeven (+$0.25) on {len(locked)} position(s): {', '.join(locked)}" if locked else "⚠️ Positions must be >+$0.25 in profit to lock BE."

    existing = {}
    if os.path.exists(override_file):
        try:
            with open(override_file, "r", encoding="utf-8", errors="ignore") as f:
                for row in csv.reader(f):
                    if len(row) >= 3 and row[0].strip().isdigit():
                        existing[int(row[0].strip())] = (row[1].strip().upper(), float(row[2].strip()))
        except Exception:
            pass

    tickets_touched = []
    for p in positions:
        t_id = int(p.ticket)
        tickets_touched.append(f"#{t_id}")
        if mode == "CLEAR" or val <= 0:
            existing.pop(t_id, None)
        else:
            existing[t_id] = (mode, round(float(val), 2))

    tmp = f"{override_file}.tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        for t_id, (m_str, v_num) in existing.items():
            writer.writerow([t_id, m_str, v_num])
    os.replace(tmp, override_file)

    if mode == "CLEAR":
        return f"🔄 Cleared Trailing Overrides on {', '.join(tickets_touched)} (Reverted to 4-Stage Profit Ratchet)."
    return f"🔥 Armed {mode} = {val} Trailing Override on {', '.join(tickets_touched)}."


def handle_telegram_command(chat_id: str, text: str):
    cmd_parts = text.strip().split()
    cmd = cmd_parts[0].lower().split("@")[0]

    if cmd in ["/start", "/help"]:
        help_msg = (
            "🤖 MT5 UNIFIED SNIPER v10.5 — TELEGRAM COMMANDS\n\n"
            "📊 MANUAL TRADING & KEY LEVELS:\n"
            "• /brief (or /levels) — Instant Bias, Trend Regime (H4 ADX / D1 EMAs), 5-Row Ladder & Multi-Year Demand Shelves\n"
            "• /lock_be — Lock +$0.25 Breakeven on all open positions\n"
            "• /trail_atr 1.5 — Trail all open positions by 1.5x M15 ATR\n"
            "• /trail_pips 30 — Trail all open positions by 30 pips ($3.00)\n"
            "• /clear_trail — Revert open positions to 4-Stage Profit Ratchet\n\n"
            "🧠 AI TELEMETRY & DOSSIER SYNC (Hard Refresh):\n"
            "• /sniper_sync — Hard-refreshes 6-Pillar Macro Dossier + M15 Chart + Full v10.5 Multi-Year Telemetry\n"
            "• /macro_sync — Hard-refreshes 6-Pillar Macro Dossier + H4 Chart + Full v10.5 Telemetry\n"
            "• /refresh_dossier [optional news] (or /agent_sync) — Force-refresh & display the 6-Pillar Macro Dossier only\n"
            "• /cloud_sync — Trigger an immediate Cloud Brain 3-Agent Swarm run\n\n"
            "📒 AUDIT & REPORTS:\n"
            "• /report [days] — Detailed Performance Audit (e.g. /report, /report 3, /report 14, /report 30)\n"
            "• /export_ledger — Download swarm_ledger.csv"
        )
        send_telegram_text(chat_id, help_msg)
        return

    if cmd in ["/brief", "/levels"]:
        send_telegram_text(chat_id, "🎯 Building v10.5 Manual Trader HUD & Multi-Year Key Levels...")
        img_path, hud_text = build_manual_trader_brief()
        send_telegram_media(chat_id, img_path, hud_text)
        return

    if cmd == "/sniper_sync":
        send_telegram_text(chat_id, "🔄 Hard-refreshing 6-Pillar Macro Dossier & capturing M15 Sniper Chart...")
        sym = resolve_active_symbol()
        poc, _ = get_intraday_poc_and_vwap(sym)
        info = mt5.symbol_info(sym)
        spot = round((info.bid + info.ask) / 2.0, 2) if info else 0.0
        ext = get_structural_extremes_and_ladders(sym, spot)
        img_path = prepare_chart_and_capture(sym, ext["pdh"], ext["pdl"], tier="SNIPER", poc=poc)
        telem = build_headless_telemetry("TELEGRAM_SNIPER_SYNC", sym, force_macro_refresh=True)
        send_telegram_media(chat_id, img_path, telem)
        return

    if cmd == "/macro_sync":
        send_telegram_text(chat_id, "🔄 Hard-refreshing 6-Pillar Macro Dossier & capturing H4 Macro Chart...")
        sym = resolve_active_symbol()
        poc, _ = get_intraday_poc_and_vwap(sym)
        info = mt5.symbol_info(sym)
        spot = round((info.bid + info.ask) / 2.0, 2) if info else 0.0
        ext = get_structural_extremes_and_ladders(sym, spot)
        img_path = prepare_chart_and_capture(sym, ext["pdh"], ext["pdl"], tier="MACRO", poc=poc)
        telem = build_headless_telemetry("TELEGRAM_MACRO_SYNC", sym, force_macro_refresh=True)
        send_telegram_media(chat_id, img_path, telem)
        return

    if cmd in ["/agent_sync", "/refresh_dossier", "/dossier"]:
        split_msg = text.strip().split(None, 1)
        news_note = split_msg[1].strip() if len(split_msg) > 1 else ""
        if news_note:
            send_telegram_text(chat_id, f"[REFRESH] Running live grounded 6-Pillar Macro Dossier refresh with note: {news_note}")
        else:
            send_telegram_text(chat_id, "[REFRESH] Running live grounded 6-Pillar Macro & Economic Dossier refresh...")
        dossier = run_gemini_macro_agent(
            force=True,
            news_note=news_note,
            trigger_source="MANUAL_TELEGRAM",
            notify_telegram=False
        )
        send_telegram_text(chat_id, dossier)
        return

    if cmd in ["/cloud_sync", "/swarm_now"]:
        send_telegram_text(chat_id, "🧠 Triggering immediate Cloud Brain 3-Agent Swarm Analysis...")
        try:
            from autonomous_engine import run_swarm_analysis
            threading.Thread(target=run_swarm_analysis, args=("TELEGRAM_MANUAL_SWARM", False), daemon=True).start()
        except Exception as e:
            send_telegram_text(chat_id, f"❌ Could not spawn Cloud Brain run: {e}")
        return

    if cmd == "/lock_be":
        msg = apply_telegram_trailing_to_all_open_positions("LOCK_BE", 0.0)
        send_telegram_text(chat_id, msg)
        return

    if cmd == "/trail_atr":
        val = float(cmd_parts[1]) if len(cmd_parts) > 1 else 1.5
        msg = apply_telegram_trailing_to_all_open_positions("ATR", val)
        send_telegram_text(chat_id, msg)
        return

    if cmd == "/trail_pips":
        val = float(cmd_parts[1]) if len(cmd_parts) > 1 else 30.0
        msg = apply_telegram_trailing_to_all_open_positions("PIPS", val)
        send_telegram_text(chat_id, msg)
        return

    if cmd == "/clear_trail":
        msg = apply_telegram_trailing_to_all_open_positions("CLEAR", 0.0)
        send_telegram_text(chat_id, msg)
        return

    if cmd == "/report":
        days = 7
        if len(cmd_parts) > 1:
            try:
                days = max(1, min(365, int(cmd_parts[1])))
            except Exception:
                days = 7

        initialize_isolated_mt5()
        sym = resolve_active_symbol()
        acc = mt5.account_info()
        positions = mt5.positions_get() or []
        bal = round(float(acc.balance), 2) if acc else 0.0
        eq = round(float(acc.equity), 2) if acc else 0.0
        flt = round(eq - bal, 2)
        safe_eq = calculate_resulting_equity(sym)
        m_lvl = round(float(acc.margin_level), 1) if (acc and acc.margin_level) else 0.0

        pos_lines = [
            f"  • #{p.ticket} ({p.symbol}) {'BUY' if p.type == mt5.POSITION_TYPE_BUY else 'SELL'} {p.volume}L @ ${round(p.price_open, 2)} | SL:${round(p.sl, 2)} | TP:${round(p.tp, 2)} | PnL:${round(p.profit, 2):+.2f}"
            for p in positions
        ]
        live_header = (
            f"💼 [LIVE ACCOUNT SNAPSHOT | {get_now_gst().strftime('%d-%m-%Y %H:%M GST')}]\n"
            f"• Balance: ${bal:.2f} | Equity: ${eq:.2f} (Floating: ${flt:+.2f})\n"
            f"• True Safe Equity: ${safe_eq:.2f} | Margin Level: {m_lvl}%\n"
            f"• Open Positions ({len(positions)}):\n"
            + ("\n".join(pos_lines) if pos_lines else "  None")
        )
        ledger_audit = generate_telegram_report(days=days, symbol=sym)
        send_telegram_text(chat_id, f"{live_header}\n\n{ledger_audit}")
        return

    if cmd == "/export_ledger":
        if os.path.exists(LEDGER_FILE):
            send_telegram_document(chat_id, LEDGER_FILE, caption="📒 swarm_ledger.csv forensic export")
        else:
            send_telegram_text(chat_id, "⚠️ No swarm_ledger.csv file found yet.")
        return


def poll_telegram_updates():
    initialize_isolated_mt5()
    st = load_bot_state()
    if "RECEIVER" in str(st.get("node_role", "")).upper():
        log_warning("⏸️ [TELEGRAM BRIDGE v10.5] Disabled on RECEIVER_SLAVE node to prevent polling clash.")
        return

    log_success("📲 Telegram Bridge v10.5 Online (/report [days], /brief, Multi-Year HTF Structure, Hard Refresh)...")
    threading.Thread(target=_v106_background_dossier_watchdog, daemon=True).start()
    offset = 0
    url = f"{HTTPS}api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates"

    while True:
        try:
            r = requests.get(url, params={"offset": offset, "timeout": 25}, timeout=(10, 32))
            if r.status_code == 200:
                updates = r.json().get("result", [])
                for u in updates:
                    offset = int(u["update_id"]) + 1
                    msg = u.get("message") or u.get("edited_message") or {}
                    chat_id = str(msg.get("chat", {}).get("id", ""))
                    text = str(msg.get("text", "")).strip()
                    if chat_id == ALLOWED_CHAT_ID and text.startswith("/"):
                        threading.Thread(target=handle_telegram_command, args=(chat_id, text), daemon=True).start()
        except Exception as e:
            safe_e = str(e).replace(TELEGRAM_BOT_TOKEN, "<REDACTED>") if TELEGRAM_BOT_TOKEN else str(e)
            log_warning(f"Telegram polling notice: {safe_e}")
            time.sleep(4)
        time.sleep(1)


if __name__ == "__main__":
    poll_telegram_updates()