# Nexus Quant Desk — Living Handover (`docs/HANDOVER_LIVE.md`)

## 1. Current Phase, Milestone & Latest Git Commit Hash
- **Milestone:** **Phase 4 / Live VPS Hardening & Option A Gemini Budget Schedule** — Base commit `4c02833` (NumPy scalar `to_decimal()` fix + 4H watchdog HTTP 429 quota backoff) + Option A session-targeted budget schedule (`local_node/autonomous_engine.py`, `local_node/telegram_bridge.py`, regression tests, `docs/HANDOVER_LIVE.md`) — *Option A pass uncommitted, ready for commit on `nexus-dev`*.
- **Repo / Branch:** `thambidevai-art/nexus-trade-desk` (`nexus-dev`), base HEAD `4c02833` (prior tags: `phase-1-complete`, `phase-2-complete`, `phase-3-complete`).
- **Isolation Check:** Zero upstream remote to `mt5-unified-sniper`; zero live Gold systems touched; `cloud_brain/deploy_cloud_run.ps1` hardcodes `--service nexus-trade-brain --region me-central1 --project mt5-sniper-v7-513912` and blocks `mt5-sniper-brain`; zero Receiver `:8013` code.
- **Explicitly Deferred:** `rclone` / Google Drive weekly audit snapshot script (`nexus_weekly_snapshot.md` / `Quant_Audit_Inbox/`) remains paused until requested later.
- **Next Gate:** Commit Option A schedule patch on `nexus-dev`, promote local-node changes to VPS `02-Live\` via `deploy_from_repo.py` (zero Cloud Run redeploy required for this pass), verify live scheduled slots & manual Telegram commands, and complete Demo validation before enabling live trading.

## 2. Files Modified & Exact Behavior Delta
- **`local_node/instrument_registry.py`, `local_node/telegram_bridge.py`, `local_node/watcher.py`** *(commit `4c02833`, BOM-free UTF-8, LF)*: Pure-stdlib `numbers.Integral` / `numbers.Real` support in `to_decimal()` for live MT5 NumPy structured bars (`int64`, `uint64`, `intc`, `float64`, `float32`) with fail-closed rejection of `bool`, NumPy `bool_`/`bool`, `NaN`/`Inf`, and `None`; immediate stop + exponential cooldown (`15m -> 30m -> 60m`) + secret-redacted `quotaId`/`quotaMetric` logging on HTTP 429 quota/billing exhaustion.
- **`local_node/autonomous_engine.py`** *(Option A budget schedule pass, BOM-free UTF-8, LF)*:
  - Replaced all-day 2H Auto-Swarm cron with session-targeted Mon–Fri GST hours using explicit `GST_TZ = timezone(timedelta(hours=4))`: default `[11, 16]` (`EURUSD` at `11:05` / `16:05` GST, `EURGBP` at `11:07` / `16:07` GST, preserving 2-minute prefix-caching stagger via `cron_minute_offset`).
  - Made cron hours configurable via `SWARM_CRON_HOURS_GST` in `bot_state.json` or env (list `[11, 15, 19]` or CSV `"11,15,19"`, validated `0..23`, safe fallback to `(11, 16)`).
  - Changed `DEFAULT_SWARM_THINKING_LEVEL` from `"MEDIUM"` to `"LOW"` (`gemini-helium` default; `HIGH_CONVICTION_MODEL=gemini-4-neon` selectable on demand).
  - Added scheduled pre-dispatch cost gate: skips Cloud Brain HTTP dispatch when `spread_to_atr_ratio > 0.22` (matching server-side gate), or when paused by Bank Holiday / circuit breaker. Manual `/cloud_sync` bypasses the spread/ATR cost gate and remains immediate.
  - Tidied duplicate leading `[NEXUS] ` log prefixes on `log_*` calls.
- **`local_node/telegram_bridge.py`** *(Option A budget schedule pass, BOM-free UTF-8, LF)*:
  - Replaced every-4H scheduled Macro Watchdog refresh with Mon–Fri GST scheduled slots: default `09:30` (pre-London) and `15:30` (pre-NY) via explicit `GST_TZ`, configurable via `MACRO_WATCHDOG_SLOTS_GST` in `bot_state.json`/env with safe fallback to `("09:30", "15:30")`.
  - Added atomic per-slot dedup stamp (`macro_watchdog_slots.json`) so daemon restarts within the same slot window do not double-refresh.
  - Preserved HTTP 429 quota cooldown (`15m -> 30m -> 60m`) from `4c02833`; manual `/macro_sync`, `/sniper_sync`, `/cloud_sync`, and `/refresh_dossier` remain immediate and bypass scheduled-window gating.
- **`tests/test_phase2c_watcher_engine.py` & `tests/test_phase2b_macro_telegram.py`**: Updated schedule tests and added regression assertions for `SWARM_CRON_HOURS_GST`, `SWARM_THINKING_LEVEL=LOW`, pre-dispatch spread/ATR cost gate vs manual `/cloud_sync`, `MACRO_WATCHDOG_SLOTS_GST`, restart-safe per-slot dedup, and HTTP 429 cooldown.
- **Untouched in Option A Pass:** `cloud_brain/*`, `mql5/*`, `deploy_from_repo.py`, `config/instruments.json`, `instrument_registry.py`, `risk_manager.py`, `execution.py`, `server.py`, `dashboard_ui.py` (zero Cloud Run redeploy needed).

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
- **Live VPS Smoke Test (`be95782` -> `4c02833`):** Verified `server.py` (`:8022` HTTP 401), `autonomous_engine.py`, and `watcher_state.json` isolation; resolved `bar.tick_volume: uint64` and HTTP 429 retry storm in `4c02833`.
- **Compile Check:** `.venv\Scripts\python.exe -m compileall -q -f local_node cloud_brain tests` -> **exit 0**.
- **Offline Unit Tests:** `.venv\Scripts\python.exe -m pytest -q` -> **155 passed, 1 skipped** (`numpy` structured-array test runs on VPS with `numpy 2.5.5`).
- **Encoding & Hygiene Scan:** All modified files verified **BOM-free UTF-8 + LF (`\n`)**, `docs/HANDOVER_LIVE.md <= 180` lines.

## 5. Open Risks, Queued Backlog & Exact Next Step
- **Queued Cloud Run Hardening Backlog:** Refactor `cloud_brain/cloud_swarm.py` to enforce bearer auth via FastAPI `Depends(...)` before Pydantic body validation (deferred to a dedicated Cloud Run pass so Option A requires zero Cloud Run redeploy).
- **VPS Safety Reminder:** VPS MT5 is currently logged into a **REAL** Equiti account (`EquitiSecurities-Live`); keep `trading_enabled: false` and `outbound_copy_enabled: false` until Demo account switch and end-to-end Phase 4 validation.
- **Exact Next Step:** Commit Option A budget schedule patch on `nexus-dev`, pull and promote to VPS `02-Live\` via `deploy_from_repo.py`, restart local daemons, and verify `09:30`/`15:30` GST Macro Watchdog and `11:05/11:07` & `16:05/16:07` GST Auto-Swarm slots.
