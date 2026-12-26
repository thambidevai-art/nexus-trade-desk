import json


def render_positions_rows(positions: list, m15_atr: float, token: str) -> str:
    atr_075 = round(m15_atr * 0.75, 2)
    atr_100 = round(m15_atr * 1.00, 2)
    atr_150 = round(m15_atr * 1.50, 2)

    if not positions:
        return (
            "<tr><td colspan='7' style='text-align:center; color:#94a3b8; padding:18px;'>"
            "No open positions on MT5 terminal. Armed traps & watchers are standing by."
            "</td></tr>"
        )

    rows = []
    for p in positions:
        t_id = p["ticket"]
        magic = int(p.get("magic", 0))
        if 7700000 <= magic <= 7799999:
            ch_badge = f"<span class='badge badge-auto'>🤖 AUTO #{magic}</span>"
        elif 1300000 <= magic <= 1399999:
            ch_badge = f"<span class='badge badge-dash'>🪤 PLAYBOOK #{magic}</span>"
        else:
            ch_badge = "<span class='badge badge-manual'>🖐️ MANUAL #0</span>"

        dir_badge = "<span class='dir-buy'>BUY</span>" if p["type"] == "BUY" else "<span class='dir-sell'>SELL</span>"
        pnl = float(p.get("profit", 0.0))
        pnl_cls = "pnl-pos" if pnl >= 0 else "pnl-neg"
        prog = float(p.get("progress_pct", 0.0))
        status_txt = p.get("status_text", "⏳ Stage 0: Initial Armor")

        rows.append(f"""
        <tr>
          <td><b>#{t_id}</b><br>{ch_badge}</td>
          <td>{dir_badge}<br><b>{p['volume']}</b> lots</td>
          <td>Entry: <b>${p['price_open']}</b><br>Now: <b>${p['price_current']}</b></td>
          <td>SL: <span style='color:#f87171'>${p['sl']}</span><br>TP: <span style='color:#4ade80'>${p['tp']}</span></td>
          <td class='{pnl_cls}'><b>${pnl:+.2f}</b><br><small>{prog}% to TP</small></td>
          <td><span class='status-pill'>{status_txt}</span></td>
          <td>
            <div class='trail-toolbar'>
              <form method='post' action='/api/set_trailing' style='display:inline;'>
                <input type='hidden' name='token' value='{token}'>
                <input type='hidden' name='ticket' value='{t_id}'>
                <input type='hidden' name='mode' value='ATR'>
                <button name='value' value='0.75' class='btn-mini btn-atr' title='Trail by 0.75x ATR (${atr_075})'>0.75x ATR</button>
                <button name='value' value='1.0' class='btn-mini btn-atr' title='Trail by 1.0x ATR (${atr_100})'>1.0x ATR</button>
                <button name='value' value='1.5' class='btn-mini btn-atr' title='Trail by 1.5x ATR (${atr_150})'>1.5x ATR</button>
              </form>
              <form method='post' action='/api/set_trailing' style='display:inline-flex; gap:4px; align-items:center;'>
                <input type='hidden' name='token' value='{token}'>
                <input type='hidden' name='ticket' value='{t_id}'>
                <input type='hidden' name='mode' value='PIPS'>
                <input type='number' name='value' class='pip-input' placeholder='Pips' value='30' step='any' min='1' style='width:58px; padding:3px 5px; background:#0f172a; color:#fff; border:1px solid #334155; border-radius:4px; font-size:11px;'>
                <button type='submit' class='btn-mini btn-pip'>Trail Pips</button>
              </form>
              <form method='post' action='/api/set_trailing' style='display:inline;'>
                <input type='hidden' name='token' value='{token}'>
                <input type='hidden' name='ticket' value='{t_id}'>
                <button name='mode' value='LOCK_BE' class='btn-mini btn-be'>🛡️ Lock BE</button>
                <button name='mode' value='CLEAR' class='btn-mini btn-clear'>Reset</button>
              </form>
              <form method='post' action='/api/position_action' style='display:inline;'>
                <input type='hidden' name='token' value='{token}'>
                <input type='hidden' name='ticket' value='{t_id}'>
                <button name='action_type' value='CLOSE_50' class='btn-mini btn-warn'>✂️ 50%</button>
                <button name='action_type' value='CLOSE_FULL' class='btn-mini btn-danger'>❌ Close</button>
              </form>
            </div>
          </td>
        </tr>
        """)
    return "".join(rows)


def render_traps_rows(a_traps: list, v_traps: list, token: str) -> str:
    combined = [("auto", idx, t) for idx, t in enumerate(a_traps if isinstance(a_traps, list) else [])] + \
               [("manual", idx, t) for idx, t in enumerate(v_traps if isinstance(v_traps, list) else [])]
    if not combined:
        return "<tr><td colspan='8' style='text-align:center; color:#94a3b8; padding:14px;'>No pending virtual traps armed.</td></tr>"

    rows = []
    for src_key, idx, t in combined:
        t_name = t.get("scenario_name", t.get("name", "Sniper_Trap"))
        t_ot = t.get("order_type", "BUY_LIMIT")
        t_entry = t.get("entry_price", 0.0)
        t_sl = t.get("stop_loss", 0.0)
        t_tp = t.get("chosen_tp", t.get("take_profit", t.get("take_profit_1", 0.0)))
        t_lot = t.get("lot_size", 0.01)
        t_rr = t.get("rr_ratio", 0.0)
        t_conf = t.get("confidence_score", 75)
        t_magic = t.get("magic", 0)
        conds = t.get("execution_conditions", [])
        cond_str = ", ".join(f"{c.get('operator')} @ ${c.get('target_value')}" for c in conds) if conds else "Zone Touch"
        badge_cls = "badge-auto" if src_key == "auto" else "badge-dash"

        rows.append(f"""
        <tr>
          <td><span class='badge {badge_cls}'>#{t_magic}</span> <b>{t_name}</b></td>
          <td><b>{t_ot}</b></td>
          <td><b>${t_entry}</b></td>
          <td style='color:#f87171'>${t_sl}</td>
          <td style='color:#4ade80'>${t_tp}</td>
          <td><b>{t_lot}</b> lots <small>({t_conf}% | R:R {t_rr})</small></td>
          <td><small>{cond_str}</small></td>
          <td><a href='/cancel_single_trap/{src_key}/{idx}?token={token}' class='btn-mini btn-danger' style='text-decoration:none;'>🗑️ Cancel</a></td>
        </tr>
        """)
    return "".join(rows)


def render_sender_master_settings_card(st: dict, token: str) -> str:
    """
    Renders ONLY Master-relevant settings on SENDER_MASTER (:8022).
    No Receiver Copier or Lot Multiplier settings appear here to eliminate confusion!
    """
    tp_pref = str(st.get("tp_preference", "TP1_FIRST")).upper()
    cur_sym = str(st.get("configured_symbol", "AUTO"))
    cur_scope = str(st.get("circuit_breaker_scope", "AUTO_ONLY_77XX")).upper()
    rep_enabled = bool(st.get("replicate_to_receiver", True))
    auto_risk = float(st.get("auto_swarm_risk_pct", 2.0))
    dash_risk = float(st.get("risk_pct", 2.0))

    risk_presets = [1.0, 2.0, 3.0, 5.0, 8.0, 10.0]
    auto_risk_pills = ""
    for rp in risk_presets:
        active_cls = "preset-btn-active" if abs(auto_risk - rp) < 0.01 else ""
        auto_risk_pills += f"<button type='button' class='preset-btn {active_cls}' onclick=\"setMasterAutoRisk({rp}, this)\">{int(rp)}%</button>"

    return f"""
    <div class='card'>
      <div class='card-title'>
        <span>⚙️ Master Risk, Target TP & Guardrail Settings (Sender :8022)</span>
        <span class='active-mode-banner'>🟢 MASTER NODE ACTIVE | Auto Risk: {auto_risk}% | Target: {tp_pref}</span>
      </div>

      <form method='post' action='/api/update_settings' id='master_settings_form'>
        <input type='hidden' name='token' value='{token}'>
        <!-- Keep Receiver fields untouched in background on Master -->
        <input type='hidden' name='receiver_execution_mode' value='{st.get("receiver_execution_mode", "REPLICATE_TRAPS")}'>
        <input type='hidden' name='receiver_sizing_mode' value='{st.get("receiver_sizing_mode", "DYNAMIC_RISK_PCT")}'>
        <input type='hidden' name='receiver_lot_multiplier' value='{st.get("receiver_lot_multiplier", 3.0)}'>

        <!-- 1. MASTER AUTO-SWARM (77XXXX) RISK % -->
        <span class='section-label'>1. Auto-Swarm (77XXXXX) Per-Trade Safe Equity Risk %</span>
        <div class='scaling-box active-scale'>
          <div style='display:flex; justify-content:space-between; align-items:center;'>
            <span style='font-weight:700; font-size:13px; color:#f8fafc;'>🤖 Autonomous Swarm Risk % (0.5x if Confidence &lt; 60)</span>
            <span class='state-tag state-on'>🟢 ACTIVE: {auto_risk}%</span>
          </div>
          <div class='pill-row'>
            {auto_risk_pills}
            <span style='font-size:12px; color:#94a3b8; margin-left:6px;'>Custom %:</span>
            <input type='number' id='master_auto_risk_input' name='auto_swarm_risk_pct' value='{auto_risk}' step='any' min='0.1' max='30.0' style='width:80px;'>
          </div>
        </div>

        <!-- 2. TAKE-PROFIT TARGET MODE -->
        <span class='section-label'>2. Take-Profit Target Mode (Win-Rate vs Extended Target)</span>
        <div class='radio-group' style='grid-template-columns:1fr 1fr;'>
          <label class='radio-card {"active-card" if tp_pref=="TP1_FIRST" else ""}'>
            <input type='radio' name='tp_preference' value='TP1_FIRST' {"checked" if tp_pref=="TP1_FIRST" else ""}>
            <div style='width:100%;'>
              <div style='display:flex; justify-content:space-between; align-items:center;'>
                <span class='radio-card-title'>🎯 TP1 First (Recommended)</span>
                <span class='state-tag {"state-on" if tp_pref=="TP1_FIRST" else "state-off"}'>{"🟢 ACTIVE" if tp_pref=="TP1_FIRST" else "INACTIVE"}</span>
              </div>
              <div class='radio-card-sub'>High Win-Rate TP1 + 90% Ratchet Free-Runner to TP2+</div>
            </div>
          </label>
          <label class='radio-card {"active-card" if tp_pref=="TP2_DIRECT" else ""}'>
            <input type='radio' name='tp_preference' value='TP2_DIRECT' {"checked" if tp_pref=="TP2_DIRECT" else ""}>
            <div style='width:100%;'>
              <div style='display:flex; justify-content:space-between; align-items:center;'>
                <span class='radio-card-title'>🚀 TP2 Direct</span>
                <span class='state-tag {"state-on" if tp_pref=="TP2_DIRECT" else "state-off"}'>{"🟢 ACTIVE" if tp_pref=="TP2_DIRECT" else "INACTIVE"}</span>
              </div>
              <div class='radio-card-sub'>Places full order TP directly at extended TP2</div>
            </div>
          </label>
        </div>

        <!-- 3. MASTER -> RECEIVER BROADCAST LINK -->
        <span class='section-label'>3. Signal Broadcast Link to Receiver (:8013)</span>
        <div class='radio-group' style='grid-template-columns:1fr 1fr;'>
          <label class='radio-card {"active-card" if rep_enabled else ""}'>
            <input type='radio' name='replicate_to_receiver' value='true' {"checked" if rep_enabled else ""}>
            <div style='width:100%;'>
              <div style='display:flex; justify-content:space-between; align-items:center;'>
                <span class='radio-card-title'>📡 Broadcast Signals ON</span>
                <span class='state-tag {"state-on" if rep_enabled else "state-off"}'>{"🟢 ACTIVE" if rep_enabled else "OFF"}</span>
              </div>
              <div class='radio-card-sub'>Sends traps & fills to Receiver (:8013)</div>
            </div>
          </label>
          <label class='radio-card {"active-card" if not rep_enabled else ""}'>
            <input type='radio' name='replicate_to_receiver' value='false' {"checked" if not rep_enabled else ""}>
            <div style='width:100%;'>
              <div style='display:flex; justify-content:space-between; align-items:center;'>
                <span class='radio-card-title'>🔇 Broadcast OFF</span>
                <span class='state-tag {"state-paused" if not rep_enabled else "state-off"}'>{"🔴 MUTED" if not rep_enabled else "OFF"}</span>
              </div>
              <div class='radio-card-sub'>Master trades standalone without notifying Receiver</div>
            </div>
          </label>
        </div>

        <!-- 4. SYMBOL & CIRCUIT BREAKER SCOPE -->
        <div style='display:grid; grid-template-columns:1fr 1fr; gap:12px; margin-top:10px;'>
          <div>
            <span class='section-label'>4. Broker Symbol Binding</span>
            <div class='pill-row' style='margin-top:4px;'>
              <label class='pill-radio'>
                <input type='radio' name='configured_symbol' value='AUTO' {"checked" if cur_sym=="AUTO" else ""}>
                <span>AUTO-DETECT</span>
              </label>
              <label class='pill-radio'>
                <input type='radio' name='configured_symbol' value='XAUUSD.micro' {"checked" if cur_sym=="XAUUSD.micro" else ""}>
                <span>XAUUSD.micro</span>
              </label>
              <label class='pill-radio'>
                <input type='radio' name='configured_symbol' value='XAUUSD' {"checked" if cur_sym=="XAUUSD" else ""}>
                <span>XAUUSD</span>
              </label>
            </div>
          </div>

          <div>
            <span class='section-label'>5. Circuit Breaker Scope</span>
            <div class='pill-row' style='margin-top:4px;'>
              <label class='pill-radio'>
                <input type='radio' name='circuit_breaker_scope' value='AUTO_ONLY_77XX' {"checked" if cur_scope=="AUTO_ONLY_77XX" else ""}>
                <span>77XXXX Only</span>
              </label>
              <label class='pill-radio'>
                <input type='radio' name='circuit_breaker_scope' value='ALL_TRADES' {"checked" if cur_scope=="ALL_TRADES" else ""}>
                <span>All Trades</span>
              </label>
            </div>
          </div>
        </div>

        <!-- 5. GUARDRAIL LIMITS -->
        <div style='display:grid; grid-template-columns:repeat(4, 1fr); gap:10px; margin-top:14px; font-size:11.5px; color:#94a3b8;'>
          <label>Playbook 13XX Risk %:<br>
            <input type='number' name='risk_pct' value='{dash_risk}' step='any' min='0.1' max='30.0' style='width:85%; margin-top:4px;'>
          </label>
          <label>Max Consec Losses:<br>
            <input type='number' name='max_consecutive_losses' value='{st.get("max_consecutive_losses", 3)}' step='1' min='1' max='20' style='width:85%; margin-top:4px;'>
          </label>
          <label>Max Daily Losses:<br>
            <input type='number' name='max_daily_losses' value='{st.get("max_daily_losses", 5)}' step='1' min='1' max='30' style='width:85%; margin-top:4px;'>
          </label>
          <label>Manual Loss Cap %:<br>
            <input type='number' name='manual_max_loss_pct' value='{st.get("manual_max_loss_pct", 30.0)}' step='any' min='5.0' max='50.0' style='width:85%; margin-top:4px;'>
          </label>
        </div>

        <button type='submit' class='btn-primary' style='margin-top:16px; width:100%;'>💾 Save Master Configuration Now</button>
      </form>
    </div>
    """


def render_receiver_copier_settings_card(st: dict, token: str) -> str:
    """
    Renders the dedicated Receiver Copier & Scaling Control Card on RECEIVER_SLAVE (:8013).
    Includes unmistakable 🟢 ACTIVE / 🔴 PAUSED badges and step='any' inputs so 5.0, 10.0, 20.0 save cleanly!
    """
    exec_mode = str(st.get("receiver_execution_mode", "REPLICATE_TRAPS")).upper()
    sizing_mode = str(st.get("receiver_sizing_mode", "DYNAMIC_RISK_PCT")).upper()
    tp_pref = str(st.get("tp_preference", "TP1_FIRST")).upper()
    cur_mult = float(st.get("receiver_lot_multiplier", 3.0))
    cur_risk = float(st.get("risk_pct", 2.0))
    cur_sym = str(st.get("configured_symbol", "AUTO"))
    cur_scope = str(st.get("circuit_breaker_scope", "ALL_TRADES")).upper()

    if exec_mode == "INSTANT_DEAL_COPY":
        mode_banner_txt = "🟢 COPIER ACTIVE: Instant Deal Copy (Direct Market Fill)"
        mode_banner_cls = "active-mode-banner"
    elif exec_mode == "REPLICATE_TRAPS":
        mode_banner_txt = "🟢 COPIER ACTIVE: Replicate Traps (Local Spread/ATR Eval)"
        mode_banner_cls = "active-mode-banner"
    else:
        mode_banner_txt = "🔴 COPIER PAUSED: Not Copying New Trades"
        mode_banner_cls = "paused-mode-banner"

    scale_banner_txt = (
        f"📐 SCALING ACTIVE: {cur_mult:g}x Master Lot Multiplier"
        if sizing_mode == "LOT_MULTIPLIER"
        else f"⚖️ SCALING ACTIVE: {cur_risk:g}% Per-Position Safe Equity Risk"
    )

    mult_presets = [1.0, 2.0, 3.0, 5.0, 10.0, 15.0, 20.0]
    mult_buttons_html = ""
    for mp in mult_presets:
        is_act = (sizing_mode == "LOT_MULTIPLIER") and (abs(cur_mult - mp) < 0.01)
        act_cls = "preset-btn-active" if is_act else ""
        mult_buttons_html += (
            f"<button type='button' class='preset-btn mult-btn {act_cls}' "
            f"onclick=\"selectMultiplierPreset({mp}, this)\">{int(mp)}x</button>"
        )

    risk_presets = [1.0, 2.0, 3.0, 5.0, 8.0, 10.0]
    risk_buttons_html = ""
    for rp in risk_presets:
        is_act = (sizing_mode == "DYNAMIC_RISK_PCT") and (abs(cur_risk - rp) < 0.01)
        act_cls = "preset-btn-active" if is_act else ""
        risk_buttons_html += (
            f"<button type='button' class='preset-btn risk-btn {act_cls}' "
            f"onclick=\"selectRiskPreset({rp}, this)\">{int(rp)}%</button>"
        )

    return f"""
    <div class='card'>
      <div class='card-title'>
        <span>⚙️ Receiver Copier Mode & Position Scaling Control Center (:8013)</span>
        <div style='display:flex; gap:6px; flex-wrap:wrap;'>
          <span class='{mode_banner_cls}' id='top_copier_badge'>{mode_banner_txt}</span>
          <span class='active-mode-banner' id='top_scale_badge'>{scale_banner_txt}</span>
        </div>
      </div>

      <form method='post' action='/api/update_settings' id='receiver_settings_form'>
        <input type='hidden' name='token' value='{token}'>
        <input type='hidden' name='auto_swarm_risk_pct' value='{st.get("auto_swarm_risk_pct", 2.0)}'>
        <input type='hidden' name='replicate_to_receiver' value='false'>

        <!-- 1. COPIER EXECUTION MODE (3 EXPLICIT CARDS WITH ACTIVE BADGE) -->
        <span class='section-label'>1. Copier Execution Mode (Select One — Active Mode Highlighted)</span>
        <div class='radio-group'>
          <label class='radio-card {"active-card" if exec_mode=="INSTANT_DEAL_COPY" else ""}' onclick="updateExecModeUI('INSTANT_DEAL_COPY')">
            <input type='radio' name='receiver_execution_mode' value='INSTANT_DEAL_COPY' {"checked" if exec_mode=="INSTANT_DEAL_COPY" else ""}>
            <div style='width:100%;'>
              <div style='display:flex; justify-content:space-between; align-items:center;'>
                <span class='radio-card-title'>⚡ Instant Deal Copy</span>
                <span class='state-tag {"state-on" if exec_mode=="INSTANT_DEAL_COPY" else "state-off"}' id='tag_instant'>{"🟢 ACTIVE" if exec_mode=="INSTANT_DEAL_COPY" else "INACTIVE"}</span>
              </div>
              <div class='radio-card-sub'>Opens market trade immediately when Master fills</div>
            </div>
          </label>

          <label class='radio-card {"active-card" if exec_mode=="REPLICATE_TRAPS" else ""}' onclick="updateExecModeUI('REPLICATE_TRAPS')">
            <input type='radio' name='receiver_execution_mode' value='REPLICATE_TRAPS' {"checked" if exec_mode=="REPLICATE_TRAPS" else ""}>
            <div style='width:100%;'>
              <div style='display:flex; justify-content:space-between; align-items:center;'>
                <span class='radio-card-title'>🪤 Replicate Traps</span>
                <span class='state-tag {"state-on" if exec_mode=="REPLICATE_TRAPS" else "state-off"}' id='tag_replicate'>{"🟢 ACTIVE" if exec_mode=="REPLICATE_TRAPS" else "INACTIVE"}</span>
              </div>
              <div class='radio-card-sub'>Copies pending trap &amp; evaluates local spread/candles</div>
            </div>
          </label>

          <label class='radio-card {"active-card-paused" if exec_mode=="PAUSED" else ""}' onclick="updateExecModeUI('PAUSED')">
            <input type='radio' name='receiver_execution_mode' value='PAUSED' {"checked" if exec_mode=="PAUSED" else ""}>
            <div style='width:100%;'>
              <div style='display:flex; justify-content:space-between; align-items:center;'>
                <span class='radio-card-title'>⏸️ Pause Copier</span>
                <span class='state-tag {"state-paused" if exec_mode=="PAUSED" else "state-off"}' id='tag_paused'>{"🔴 PAUSED (ACTIVE)" if exec_mode=="PAUSED" else "INACTIVE"}</span>
              </div>
              <div class='radio-card-sub'>Halts new copies while managing open trades</div>
            </div>
          </label>
        </div>

        <!-- 2. POSITION SIZING & SCALING METHOD (OPTION A MULTIPLIER vs OPTION B SAFE EQUITY %) -->
        <span class='section-label'>2. Position Sizing &amp; Copier Scaling Method (Choose Option A or Option B)</span>

        <!-- OPTION A: DIRECT VOLUME MULTIPLIER (1x to 20x) -->
        <div class='scaling-box {"active-scale" if sizing_mode=="LOT_MULTIPLIER" else ""}' id='box_multiplier'>
          <div style='display:flex; justify-content:space-between; align-items:center;'>
            <label style='display:flex; align-items:center; cursor:pointer; font-weight:700; font-size:13.5px; color:#f8fafc;'>
              <input type='radio' id='radio_lot_mult' name='receiver_sizing_mode' value='LOT_MULTIPLIER' {"checked" if sizing_mode=="LOT_MULTIPLIER" else ""} onchange='highlightScalingBox()' style='width:17px; height:17px; margin-right:9px; accent-color:#10b981;'>
              📐 Option A: Direct Copy with Volume Multiplier (e.g. 3x, 5x, 10x, 20x of Master Lot)
            </label>
            <span class='state-tag {"state-on" if sizing_mode=="LOT_MULTIPLIER" else "state-off"}' id='tag_scale_mult'>
              {"🟢 ACTIVE (" + f"{cur_mult:g}x)" if sizing_mode=="LOT_MULTIPLIER" else "INACTIVE"}
            </span>
          </div>
          <div style='margin-left:26px; margin-top:8px;'>
            <div style='font-size:11.5px; color:#94a3b8;'>Click any multiplier preset (automatically selects Option A) or type any custom number (e.g. 3, 5, 7.5, 20):</div>
            <div class='pill-row'>
              {mult_buttons_html}
              <span style='font-size:12px; color:#94a3b8; margin-left:6px;'>Custom X:</span>
              <input type='number' id='custom_mult_input' name='receiver_lot_multiplier' value='{cur_mult:g}' step='any' min='0.1' max='100.0' oninput="activateMultiplierModeFromInput()" style='width:80px;'>
            </div>
          </div>
        </div>

        <!-- OPTION B: PER-POSITION SAFE EQUITY RISK % -->
        <div class='scaling-box {"active-scale" if sizing_mode=="DYNAMIC_RISK_PCT" else ""}' id='box_risk_pct'>
          <div style='display:flex; justify-content:space-between; align-items:center;'>
            <label style='display:flex; align-items:center; cursor:pointer; font-weight:700; font-size:13.5px; color:#f8fafc;'>
              <input type='radio' id='radio_dyn_risk' name='receiver_sizing_mode' value='DYNAMIC_RISK_PCT' {"checked" if sizing_mode=="DYNAMIC_RISK_PCT" else ""} onchange='highlightScalingBox()' style='width:17px; height:17px; margin-right:9px; accent-color:#10b981;'>
              ⚖️ Option B: Per-Position Safe Equity Risk % (Sizes Lot by Local SL Distance &amp; Safe Equity)
            </label>
            <span class='state-tag {"state-on" if sizing_mode=="DYNAMIC_RISK_PCT" else "state-off"}' id='tag_scale_risk'>
              {"🟢 ACTIVE (" + f"{cur_risk:g}%)" if sizing_mode=="DYNAMIC_RISK_PCT" else "INACTIVE"}
            </span>
          </div>
          <div style='margin-left:26px; margin-top:8px;'>
            <div style='font-size:11.5px; color:#94a3b8;'>Click a Risk % preset (automatically selects Option B) or type any custom %:</div>
            <div class='pill-row'>
              {risk_buttons_html}
              <span style='font-size:12px; color:#94a3b8; margin-left:6px;'>Custom %:</span>
              <input type='number' id='custom_risk_input' name='risk_pct' value='{cur_risk:g}' step='any' min='0.1' max='30.0' oninput="activateRiskModeFromInput()" style='width:80px;'>
            </div>
          </div>
        </div>

        <!-- 3. TAKE-PROFIT TARGET MODE -->
        <span class='section-label'>3. Take-Profit Target Mode (Win-Rate vs Extended Target)</span>
        <div class='pill-row' style='margin-bottom:14px;'>
          <label class='pill-radio'>
            <input type='radio' name='tp_preference' value='TP1_FIRST' {"checked" if tp_pref=="TP1_FIRST" else ""}>
            <span>🎯 TP1 First (High Win-Rate + 90% Ratchet Free-Runner to TP2+)</span>
          </label>
          <label class='pill-radio'>
            <input type='radio' name='tp_preference' value='TP2_DIRECT' {"checked" if tp_pref=="TP2_DIRECT" else ""}>
            <span>🚀 TP2 Direct (Full Extended Target)</span>
          </label>
        </div>

        <!-- 4. SYMBOL & CIRCUIT BREAKER RADIO BUTTONS -->
        <div style='display:grid; grid-template-columns:1fr 1fr; gap:12px; margin-top:10px;'>
          <div>
            <span class='section-label'>4. Receiver Symbol Binding</span>
            <div class='pill-row' style='margin-top:4px;'>
              <label class='pill-radio'>
                <input type='radio' name='configured_symbol' value='AUTO' {"checked" if cur_sym=="AUTO" else ""}>
                <span>AUTO-DETECT</span>
              </label>
              <label class='pill-radio'>
                <input type='radio' name='configured_symbol' value='XAUUSD.micro' {"checked" if cur_sym=="XAUUSD.micro" else ""}>
                <span>XAUUSD.micro</span>
              </label>
              <label class='pill-radio'>
                <input type='radio' name='configured_symbol' value='XAUUSD' {"checked" if cur_sym=="XAUUSD" else ""}>
                <span>XAUUSD</span>
              </label>
            </div>
          </div>

          <div>
            <span class='section-label'>5. Circuit Breaker Scope</span>
            <div class='pill-row' style='margin-top:4px;'>
              <label class='pill-radio'>
                <input type='radio' name='circuit_breaker_scope' value='ALL_TRADES' {"checked" if cur_scope=="ALL_TRADES" else ""}>
                <span>All Trades</span>
              </label>
              <label class='pill-radio'>
                <input type='radio' name='circuit_breaker_scope' value='AUTO_ONLY_77XX' {"checked" if cur_scope=="AUTO_ONLY_77XX" else ""}>
                <span>77XXXX Only</span>
              </label>
            </div>
          </div>
        </div>

        <!-- 5. RECEIVER GUARDRAIL LIMITS -->
        <div style='display:grid; grid-template-columns:repeat(3, 1fr); gap:10px; margin-top:14px; font-size:11.5px; color:#94a3b8;'>
          <label>Max Consec Losses:<br>
            <input type='number' name='max_consecutive_losses' value='{st.get("max_consecutive_losses", 3)}' step='1' min='1' max='20' style='width:88%; margin-top:4px;'>
          </label>
          <label>Max Daily Losses:<br>
            <input type='number' name='max_daily_losses' value='{st.get("max_daily_losses", 5)}' step='1' min='1' max='30' style='width:88%; margin-top:4px;'>
          </label>
          <label>Manual Loss Cap %:<br>
            <input type='number' name='manual_max_loss_pct' value='{st.get("manual_max_loss_pct", 30.0)}' step='any' min='5.0' max='50.0' style='width:88%; margin-top:4px;'>
          </label>
        </div>

        <button type='submit' class='btn-primary' style='margin-top:16px; width:100%;'>💾 Save &amp; Apply Receiver Copier Configuration Now</button>
      </form>
    </div>
    """


def render_full_dashboard_html(st: dict, live: dict, vault_data: dict, banner: str, token: str) -> str:
    role = str(st.get("node_role", "SENDER_MASTER")).upper()
    is_receiver = "RECEIVER" in role

    sym = live["sym"]
    spot = live["spot"]
    spread_pts = live["spread_pts"]
    poc = live["poc"]
    vwap = live["vwap"]
    m15_atr = live["m15_atr"]
    atr_075 = live["atr_075"]
    atr_150 = live["atr_150"]
    balance = live["balance"]
    equity = live["equity"]
    safe_eq = live["safe_eq"]
    ndx_chg = live["ndx_chg"]
    vix_price = live["vix_price"]
    vix_chg = live["vix_chg"]
    counts = live["counts"]
    pos_rows_html = live["pos_rows_html"]
    trap_rows_html = live["trap_rows_html"]

    debate_html = ""
    if vault_data and vault_data.get("raw_ai_response"):
        raw_resp = vault_data["raw_ai_response"]
        ts_str = vault_data.get("timestamp_gst", "")
        trig_str = vault_data.get("trigger_reason", "")
        if isinstance(raw_resp, list):
            for turn in raw_resp:
                ag_name = turn.get("agent", "Agent")
                ag_model = turn.get("model", "gemini-2.5-pro")
                ag_content = str(turn.get("content", "")).replace("<", "&lt;").replace(">", "&gt;")
                debate_html += f"""
                <div style='background:#0f172a; border:1px solid #1e293b; border-radius:6px; padding:10px; margin-bottom:8px;'>
                  <div style='color:#38bdf8; font-weight:700; font-size:12px; margin-bottom:4px;'>🧠 {ag_name} <span style='color:#64748b;'>({ag_model})</span></div>
                  <pre style='white-space:pre-wrap; font-size:11.5px; color:#cbd5e1; margin:0; font-family:Consolas,monospace;'>{ag_content}</pre>
                </div>
                """
        else:
            pretty_json = json.dumps(raw_resp, indent=2).replace("<", "&lt;").replace(">", "&gt;")
            debate_html = f"<pre style='white-space:pre-wrap; font-size:11.5px; color:#cbd5e1;'>{pretty_json}</pre>"
        debate_header = f"Latest Debate: Magic #{vault_data.get('magic_id')} | {trig_str} | {ts_str}"
    else:
        debate_header = "No Cloud Swarm debate recorded in decision_vault/ yet."
        debate_html = "<div style='color:#64748b; font-size:12px;'>Run <code>python autonomous_engine.py --live-once</code> on Master to populate the 3-Agent Debate transcript.</div>"

    # Left Column: Role-specific Settings Card (Master Risk Card on :8022 vs Receiver Copier Card on :8013)
    settings_card_html = (
        render_receiver_copier_settings_card(st, token)
        if is_receiver
        else render_sender_master_settings_card(st, token)
    )

    # Right Column: Master Playbook Deployer (ONLY on Sender :8022) + Vault Viewer
    master_playbook_panel = ""
    if not is_receiver:
        master_playbook_panel = f"""
        <div class='card'>
          <div class='card-title'>🚀 Deploy Manual AI Playbook JSON (Master 13XXXXX Channel)</div>
          <form method='post' action='/deploy_playbook'>
            <input type='hidden' name='token' value='{token}'>
            <textarea name='playbook_json' rows='7' placeholder='Paste Gemini / Telegram 2-Scenario JSON Playbook here... (Page will never auto-reload while you type or paste)' style='width:100%; background:#0f172a; color:#e2e8f0; border:1px solid #334155; border-radius:6px; padding:10px; font-family:Consolas,monospace; font-size:12px;'></textarea>
            <div style='display:flex; gap:14px; align-items:center; margin-top:10px; flex-wrap:wrap;'>
              <label style='font-size:12px;'>Risk %:
                <input type='number' name='risk_pct' value='{st.get("risk_pct", 2.0)}' step='any' min='0.1' max='30' style='width:70px;'>
              </label>
              <label style='font-size:12px;'>Lot Override (0=Auto):
                <input type='number' name='lot_override' value='0.0' step='any' min='0.0' style='width:75px;'>
              </label>
              <label style='font-size:12px; display:flex; align-items:center; gap:5px;'>
                <input type='checkbox' name='replicate_flag' value='true' {"checked" if st.get("replicate_to_receiver", True) else ""}>
                📡 Broadcast to Receiver (:8013)
              </label>
              <button type='submit' class='btn-primary'>🚀 Validate &amp; Arm 13XXXXX Traps</button>
            </div>
          </form>
        </div>
        """

    node_color = "#a855f7" if is_receiver else "#10b981"
    node_badge_txt = "🟣 RECEIVER SLAVE NODE (:8013)" if is_receiver else "🟢 SENDER MASTER NODE (:8022)"
    kill_btn_txt = "🟢 RELEASE KILL SWITCH" if st.get("kill_switch") else "🛑 ENGAGE KILL SWITCH"
    kill_btn_cls = "btn-success" if st.get("kill_switch") else "btn-danger"

    return f"""<!DOCTYPE html>
<html>
<head>
  <meta charset='utf-8'>
  <meta name='viewport' content='width=device-width, initial-scale=1'>
  <title>MT5 Unified Sniper v10.3 — {role}</title>
  <style>
    body {{ background:#0b1120; color:#e2e8f0; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif; margin:0; padding:16px; }}
    .top-bar {{ display:flex; justify-content:space-between; align-items:center; background:#111827; border:1px solid #1f2937; border-left:5px solid {node_color}; padding:12px 18px; border-radius:8px; margin-bottom:14px; flex-wrap:wrap; gap:10px; }}
    .hud-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(155px, 1fr)); gap:10px; margin-bottom:14px; }}
    .hud-box {{ background:#111827; border:1px solid #1f2937; padding:10px 12px; border-radius:8px; }}
    .hud-label {{ color:#94a3b8; font-size:11px; text-transform:uppercase; letter-spacing:0.5px; }}
    .hud-val {{ font-size:17px; font-weight:700; color:#f8fafc; margin-top:3px; }}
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
    .btn-atr:hover {{ background:#1d4ed8; }}
    .btn-pip {{ background:#0d9488; }}
    .btn-be {{ background:#ca8a04; }}
    .btn-clear {{ background:#475569; }}
    .btn-warn {{ background:#d97706; }}
    .btn-danger {{ background:#dc2626; }}
    .btn-success {{ background:#16a34a; }}
    .btn-primary {{ background:#2563eb; color:#fff; border:none; padding:11px 18px; border-radius:6px; font-weight:700; cursor:pointer; font-size:13px; transition:0.15s; }}
    .btn-primary:hover {{ background:#1d4ed8; }}
    .banner {{ background:#1e293b; border-left:4px solid #38bdf8; padding:10px 14px; border-radius:6px; margin-bottom:14px; font-size:13px; font-weight:600; }}
    .grid-2 {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(430px, 1fr)); gap:14px; }}
    input[type=number], input[type=text] {{ background:#0f172a; color:#f8fafc; border:1px solid #334155; padding:6px 10px; border-radius:6px; font-size:13px; font-weight:700; }}

    .active-mode-banner {{ background:#065f46; border:1px solid #10b981; color:#ecfdf5; padding:4px 10px; border-radius:6px; font-size:11.5px; font-weight:700; }}
    .paused-mode-banner {{ background:#7f1d1d; border:1px solid #ef4444; color:#fef2f2; padding:4px 10px; border-radius:6px; font-size:11.5px; font-weight:700; }}
    .state-tag {{ padding:2px 7px; border-radius:4px; font-size:10px; font-weight:800; letter-spacing:0.4px; }}
    .state-on {{ background:#059669; color:#ffffff; }}
    .state-paused {{ background:#dc2626; color:#ffffff; }}
    .state-off {{ background:#1e293b; color:#64748b; }}

    .section-label {{ font-size:11.5px; font-weight:700; color:#94a3b8; text-transform:uppercase; letter-spacing:0.5px; margin-bottom:6px; display:block; }}
    .radio-group {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(155px, 1fr)); gap:8px; margin-bottom:14px; }}
    .radio-card {{ position:relative; display:flex; align-items:center; background:#0f172a; border:2px solid #1e293b; border-radius:8px; padding:10px 12px; cursor:pointer; transition:all 0.15s ease; }}
    .radio-card:hover {{ border-color:#475569; }}
    .radio-card input[type=radio] {{ accent-color:#38bdf8; width:16px; height:16px; margin-right:10px; cursor:pointer; }}
    .radio-card.active-card {{ border-color:#10b981; background:#064e3b44; box-shadow:0 0 10px rgba(16,185,129,0.2); }}
    .radio-card.active-card-paused {{ border-color:#ef4444; background:#7f1d1d44; box-shadow:0 0 10px rgba(239,68,68,0.2); }}
    .radio-card-title {{ font-size:12.5px; font-weight:700; color:#f8fafc; }}
    .radio-card-sub {{ font-size:10.5px; color:#94a3b8; margin-top:3px; }}

    .scaling-box {{ background:#0f172a; border:2px solid #1e293b; border-radius:8px; padding:12px 14px; margin-bottom:12px; transition:all 0.2s; }}
    .scaling-box.active-scale {{ border-color:#10b981; background:#064e3b33; }}
    .pill-row {{ display:flex; gap:6px; flex-wrap:wrap; align-items:center; margin-top:8px; }}
    .preset-btn {{ padding:6px 12px; background:#1e293b; border:1px solid #334155; border-radius:6px; font-size:12px; font-weight:700; color:#cbd5e1; cursor:pointer; transition:0.15s; }}
    .preset-btn:hover {{ border-color:#60a5fa; color:#fff; }}
    .preset-btn-active {{ background:#2563eb !important; border-color:#60a5fa !important; color:#ffffff !important; box-shadow:0 0 8px rgba(37,99,235,0.5); }}

    .pill-radio {{ cursor:pointer; }}
    .pill-radio input[type=radio] {{ display:none; }}
    .pill-radio span {{ display:inline-block; padding:6px 12px; background:#1e293b; border:1px solid #334155; border-radius:6px; font-size:12px; font-weight:700; color:#cbd5e1; transition:0.15s; }}
    .pill-radio input[type=radio]:checked + span {{ background:#2563eb; border-color:#60a5fa; color:#ffffff; box-shadow:0 0 8px rgba(37,99,235,0.5); }}
  </style>
</head>
<body>
  <div class='top-bar'>
    <div>
      <div style='font-size:18px; font-weight:800;'>🎯 MT5 UNIFIED SNIPER v10.3 <span style='color:{node_color}; margin-left:8px;'>{node_badge_txt}</span></div>
      <div style='font-size:11.5px; color:#94a3b8; margin-top:2px;'>Symbol: <b id='hud_sym'>{sym}</b> | Smart AJAX Telemetry (Forms Never Reset While Editing)</div>
    </div>
    <div style='display:flex; gap:8px; flex-wrap:wrap;'>
      <a href='/unlock_circuit?token={token}' class='btn-mini btn-atr' style='text-decoration:none; padding:7px 12px;'>🔓 Reset Circuit Breaker</a>
      <a href='/purge_traps/all?token={token}' class='btn-mini btn-warn' style='text-decoration:none; padding:7px 12px;'>🧹 Purge All Traps</a>
      <a href='/export_ledger?token={token}' class='btn-mini btn-pip' style='text-decoration:none; padding:7px 12px;'>📥 Export CSV Ledger</a>
      <a href='/toggle_kill?token={token}' class='btn-mini {kill_btn_cls}' style='text-decoration:none; padding:7px 12px;'>{kill_btn_txt}</a>
    </div>
  </div>

  <div class='banner' id='live_banner'>{banner}</div>

  <div class='hud-grid'>
    <div class='hud-box'>
      <div class='hud-label'>Balance / Equity</div>
      <div class='hud-val' id='hud_bal_eq'>${balance:,.2f} <span style='font-size:13px; color:#38bdf8;'>/ ${equity:,.2f}</span></div>
    </div>
    <div class='hud-box'>
      <div class='hud-label'>🛡️ True Safe Equity (If All SLs Hit)</div>
      <div class='hud-val' id='hud_safe_eq' style='color:#4ade80;'>${safe_eq:,.2f}</div>
    </div>
    <div class='hud-box'>
      <div class='hud-label'>Live Spot &amp; Spread</div>
      <div class='hud-val' id='hud_spot'>${spot:,.2f} <span style='font-size:12px; color:#facc15;'>({spread_pts} pts)</span></div>
    </div>
    <div class='hud-box'>
      <div class='hud-label'>Daily POC / Session VWAP</div>
      <div class='hud-val' id='hud_poc_vwap'>${poc:,.2f} <span style='font-size:13px; color:#94a3b8;'>/ ${vwap:,.2f}</span></div>
    </div>
    <div class='hud-box'>
      <div class='hud-label'>M15 ATR (Trail Presets)</div>
      <div class='hud-val' id='hud_atr'>${m15_atr} <span style='font-size:11px; color:#94a3b8;'>(0.75x=${atr_075} | 1.5x=${atr_150})</span></div>
    </div>
    <div class='hud-box'>
      <div class='hud-label'>Tech (NDX) &amp; VIX Radar</div>
      <div class='hud-val' id='hud_macro' style='font-size:14px;'>NDX: {ndx_chg:+.2f}% | VIX: {vix_price} ({vix_chg:+.1f}%)</div>
    </div>
    <div class='hud-box'>
      <div class='hud-label'>Channel Slots (2 Dir / 3 Tot)</div>
      <div class='hud-val' id='hud_slots' style='font-size:12.5px;'>77X: {counts.get('auto_total',0)}/3 ({counts.get('auto_buys',0)}L/{counts.get('auto_sells',0)}S) | 13X: {counts.get('dash_total',0)}/3 | Man: {counts.get('manual_total',0)}</div>
    </div>
  </div>

  <!-- SECTION 1: LIVE RUNNING POSITIONS & 1-CLICK TRAILING STOP CONTROLS -->
  <div class='card'>
    <div class='card-title'>
      <span>⚡ Live Running Positions &amp; Per-Ticket Trailing Stop Controls</span>
      <span style='font-size:11px; color:#4ade80;'>🟢 Smart Background Sync Active (Updates every 3s without reloading page)</span>
    </div>
    <table>
      <thead>
        <tr>
          <th>Ticket &amp; Channel</th>
          <th>Side &amp; Lot</th>
          <th>Entry / Current</th>
          <th>SL / TP</th>
          <th>Floating PnL</th>
          <th>Current Ratchet / Trail Status</th>
          <th>1-Click Trailing Stop &amp; Tactical Actions</th>
        </tr>
      </thead>
      <tbody id='positions_tbody'>
        {pos_rows_html}
      </tbody>
    </table>
  </div>

  <!-- SECTION 2: ARMED VIRTUAL TRAPS QUEUE -->
  <div class='card'>
    <div class='card-title'>
      <span>🪤 Armed Virtual Traps Queue (77XXXXX Auto-Swarm &amp; 13XXXXX Playbook)</span>
      <div>
        <a href='/purge_traps/auto?token={token}' class='btn-mini btn-clear' style='text-decoration:none;'>Purge 77XXXXX</a>
        <a href='/purge_traps/manual?token={token}' class='btn-mini btn-clear' style='text-decoration:none;'>Purge 13XXXXX</a>
      </div>
    </div>
    <table>
      <thead>
        <tr>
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

  <!-- SECTION 3: ROLE-SPECIFIC SETTINGS + PLAYBOOK / DEBATE VIEWER -->
  <div class='grid-2'>
    {settings_card_html}

    <div>
      {master_playbook_panel}
      <div class='card'>
        <details>
          <summary style='cursor:pointer; font-weight:700; color:#38bdf8; font-size:13.5px;'>🧠 Latest 3-Agent Cloud Brain Debate Transcript (Zero-CPU Vault Viewer)</summary>
          <div style='margin-top:10px;'>
            <div style='font-size:11.5px; color:#94a3b8; margin-bottom:8px;'>{debate_header}</div>
            {debate_html}
          </div>
        </details>
      </div>
    </div>
  </div>

  <script>
    function setMasterAutoRisk(val, btnEl) {{
      const inp = document.getElementById('master_auto_risk_input');
      if (inp) inp.value = val;
      document.querySelectorAll('.preset-btn').forEach(b => b.classList.remove('preset-btn-active'));
      if (btnEl) btnEl.classList.add('preset-btn-active');
    }}

    function updateExecModeUI(mode) {{
      const cards = document.querySelectorAll('.radio-group .radio-card');
      cards.forEach(c => {{
        c.classList.remove('active-card');
        c.classList.remove('active-card-paused');
      }});
      const tInst = document.getElementById('tag_instant');
      const tRep  = document.getElementById('tag_replicate');
      const tPau  = document.getElementById('tag_paused');
      if (tInst) {{ tInst.className = 'state-tag ' + (mode === 'INSTANT_DEAL_COPY' ? 'state-on' : 'state-off'); tInst.innerText = mode === 'INSTANT_DEAL_COPY' ? '🟢 ACTIVE' : 'INACTIVE'; }}
      if (tRep)  {{ tRep.className  = 'state-tag ' + (mode === 'REPLICATE_TRAPS' ? 'state-on' : 'state-off'); tRep.innerText  = mode === 'REPLICATE_TRAPS' ? '🟢 ACTIVE' : 'INACTIVE'; }}
      if (tPau)  {{ tPau.className  = 'state-tag ' + (mode === 'PAUSED' ? 'state-paused' : 'state-off'); tPau.innerText  = mode === 'PAUSED' ? '🔴 PAUSED (ACTIVE)' : 'INACTIVE'; }}

      const checkedRadio = document.querySelector(`input[name="receiver_execution_mode"][value="${{mode}}"]`);
      if (checkedRadio) {{
        checkedRadio.checked = true;
        const parentCard = checkedRadio.closest('.radio-card');
        if (parentCard) parentCard.classList.add(mode === 'PAUSED' ? 'active-card-paused' : 'active-card');
      }}
    }}

    function highlightScalingBox() {{
      const multRadio = document.getElementById('radio_lot_mult');
      const isMult = multRadio && multRadio.checked;
      const boxMult = document.getElementById('box_multiplier');
      const boxRisk = document.getElementById('box_risk_pct');
      const tagMult = document.getElementById('tag_scale_mult');
      const tagRisk = document.getElementById('tag_scale_risk');
      const multVal = document.getElementById('custom_mult_input') ? document.getElementById('custom_mult_input').value : '3';
      const riskVal = document.getElementById('custom_risk_input') ? document.getElementById('custom_risk_input').value : '2';

      if (boxMult) boxMult.className = 'scaling-box ' + (isMult ? 'active-scale' : '');
      if (boxRisk) boxRisk.className = 'scaling-box ' + (!isMult ? 'active-scale' : '');

      if (tagMult) {{
        tagMult.className = 'state-tag ' + (isMult ? 'state-on' : 'state-off');
        tagMult.innerText = isMult ? `🟢 ACTIVE (${{multVal}}x)` : 'INACTIVE';
      }}
      if (tagRisk) {{
        tagRisk.className = 'state-tag ' + (!isMult ? 'state-on' : 'state-off');
        tagRisk.innerText = !isMult ? `🟢 ACTIVE (${{riskVal}}%)` : 'INACTIVE';
      }}
    }}

    function selectMultiplierPreset(val, btnEl) {{
      const multInput = document.getElementById('custom_mult_input');
      const multRadio = document.getElementById('radio_lot_mult');
      if (multInput) multInput.value = val;
      if (multRadio) multRadio.checked = true;
      document.querySelectorAll('.mult-btn').forEach(b => b.classList.remove('preset-btn-active'));
      document.querySelectorAll('.risk-btn').forEach(b => b.classList.remove('preset-btn-active'));
      if (btnEl) btnEl.classList.add('preset-btn-active');
      highlightScalingBox();
    }}

    function selectRiskPreset(val, btnEl) {{
      const riskInput = document.getElementById('custom_risk_input');
      const riskRadio = document.getElementById('radio_dyn_risk');
      if (riskInput) riskInput.value = val;
      if (riskRadio) riskRadio.checked = true;
      document.querySelectorAll('.risk-btn').forEach(b => b.classList.remove('preset-btn-active'));
      document.querySelectorAll('.mult-btn').forEach(b => b.classList.remove('preset-btn-active'));
      if (btnEl) btnEl.classList.add('preset-btn-active');
      highlightScalingBox();
    }}

    function activateMultiplierModeFromInput() {{
      const multRadio = document.getElementById('radio_lot_mult');
      if (multRadio) multRadio.checked = true;
      document.querySelectorAll('.mult-btn').forEach(b => b.classList.remove('preset-btn-active'));
      highlightScalingBox();
    }}

    function activateRiskModeFromInput() {{
      const riskRadio = document.getElementById('radio_dyn_risk');
      if (riskRadio) riskRadio.checked = true;
      document.querySelectorAll('.risk-btn').forEach(b => b.classList.remove('preset-btn-active'));
      highlightScalingBox();
    }}

    // Smart Background AJAX Updater: Refreshes HUD, Positions & Traps every 3s WITHOUT touching Settings Forms!
    setInterval(async () => {{
      try {{
        const activeEl = document.activeElement;
        const isTypingPips = activeEl && activeEl.classList && activeEl.classList.contains('pip-input');

        const resp = await fetch('/api/live_state?token={token}');
        if (!resp.ok) return;
        const d = await resp.json();

        document.getElementById('hud_sym').innerText = d.sym;
        document.getElementById('hud_bal_eq').innerHTML = '$' + d.balance.toLocaleString('en-US', {{minimumFractionDigits:2, maximumFractionDigits:2}}) + " <span style='font-size:13px; color:#38bdf8;'>/ $" + d.equity.toLocaleString('en-US', {{minimumFractionDigits:2, maximumFractionDigits:2}}) + "</span>";
        document.getElementById('hud_safe_eq').innerText = '$' + d.safe_eq.toLocaleString('en-US', {{minimumFractionDigits:2, maximumFractionDigits:2}});
        document.getElementById('hud_spot').innerHTML = '$' + d.spot.toLocaleString('en-US', {{minimumFractionDigits:2, maximumFractionDigits:2}}) + " <span style='font-size:12px; color:#facc15;'>(" + d.spread_pts + " pts)</span>";
        document.getElementById('hud_poc_vwap').innerHTML = '$' + d.poc.toFixed(2) + " <span style='font-size:13px; color:#94a3b8;'>/ $" + d.vwap.toFixed(2) + "</span>";
        document.getElementById('hud_atr').innerHTML = '$' + d.m15_atr + " <span style='font-size:11px; color:#94a3b8;'>(0.75x=$" + d.atr_075 + " | 1.5x=$" + d.atr_150 + ")</span>";
        const c = d.counts || {{}};
        document.getElementById('hud_slots').innerText = `77X: ${{c.auto_total||0}}/3 (${{c.auto_buys||0}}L/${{c.auto_sells||0}}S) | 13X: ${{c.dash_total||0}}/3 | Man: ${{c.manual_total||0}}`;

        if (!isTypingPips) {{
          document.getElementById('positions_tbody').innerHTML = d.pos_rows_html;
        }}
        document.getElementById('traps_tbody').innerHTML = d.trap_rows_html;
      }} catch (e) {{}}
    }}, 3000);
  </script>
</body>
</html>"""
