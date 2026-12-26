# 03 — MT5 Unified Sniper v10.5: Changelog & Lessons Learned

**Baseline Version:** `v10.5-stable` (Frozen November 19, 2026)  
**Scope:** Chronological release history (`v10.3 -> v10.4 -> v10.5`), forensic engineering post-mortems, operational lessons learned, and v10.6+ handoff roadmap for the new workspace.

---

## 1. Chronological Changelog (`v10.3 -> v10.4 -> v10.5`)

### v10.3 — Modular 3-Node Foundation
* **Decoupled 3-Node Topology:** Established Google Cloud Run Brain (`mt5-sniper-brain` in `me-central1`) + Dual-User Windows Server VPS (`Administrator` Master / `Thambi` Receiver in `/portable` MT5 mode).
* **Modularized Command Center:** Split FastAPI backend (`server.py`) from UI rendering (`dashboard_ui.py`), adding role-separated Master vs. Receiver cards and a 3-second zero-reload AJAX polling loop (`/api/live_state`).
* **Quantitative Gate & Sizing:** Introduced Intraday POC/Session VWAP gate, True Safe Equity calculation, Hybrid SL Pad (`3x Spread + max($1.80, 0.35x M15_ATR)`), per-channel capacity caps (`2` same-direction / `3` total for `77XXXXX` and `13XXXXX`; unlimited for `Magic == 0`), and `17`-column CSV ledger + `decision_vault/` forensic archiving.
* **Execution & MQL5 Ratchet:** Added zero-dependency Yahoo Finance v8 intermarket fetcher (`DXY`, `US10Y`, `US02Y`, `XAGUSD`, `NDX`, `VIX`), `$1.20` market-conversion pocket, watermarked circuit breaker (`circuit_reset_ts`), and `PositionManager_V10.mq5` 4-stage ratchet + annotated chart screenshot bridge.

### v10.4 — Forensic Execution Hardening, Security & Cost Optimization
* **Order-Type-Aware Gate & Invalidation (`execution.py`, `server.py`):**
  * Fixed `check_trap_invalidation()` so `BUY_LIMIT` / `SELL_LIMIT` pullback traps are never falsely purged when Spot is between Entry and TP; pre-trigger TP-overshoot invalidation applies strictly to `BUY_STOP` / `SELL_STOP`.
  * Fixed `enforce_local_poc_vwap_and_rr_gate()` so `BUY_STOP` / `SELL_STOP` setups are validated geometrically (`raw_sl < raw_entry < tp1` or inverse) instead of being rejected while Spot is still on the pre-breakout side of SL.
  * Added relaxed Receiver replication R:R floor (`0.75` via `is_replicated=True`) with explicit console logging to absorb minor broker spread differences.
* **Two-Stage Trap Trigger & Pending Order Hygiene (`execution.py`, `watcher.py`):**
  * Added `created_at_mt5_bar_ts` forward-only candle evaluation so traps ignore bars that closed prior to trap creation.
  * Added `$2.00` live Spot proximity pocket before dispatching MT5 pending orders, plus automatic 6-hour pending order TTL, batch-supersede purging, and Friday `21:00 UTC` full position + pending order sweep.
* **Universal Playbook JSON Normalizer (`server.py`):**
  * Automatically maps `"value"` -> `"target_value"` in conditions, inherits root-level `"confidence_score"` into scenarios, and infers missing `"order_type"` from direction and live Spot.
* **Smart Adaptive SL Shield (`risk_manager.py`):**
  * Tight raw wick SLs (`< 1.2x M15_ATR`) receive the full Hybrid Pad; pre-padded structural SLs (`>= 1.2x M15_ATR`) receive spread-only buffer (`2x Spread`), preventing R:R degradation.
* **Macro Dossier Memory & Ledger Integrity (`telegram_bridge.py`, `watcher.py`):**
  * Fed prior `macro_dossier.json` into 4-hour refreshes so verified weekly economic prints are never forgotten mid-week; locked `TECH_MARGIN_CALL_LIQUIDATION` strictly to live `NDX`/`VIX` telemetry.
  * Persisted `last_processed_deal_ticket` in `bot_state.json` (eliminating duplicate `TRADE_CLOSED` logs across restarts) and traced `Magic == 0` partial-close deals back to parent `77XXXXX`/`13XXXXX` positions via `d.position_id`.
* **Security & Port Hardening (`server.py`, `execution.py`, `dashboard_ui.py`):**
  * Migrated dashboards to Ports **`8022`** (Master) and **`8013`** (Receiver) with strict HTTP `401` passphrase enforcement (removing default fallback tokens) and Windows Firewall rules.
* **Option A Manual Auto-Armor (`risk_manager.py`, `watcher.py`, `PositionManager_V10.mq5`):**
  * Anchored manual protection strictly to fixed `ACCOUNT_BALANCE` (`30%` max cap). If a manual position (`Magic == 0`) already has `curSL > 0`, both Python and MQL5 **100% respect it** and never drag or force-close it.
* **API Cost & Model Stability (`cloud_swarm.py`, `telegram_bridge.py`):**
  * Removed deprecated `gemini-2.5-flash` / `gemini-2.5-pro` and expensive Pro fallbacks; locked retry loops to `gemini-flash-latest` and set `use_google_search=False` on Cloud Brain (relying on Master's 4-hour 6-Pillar Macro Dossier).

### v10.5 — HTF Macro Regime Engine, Anti-Knife-Catch & High-Payoff Ratchet (Current Stable)
* **Multi-Year HTF Structural Anchor & Regime Engine (`telegram_bridge.py`):**
  * Added `get_htf_macro_structure_and_regime()` scanning `250 D1` (~1Y), `104 W1` (2Y), and `36 MN1` (3Y) bars for `D1 EMA 20/50/200`, `H4 ADX(14)` (`+DI`/`-DI`), D1 consecutive closes, deterministic `Trend_Regime`, unbroken Weekly/Monthly Demand & Supply Shelves, `$50` institutional round numbers, and D1 Fib extensions (`1.272`, `1.618`).
  * Restored & upgraded `/report [days]` (live account health + Win Rate, Profit Factor, Payoff Ratio, Directional Split, Channel Breakdown, Last 5 Closed Deals) and upgraded `/brief` HUD with HTF regime & multi-year shelves.
* **Strong-Trend Veto & Air-Pocket Anchoring (`cloud_swarm.py` + `xauusd-analysis-v5-5`):**
  * Agents 1–3 now consume `[HTF_MACRO_STRUCTURE_&_REGIME]`. During `STRONG_BEAR_TREND` / `STRONG_BULL_TREND` (`H4 ADX >= 28` + Spot beyond `D1 EMA20`), M15 counter-trend knife-catch `scenario_b` setups are strictly forbidden; `scenario_b` becomes a secondary trend pullback (or requires an `H1` rejection directly at an unbroken 2Y–3Y Weekly/Monthly shelf).
* **Tighter Quality Filter & Small-Account Guard (`server.py`, `risk_manager.py`):**
  * Raised `MIN_CONFIDENCE_TO_ARM` from `42` to **`55`** to filter low-conviction chop.
  * Added small-account `.micro` lot cap (`0.20` max lots while `Safe Equity < $120.00`).
* **High-Payoff 4-Stage Profit Ratchet (`PositionManager_V10.mq5`):**
  * Widened breathing room to fix inverted payoff ratios: **Stage 1 (`55%` TP)** -> Breakeven (`+$0.30`); **Stage 2 (`80%` TP)** -> Lock `+45%`; **Stage 3/4 (`95%` TP)** -> Scale out `50%`, lock `+70%` floor, remove TP (`0.0`), and trail remaining `50%` at **`1.8x M15_ATR`**.

---

## 2. Engineering Post-Mortems & Lessons Learned

### Lesson 1 — Never Conflate Limit and Stop Order Geometry in Validation Gates
* **Incident:** On Nov 12–13, `18` valid `BUY_LIMIT`/`SELL_LIMIT` pullback traps (`#7759735`, `#7757192`, etc.) were purged within 2 seconds for "Spot already reached TP," while `5` valid `SELL_STOP` continuation setups (`#7770781`, `#7764496`, etc.) were rejected because Spot was above the post-breakout SL.
* **Root Cause:** A single directional check (`is_buy`) was applied uniformly to both Limit and Stop orders.
* **Permanent Rule:** Always branch pre-trigger validation by `order_type`: Limit orders invalidate on SL breach (never on Spot being on the TP side of Entry), while Stop orders validate strictly on internal price geometry (`SL < Entry < TP` or `SL > Entry > TP`) and invalidate only on pre-trigger TP overshoot.

### Lesson 2 — External AI JSON Schemas Drift; Normalize at the Ingestion Boundary
* **Incident:** Manual Telegram Sniper playbook `#1360368` (Nov 12, `09:12 GST`) was purged in **1 second** and sized at `0.9` lots (`10%` risk) instead of Asian half-risk.
* **Root Cause:** The prompt emitted `"value": 3988.50` instead of `"target_value"` (causing `c.get("target_value", 0.0)` to evaluate `Spot > 0.0 == True` immediately) and placed `"confidence_score": 55` at the JSON root (causing per-scenario lookup to default to `75`).
* **Permanent Rule:** Never trust external prompt JSON keys verbatim. Always run `server.py`'s Universal JSON Normalizer before any gate or sizing math.

### Lesson 3 — Historical Candles & Unmanaged Broker Pending Orders Create Silent Weekend Risk
* **Incident:** `#7763565` (`SELL_LIMIT @ $3984.00`) and `#1314166` (`BUY_STOP @ $4013.97`) fired immediately on M15 candles that had closed *before* the traps were created, leaving orphaned MT5 pending orders open over the weekend.
* **Permanent Rule:** Enforce forward-only candle evaluation (`rates[-2]["time"] > created_at_mt5_bar_ts`), hold traps virtually until Spot is within `$2.00` of Entry, enforce a 6-hour broker pending TTL, and run a mandatory Friday `21:00 UTC` sweep of both open positions and pending orders.

### Lesson 4 — Double-Padding Stop-Losses Quietly Destroys R:R
* **Incident:** When an AI or manual analyst already placed a structural SL `$8–$12` away, `risk_manager.py` blindly added another `$4–$5` Hybrid Pad on top, pushing R:R below `0.90` and causing valid setups to be rejected or undersized.
* **Permanent Rule:** Measure `raw_risk_dist` against `M15_ATR` first. Apply full Hybrid Padding only to tight raw wick SLs (`< 1.2x ATR`); apply spread-only padding to pre-buffered structural SLs (`>= 1.2x ATR`).

### Lesson 5 — Stateless Macro Refreshes Suffer Mid-Week "Amnesia"
* **Incident:** On Nov 12 at `10:30 GST`, a 4-hour Macro Dossier refresh forgot Tuesday's verified hot CPI (`0.4% vs 0.3%`) and wrote `"UNVERIFIED"`, flipping Macro Bias from Bearish (`40`) to Bullish (`60`) and buying directly into a `$117` selloff (`#7770781`, `-$2.81`).
* **Permanent Rule:** Always inject the prior `macro_dossier.json` into every 4-hour refresh so verified weekly Tier-1 prints persist until the week closes, and bind `TECH_MARGIN_CALL_LIQUIDATION` flags strictly to live `NDX`/`VIX` telemetry.

### Lesson 6 — Tight Early Profit Ratchets & Counter-Trend M15 Knife-Catches Invert Expectancy
* **Incident:** During the Nov 16–19 downtrend, M15 counter-trend `BUY_LIMIT` knife-catches went `0W/2L` (`-$4.20`), and locking `+25%` at `50%` TP choked winning trades on normal M15 retests (average winner `7.32 pts` vs. average loss `11.60 pts`).
* **Permanent Rule:** Require HTF regime awareness (`H4 ADX >= 28` + `D1 EMA20` Strong-Trend Veto) before allowing counter-trend setups, and give winners breathing room (`55% -> BE`, `80% -> +45%`, `95% -> 50% partial + 1.8x ATR runner`).

### Lesson 7 — Anchor Manual Trade Protection to Fixed Balance, Never Shrinking Equity
* **Incident:** Anchoring manual SL protection to `min(balance, equity)` created a feedback loop during floating drawdowns, risking unwanted drags or forced closures on discretionary trades that already had intentional stop-losses.
* **Permanent Rule (Option A):** Anchor initial manual auto-armor strictly to fixed `ACCOUNT_BALANCE`, and if `curSL > 0` already exists on a `Magic == 0` trade, respect it 100%.

### Lesson 8 — Track Partial-Close Attribution & Deal Watermarks Across Restarts
* **Incident:** Restarting `watcher.py` re-logged `#2002653202` three times, and MQL5's 50% partial close on `#2002756057` (`+$1.53`) was misattributed to `MANUAL_MT5` (`Magic 0`) instead of `AUTO_SWARM` (`#7777632`).
* **Permanent Rule:** Persist `last_processed_deal_ticket` in `bot_state.json` and always resolve `Magic == 0` closing deals back to their parent `position_id` entry deal's magic number.

### Lesson 9 — Operational & Cloud Deployment Discipline
* **GCP Project ID vs. Display Name:** The Cloud Run brain lives in Project ID **`mt5-sniper-v7-513912`** (Project Number `456794560741`, authenticated as `thambi.800retail@gmail.com`)—not the display name `mt5-sniper-v7`.
* **Dual API Key Footprint:** Rotating `GEMINI_API_KEY` requires updating **both** Google Cloud Run (`mt5-sniper-brain`) **and** local Master VPS (`telegram_bridge.py` / Windows User env var). Watch out for PowerShell treating a leading `$` before a key string as an empty variable.
* **Eliminate Redundant Billing & Deprecation 404s:** Remove deprecated model aliases (`gemini-2.5-flash`) immediately—404 failovers double HTTP traffic. Disable `use_google_search=True` on Cloud Brain since Master already injects the 6-Pillar Macro Dossier.
* **Windows PowerShell Gotchas:**
  * Use `python -m compileall -f <Dir>` instead of `python -m py_compile <Dir>\*.py` (PowerShell does not expand wildcards for `python.exe`).
  * Use `Start-Process cmd.exe -ArgumentList '/k ...'` instead of Batch `start "Title" cmd /k` inside PowerShell.
  * Pass plain quoted URLs to `curl.exe -s "https://..."` (never Markdown `[url](url)` links).
* **Zero-Downtime Staging:** Never run two live bot folders against the same MT5 terminal or Telegram token (causes HTTP `409` polling clashes). Always stage offline in `C:\MT5_Sniper_V10_X_Staging\`, compile-check, back up live `.py` files, and promote atomically without touching `bot_state.json`, `swarm_ledger.csv`, or `decision_vault/`.

---

## 3. Handoff Roadmap for `v10.6+` (New Notebook Baseline)

1. **Model Upgrade Window (Jan 1, 2027):** Keep `gemini-flash-latest` (`gemini-3.8-flash` at `$0.75 / $3.75` per 1M tokens) through Dec 31, 2026. On Jan 1, 2027 (when 3.8 Flash doubles to `$1.50 / $7.50`), switch Cloud Run to **`gemini-4-hydrogen`** (`$1.50 / $7.50`) via a single `gcloud run services update` env-var change—zero code changes required.
2. **GitHub-First Workflow:** Treat `C:\MT5_Sniper_V10_Repo\` (tagged `v10.5-stable`) as the single source of truth for all future branches (`v10.6-dev`), committing docs into `docs/` and keeping all secrets strictly in `.env` / Cloud Run env vars.
3. **Performance Telemetry Review:** After 2–3 weeks of live `v10.5` execution, audit `/report 14` and `swarm_ledger.csv` to verify that the `55% / 80% / 95%` ratchet + `1.8x ATR` runner has flipped the Payoff Ratio above `1.20` and eliminated counter-trend knife-catch drawdowns.