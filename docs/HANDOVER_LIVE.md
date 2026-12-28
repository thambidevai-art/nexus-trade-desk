# Nexus Quant Desk — Living Handover (`docs/HANDOVER_LIVE.md`)

## 1. Current Phase, Milestone & Latest Git Commit Hash
- **Milestone:** **Phase 4 / Live VPS Hardening — Playbook Deployer Inline UX Pass** — Base commit `1e0444e` (Option A Gemini budget schedule + pre-dispatch cost gate; prior `4c02833` NumPy scalar fix + HTTP 429 cooldown) + `dashboard_ui.py` inline deployment status/verdicts UX pass — *uncommitted, ready for review on `nexus-dev`*.
- **Repo / Branch:** `thambidevai-art/nexus-trade-desk` (`nexus-dev`), base HEAD `1e0444e` (prior tags: `phase-1-complete`, `phase-2-complete`, `phase-3-complete`).
- **Isolation Check:** Zero upstream remote to `mt5-unified-sniper`; zero live Gold systems touched; `cloud_brain/deploy_cloud_run.ps1` hardcodes `--service nexus-trade-brain --region me-central1 --project mt5-sniper-v7-513912` and blocks `mt5-sniper-brain`; zero Receiver `:8013` code.
- **Explicitly Deferred:** `rclone` / Google Drive weekly audit snapshot script (`nexus_weekly_snapshot.md` / `Quant_Audit_Inbox/`) remains paused until requested later.
- **Next Gate:** Review diff, commit & push Playbook Deployer UX pass on `nexus-dev`, promote local-node files to VPS `02-Live\` via `deploy_from_repo.py` (zero Cloud Run redeploy required), verify VPS `bot_state.json` `SWARM_THINKING_LEVEL: "LOW"`, and complete Demo validation.

## 2. Files Modified & Exact Behavior Delta
- **`local_node/dashboard_ui.py`** *(Playbook Deployer inline UX pass, BOM-free UTF-8, LF)*:
  - `render_playbook_deployer_card()`: Added `id='playbook_deploy_btn'` on the submit button and an inline `<div id='playbook_deploy_result' role='status' aria-live='polite'>` immediately beneath `</form>`.
  - `render_full_dashboard_html()` inline `<script>`: Added XSS-safe `renderDeployResult(state, headline, verdicts)` (`pending`/`armed`/`rejected`, strictly `document.createElement` + `textContent`, zero `innerHTML`) so verdicts containing `<` (e.g. `Confidence 42 < 55`) render safely. Updated `submitPlaybookDeploy(ev)` to disable `#playbook_deploy_btn` (`'Validating...'`) while in flight, show immediate `pending` feedback, parse `await resp.text()` in `try/catch` with `HTTP <status>: <body...>` non-JSON fallback, classify `armed` strictly on `resp.ok && data.status === 'armed'`, render verdicts inline + update `#live_banner`, call `refreshLiveState()`, surface network errors, and always restore the button in `finally`.
- **`local_node/autonomous_engine.py`, `local_node/telegram_bridge.py`, `tests/test_phase2b_macro_telegram.py`, `tests/test_phase2c_watcher_engine.py`** *(commit `1e0444e`)*: Option A Gemini budget schedule (`11:05/11:07` & `16:05/16:07` GST Auto-Swarm via `SWARM_CRON_HOURS_GST`, `SWARM_THINKING_LEVEL: LOW`, pre-dispatch `spread_to_atr_ratio > 0.22` cost gate; `09:30`/`15:30` GST Macro Watchdog slots via `MACRO_WATCHDOG_SLOTS_GST` + atomic `macro_watchdog_slots.json` dedup).
- **Untouched in This Pass:** `server.py`, `autonomous_engine.py`, `telegram_bridge.py`, `cloud_brain/*`, `mql5/*`, `config/instruments.json`, `instrument_registry.py`, `risk_manager.py`, `execution.py`, `deploy_from_repo.py`.

## 3. Active Config, Verified VPS/Broker Baseline & Model Routing
- **VPS (`TIHE1XO10XWE369`):** Win Server 2022 Datacenter Build `20348` | **2 vCores** | **3.61 GB usable RAM** | 49.9 GB NVMe | OS timezone **`PST`** -> ALWAYS use timezone-aware UTC / `GST_TZ`.
- **Toolchain & Layout (`C:\01-Nexus\`, `01-Repo`..`08-Logs`):** Python `3.12.10`, `MetaTrader5 5.0.6231`, `numpy 2.5.5` (`01-Repo\.venv\` & `02-Live\.venv\`), Git `2.56.1.windows.2` (`core.autocrlf=false`), `rclone v1.76.1` (deferred), `gcloud 596.0.2`.
- **Cloud Run Live Service:** `nexus-trade-brain` (`me-central1`, `mt5-sniper-v7-513912`), live `CLOUD_BRAIN_URL` wired on VPS to `nexus-trade-brain`.
- **Env Vars (Names Only — Zero Values in Git):** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `WEBHOOK_SECRET_TOKEN`, `GEMINI_API_KEY`, `DASHBOARD_PASSPHRASE`, `MT5_PATH`, `SECRET_TOKEN` (Cloud Run), `CLOUD_BRAIN_URL` / `NEXUS_BRAIN_URL`, optional `SWARM_CRON_HOURS_GST`, optional `MACRO_WATCHDOG_SLOTS_GST`.
- **Safety Defaults (`config/instruments.json`):** `default_trading_enabled: false`, `default_outbound_copy_enabled: false`, `max_spread_to_atr_ratio: 0.22`, `min_sl_atr_multiplier: 1.0`, `max_min_lot_risk_multiplier: 1.5`, `default_commission_per_lot_usd: 7.0`, `max_portfolio_open_risk_pct: 6.0`, `max_same_direction_per_currency: 1`.
- **MT5 & Equiti Account:** MT5 Build `6416` (`portable_match=True`), `EquitiSecurities-Live` (`REAL`, `HEDGING`, `USD`, `1:500`, swap-free — keep `trading_enabled: false` until Demo switch / sign-off).

| Canonical | Broker (`.sd`) | Status / Role / Style | Digits | `pip_size` / `min_ladder_pips` | `tick_val` / `loss` | `vol` (min/step/max) | `fill_mask` | Option A Cron (GST) / Lenses |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `EURUSD` (`eu`) | `EURUSD.sd` | ACTIVE / `TRADING` / `TREND_AND_PULLBACK` | 5 | `0.0001` / `15.0` | `1.0` / `1.0` | `0.01 / 0.01 / 50.0` | `2` (IOC) | `11:05`, `16:05` / `EU_ECB` |
| `EURGBP` (`eg`) | `EURGBP.sd` | ACTIVE / `TRADING` / `MEAN_REVERSION_PREFERRED` | 5 | `0.0001` / `12.0` | `1.27814` / `1.27962` | `0.01 / 0.01 / 50.0` | `2` (IOC) | `11:07`, `16:07` / `EU_ECB`, `UK_BOE` |
| `USDJPY` (`uj`) | `USDJPY.sd` | DISABLED / `TRADING` / ceiling `162.0` | 3 | `0.01` / `20.0` | `0.61724585` / `0.61772627` | `0.01 / 0.01 / 150.0` | `2` (IOC) | `:09` / `JP_BOJ_CARRY` |
| `GBPUSD` (`gu`) | `GBPUSD.sd` | DISABLED / `CONVERSION_CROSS` | 5 | `0.0001` / `15.0` | `1.0` / `1.0` | `0.01 / 0.01 / 50.0` | `2` (IOC) | *(none)* |

- **Model Routing & Option A Budget (< \$8/mo, target ~\$5.42–\$5.67/mo):**
  - `MACRO_MODEL=gemini-helium` (`LOW`), scheduled Mon–Fri at `09:30` & `15:30` GST (`MACRO_WATCHDOG_SLOTS_GST`).
  - `SWARM_MODEL=gemini-helium` (`SWARM_THINKING_LEVEL=LOW`), scheduled Mon–Fri at `11:05/11:07` & `16:05/16:07` GST (`SWARM_CRON_HOURS_GST`), with `HIGH_CONVICTION_MODEL=gemini-4-neon` selectable on demand.

## 4. Offline & VPS Verification Proof
- **Compile Check:** `.venv\Scripts\python.exe -m compileall -f local_node cloud_brain` -> **exit 0**.
- **Offline Unit Tests:** `.venv\Scripts\python.exe -m pytest -q` -> **155 passed, 1 skipped** (`numpy` structured-array test executes on VPS with `numpy 2.5.5`).
- **Dashboard HTML/JS Render Check:** Rendered `render_full_dashboard_html()` with stub data — verified `id='playbook_deploy_btn'`, `id='playbook_deploy_result'`, zero leftover `{{` / `}}`, zero `innerHTML` in `renderDeployResult` / `submitPlaybookDeploy`, and JS syntax validated cleanly.
- **Encoding & Hygiene Scan:** `local_node/dashboard_ui.py` and `docs/HANDOVER_LIVE.md` verified **BOM-free UTF-8 + LF (`\n`)**, `docs/HANDOVER_LIVE.md <= 180` lines.

## 5. Open Risks, Queued Backlog & Exact Next Step
- **VPS `bot_state.json` Toggle Reminder:** Existing live `bot_state.json` on the VPS may still persist `"SWARM_THINKING_LEVEL": "MEDIUM"` from earlier runs — toggle `SWARM_THINKING_LEVEL` to `"LOW"` in the `:8022` dashboard (or `bot_state.json`) to realize the full Option A budget savings.
- **Queued Cloud Run Hardening Backlog:** Refactor `cloud_brain/cloud_swarm.py` to enforce bearer auth via FastAPI `Depends(...)` before Pydantic body validation in a dedicated Cloud Run pass.
- **VPS Safety Reminder:** VPS MT5 is currently logged into a **REAL** Equiti account (`EquitiSecurities-Live`); keep `trading_enabled: false` and `outbound_copy_enabled: false` until Demo account switch and end-to-end Phase 4 validation.
- **Exact Next Step:** Review `git diff`, commit & push on `nexus-dev`, promote to VPS `02-Live\` via `deploy_from_repo.py`, restart `server.py`, and confirm inline Playbook Deployer feedback + `SWARM_THINKING_LEVEL: "LOW"` in `bot_state.json`.
