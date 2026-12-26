# 01 — MT5 Unified Sniper v10.5: Architecture & Operations Manual

**Baseline Version:** `v10.5-stable` (Frozen November 19, 2026)  
**Primary Instrument:** `XAUUSD.micro` / `XAUUSD` (auto-resolved per terminal)  
**Timezone Standard:** Dubai GST (`UTC+4`) across console logs, cron schedules, and trade ledgers  
**Companion Skill:** `xauusd-analysis-v5-5` (synced to v10.5 HTF macro & anti-knife-catch telemetry)

---

## 1. Three-Node Production Topology

The system operates on a decoupled **Cloud-Brain + Dual-User Windows Server VPS** topology (`153.52.177.241` on Hyonix) designed for zero-clash execution between Sender (Master) and Receiver (Slave) MT5 accounts.

| Node | Host / User | Directory / Endpoint | Active Processes | Primary Responsibility |
| :--- | :--- | :--- | :--- | :--- |
| **Node 1: Cloud Brain** | Google Cloud Run (`me-central1`, Project ID `mt5-sniper-v7-513912`, Project #`456794560741`) | `https://mt5-sniper-brain-456794560741.me-central1.run.app/analyze_market` | `cloud_swarm.py` (Python 3.11, FastAPI/Uvicorn, Port `8080`, `512Mi` RAM, `1 CPU`, timeout `120s`, max 2 instances) | Stateless 3-Agent Triple-Lens debate (`Agent 1` Macro -> `Agent 2` Structure -> `Agent 3` Execution Chief) returning validated JSON playbooks. |
| **Node 2: Sender / Master** | Hyonix VPS — Windows User `Administrator` | `C:\MT5_Sniper_V10_Master\`<br>MT5: `C:\Program Files\MetaTrader 5\terminal64.exe` | **4 Daemons:** `watcher.py`, `server.py` (Port `8022`), `telegram_bridge.py`, `autonomous_engine.py` | Generates telemetry & 6-Pillar Macro Dossier, runs 24/5 Auto-Swarm, hosts Telegram Bot & Master Dashboard, executes Master trades, and broadcasts traps/fills to Receiver. |
| **Node 3: Receiver / Slave** | Hyonix VPS — Windows User `Thambi` | `C:\MT5_Sniper_V10_Receiver\`<br>MT5: `C:\MT5_Receiver_Terminal\terminal64.exe /portable` | **2 Daemons:** `watcher.py`, `server.py` (Port `8013`) | Receives Master traps (`/api/replicate_traps`) or instant fills (`/api/copy_deal`) over `127.0.0.1:8013`, scales lots (`LOT_MULTIPLIER` or `DYNAMIC_RISK_PCT`), and runs local MQL5 ratchet. |

### Why Only 2 Daemons Run on Receiver
`telegram_bridge.py` and `autonomous_engine.py` are intentionally **disabled on Receiver** to prevent Telegram `getUpdates` HTTP 409 polling conflicts and duplicate Cloud Brain API calls.

---

## 2. Network, Security & Model Configuration

* **Master Command Center:** `http://153.52.177.241:8022/?token=<DASHBOARD_PASSPHRASE>`
* **Receiver Command Center:** `http://153.52.177.241:8013/?token=<DASHBOARD_PASSPHRASE>`
* **Strict Auth Enforcement:** Visiting `/` or any dashboard endpoint without `?token=<DASHBOARD_PASSPHRASE>` returns **HTTP 401 Unauthorized** (no fallback default token).
* **Internal Loopback Webhooks (Master -> Receiver):**
  * `http://127.0.0.1:8013/api/replicate_traps` (Virtual Trap Replication with `sender_contract_size` and relaxed `0.75` R:R floor)
  * `http://127.0.0.1:8013/api/copy_deal` (Instant Market Deal Copy when Receiver is in `INSTANT_DEAL_COPY` mode)
  * Authenticated via `<WEBHOOK_SECRET_TOKEN>` (`SECRET_TOKEN` env var).
* **Required Windows Firewall Inbound Rules:** TCP ports **`8022`** (Master) and **`8013`** (Receiver).
* **Required Environment Variables (`.env` / Cloud Run):**
  * `GEMINI_API_KEY` — Required on **both** Cloud Run (`cloud_swarm.py`) and local Master VPS (`telegram_bridge.py` for the 4-hour 6-Pillar Macro Dossier).
  * `GEMINI_MODEL` / `GEMINI_MODEL_NAME` — Set to `gemini-flash-latest` (currently backed by `gemini-3.8-flash` at `$0.75 / $3.75` per 1M tokens through Dec 31, 2026; upgradeable to `gemini-4-hydrogen` via a single `gcloud run services update` command with zero code changes).
  * `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DASHBOARD_PASSPHRASE`, `SECRET_TOKEN`.
* **Cost Optimization Architecture (Active in v10.5):**
  * Google Search Grounding (`{"google_search": {}}`) is **ON** only in local `telegram_bridge.py` (4-hour Macro Dossier + `/sniper_sync` / `POST_TIER1` refreshes) and **OFF** (`use_google_search=False`) inside `cloud_swarm.py` Agent 1 to eliminate redundant `$0.035/req` grounding fees.
  * Automatic fallback retries `gemini-flash-latest` only (removed `gemini-pro-latest` and deprecated `gemini-2.5-*` models from the retry loop).

---

## 3. Core Execution & Governance Rules (v10.5 Baseline)

| Subsystem | Active v10.5 Rule / Threshold |
| :--- | :--- |
| **Quality & R:R Gate (`server.py`)** | `MIN_CONFIDENCE_TO_ARM = 55`; Minimum R:R `>= 0.90` (`TP1_FIRST`) or `>= 1.00` (`TP2_DIRECT`); Receiver replicated traps accepted down to `0.75` R:R. |
| **Strong-Trend Anti-Knife-Catch (`cloud_swarm.py`)** | Reads `[HTF_MACRO_STRUCTURE_&_REGIME]` (`Trend_Regime`, `H4_ADX(14)`, `D1 EMA 20/50/200`, 2Y–3Y Weekly/Monthly Demand Shelves, `$50` Round Numbers, D1 Fib Extensions). In `STRONG_BEAR_TREND` (`H4 ADX >= 28` & `Spot < D1 EMA20`), vetoes M15 counter-trend `BUY_LIMIT` knife-catches (mirrored for `STRONG_BULL_TREND`). |
| **Smart Adaptive SL Shield (`risk_manager.py`)** | Raw wick SL (`|Entry - Raw_SL| < 1.2x M15_ATR`) receives Hybrid Pad `3x Spread + max($1.80, 0.35x M15_ATR)`; pre-padded structural SL (`>= 1.2x M15_ATR`) receives `2.0x Spread` only. |
| **True Safe Equity & Lot Caps (`risk_manager.py`)** | Safe Equity = $\min(\text{Equity} - \sum \text{Risk}_{\text{Current}\to\text{SL}}, \ \text{Balance} + \sum \text{PnL}_{\text{Entry}\to\text{SL}})$. Small-account lot safety cap active on Master `.micro`. |
| **Channel Capacity Limits (`execution.py`)** | `77XXXXX` (Auto-Swarm): Max **2 same-direction / 3 total**; `13XXXXX` (Playbook): Max **2 same-direction / 3 total**; `Magic == 0` (Manual): **Unlimited**. |
| **Trap Trigger & Cleanup (`execution.py`, `watcher.py`)** | Forward-only candle timestamps (`rates[-2]["time"] > created_at_mt5_bar_ts`), `$2.00` proximity pocket before MT5 dispatch, `$1.20` market-conversion pocket, 6-hour pending order TTL, and Friday `21:00 UTC` full position + pending order sweep. |
| **Watermarked Circuit Breaker (`watcher.py`)** | Halts execution after **3 consecutive losses** or **5 daily losses** (GST day) occurring after `circuit_reset_ts`. |
| **Manual Auto-Armor — Option A (`risk_manager.py`, `PositionManager_V10.mq5`)** | Anchored strictly to fixed `ACCOUNT_BALANCE` (`30%` max initial cap). If a manual position (`Magic == 0`) already has `curSL > 0`, both Python and MQL5 **100% respect it** and never force-close or drag it. Only injects initial SL (`minBreath = max($5.00, 0.85x ATR)`) + `1.8R` TP when `curSL == 0`. |
| **High-Payoff 4-Stage Profit Ratchet (`PositionManager_V10.mq5`)** | **Stage 1 (`55%` TP):** Move SL to Breakeven (`+$0.30`). **Stage 2 (`80%` TP):** Lock `+45%` of TP. **Stage 3/4 (`95%` TP):** Partial close `50%` volume (preserving parent Magic), lock `+70%` floor, remove TP (`0.0`), and trail remaining `50%` at `1.8x M15_ATR`. |
| **Autonomous 24/5 Schedule (`autonomous_engine.py`)** | 2H cron Mon–Fri (`08:05–22:05 GST`), dynamic Tier-1 USD News triggers (`PRE_60M` / `POST_15M`), instant post-close re-trigger, blocked on weekends and Mondays before `08:00 GST`. |

---

## 4. Telegram Command Manual (Master Node Only)

| Command | Function & Output |
| :--- | :--- |
| `/sniper_sync` | Forces a hard refresh of the 6-Pillar Macro Dossier (`force_macro_refresh=True`), captures annotated M15 `chart_sync.png` (`SNIPER_PDH` Red, `SNIPER_PDL` Lime, `SNIPER_POC` Gold Dashed), and sends native `/sendPhoto` + clean plain-text `[SESSION_STATE v10.5]` + `[HTF_MACRO_STRUCTURE_&_REGIME]` telemetry for mobile share-and-paste. |
| `/macro_sync` | Same full refresh workflow, switching MT5 chart to **H4** timeframe before capturing `chart_sync.png`. |
| `/agent_sync` / `/cloud_sync` | Forces a fresh Macro Dossier update, dispatches live telemetry directly to Cloud Run `/analyze_market`, and reports the resulting playbook / armed traps with Macro Bias, Score, and 1-line rationale. |
| `/brief` (or `/levels`) | Prints live HUD with `Trend_Regime`, `H4 ADX(14)`, `D1 EMA 20/50/200`, 5-Row Key Levels Ladder, 2Y–3Y Weekly/Monthly Demand Shelves, and Manual Auto-Armor preview. |
| `/report [days]` | Defaults to 7 days (e.g., `/report 1`, `/report 3`, `/report 30`). Returns live Account Health + Win Rate, Profit Factor, Gross Profit/Loss, Avg Win/Loss, Payoff Ratio, Directional Split (`SHORT` vs `LONG`), Channel Breakdown (`AUTO_SWARM`, `TELEGRAM_DASHBOARD`, `MANUAL_MT5`), and Last 5 Closed Deals. |
| `/lock_be`, `/trail_atr`, `/trail_pips` | Writes manual trailing overrides to `trailing_overrides.csv`, overriding the default 4-stage ratchet for the targeted ticket. |
| `/export_ledger` | Sends `swarm_ledger.csv` directly to Telegram for offline forensic audit. |

---

## 5. Standard Operating Procedures (SOPs)

### 5.1 Daily Startup & Restart
* **Master (User `Administrator`):** Close existing Python windows, then run `C:\MT5_Sniper_V10_Master\start_v10_master.bat` (launches 4 windows: Watcher, Command Center `:8022`, Telegram Bridge, Autonomous Swarm).
* **Receiver (User `Thambi`):** Close existing Python windows, then run `C:\MT5_Sniper_V10_Receiver\start_v10_receiver.bat` (launches 2 windows: Watcher, Command Center `:8013`).
* **Verify Listening Ports (PowerShell):**

```powershell
netstat -ano | findstr ":8022 :8013"
```

### 5.2 Deploying Cloud Brain (`cloud_swarm.py`) to Google Cloud Run

```powershell
gcloud config set project mt5-sniper-v7-513912
cd C:\MT5_Trading_Bot_V7\Cloud_swarm
gcloud run deploy mt5-sniper-brain --source . --region me-central1 --allow-unauthenticated --memory 512Mi --cpu 1 --timeout 120 --max-instances 2 --set-env-vars="GEMINI_API_KEY=<YOUR_GEMINI_API_KEY>,GEMINI_MODEL=gemini-flash-latest,GEMINI_MODEL_NAME=gemini-flash-latest,SECRET_TOKEN=<YOUR_WEBHOOK_SECRET_TOKEN>"
curl.exe -s "https://mt5-sniper-brain-456794560741.me-central1.run.app/"
```

*(To rotate the API key or upgrade models later—e.g., to `gemini-4-hydrogen`—run `gcloud run services update mt5-sniper-brain --region me-central1 --update-env-vars="GEMINI_MODEL=gemini-4-hydrogen,GEMINI_MODEL_NAME=gemini-4-hydrogen"` with zero code changes.)*

### 5.3 Updating & Compiling the MQL5 Expert Advisor
1. Copy `PositionManager_V10.mq5` into **both** terminals' `MQL5\Experts\` directories:
   * Master: `%APPDATA%\MetaQuotes\Terminal\DD0DD2E2D928BE723A6D245A160D3117\MQL5\Experts\`
   * Receiver: `C:\MT5_Receiver_Terminal\MQL5\Experts\`
2. Open in MetaEditor and press **F7** (confirm `0 errors, 0 warnings`).
3. Verify `InpNodeRole` is set to `ROLE_SENDER_MASTER` on Master and `ROLE_RECEIVER_SLAVE` on Receiver.

### 5.4 Safe Upgrade & 5-Second Rollback SOP
Always stage new Python releases offline in a staging folder (`C:\MT5_Sniper_V10_X_Staging\`), validate syntax with `python -m compileall -f <StagingDir>`, back up live `.py` files first, and **never overwrite** `bot_state.json`, `swarm_ledger.csv`, or `decision_vault\` during upgrades.

* **5-Second Local Rollback (PowerShell):**

```powershell
Copy-Item "C:\MT5_Sniper_Backup_v10_4\Master\*.py"   "C:\MT5_Sniper_V10_Master\"   -Force
Copy-Item "C:\MT5_Sniper_Backup_v10_4\Receiver\*.py" "C:\MT5_Sniper_V10_Receiver\" -Force
```

* **Cloud Run Rollback:** Route 100% traffic to the previous healthy revision (`mt5-sniper-brain-00009-f5w`) in Google Cloud Run Revision History.