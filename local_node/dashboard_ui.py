"""[NEXUS] Single-node lightweight AJAX Command Center HTML renderer.

Pure Python stdlib module (zero external UI frameworks or bundlers; optimized
for the 3.61 GB usable RAM VPS):
- Multi-symbol FX Crosshairs HUD / Watchlist with exact broker digits (no `$` on FX prices).
- Currency Bucket directional exposure & 6.0% Portfolio Open Risk meter.
- Per-symbol Two-Tier Circuit Breaker pills (read-only `watcher_state.json`).
- Dynamic Model Switcher + Thinking Level controls (`MACRO_MODEL`, `SWARM_MODEL`,
  `HIGH_CONVICTION_MODEL`, `MACRO_THINKING_LEVEL`, `SWARM_THINKING_LEVEL`).
- Fail-closed `trading_enabled` & `outbound_copy_enabled` safety switches.
- Explicit symbol selector on the Manual Playbook Deployer (no silent default).
- Zero raw secret tokens embedded in HTML (relies on HttpOnly session cookie).
"""

from __future__ import annotations

import html
import json
from typing import Any, Mapping, Sequence


MODEL_PRESETS = (
    "gemini-helium",
    "gemini-4-neon",
    "gemini-2.5-pro",
    "gemini-2.5-flash",
)
THINKING_LEVELS = ("LOW", "MEDIUM", "HIGH")


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def _fmt_fx(val: Any, digits: int = 5) -> str:
    try:
        num = float(val or 0.0)
    except Exception:
        return f"{0.0:.{digits}f}"
    return f"{num:.{digits}f}"


def render_positions_rows(
    positions: Sequence[Mapping[str, Any]],
    symbols_telemetry: Mapping[str, Mapping[str, Any]] | None = None,
) -> str:
    if not positions:
        return (
            "<tr><td colspan='8' style='text-align:center; color:#94a3b8; padding:18px;'>"
            "No open positions on MT5 terminal. Armed traps &amp; watchers are standing by."
            "</td></tr>"
        )

    sym_map = symbols_telemetry or {}
    rows: list[str] = []
    for p in positions:
        t_id = int(p.get("ticket", 0))
        sym = str(p.get("symbol", ""))
        snap = sym_map.get(sym) or {}
        digits = int(p.get("digits", snap.get("digits", 5)))
        m15_atr = float(snap.get("m15_atr", 0.0))
        atr_075 = _fmt_fx(m15_atr * 0.75, digits)
        atr_100 = _fmt_fx(m15_atr * 1.00, digits)
        atr_150 = _fmt_fx(m15_atr * 1.50, digits)

        magic = int(p.get("magic", 0))
        if 7700000 <= magic <= 7799999:
            ch_badge = f"<span class='badge badge-auto'>AUTO #{magic}</span>"
        elif 1300000 <= magic <= 1399999:
            ch_badge = f"<span class='badge badge-dash'>PLAYBOOK #{magic}</span>"
        else:
            ch_badge = "<span class='badge badge-manual'>MANUAL #0</span>"

        is_buy = str(p.get("type", "BUY")).upper() == "BUY"
        dir_badge = "<span class='dir-buy'>BUY</span>" if is_buy else "<span class='dir-sell'>SELL</span>"
        pnl = float(p.get("profit", 0.0))
        pnl_cls = "pnl-pos" if pnl >= 0 else "pnl-neg"
        prog = float(p.get("progress_pct", 0.0))
        status_txt = _esc(p.get("status_text", "Stage 0: Initial Armor"))

        open_s = _fmt_fx(p.get("price_open", 0.0), digits)
        cur_s = _fmt_fx(p.get("price_current", 0.0), digits)
        sl_val = float(p.get("sl", 0.0) or 0.0)
        tp_val = float(p.get("tp", 0.0) or 0.0)
        sl_s = _fmt_fx(sl_val, digits) if sl_val > 0 else "NONE (UNPROTECTED)"
        tp_s = _fmt_fx(tp_val, digits) if tp_val > 0 else "-"

        rows.append(
            f"""
        <tr>
          <td><b>#{t_id}</b><br>{ch_badge}</td>
          <td><b>{_esc(sym)}</b><br><small style='color:#94a3b8;'>{digits}d</small></td>
          <td>{dir_badge}<br><b>{float(p.get('volume', 0.0)):.2f}</b> lots</td>
          <td>Entry: <b>{open_s}</b><br>Now: <b>{cur_s}</b></td>
          <td>SL: <span style='color:#f87171'>{sl_s}</span><br>TP: <span style='color:#4ade80'>{tp_s}</span></td>
          <td class='{pnl_cls}'><b>${pnl:+.2f}</b><br><small>{prog:.1f}% to TP</small></td>
          <td><span class='status-pill'>{status_txt}</span></td>
          <td>
            <div class='trail-toolbar'>
              <button type='button' class='btn-mini btn-atr' title='Trail 0.75x ATR ({atr_075})' onclick="submitTrailing({t_id}, 'TRAIL_ATR', 0.75)">0.75x ATR</button>
              <button type='button' class='btn-mini btn-atr' title='Trail 1.0x ATR ({atr_100})' onclick="submitTrailing({t_id}, 'TRAIL_ATR', 1.0)">1.0x ATR</button>
              <button type='button' class='btn-mini btn-atr' title='Trail 1.5x ATR ({atr_150})' onclick="submitTrailing({t_id}, 'TRAIL_ATR', 1.5)">1.5x ATR</button>
              <input type='number' id='pip_in_{t_id}' class='pip-input' value='20' step='any' min='1' style='width:54px; padding:3px 5px; background:#0f172a; color:#fff; border:1px solid #334155; border-radius:4px; font-size:11px;'>
              <button type='button' class='btn-mini btn-pip' onclick="submitTrailing({t_id}, 'TRAIL_PIPS', document.getElementById('pip_in_{t_id}').value)">Trail Pips</button>
              <button type='button' class='btn-mini btn-be' onclick="submitTrailing({t_id}, 'LOCK_BE', 0)">Lock BE</button>
              <button type='button' class='btn-mini btn-clear' onclick="submitTrailing({t_id}, 'CLEAR_TRAIL', 0)">Reset</button>
              <button type='button' class='btn-mini btn-warn' onclick="submitPositionAction({t_id}, 'CLOSE_50')">50%</button>
              <button type='button' class='btn-mini btn-danger' onclick="submitPositionAction({t_id}, 'CLOSE_FULL')">Close</button>
            </div>
          </td>
        </tr>
        """
        )
    return "".join(rows)


def render_traps_rows(
    a_traps: Sequence[Mapping[str, Any]],
    v_traps: Sequence[Mapping[str, Any]],
) -> str:
    combined = [
        ("auto", idx, t)
        for idx, t in enumerate(a_traps if isinstance(a_traps, (list, tuple)) else [])
    ] + [
        ("manual", idx, t)
        for idx, t in enumerate(v_traps if isinstance(v_traps, (list, tuple)) else [])
    ]
    if not combined:
        return (
            "<tr><td colspan='9' style='text-align:center; color:#94a3b8; padding:14px;'>"
            "No pending virtual traps armed."
            "</td></tr>"
        )

    rows: list[str] = []
    for src_key, idx, t in combined:
        t_sym = str(t.get("symbol") or t.get("canonical_symbol") or "")
        digits = int(t.get("digits", 5))
        t_name = _esc(t.get("scenario_name", t.get("name", "NEXUS_Trap")))
        t_ot = _esc(t.get("order_type", "BUY_LIMIT"))
        t_entry = _fmt_fx(t.get("entry_price", 0.0), digits)
        t_sl = _fmt_fx(t.get("stop_loss", 0.0), digits)
        t_tp = _fmt_fx(t.get("chosen_tp", t.get("take_profit", t.get("take_profit_1", 0.0))), digits)
        t_lot = float(t.get("lot_size", 0.0))
        t_rr = float(t.get("rr_ratio", 0.0))
        t_conf = int(t.get("confidence_score", 75))
        t_magic = int(t.get("magic", 0))
        conds = t.get("execution_conditions") or []
        cond_str = (
            ", ".join(
                f"{_esc(c.get('operator'))} @ {_fmt_fx(c.get('target_value', 0.0), digits)}"
                for c in conds
                if isinstance(c, Mapping)
            )
            if conds
            else "Zone Touch"
        )
        badge_cls = "badge-auto" if src_key == "auto" else "badge-dash"

        rows.append(
            f"""
        <tr>
          <td><b>{_esc(t_sym)}</b></td>
          <td><span class='badge {badge_cls}'>#{t_magic}</span> <b>{t_name}</b></td>
          <td><b>{t_ot}</b></td>
          <td><b>{t_entry}</b></td>
          <td style='color:#f87171'>{t_sl}</td>
          <td style='color:#4ade80'>{t_tp}</td>
          <td><b>{t_lot:.2f}</b> lots <small>({t_conf}% | R:R {t_rr:.2f})</small></td>
          <td><small>{cond_str}</small></td>
          <td><a href='/cancel_single_trap/{src_key}/{idx}' class='btn-mini btn-danger' style='text-decoration:none;'>Cancel</a></td>
        </tr>
        """
        )
    return "".join(rows)


def _render_watchlist_cards(symbols_telemetry: Mapping[str, Mapping[str, Any]]) -> str:
    if not symbols_telemetry:
        return "<div class='hud-box'><div class='hud-label'>FX Watchlist</div><div class='hud-val'>No enabled instruments</div></div>"

    cards: list[str] = []
    for b_sym, s in symbols_telemetry.items():
        canon = _esc(s.get("canonical", b_sym))
        alias = _esc(s.get("alias", ""))
        digits = int(s.get("digits", 5))
        spot_s = _esc(s.get("spot_formatted", _fmt_fx(s.get("spot", 0.0), digits)))
        spread_pips = float(s.get("spread_pips", 0.0))
        poc_s = _esc(s.get("poc_formatted", _fmt_fx(s.get("poc", 0.0), digits)))
        vwap_s = _esc(s.get("vwap_formatted", _fmt_fx(s.get("vwap", 0.0), digits)))
        atr_s = _esc(s.get("m15_atr_formatted", _fmt_fx(s.get("m15_atr", 0.0), digits)))
        cb_paused = bool(s.get("cb_paused", False))
        cb_losses = int(s.get("cb_consecutive_losses", 0))
        cb_pill = (
            "<span class='state-tag state-paused'>CB PAUSED</span>"
            if cb_paused
            else "<span class='state-tag state-on'>CB ARMED</span>"
        )
        cards.append(
            f"""
        <div class='hud-box' data-symbol='{_esc(b_sym)}'>
          <div style='display:flex; justify-content:space-between; align-items:center;'>
            <span class='hud-label'><b>{canon}</b> ({_esc(b_sym)} / {alias}) [{digits}d]</span>
            {cb_pill}
          </div>
          <div class='hud-val'>{spot_s} <span style='font-size:12px; color:#facc15;'>({spread_pips:.1f} pips)</span></div>
          <div style='font-size:11px; color:#94a3b8; margin-top:4px;'>
            POC: {poc_s} | VWAP: {vwap_s} | M15 ATR: {atr_s} | Consec Losses: {cb_losses}
          </div>
        </div>
        """
        )
    return "".join(cards)


def _render_portfolio_risk_panel(portfolio_risk: Mapping[str, Any], cb_info: Mapping[str, Any]) -> str:
    buckets = portfolio_risk.get("currency_buckets") or {}
    max_bucket = int(portfolio_risk.get("max_same_direction_per_currency", 1))
    open_risk_pct = float(portfolio_risk.get("open_risk_pct", 0.0))
    open_risk_usd = float(portfolio_risk.get("open_risk_usd", 0.0))
    max_cap_pct = float(portfolio_risk.get("max_portfolio_open_risk_pct", 6.0))
    cap_exceeded = bool(portfolio_risk.get("open_risk_cap_exceeded", False))
    unprotected = portfolio_risk.get("unprotected_manual_positions") or []

    daily_cb = cb_info.get("daily_portfolio_cb") or {}
    global_tripped = bool(cb_info.get("global_tripped", False))
    daily_losses = int(daily_cb.get("daily_losses", 0))
    daily_pnl = float(daily_cb.get("daily_realized_pnl_usd", 0.0))

    meter_pct = min(100.0, (open_risk_pct / max_cap_pct) * 100.0) if max_cap_pct > 0 else 0.0
    meter_color = "#ef4444" if (cap_exceeded or unprotected) else ("#f59e0b" if open_risk_pct >= 4.0 else "#10b981")

    bucket_pills = []
    for ccy, cnt in sorted(buckets.items()):
        l_cnt = int(cnt.get("long", 0))
        s_cnt = int(cnt.get("short", 0))
        breach = (l_cnt > max_bucket) or (s_cnt > max_bucket)
        cls = "state-paused" if breach else "state-off"
        bucket_pills.append(
            f"<span class='state-tag {cls}' style='font-size:11px; padding:4px 8px;'>{_esc(ccy)}: {l_cnt}L / {s_cnt}S (cap {max_bucket})</span>"
        )
    buckets_html = " ".join(bucket_pills) if bucket_pills else "<span style='color:#64748b; font-size:12px;'>Flat across all currency buckets</span>"

    unprot_html = ""
    if unprotected:
        t_list = ", ".join(f"#{u.get('ticket')} ({_esc(u.get('symbol'))})" for u in unprotected)
        unprot_html = (
            f"<div style='margin-top:8px; padding:6px 10px; background:#7f1d1d; border:1px solid #ef4444; "
            f"border-radius:6px; font-size:11.5px; color:#fef2f2;'>"
            f"UNPROTECTED MANUAL POSITION (Magic 0, SL == 0): {t_list} — New automated risk blocked.</div>"
        )

    global_cb_badge = (
        "<span class='state-tag state-paused'>TIER-2 GLOBAL CB TRIPPED</span>"
        if global_tripped
        else "<span class='state-tag state-on'>TIER-2 GLOBAL CB OK</span>"
    )

    return f"""
    <div class='card'>
      <div class='card-title'>
        <span>Portfolio Risk Cap ({max_cap_pct:.1f}%), Currency Buckets &amp; Two-Tier Circuit Breaker</span>
        {global_cb_badge}
      </div>
      <div style='display:grid; grid-template-columns:1fr 1fr; gap:14px; align-items:center;'>
        <div>
          <div style='display:flex; justify-content:space-between; font-size:12px; margin-bottom:4px;'>
            <span>Portfolio Open Risk: <b>{open_risk_pct:.2f}%</b> (${open_risk_usd:.2f})</span>
            <span>Cap: <b>{max_cap_pct:.1f}%</b></span>
          </div>
          <div style='width:100%; height:10px; background:#1e293b; border-radius:5px; overflow:hidden;'>
            <div id='risk_meter_bar' style='width:{meter_pct:.1f}%; height:100%; background:{meter_color};'></div>
          </div>
          <div style='font-size:11px; color:#94a3b8; margin-top:6px;'>
            Daily Realized PnL (GST): <b>${daily_pnl:+.2f}</b> | Daily Losses: <b>{daily_losses}</b>
          </div>
          {unprot_html}
        </div>
        <div>
          <div class='section-label'>Universal Currency Bucket Exposure (Cap: {max_bucket}/direction)</div>
          <div id='currency_buckets_box' style='display:flex; gap:6px; flex-wrap:wrap;'>{buckets_html}</div>
        </div>
      </div>
    </div>
    """


def _render_model_options(selected: str) -> str:
    opts = list(MODEL_PRESETS)
    if selected and selected not in opts:
        opts.insert(0, selected)
    return "".join(
        f"<option value='{_esc(m)}' {'selected' if m == selected else ''}>{_esc(m)}</option>"
        for m in opts
    )


def _render_thinking_options(selected: str) -> str:
    sel_u = str(selected or "").upper()
    return "".join(
        f"<option value='{lvl}' {'selected' if lvl == sel_u else ''}>{lvl}</option>"
        for lvl in THINKING_LEVELS
    )


def render_nexus_settings_card(st: Mapping[str, Any]) -> str:
    trading_on = bool(st.get("trading_enabled", False))
    copy_on = bool(st.get("outbound_copy_enabled", False))
    tp_pref = str(st.get("tp_preference", "TP2_DIRECT")).upper()
    cur_scope = str(st.get("circuit_breaker_scope", "AUTO_ONLY_77XX")).upper()
    auto_risk = float(st.get("auto_swarm_risk_pct", 2.0))
    dash_risk = float(st.get("risk_pct", 2.0))

    macro_model = str(st.get("MACRO_MODEL", "gemini-helium"))
    swarm_model = str(st.get("SWARM_MODEL", "gemini-helium"))
    hc_model = str(st.get("HIGH_CONVICTION_MODEL", "gemini-4-neon"))
    macro_think = str(st.get("MACRO_THINKING_LEVEL", "LOW")).upper()
    swarm_think = str(st.get("SWARM_THINKING_LEVEL", "MEDIUM")).upper()

    safety_banner_cls = "active-mode-banner" if trading_on else "paused-mode-banner"
    safety_banner_txt = (
        "TRADING LIVE (ARMED)"
        if trading_on
        else "TRADING PAUSED / FAIL-CLOSED (REAL EQUITI SAFETY GUARD)"
    )

    return f"""
    <div class='card'>
      <div class='card-title'>
        <span>[NEXUS] Safety Switches, Dynamic Model Switcher &amp; Risk Controls</span>
        <span class='{safety_banner_cls}' id='settings_safety_badge'>{safety_banner_txt}</span>
      </div>

      <form id='nexus_settings_form' onsubmit='return submitNexusSettings(event)'>
        <!-- 1. FAIL-CLOSED EXECUTION & OUTBOUND COPY SWITCHES -->
        <span class='section-label'>1. Fail-Closed Master Safety Switches</span>
        <div class='radio-group' style='grid-template-columns:1fr 1fr;'>
          <div class='scaling-box {"active-scale" if trading_on else "paused-scale"}'>
            <div style='display:flex; justify-content:space-between; align-items:center;'>
              <span style='font-weight:700; font-size:12.5px;'>Automated Trading Dispatch</span>
              <span class='state-tag {"state-on" if trading_on else "state-paused"}'>{"LIVE ON" if trading_on else "PAUSED OFF"}</span>
            </div>
            <div class='pill-row'>
              <label class='pill-radio'>
                <input type='radio' name='trading_enabled' value='false' {"checked" if not trading_on else ""}>
                <span>OFF / PAUSED (Safe Default)</span>
              </label>
              <label class='pill-radio'>
                <input type='radio' name='trading_enabled' value='true' {"checked" if trading_on else ""}>
                <span>ON / LIVE</span>
              </label>
            </div>
          </div>

          <div class='scaling-box {"active-scale" if copy_on else "paused-scale"}'>
            <div style='display:flex; justify-content:space-between; align-items:center;'>
              <span style='font-weight:700; font-size:12.5px;'>Outbound Copy Broadcaster</span>
              <span class='state-tag {"state-on" if copy_on else "state-paused"}'>{"ON" if copy_on else "OFF (DORMANT)"}</span>
            </div>
            <div class='pill-row'>
              <label class='pill-radio'>
                <input type='radio' name='outbound_copy_enabled' value='false' {"checked" if not copy_on else ""}>
                <span>OFF (Dormant)</span>
              </label>
              <label class='pill-radio'>
                <input type='radio' name='outbound_copy_enabled' value='true' {"checked" if copy_on else ""}>
                <span>ON</span>
              </label>
            </div>
          </div>
        </div>

        <!-- 2. DYNAMIC MODEL SWITCHER & THINKING LEVELS -->
        <span class='section-label'>2. Dynamic Model Switcher &amp; Thinking Level Controls</span>
        <div style='display:grid; grid-template-columns:repeat(auto-fit, minmax(180px, 1fr)); gap:10px; margin-bottom:14px;'>
          <label class='field-label'>MACRO_MODEL
            <select name='MACRO_MODEL' class='select-input'>{_render_model_options(macro_model)}</select>
          </label>
          <label class='field-label'>MACRO_THINKING_LEVEL
            <select name='MACRO_THINKING_LEVEL' class='select-input'>{_render_thinking_options(macro_think)}</select>
          </label>
          <label class='field-label'>SWARM_MODEL
            <select name='SWARM_MODEL' class='select-input'>{_render_model_options(swarm_model)}</select>
          </label>
          <label class='field-label'>SWARM_THINKING_LEVEL
            <select name='SWARM_THINKING_LEVEL' class='select-input'>{_render_thinking_options(swarm_think)}</select>
          </label>
          <label class='field-label'>HIGH_CONVICTION_MODEL
            <select name='HIGH_CONVICTION_MODEL' class='select-input'>{_render_model_options(hc_model)}</select>
          </label>
        </div>

        <!-- 3. RISK, TARGET TP & CIRCUIT BREAKER GUARDRAILS -->
        <span class='section-label'>3. Per-Trade Risk %, Target TP &amp; Circuit Breaker Limits</span>
        <div style='display:grid; grid-template-columns:repeat(3, 1fr); gap:10px; margin-bottom:12px;'>
          <label class='field-label'>77XX Auto Risk %
            <input type='number' name='auto_swarm_risk_pct' value='{auto_risk:g}' step='any' min='0.1' max='30.0'>
          </label>
          <label class='field-label'>13XX Playbook Risk %
            <input type='number' name='risk_pct' value='{dash_risk:g}' step='any' min='0.1' max='30.0'>
          </label>
          <label class='field-label'>TP Preference
            <select name='tp_preference' class='select-input'>
              <option value='TP1_FIRST' {"selected" if tp_pref=="TP1_FIRST" else ""}>TP1_FIRST</option>
              <option value='TP2_DIRECT' {"selected" if tp_pref=="TP2_DIRECT" else ""}>TP2_DIRECT</option>
            </select>
          </label>
          <label class='field-label'>CB Scope
            <select name='circuit_breaker_scope' class='select-input'>
              <option value='AUTO_ONLY_77XX' {"selected" if cur_scope=="AUTO_ONLY_77XX" else ""}>AUTO_ONLY_77XX</option>
              <option value='ALL_TRADES' {"selected" if cur_scope=="ALL_TRADES" else ""}>ALL_TRADES</option>
            </select>
          </label>
          <label class='field-label'>Max Consec Losses
            <input type='number' name='max_consecutive_losses' value='{int(st.get("max_consecutive_losses", 3))}' step='1' min='1' max='20'>
          </label>
          <label class='field-label'>Max Daily Losses
            <input type='number' name='max_daily_losses' value='{int(st.get("max_daily_losses", 5))}' step='1' min='1' max='30'>
          </label>
        </div>

        <button type='submit' class='btn-primary' style='width:100%;'>Save [NEXUS] Configuration</button>
      </form>
    </div>
    """


def render_playbook_deployer_card(
    st: Mapping[str, Any],
    enabled_instruments: Sequence[Any],
) -> str:
    options_html = ["<option value='' selected disabled>-- Select Enabled Instrument (Required) --</option>"]
    for inst in enabled_instruments:
        canon = getattr(inst, "canonical", "")
        broker_sym = getattr(inst, "broker_symbol", "")
        alias = getattr(inst, "alias", "")
        digits = getattr(inst, "digits", 5)
        options_html.append(
            f"<option value='{_esc(canon)}'>{_esc(canon)} ({_esc(broker_sym)} | alias: {_esc(alias)} | {digits}d)</option>"
        )

    return f"""
    <div class='card'>
      <div class='card-title'>Deploy Manual AI Playbook JSON (13XXXXX Channel)</div>
      <form id='playbook_deploy_form' onsubmit='return submitPlaybookDeploy(event)'>
        <div style='margin-bottom:10px;'>
          <label class='field-label'>Target Instrument (Explicit — No Silent Default)
            <select name='symbol' id='playbook_symbol_select' class='select-input' required>
              {''.join(options_html)}
            </select>
          </label>
        </div>
        <textarea name='playbook_json' rows='7' placeholder='Paste 2-Scenario FX JSON Playbook here... (AJAX submit — page will not reload while typing)' style='width:100%; box-sizing:border-box; background:#0f172a; color:#e2e8f0; border:1px solid #334155; border-radius:6px; padding:10px; font-family:Consolas,monospace; font-size:12px;'></textarea>
        <div style='display:flex; gap:12px; align-items:center; margin-top:10px; flex-wrap:wrap;'>
          <label style='font-size:12px;'>Risk %:
            <input type='number' name='risk_pct' value='{float(st.get("risk_pct", 2.0)):g}' step='any' min='0.1' max='30' style='width:72px;'>
          </label>
          <label style='font-size:12px;'>Lot Override (0=Auto):
            <input type='number' name='lot_override' value='0.0' step='any' min='0.0' style='width:78px;'>
          </label>
          <button type='submit' id='playbook_deploy_btn' class='btn-primary'>Validate &amp; Arm 13XXXXX Traps</button>
        </div>
      </form>
      <div id='playbook_deploy_result' role='status' aria-live='polite' style='display:none; margin-top:12px; padding:10px 12px; border-radius:6px; font-size:12.5px; line-height:1.45;'></div>
    </div>
    """


def render_full_dashboard_html(
    st: Mapping[str, Any],
    live: Mapping[str, Any],
    vault_data: Mapping[str, Any] | None,
    banner: str,
    enabled_instruments: Sequence[Any] = (),
) -> str:
    symbols_telemetry = live.get("symbols") or {}
    balance = float(live.get("balance", 0.0))
    equity = float(live.get("equity", 0.0))
    safe_eq = float(live.get("safe_eq", 0.0))
    ndx_chg = float(live.get("ndx_chg", 0.0))
    vix_price = float(live.get("vix_price", 0.0))
    vix_chg = float(live.get("vix_chg", 0.0))
    counts = live.get("counts") or {}
    pos_rows_html = str(live.get("pos_rows_html", ""))
    trap_rows_html = str(live.get("trap_rows_html", ""))
    portfolio_risk = live.get("portfolio_risk") or {}
    cb_info = live.get("circuit_breaker") or {}

    debate_html = ""
    if vault_data and vault_data.get("raw_ai_response"):
        raw_resp = vault_data["raw_ai_response"]
        ts_str = _esc(vault_data.get("timestamp_gst", ""))
        trig_str = _esc(vault_data.get("trigger_reason", ""))
        if isinstance(raw_resp, list):
            for turn in raw_resp:
                ag_name = _esc(turn.get("agent", "Agent"))
                ag_model = _esc(turn.get("model", "gemini-helium"))
                ag_content = _esc(turn.get("content", ""))
                debate_html += f"""
                <div style='background:#0f172a; border:1px solid #1e293b; border-radius:6px; padding:10px; margin-bottom:8px;'>
                  <div style='color:#38bdf8; font-weight:700; font-size:12px; margin-bottom:4px;'>{ag_name} <span style='color:#64748b;'>({ag_model})</span></div>
                  <pre style='white-space:pre-wrap; font-size:11.5px; color:#cbd5e1; margin:0; font-family:Consolas,monospace;'>{ag_content}</pre>
                </div>
                """
        else:
            pretty_json = _esc(json.dumps(raw_resp, indent=2))
            debate_html = f"<pre style='white-space:pre-wrap; font-size:11.5px; color:#cbd5e1;'>{pretty_json}</pre>"
        debate_header = f"Latest Debate: Magic #{_esc(vault_data.get('magic_id'))} | {trig_str} | {ts_str}"
    else:
        debate_header = "No Cloud Swarm debate recorded in decision_vault/ yet."
        debate_html = "<div style='color:#64748b; font-size:12px;'>Run <code>python autonomous_engine.py --live-once</code> to populate the Cloud Brain debate transcript.</div>"

    kill_active = bool(st.get("kill_switch", False))
    kill_btn_txt = "RELEASE KILL SWITCH" if kill_active else "ENGAGE KILL SWITCH"
    kill_btn_cls = "btn-success" if kill_active else "btn-danger"
    trading_on = bool(st.get("trading_enabled", False))
    node_badge_txt = "LIVE ARMED (:8022)" if trading_on else "PAUSED / SAFE STAND-BY (:8022)"
    node_color = "#10b981" if trading_on else "#ef4444"

    watchlist_html = _render_watchlist_cards(symbols_telemetry)
    risk_panel_html = _render_portfolio_risk_panel(portfolio_risk, cb_info)
    settings_card_html = render_nexus_settings_card(st)
    deployer_card_html = render_playbook_deployer_card(st, enabled_instruments)

    return f"""<!DOCTYPE html>
<html>
<head>
  <meta charset='utf-8'>
  <meta name='viewport' content='width=device-width, initial-scale=1'>
  <title>[NEXUS] Quant Desk Command Center</title>
  <style>
    body {{ background:#0b1120; color:#e2e8f0; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif; margin:0; padding:16px; }}
    .top-bar {{ display:flex; justify-content:space-between; align-items:center; background:#111827; border:1px solid #1f2937; border-left:5px solid {node_color}; padding:12px 18px; border-radius:8px; margin-bottom:14px; flex-wrap:wrap; gap:10px; }}
    .hud-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(185px, 1fr)); gap:10px; margin-bottom:14px; }}
    .hud-box {{ background:#111827; border:1px solid #1f2937; padding:10px 12px; border-radius:8px; }}
    .hud-label {{ color:#94a3b8; font-size:11px; text-transform:uppercase; letter-spacing:0.4px; }}
    .hud-val {{ font-size:16.5px; font-weight:700; color:#f8fafc; margin-top:3px; }}
    .card {{ background:#111827; border:1px solid #1f2937; border-radius:8px; padding:16px; margin-bottom:14px; }}
    .card-title {{ font-size:14.5px; font-weight:700; color:#38bdf8; margin-bottom:12px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; }}
    table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
    th {{ text-align:left; color:#94a3b8; border-bottom:1px solid #1f2937; padding:8px 6px; font-size:11px; text-transform:uppercase; }}
    td {{ padding:10px 6px; border-bottom:1px solid #1e293b; vertical-align:middle; }}
    .badge {{ padding:2px 6px; border-radius:4px; font-size:10.5px; font-weight:700; }}
    .badge-auto {{ background:#1e3a8a; color:#93c5fd; }}
    .badge-dash {{ background:#064e3b; color:#6ee7b7; }}
    .badge-manual {{ background:#581c87; color:#e9d5ff; }}
    .dir-buy {{ color:#4ade80; font-weight:700; }}
    .dir-sell {{ color:#f87171; font-weight:700; }}
    .pnl-pos {{ color:#4ade80; }}
    .pnl-neg {{ color:#f87171; }}
    .status-pill {{ background:#1e293b; border:1px solid #334155; color:#facc15; padding:4px 8px; border-radius:6px; font-size:11.5px; font-weight:600; display:inline-block; }}
    .trail-toolbar {{ display:flex; gap:5px; flex-wrap:wrap; align-items:center; }}
    .btn-mini {{ border:none; padding:4px 8px; border-radius:4px; font-size:11px; font-weight:600; cursor:pointer; color:#fff; }}
    .btn-atr {{ background:#2563eb; }}
    .btn-pip {{ background:#0d9488; }}
    .btn-be {{ background:#ca8a04; }}
    .btn-clear {{ background:#475569; }}
    .btn-warn {{ background:#d97706; }}
    .btn-danger {{ background:#dc2626; }}
    .btn-success {{ background:#16a34a; }}
    .btn-primary {{ background:#2563eb; color:#fff; border:none; padding:10px 16px; border-radius:6px; font-weight:700; cursor:pointer; font-size:13px; }}
    .banner {{ background:#1e293b; border-left:4px solid #38bdf8; padding:10px 14px; border-radius:6px; margin-bottom:14px; font-size:13px; font-weight:600; }}
    .grid-2 {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(430px, 1fr)); gap:14px; }}
    input[type=number], input[type=text], .select-input {{ width:100%; box-sizing:border-box; background:#0f172a; color:#f8fafc; border:1px solid #334155; padding:6px 10px; border-radius:6px; font-size:12.5px; font-weight:600; margin-top:4px; }}
    .field-label {{ display:block; font-size:11.5px; color:#94a3b8; font-weight:600; }}
    .active-mode-banner {{ background:#065f46; border:1px solid #10b981; color:#ecfdf5; padding:4px 10px; border-radius:6px; font-size:11.5px; font-weight:700; }}
    .paused-mode-banner {{ background:#7f1d1d; border:1px solid #ef4444; color:#fef2f2; padding:4px 10px; border-radius:6px; font-size:11.5px; font-weight:700; }}
    .state-tag {{ padding:2px 7px; border-radius:4px; font-size:10px; font-weight:800; letter-spacing:0.4px; }}
    .state-on {{ background:#059669; color:#ffffff; }}
    .state-paused {{ background:#dc2626; color:#ffffff; }}
    .state-off {{ background:#1e293b; color:#cbd5e1; }}
    .section-label {{ font-size:11.5px; font-weight:700; color:#94a3b8; text-transform:uppercase; letter-spacing:0.5px; margin-bottom:6px; display:block; }}
    .radio-group {{ display:grid; gap:10px; margin-bottom:14px; }}
    .scaling-box {{ background:#0f172a; border:2px solid #1e293b; border-radius:8px; padding:12px; }}
    .scaling-box.active-scale {{ border-color:#10b981; background:#064e3b33; }}
    .scaling-box.paused-scale {{ border-color:#ef4444; background:#7f1d1d33; }}
    .pill-row {{ display:flex; gap:6px; flex-wrap:wrap; align-items:center; margin-top:8px; }}
    .pill-radio {{ cursor:pointer; }}
    .pill-radio input[type=radio] {{ display:none; }}
    .pill-radio span {{ display:inline-block; padding:6px 10px; background:#1e293b; border:1px solid #334155; border-radius:6px; font-size:11.5px; font-weight:700; color:#cbd5e1; }}
    .pill-radio input[type=radio]:checked + span {{ background:#2563eb; border-color:#60a5fa; color:#ffffff; }}
  </style>
</head>
<body>
  <div class='top-bar'>
    <div>
      <div style='font-size:18px; font-weight:800;'>[NEXUS] QUANT DESK COMMAND CENTER <span style='color:{node_color}; margin-left:8px;'>{node_badge_txt}</span></div>
      <div style='font-size:11.5px; color:#94a3b8; margin-top:2px;'>Single-Node Multi-Symbol FX Control Plane | Non-Reloading AJAX Telemetry</div>
    </div>
    <div style='display:flex; gap:8px; flex-wrap:wrap;'>
      <a href='/unlock_circuit' class='btn-mini btn-atr' style='text-decoration:none; padding:7px 12px;'>Reset Circuit Timestamp</a>
      <a href='/purge_traps/all' class='btn-mini btn-warn' style='text-decoration:none; padding:7px 12px;'>Purge All Traps</a>
      <a href='/export_ledger' class='btn-mini btn-pip' style='text-decoration:none; padding:7px 12px;'>Export CSV Ledger</a>
      <a href='/toggle_kill' class='btn-mini {kill_btn_cls}' style='text-decoration:none; padding:7px 12px;'>{kill_btn_txt}</a>
    </div>
  </div>

  <div class='banner' id='live_banner'>{_esc(banner)}</div>

  <!-- ACCOUNT & INTERMARKET HUD -->
  <div class='hud-grid'>
    <div class='hud-box'>
      <div class='hud-label'>Balance / Equity (USD)</div>
      <div class='hud-val' id='hud_bal_eq'>${balance:,.2f} <span style='font-size:13px; color:#38bdf8;'>/ ${equity:,.2f}</span></div>
    </div>
    <div class='hud-box'>
      <div class='hud-label'>True Safe Equity (If All SLs Hit)</div>
      <div class='hud-val' id='hud_safe_eq' style='color:#4ade80;'>${safe_eq:,.2f}</div>
    </div>
    <div class='hud-box'>
      <div class='hud-label'>Intermarket Radar (NDX / VIX)</div>
      <div class='hud-val' id='hud_macro' style='font-size:14px;'>NDX: {ndx_chg:+.2f}% | VIX: {vix_price:.2f} ({vix_chg:+.1f}%)</div>
    </div>
    <div class='hud-box'>
      <div class='hud-label'>Channel Slots (2 Dir / 3 Tot)</div>
      <div class='hud-val' id='hud_slots' style='font-size:12.5px;'>77X: {counts.get('auto_total',0)}/3 ({counts.get('auto_buys',0)}L/{counts.get('auto_sells',0)}S) | 13X: {counts.get('dash_total',0)}/3 | Man: {counts.get('manual_total',0)}</div>
    </div>
  </div>

  <!-- MULTI-SYMBOL FX CROSSHAIRS WATCHLIST -->
  <div class='hud-grid' id='fx_watchlist_grid'>
    {watchlist_html}
  </div>

  <!-- PORTFOLIO RISK CAP, CURRENCY BUCKETS & TWO-TIER CB -->
  {risk_panel_html}

  <!-- LIVE RUNNING POSITIONS -->
  <div class='card'>
    <div class='card-title'>
      <span>Live Running FX Positions &amp; Per-Ticket Trailing Controls</span>
      <span style='font-size:11px; color:#4ade80;'>Smart Background Sync Active (3s AJAX)</span>
    </div>
    <table>
      <thead>
        <tr>
          <th>Ticket &amp; Channel</th>
          <th>Instrument</th>
          <th>Side &amp; Lot</th>
          <th>Entry / Current</th>
          <th>SL / TP</th>
          <th>Floating PnL</th>
          <th>Ratchet / Trail Status</th>
          <th>Trailing &amp; Tactical Actions</th>
        </tr>
      </thead>
      <tbody id='positions_tbody'>
        {pos_rows_html}
      </tbody>
    </table>
  </div>

  <!-- ARMED VIRTUAL TRAPS QUEUE -->
  <div class='card'>
    <div class='card-title'>
      <span>Armed Virtual Traps Queue (77XXXXX Auto-Swarm &amp; 13XXXXX Playbook)</span>
      <div>
        <a href='/purge_traps/auto' class='btn-mini btn-clear' style='text-decoration:none;'>Purge 77XXXXX</a>
        <a href='/purge_traps/manual' class='btn-mini btn-clear' style='text-decoration:none;'>Purge 13XXXXX</a>
      </div>
    </div>
    <table>
      <thead>
        <tr>
          <th>Instrument</th>
          <th>Batch &amp; Scenario</th>
          <th>Order Type</th>
          <th>Sprd-Adj Entry</th>
          <th>Buffered SL</th>
          <th>Target TP</th>
          <th>Sized Lot &amp; R:R</th>
          <th>Trigger Condition</th>
          <th>Action</th>
        </tr>
      </thead>
      <tbody id='traps_tbody'>
        {trap_rows_html}
      </tbody>
    </table>
  </div>

  <!-- SETTINGS & MANUAL PLAYBOOK DEPLOYER -->
  <div class='grid-2'>
    {settings_card_html}

    <div>
      {deployer_card_html}
      <div class='card'>
        <details>
          <summary style='cursor:pointer; font-weight:700; color:#38bdf8; font-size:13.5px;'>Latest Cloud Brain Debate Transcript (Decision Vault)</summary>
          <div style='margin-top:10px;'>
            <div style='font-size:11.5px; color:#94a3b8; margin-bottom:8px;'>{debate_header}</div>
            {debate_html}
          </div>
        </details>
      </div>
    </div>
  </div>

  <script>
    function setBanner(msg) {{
      const el = document.getElementById('live_banner');
      if (el && msg) el.innerText = msg;
    }}

    async function submitNexusSettings(ev) {{
      ev.preventDefault();
      const form = ev.target;
      const fd = new FormData(form);
      const body = Object.fromEntries(fd.entries());
      const resp = await fetch('/api/update_settings', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(body)
      }});
      const data = await resp.json();
      setBanner(data.banner || data.detail || 'Settings updated');
      await refreshLiveState();
      return false;
    }}

    function renderDeployResult(state, headline, verdicts) {{
      const box = document.getElementById('playbook_deploy_result');
      if (!box) return;
      const styles = {{
        pending: {{ bg: '#1e293b', border: '#38bdf8', color: '#e0f2fe' }},
        armed: {{ bg: '#064e3b', border: '#10b981', color: '#ecfdf5' }},
        rejected: {{ bg: '#7f1d1d', border: '#ef4444', color: '#fef2f2' }}
      }};
      const palette = styles[state] || styles.rejected;
      box.style.display = 'block';
      box.style.background = palette.bg;
      box.style.border = '1px solid ' + palette.border;
      box.style.borderLeft = '4px solid ' + palette.border;
      box.style.color = palette.color;
      box.replaceChildren();

      const titleEl = document.createElement('div');
      titleEl.style.fontWeight = '700';
      titleEl.textContent = headline || 'Playbook processed';
      box.appendChild(titleEl);

      if (Array.isArray(verdicts) && verdicts.length > 0) {{
        const listEl = document.createElement('ul');
        listEl.style.margin = '6px 0 0 0';
        listEl.style.paddingLeft = '18px';
        listEl.style.fontSize = '12px';
        for (const item of verdicts) {{
          const li = document.createElement('li');
          li.textContent = String(item);
          listEl.appendChild(li);
        }}
        box.appendChild(listEl);
      }}
    }}

    async function submitPlaybookDeploy(ev) {{
      ev.preventDefault();
      const form = ev.target;
      const btn = document.getElementById('playbook_deploy_btn');
      const origLabel = btn ? btn.textContent : '';
      if (btn) {{
        btn.disabled = true;
        btn.textContent = 'Validating...';
      }}
      renderDeployResult('pending', '[NEXUS] Validating playbook scenarios against local FX gates...', []);
      try {{
        const fd = new FormData(form);
        const body = Object.fromEntries(fd.entries());
        const resp = await fetch('/deploy_playbook', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(body)
        }});
        const rawText = await resp.text();
        let data = null;
        try {{
          data = rawText ? JSON.parse(rawText) : null;
        }} catch (_parseErr) {{
          data = null;
        }}
        const compactBody = (rawText || '').replace(/\\s+/g, ' ').trim().slice(0, 240);
        const fallback = 'HTTP ' + resp.status + (compactBody ? ': ' + compactBody : '');
        const msg = (data && (data.banner || data.error || data.detail)) || fallback;
        const verdicts = (data && Array.isArray(data.verdicts)) ? data.verdicts : [];
        const isArmed = Boolean(resp.ok && data && data.status === 'armed');
        renderDeployResult(isArmed ? 'armed' : 'rejected', msg, verdicts);
        setBanner(msg);
        await refreshLiveState();
      }} catch (err) {{
        const errMsg = '[NEXUS] Deploy request failed: ' + (err && err.message ? err.message : String(err));
        renderDeployResult('rejected', errMsg, []);
        setBanner(errMsg);
      }} finally {{
        if (btn) {{
          btn.disabled = false;
          btn.textContent = origLabel || 'Validate & Arm 13XXXXX Traps';
        }}
      }}
      return false;
    }}

    async function submitTrailing(ticket, mode, value) {{
      const resp = await fetch('/api/set_trailing', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ ticket: ticket, mode: mode, value: Number(value || 0) }})
      }});
      const data = await resp.json();
      setBanner(data.banner || data.detail || 'Trailing updated');
      await refreshLiveState();
    }}

    async function submitPositionAction(ticket, actionType) {{
      const resp = await fetch('/api/position_action', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ ticket: ticket, action_type: actionType }})
      }});
      const data = await resp.json();
      setBanner(data.banner || data.detail || 'Position action executed');
      await refreshLiveState();
    }}

    async function refreshLiveState() {{
      try {{
        const activeEl = document.activeElement;
        const isTypingPips = activeEl && activeEl.classList && activeEl.classList.contains('pip-input');
        const resp = await fetch('/api/live_state');
        if (!resp.ok) return;
        const d = await resp.json();
        document.getElementById('hud_bal_eq').innerHTML = '$' + d.balance.toLocaleString('en-US', {{minimumFractionDigits:2, maximumFractionDigits:2}}) + " <span style='font-size:13px; color:#38bdf8;'>/ $" + d.equity.toLocaleString('en-US', {{minimumFractionDigits:2, maximumFractionDigits:2}}) + "</span>";
        document.getElementById('hud_safe_eq').innerText = '$' + d.safe_eq.toLocaleString('en-US', {{minimumFractionDigits:2, maximumFractionDigits:2}});
        const c = d.counts || {{}};
        document.getElementById('hud_slots').innerText = `77X: ${{c.auto_total||0}}/3 (${{c.auto_buys||0}}L/${{c.auto_sells||0}}S) | 13X: ${{c.dash_total||0}}/3 | Man: ${{c.manual_total||0}}`;
        if (!isTypingPips) {{
          document.getElementById('positions_tbody').innerHTML = d.pos_rows_html;
        }}
        document.getElementById('traps_tbody').innerHTML = d.trap_rows_html;
      }} catch (e) {{}}
    }}

    setInterval(refreshLiveState, 3000);
  </script>
</body>
</html>"""
