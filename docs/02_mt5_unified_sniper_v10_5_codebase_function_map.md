# 02 — MT5 Unified Sniper v10.5: Codebase & Function Map

**Baseline Version:** `v10.5-stable` (Frozen November 19, 2026)  
**Repository Root:** `C:\MT5_Sniper_V10_Repo\` (Private GitHub Monorepo)  
**Purpose:** Authoritative "which function lies where" directory, state-file ownership matrix, and end-to-end execution flow for v10.6+ development.

---

## 1. Master Module Inventory (11 Production Code Modules)

| Repo Path | Production VPS / Cloud Path | Active On | Primary Role |
| :--- | :--- | :--- | :--- |
| `cloud_brain/cloud_swarm.py` | `C:\MT5_Trading_Bot_V7\Cloud_swarm\` -> Cloud Run (`me-central1`) | Cloud Brain | Stateless 3-Agent Triple-Lens AI debate engine returning validated JSON playbooks. |
| `local_node/autonomous_engine.py` | `C:\MT5_Sniper_V10_Master\` | Master Only | 24/5 cron scheduler, Tier-1 USD news triggers, post-close re-trigger, and `77XXXXX` Auto-Swarm dispatch. |
| `local_node/telegram_bridge.py` | `C:\MT5_Sniper_V10_Master\` *(code synced to Receiver, daemon disabled)* | Master Only | Telegram command router, 6-Pillar Macro Dossier, Multi-Year HTF Structure Engine, and chart screenshot bridge. |
| `local_node/server.py` | `C:\MT5_Sniper_V10_Master\` & `C:\MT5_Sniper_V10_Receiver\` | Both (`:8022` / `:8013`) | FastAPI Command Center backend, auth wall, POC/VWAP & R:R gate, trap recalculation, and Master-to-Receiver webhooks. |
| `local_node/dashboard_ui.py` | `C:\MT5_Sniper_V10_Master\` & `C:\MT5_Sniper_V10_Receiver\` | Both | Role-separated HTML/CSS/JS UI templates and 3-second zero-reload AJAX table renderers. |
| `local_node/execution.py` | `C:\MT5_Sniper_V10_Master\` & `C:\MT5_Sniper_V10_Receiver\` | Both | Yahoo v8 intermarket fetcher, forward-only closed-candle/wick condition engine, MT5 order dispatcher, and loopback broadcasters. |
| `local_node/watcher.py` | `C:\MT5_Sniper_V10_Master\` & `C:\MT5_Sniper_V10_Receiver\` | Both | 2-second execution daemon: polls virtual traps, enforces watermarked circuit breaker, sweeps stale/Friday orders, and syncs MT5 HUD. |
| `local_node/risk_manager.py` | `C:\MT5_Sniper_V10_Master\` & `C:\MT5_Sniper_V10_Receiver\` | Both | Isolated MT5 initialization, POC/VWAP & M15 ATR math, Smart Adaptive SL Shield, True Safe Equity sizing, and small-account lot caps. |
| `local_node/bookkeeper.py` | `C:\MT5_Sniper_V10_Master\` & `C:\MT5_Sniper_V10_Receiver\` | Both | 17-column CSV audit ledger (`swarm_ledger.csv`), forensic JSON vault (`decision_vault/`), and `/report [days]` analytics generator. |
| `local_node/logger.py` | `C:\MT5_Sniper_V10_Master\` & `C:\MT5_Sniper_V10_Receiver\` | Both | Standardized Dubai GST (`UTC+4`) timestamped console logging. |
| `mql5/PositionManager_V10.mq5` | Master & Receiver MT5 `MQL5\Experts\` | Both Terminals | Tick-by-tick C++ EA: Option A Manual Auto-Armor, 4-stage profit ratchet, dashboard trailing overrides, chart HUD, and screenshot capture. |

---

## 2. File-by-File Function Directory ("Which Function Lies Where")

### 2.1 `cloud_brain/cloud_swarm.py` (Google Cloud Run — Port `8080`)
* **Endpoints:**
  * `GET /` — Health check returning active model alias (`gemini-flash-latest`) and version banner (`v10.5`).
  * `POST /analyze_market` — Authenticated via `SECRET_TOKEN`; accepts consolidated telemetry (`[SESSION_STATE v10.5]` + `[HTF_MACRO_STRUCTURE_&_REGIME]` + 6-Pillar Macro Dossier) and executes the 3-Agent debate.
* **Core Logic & Agents:**
  * **Gemini v1beta REST Wrapper:** Calls `GEMINI_MODEL` (`gemini-flash-latest`) via `x-goog-api-key` with Flash-only retry logic and `use_google_search=False` (eliminating redundant search tool billing because local Master already supplies the 6-Pillar Macro Dossier).
  * **Agent 1 (Macro & Flow):** Scores macro bias (`0–100`) using DXY, US10Y/US02Y yields, Silver (`XAGUSD`), BRICS/physical floor, and a `-20` point `NDX`/`VIX` equity margin-call penalty.
  * **Agent 2 (Technical Structure):** Consumes `[HTF_MACRO_STRUCTURE_&_REGIME]` (`Trend_Regime`, `H4 ADX(14)`, `D1 EMA 20/50/200`, 52-week band, 2Y–3Y Weekly/Monthly Demand Shelves, `$50` round numbers, D1 Fib extensions) alongside Intraday POC, Session VWAP, and PDH/PDL. Enforces the **Strong-Trend Veto** (forbids M15 counter-trend `scenario_b` knife-catches during `STRONG_BEAR_TREND` / `STRONG_BULL_TREND`).
  * **Agent 3 (Execution Chief):** Blends Agent 1 (`40%`) + Agent 2 (`60%`), caps Asian session confidence at `55`, anchors air-pocket targets to multi-year shelves/Fibs, and emits strict JSON `scenarios` (`scenario_a`, `scenario_b`) with `execution_conditions` and `invalidation_conditions`.

### 2.2 `local_node/autonomous_engine.py` (Master Only)
* **Scheduling & Trigger Loop:**
  * **2H Cron Window:** Runs Mon–Fri between `08:05` and `22:05 GST`; hard-blocked on weekends and Mondays before `08:00 GST`.
  * **Dynamic Tier-1 News Triggers:** Reads `ff_calendar_cache.json` to fire `PRE_60M` and `POST_15M` market evaluations around high-impact USD releases.
  * **Post-Close Re-Trigger:** Detects when an active `77XXXXX` position closes and triggers a fresh Cloud Brain evaluation after a 90-second cooldown.
  * **Dispatch Pipeline:** Refreshes telemetry, posts to Cloud Run `/analyze_market`, passes returned scenarios through `server.enforce_local_poc_vwap_and_rr_gate()` (or local gate equivalent), writes accepted `77XXXXX` traps to `auto_traps.json`, logs to `bookkeeper`, and broadcasts to Receiver via `execution.replicate_traps_to_receiver_async()`.

### 2.3 `local_node/telegram_bridge.py` (Master Active)
* **Multi-Year HTF Telemetry & Macro Engines:**
  * `get_htf_macro_structure_and_regime(symbol)` — Scans `250 D1` (~1Y), `104 W1` (2Y), and `36 MN1` (3Y) bars from MT5; computes `D1 EMA 20/50/200`, `H4 ADX(14)` (+DI/-DI), D1 consecutive closes, deterministic `Trend_Regime`, unbroken Weekly/Monthly Demand & Supply Shelves, `$50` institutional round numbers, and D1 Fib extensions (`1.272`, `1.618`) for air-pocket regimes.
  * **6-Pillar Macro Dossier Generator:** Calls Gemini Flash every 4 hours (or on-demand with `force_macro_refresh=True`) and caches the 3-part macro summary in `macro_dossier.json`.
  * **ForexFactory Calendar Sync:** Fetches and caches weekly USD Tier-1 events into `ff_calendar_cache.json`.
  * **Chart Screenshot Bridge:** Writes `M15` or `H4` trigger commands to `MQL5\Files\cmd_screenshot.txt`, waits for `PositionManager_V10.mq5` to render `chart_sync.png`, and dispatches it via native Telegram `/sendPhoto`.
* **Telegram Command Handlers:**
  * `/sniper_sync` & `/macro_sync` — Full telemetry + annotated `M15`/`H4` photo + copyable plain-text `[SESSION_STATE v10.5]` & `[HTF_MACRO_STRUCTURE_&_REGIME]`.
  * `/agent_sync` / `/cloud_sync` — On-demand Cloud Brain `/analyze_market` dispatch.
  * `/brief` (or `/levels`) — Live HUD showing `Trend_Regime`, `H4 ADX`, `D1 EMAs`, 5-Row Key Levels Ladder, 2Y–3Y Demand Shelves, and Manual Auto-Armor preview.
  * `/report [days]` — Live account health + calls `bookkeeper.generate_telegram_report(days)`.
  * `/lock_be`, `/trail_atr`, `/trail_pips` — Writes live trailing overrides to `trailing_overrides.csv`.
  * `/export_ledger` — Uploads `swarm_ledger.csv` directly into Telegram chat.

### 2.4 `local_node/server.py` (FastAPI Command Center — Master `:8022`, Receiver `:8013`)
* **Auth & Parsing Helpers:**
  * `verify_token(token)` — Enforces strict passphrase (`DASHBOARD_PASSPHRASE`) or internal `SECRET_TOKEN`; returns HTTP `401` on missing/invalid tokens.
  * `get_latest_mt5_deal_timestamp()` — Captures latest MT5 deal timestamp for clean circuit-breaker watermarking.
  * `clean_and_parse_json(raw_text)` — Universal JSON normalizer stripping Markdown fences and trailing commas from pasted AI playbooks.
  * `infer_order_type(sc, spot)` — Validates and normalizes `BUY_LIMIT`, `SELL_LIMIT`, `BUY_STOP`, and `SELL_STOP` against live Spot.
* **Quantitative Gate & State Sync:**
  * `enforce_local_poc_vwap_and_rr_gate(symbol, sc_key, sc, poc, vwap, risk_pct, lot_override, sender_contract_size, is_replicated)` — Enforces `MIN_CONFIDENCE_TO_ARM = 55`, geometric validity, POC/VWAP confirmation injection for stop orders, spread-adjusted entries, Hybrid SL Pad sizing, and R:R floors (`0.90` Master `TP1_FIRST`, `1.00` `TP2_DIRECT`, `0.75` Receiver `is_replicated=True`).
  * `recalculate_existing_traps_on_settings_change()` — Immediately recalculates `lot_size`, `stop_loss`, `chosen_tp`, and `rr_ratio` across `auto_traps.json` and `virtual_traps.json` whenever dashboard settings are saved.
  * `get_mql5_override_filepath()` & `upsert_trailing_override(ticket, mode, value)` — Atomically updates `MQL5\Files\trailing_overrides.csv`.
  * `get_consolidated_telemetry_and_tables(token)` — Reads fresh `< 6s` `live_positions_cache.json` (with direct MT5 fallback) and renders HTML rows via `dashboard_ui.py`.
* **HTTP Routes:**
  * `GET /` — Renders full Command Center HTML.
  * `GET /api/live_state` — JSON payload polled every 3 seconds by dashboard JS.
  * `POST /api/set_trailing` — Locks Breakeven (`+$0.25`) or writes `ATR`/`PIPS`/`CLEAR` override.
  * `POST /api/position_action` — Executes `CLOSE_50` or `CLOSE_100` market close on a live ticket.
  * `POST /api/update_settings` — Persists Master or Receiver settings into `bot_state.json` and triggers trap recalculation.
  * `GET /toggle_kill` & `GET /unlock_circuit` — Engages/releases Kill Switch and resets watermarked loss counters.
  * `GET /purge_traps/{source_type}` & `GET /cancel_single_trap/{source_file}/{idx}` — Cancels armed traps and purges unfilled MT5 pending batches.
  * `GET /export_ledger` — Streams `swarm_ledger.csv` download.
  * `POST /deploy_playbook` — Parses manual AI JSON playbook, runs gate, arms `13XXXXX` traps in `virtual_traps.json`, logs to vault/ledger, and replicates to Receiver.
  * `POST /api/replicate_traps` — Receiver endpoint accepting Master traps (`is_replicated=True`) and arming local `auto_traps.json` / `virtual_traps.json`.
  * `POST /api/copy_deal` — Receiver endpoint executing immediate market copy when `receiver_execution_mode == "INSTANT_DEAL_COPY"`.

### 2.5 `local_node/dashboard_ui.py` (Both Nodes)
* `render_positions_rows(positions, m15_atr, token)` — Builds live position table rows with progress bars, ratchet status badges, `LOCK BE`, `ATR`/`PIPS` override inputs (`.pip-input` focus-protected against AJAX clobbering), and `50%`/`100%` close buttons.
* `render_traps_rows(a_traps, v_traps, token)` — Renders armed `77XXXXX` Auto-Swarm and `13XXXXX` Playbook virtual traps with conditions, R:R, lot size, and individual cancel actions.
* `render_sender_master_settings_card(...)` — Master-only governance card (`77XX` Risk %, `13XX` Risk %, TP Mode, Receiver Broadcast toggle, Circuit Breaker scope) + Manual JSON Playbook uploader.
* `render_receiver_copier_settings_card(...)` — Receiver-only Copier Control Center (`REPLICATE_TRAPS` / `INSTANT_DEAL_COPY` / `PAUSED`, `1x–20x` Volume Multiplier presets, `1%–10%` Safe Equity Risk presets, `step="any"` inputs).
* `render_full_dashboard_html(st, live, vault_data, banner, token)` — Assembles complete responsive dashboard with 3-second `fetch('/api/live_state')` loop and latest Decision Vault debate viewer.

### 2.6 `local_node/execution.py` (Both Nodes)
* `atomic_write_json(filepath, data)` — Writes to `.tmp` and calls `os.replace()` to prevent corrupt JSON reads across concurrent daemons.
* `generate_batch_magic(prefix)` — Generates unique `77XXXXX` (Auto-Swarm) or `13XXXXX` (Playbook) magic numbers.
* `get_supported_filling_mode(symbol)` — Inspects MT5 symbol `filling_mode` bitmask (`FOK` -> `IOC` -> `RETURN`).
* `get_intermarket_snapshot()` — Zero-dependency Yahoo Finance v8 JSON fetcher (`120s` cache) tracking `DXY`, `US10Y`, `US02Y`, `XAGUSD`, `NDX`, and `VIX`.
* `evaluate_single_condition(symbol, cond, created_at_mt5_bar_ts)` — Forward-only closed-candle evaluator (`rates[-2]["time"] > created_at_mt5_bar_ts`) for `CLOSES_ABOVE_ZONE`, `CLOSES_BELOW_ZONE`, and `WICK_REJECTION_AT_ZONE` (`$1.80` zone proximity, `>= $0.85` closed wick or `>= $1.25` live wick).
* `check_trap_invalidation(trap, spot)` — Checks explicit invalidation conditions and stop-order overshoots (strictly exempting `BUY_LIMIT`/`SELL_LIMIT` pullback traps from false pre-trigger invalidation).
* `check_channel_position_limits(magic, is_buy)` — Enforces max `2` same-direction / `3` total open positions per channel (`77XXXXX` and `13XXXXX`); leaves `Magic == 0` unlimited.
* `purge_stale_unfilled_batches(symbol, prefix)` — Deletes unfilled MT5 pending orders for a given magic prefix.
* `send_mt5_order(...)` & `dispatch_scenario_order(...)` — Enforces `$2.00` proximity pocket before dispatch, `$1.20` market-conversion pocket for limit orders, universal filling-mode retry loop, ledger logging, and instant deal replication hook.
* `replicate_traps_to_receiver_async(traps, source_tag)` & `replicate_deal_to_receiver_async(...)` — Non-blocking daemon threads posting to `http://127.0.0.1:8013/api/replicate_traps` and `/api/copy_deal`.
* `send_telegram_alert(message)` — Sends formatted operational alerts to Telegram chat.

### 2.7 `local_node/watcher.py` (Both Nodes — 2-Second Guardian Loop)
* **Main Daemon Loop:** Runs every 2 seconds across both Master and Receiver:
  * Polls `auto_traps.json` (`77XXXXX`) and `virtual_traps.json` (`13XXXXX`); evaluates `check_trap_invalidation` and `evaluate_single_condition`; dispatches triggered traps via `execution.dispatch_scenario_order`.
  * Enforces **6-hour pending order TTL** and **Friday `21:00 UTC` weekend sweep** (closing open bot positions and purging all unfilled pending orders).
  * Evaluates the **Watermarked Circuit Breaker** (scanning MT5 deal history strictly after `circuit_reset_ts` for `3` consecutive losses or `5` daily GST losses) and writes status to `auto_circuit_state.json`.
  * Reads MQL5 `ratchet_state.csv` and writes consolidated live telemetry + positions to `live_positions_cache.json` for `server.py`.
  * Exports current status, `POC`, `VWAP`, `M15_ATR`, and node role to `MQL5\Files\bot_hud_state.txt` for the EA chart overlay.
  * Detects newly closed MT5 deals and records realized PnL / outcome into `bookkeeper.log_ledger_entry()`.

### 2.8 `local_node/risk_manager.py` (Both Nodes)
* `initialize_isolated_mt5()` — Connects strictly to the node's isolated `terminal_exe_path` from `bot_state.json` (preventing Master/Receiver terminal crossover).
* `load_bot_state()` & `save_bot_state(state)` — Thread-safe read/write of `bot_state.json`.
* `resolve_active_symbol()` — Auto-resolves `XAUUSD.micro` vs `XAUUSD` (or user-configured symbol) in Market Watch.
* `get_intraday_poc_and_vwap(symbol)` — Computes session Volume-Profile Point of Control (`POC`) and `VWAP` from intraday M5/M15 bars.
* `get_m15_atr(symbol, period=14)` — Calculates 14-period M15 Average True Range.
* `adjust_entry_for_spread(symbol, raw_entry, order_type)` — Adjusts trigger price for live broker bid/ask spread.
* `calculate_resulting_equity(symbol)` — Computes **True Safe Equity**: `min(Equity - Sum(Open_SL_Risk), Balance + Sum(Open_SL_PnL))`.
* `calculate_dynamic_position_size(...)` — Applies the **Smart Adaptive SL Shield** (detects raw wick SL `< 1.15x M15_ATR` -> applies Hybrid Pad `3x Spread + max($1.80, 0.35x M15_ATR)`; pre-padded structural SL `>= 1.15x M15_ATR` -> applies `max(2x Spread, $0.60)` only), sizes lots against Safe Equity (or Receiver `LOT_MULTIPLIER` clamped at `18%` Safe Equity), and enforces the **v10.5 Small-Account Lot Cap** (`0.20` max `.micro` lots when Safe Equity `< $120.00`).

### 2.9 `local_node/bookkeeper.py` (Both Nodes)
* `log_ledger_entry(...)` — Appends structured rows to the 17-column `swarm_ledger.csv` (tracking `PYTHON_ACCEPTED`, `PYTHON_REJECTED`, `MT5_DISPATCHED`, `DEAL_CLOSED`, magic, confidence, R:R, lot size, and realized PnL).
* `log_decision_context(magic_id, source, trigger_reason, market_context, raw_ai_response, python_gate_verdicts)` — Persists full forensic AI transcripts to `decision_vault/context_{source}_{magic_id}_{timestamp}.json`.
* `get_latest_vault_debate()` — Loads the most recent vault JSON for display in the Command Center dashboard.
* `generate_telegram_report(days=7, symbol=None)` — Queries MT5 deal history over `days` and computes Win Rate, Profit Factor, Gross Profit/Loss, Avg Win/Loss (`$`), Payoff Ratio, Best/Worst Trade, Directional Split (`SHORT` vs `LONG`), Channel Breakdown (`AUTO_SWARM`, `TELEGRAM_DASHBOARD`, `MANUAL_MT5`), and Last 5 Closed Deals.

### 2.10 `local_node/logger.py` (Both Nodes)
* `log_info(msg)`, `log_success(msg)`, `log_warning(msg)`, `log_error(msg)` — Prints color-coded, Dubai GST (`UTC+4`) timestamped messages to stdout.

### 2.11 `mql5/PositionManager_V10.mq5` (Both MT5 Terminals)
* `OnInit()` / `OnDeinit()` / `OnTimer()` — Initializes `M15 ATR(14)` handle, sets 1-second timer, and orchestrates all tick-level management routines.
* `GetM15Atr()` — Reads closed-bar M15 ATR from `atrHandle` (falling back to Python `g_pyAtr`).
* `ReadPythonHudState()` — Reads `MQL5\Files\bot_hud_state.txt` (`Status, POC, VWAP, ATR, Role`).
* `ReadTrailingOverrides()` — Reads `MQL5\Files\trailing_overrides.csv` (`ticket, mode, value`).
* `CheckScreenshotCommand()` — Polls `MQL5\Files\cmd_screenshot.txt`, switches chart timeframe (`M15`/`H4`), draws `PDH`/`PDL`/`POC` lines, and saves `MQL5\Files\chart_sync.png`.
* `CleanMemory()` — Prunes closed tickets from `tradeMemory[]`.
* `CheckAndApplyManualAutoArmor()` — **Option A Governance:** Anchored to fixed `ACCOUNT_BALANCE` (`30%` max initial cap). If a manual position (`Magic == 0`) already has `curSL > 0`, it is **100% respected** (never dragged or force-closed). Only injects structural SL (`minBreath = max($5.00, 0.85x ATR)`) and `1.8R` TP when `curSL == 0`.
* `ManagePositions()` — Executes **High-Payoff 4-Stage Profit Ratchet** (or active Dashboard Trailing Override):
  * **Stage 1 (`55%` TP):** Move SL to Breakeven (`+$0.30`).
  * **Stage 2 (`80%` TP):** Lock `+45%` of initial TP distance.
  * **Stage 3 & 4 (`95%` TP):** Partial close `50%` volume (preserving parent Magic), lock `+70%` floor, remove TP (`0.0`), and trail remaining `50%` at `1.8x M15_ATR` (`InpFreeRunnerAtrMult = 1.8`).
* `ExportRatchetStateToPython()` — Writes per-ticket progress % and ratchet status to `MQL5\Files\ratchet_state.csv`.
* `RenderHUD()` — Draws on-chart telemetry comment showing Node Role (`:8022` / `:8013`), `POC`, `VWAP`, `ATR`, and active ratchet stages.

### 2.12 Infrastructure & Launchers
* `cloud_brain/Dockerfile` & `cloud_brain/requirements.txt` — Python `3.11-slim` container packaging `fastapi`, `uvicorn`, `requests`, and `pydantic` for Cloud Run.
* `local_node/start_v10_master.bat` — Launches 4 console windows (`watcher.py`, `server.py :8022`, `telegram_bridge.py`, `autonomous_engine.py`).
* `local_node/start_v10_receiver.bat` — Launches 2 console windows (`watcher.py`, `server.py :8013`).

---

## 3. State File & IPC Ownership Matrix

| File / Folder | Location | Primary Writer(s) | Reader(s) | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `bot_state.json` | Node Root | `server.py` | All Python modules | Persistent node config (role, terminal path, risk %, copier mode, kill switch, `circuit_reset_ts`). |
| `auto_traps.json` | Node Root | `autonomous_engine.py`, `server.py` | `watcher.py`, `server.py` | Armed `77XXXXX` Auto-Swarm virtual traps awaiting candle/wick confirmation. |
| `virtual_traps.json` | Node Root | `server.py` | `watcher.py`, `server.py` | Armed `13XXXXX` Manual/Telegram Playbook virtual traps. |
| `live_positions_cache.json` | Node Root | `watcher.py` | `server.py` (`/api/live_state`) | 2-second snapshot of MT5 positions, equity, spread, intermarket stats, and ratchet states. |
| `auto_circuit_state.json` | Node Root | `watcher.py`, `server.py` | `watcher.py`, `autonomous_engine.py`, `server.py` | Tracks watermarked consecutive/daily loss counts and lock status. |
| `macro_dossier.json` | Master Root | `telegram_bridge.py` | `telegram_bridge.py`, `autonomous_engine.py` | Cached 4-hour 6-Pillar Macro Dossier (avoids redundant Gemini Search calls). |
| `ff_calendar_cache.json` | Master Root | `telegram_bridge.py` | `telegram_bridge.py`, `autonomous_engine.py` | Cached weekly ForexFactory Tier-1 USD economic calendar events. |
| `swarm_ledger.csv` | Node Root | `bookkeeper.py` | User / `/export_ledger` | 17-column permanent CSV audit log of every gate verdict, dispatch, and closed deal. |
| `decision_vault/` | Node Root | `bookkeeper.py` | `server.py` (Dashboard), User | Full JSON forensic archive of AI transcripts + market telemetry per batch magic. |
| `bot_hud_state.txt` | `MQL5\Files\` | `watcher.py` | `PositionManager_V10.mq5` | IPC bridge pushing Python status, `POC`, `VWAP`, `ATR`, and role to MT5 chart. |
| `ratchet_state.csv` | `MQL5\Files\` | `PositionManager_V10.mq5` | `watcher.py` | IPC bridge pushing live MQL5 ratchet stage & progress % back to Python dashboard. |
| `trailing_overrides.csv` | `MQL5\Files\` | `server.py`, `telegram_bridge.py` | `PositionManager_V10.mq5` | IPC bridge pushing per-ticket `ATR`/`PIPS` trailing stop overrides into MT5. |
| `cmd_screenshot.txt` & `chart_sync.png` | `MQL5\Files\` | `telegram_bridge.py` (cmd) / EA (png) | EA (cmd) / `telegram_bridge.py` (png) | IPC handshake for on-demand annotated `M15`/`H4` chart captures. |

---

## 4. Magic Number & Channel Routing Convention

| Magic Prefix | Channel Name | Origin | Capacity Limit | Circuit Breaker Scope |
| :--- | :--- | :--- | :--- | :--- |
| `77XXXXX` | `AUTO_SWARM` | `autonomous_engine.py` -> Cloud Brain | Max `2` same-direction / `3` total | Covered by `AUTO_ONLY_77XX` & `ALL_TRADES` |
| `13XXXXX` | `TELEGRAM_DASHBOARD` | Manual JSON paste via `/deploy_playbook` | Max `2` same-direction / `3` total | Covered by `ALL_TRADES` |
| `0` | `MANUAL_MT5` | Direct discretionary order in MT5 | **Unlimited** | Exempt from bot capacity caps; governed by Option A Auto-Armor |

---

## 5. End-to-End Execution & Data-Flow Pipeline

    [MT5 Master Terminal] + [Yahoo v8 Intermarket] + [ForexFactory Calendar]
               │
               ▼
    [telegram_bridge.py] ──► Builds [SESSION_STATE v10.5] + [HTF_MACRO_STRUCTURE_&_REGIME]
               │             + 6-Pillar Macro Dossier (macro_dossier.json)
               ▼
    [autonomous_engine.py] (2H Cron / Tier-1 News / Post-Close)  OR  [Manual /deploy_playbook]
               │
               ▼
    [Google Cloud Run: cloud_swarm.py] (Agent 1 Macro -> Agent 2 Structure -> Agent 3 Chief)
               │ Returns validated JSON Scenarios (A & B)
               ▼
    [server.py: enforce_local_poc_vwap_and_rr_gate()] + [risk_manager.py]
      • Confidence >= 55 | R:R >= 0.90 (Master) / 0.75 (Receiver)
      • Smart Adaptive SL Shield | True Safe Equity | Small-Account Lot Cap
               │
               ├──► Writes armed traps to auto_traps.json / virtual_traps.json
               ├──► Logs forensic archive to swarm_ledger.csv & decision_vault/
               └──► Async Loopback POST ──► [Receiver :8013 /api/replicate_traps]
               │
               ▼
    [watcher.py (2s Loop)] ──► Forward-Only Closed-Candle / Wick Gate (execution.py)
               │                • Checks channel limits & watermarked circuit breaker
               │                • $2.00 proximity pocket / $1.20 market conversion
               ▼
    [MT5 Order Execution] ──► Optional Loopback POST ──► [Receiver :8013 /api/copy_deal]
               │
               ▼
    [PositionManager_V10.mq5 (1s Timer)]
      • Option A Manual Auto-Armor (Magic == 0, curSL == 0 only)
      • 4-Stage Profit Ratchet (55% BE -> 80% +45% -> 95% Partial 50% + 1.8x ATR Runner)
      • Exports ratchet_state.csv ──► [watcher.py] ──► [Dashboard :8022 / :8013]