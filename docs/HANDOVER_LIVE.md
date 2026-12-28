# Nexus Quant Desk — Living Handover (`docs/HANDOVER_LIVE.md`)

## 1. Current Phase, Milestone & Latest Git Commit Hash
- **Milestone:** Phase 2 — Pass 2A Complete (`bookkeeper.py`, dormant `outbound_broadcaster.py`, root `requirements.txt`, 21 new offline tests) — *uncommitted, ready for commit*.
- **Repo / Branch:** `thambidevai-art/nexus-trade-desk` (`nexus-dev`), base HEAD `8cf14bd` (tagged `phase-1-complete`; prior `7b7fac0`, `5157688`, `369df05`, `8273f94`).
- **Isolation Check:** Zero upstream remote to `mt5-unified-sniper`; zero live Gold systems touched.
- **Explicitly Deferred:** `rclone` / Google Drive weekly audit snapshot script (`nexus_weekly_snapshot.md` / `Quant_Audit_Inbox/`) remains paused until requested later.
- **Next Gate:** Commit Pass 2A cleanly on `nexus-dev`, then proceed to **Pass 2B** (`local_node/telegram_bridge.py`: 2-Layer Grounded Macro Engine, normalized telemetry, plain-text + `/sendPhoto` Telegram UX).

## 2. Files Modified & Exact Behavior Delta
- **`local_node/bookkeeper.py`** *(refactored, BOM-free UTF-8, LF)*: Dual-layout imports (`local_node.*` -> bare fallback for flattened `02-Live\`), timezone-aware UTC/GST (`GST_TZ = timezone(timedelta(hours=4))`), `[NEXUS]` branding (`version = "nexus-v1"`, default `node_role = "NEXUS_MASTER"`). Removes `symbol="XAUUSD.micro"` defaults and fails closed (`ValueError`) on missing/empty symbol (never guesses `EURUSD` or `XAUUSD`). Quantizes FX prices to exact broker `digits` via `InstrumentRegistry` / explicit `digits` param (zero `round(..., 2)` on FX prices; 2 decimals strictly for USD cash). Adds Planned-vs-Actual fill-variance CSV columns (`Actual_Fill_Price`, `Slippage_Pts`, `Spread_Comm_Drag_USD`, `Exit_Reason`) with automatic 17->21-column header upgrade and header-aware `csv.DictReader` so legacy rows read cleanly without `KeyError`. Multi-symbol `/report [days]` (`symbol=None` default, alias-aware filtering, `By Symbol:` breakdown, fill-variance summary, zero `$` prefix on FX prices).
- **`local_node/outbound_broadcaster.py`** *(new standalone dormant module, BOM-free UTF-8, LF)*: Dual-layout imports, zero HTTP/socket library imports. Every broadcast hook (`broadcast_traps`, `broadcast_deal`, `broadcast_position_close`) is strictly gated by `isinstance(flag, bool) and flag is True` on `bot_state["outbound_copy_enabled"]` (rejects `"true"`, `"false"`, `1`, `0`, `None`, missing keys) and returns structured no-op dicts (`dormant_disabled`, `noop_empty`, `dormant_mvp_noop`).
- **`requirements.txt`** *(new root file, BOM-free UTF-8, LF)*: Lean runtime dependency list for `C:\01-Nexus\02-Live\.venv\` derived from `local_node/*.py` imports (`MetaTrader5>=5.0.45`, `requests>=2.32.3`, `fastapi==0.115.0`, `uvicorn==0.30.6`, `python-multipart>=0.0.9`, `APScheduler>=3.10.4,<4.0`; zero `tzdata` or ML/data bloat). Stays in `01-Repo\` during `deploy_from_repo.py` runs.
- **`tests/test_phase2a_bookkeeper_broadcaster.py`** *(new, 21 offline tests, BOM-free UTF-8, LF)*: Verifies strict-bool `outbound_broadcaster` gating across 10 non-`True` types, zero network imports, flat `02-Live\` subprocess imports, fail-closed missing symbol checks, 5-digit EURUSD/EURGBP and 3-digit USDJPY ledger/vault precision, legacy 17-column CSV read & upgrade, multi-symbol `/report` with zero `$` on FX prices, and lean root `requirements.txt`.
- **Untouched:** `config/instruments.json`, `local_node/instrument_registry.py`, `local_node/risk_manager.py`, `local_node/execution.py`, `local_node/logger.py`, `watcher.py`, `server.py`, `telegram_bridge.py`, `autonomous_engine.py`, `dashboard_ui.py`, `cloud_brain/*`, `mql5/*`, `deploy_from_repo.py`.

## 3. Active Config, Verified VPS/Broker Baseline & Model Routing
- **VPS (`TIHE1XO10XWE369`):** Win Server 2022 Datacenter Build `20348` | **2 vCores** | **3.61 GB usable RAM** (`terminal64` ~196 MB) | 49.9 GB NVMe (`28.8 GB` free) | Pagefile `1408 MB`. Pure trading host (NO Antigravity; browsers closed).
- **CRITICAL Timezone Rule:** OS timezone is **`Pacific Standard Time` (PST)** — ALWAYS use timezone-aware `datetime.now(timezone.utc)` / `GST_TZ` (never naive `datetime.now()`).
- **Toolchain & Layout (`C:\01-Nexus\`, `01-Repo`..`08-Logs`):** Python `3.12.10` (`C:\Python312\python.exe`), `pip 25.0.1`, `MetaTrader5 5.0.6231` (isolated venvs `01-Repo\.venv\` & `02-Live\.venv\`), Git `2.56.1.windows.2` (`core.autocrlf=false`), `rclone v1.76.1` (deferred), `gcloud 596.0.2` (`--service nexus-trade-brain` only).
- **Runtime Logging Layout (`C:\01-Nexus\08-Logs\runtime\`):** `launcher_startup.log` (+ `.1`), `<component>_stderr.log` (+ `.1`), `nexus_<component>.log` (`5 MiB × 5`, worst-case ~120 MiB across 4 daemons on `:8022`).
- **Env Vars (Names Only — Zero Values in Git):** Set & non-empty: `TELEGRAM_BOT_TOKEN` (`@nexus_quant_desk_bot`), `TELEGRAM_CHAT_ID`, `WEBHOOK_SECRET_TOKEN` (33-char custom trim-only -> Cloud Run `SECRET_TOKEN`), `GEMINI_API_KEY`, `DASHBOARD_PASSPHRASE`, `MT5_PATH` (`C:\01-Nexus\05-MT5\terminal64.exe`). Intentionally unset: `CLOUD_BRAIN_URL` (non-fatal launcher warning). `VALID_TOKENS` fail-closed HTTP 401.
- **Safety Defaults (Single Source of Truth in `config/instruments.json`):** `default_trading_enabled: false`, `default_outbound_copy_enabled: false` (seed defaults only for fresh `bot_state.json`); `max_spread_to_atr_ratio: 0.22`, `min_sl_atr_multiplier: 1.0`, `max_min_lot_risk_multiplier: 1.5`, `default_commission_per_lot_usd: 7.0`, `max_portfolio_open_risk_pct: 6.0`, `max_same_direction_per_currency: 1`.
- **MT5 & Equiti Account:** MT5 Build `6416` (`portable_match=True`), `EquitiSecurities-Live` (`REAL`, `HEDGING`, `USD`, `1:500`, `limit_orders=500`, swap-free).

| Canonical | Broker (`.sd`) | Status / Role / Style | Digits | `pip_size` / `min_ladder_pips` | `tick_val` / `loss` | `vol` (min/step/max) | `fill_mask` | Lenses |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `EURUSD` (`eu`) | `EURUSD.sd` | ACTIVE / `TRADING` / `TREND_AND_PULLBACK` | 5 | `0.0001` / `15.0` | `1.0` / `1.0` | `0.01 / 0.01 / 50.0` | `2` (IOC) | `EU_ECB` |
| `EURGBP` (`eg`) | `EURGBP.sd` | ACTIVE / `TRADING` / `MEAN_REVERSION_PREFERRED` | 5 | `0.0001` / `12.0` | `1.27814` / `1.27962` | `0.01 / 0.01 / 50.0` | `2` (IOC) | `EU_ECB`, `UK_BOE` |
| `USDJPY` (`uj`) | `USDJPY.sd` | DISABLED / `TRADING` / ceiling `162.0` | 3 | `0.01` / `20.0` | `0.61724585` / `0.61772627` | `0.01 / 0.01 / 150.0` | `2` (IOC) | `JP_BOJ_CARRY` |
| `GBPUSD` (`gu`) | `GBPUSD.sd` | DISABLED / `CONVERSION_CROSS` | 5 | `0.0001` / `15.0` | `1.0` / `1.0` | `0.01 / 0.01 / 50.0` | `2` (IOC) | *(none)* |

- **Intermarket Feeds (`config/instruments.json`, verified verbatim):** `NDX`: `UT100Roll` / `^NDX` | `VIX`: `VIXRoll` / `^VIX` | `WTI`: `USOILRoll` / `CL=F` | `DXY`: `null` / `DX-Y.NYB` | `US10Y`: `null` / `^TNX` | `US02Y`/`DE10Y`/`JP10Y`: `SEARCH_MACRO_LENS` (never `^IRX`).
- **Model Routing (Passes 2B–2D & Phase 3):** `gemini-helium` default (`LOW` macro / `MEDIUM` swarm / optional `HIGH` or `gemini-4-neon`), `maxOutputTokens: 8192`, `thoughtsTokenCount`, `groundingMetadata`, prefix-cached `SYSTEM_PROMPT + GLOBAL_SPINE`.

## 4. Offline & VPS Verification Proof
- **Compile Check:** `.venv\Scripts\python.exe -m compileall -q -f local_node cloud_brain tests` -> **exit 0** (`COMPILEALL_EXIT=0`).
- **Offline Unit Tests:** `.venv\Scripts\python.exe -m pytest -q` -> **`107 passed`** (`PYTEST_EXIT=0`: 86 Phase 1 + 21 Pass 2A tests; zero writes to `C:\01-Nexus\`).
- **Deploy Dry-Run (Temp Dirs):** `deploy_from_repo.py --dry-run` exits `0` with zero disk writes; promotes `local_node/bookkeeper.py` & `local_node/outbound_broadcaster.py` into `02-Live\`, while root `requirements.txt` stays strictly in `01-Repo\`.
- **Encoding & Hygiene Scan:** All 5 Pass 2A files verified **BOM-free UTF-8 + LF (`\n`)**, `HANDOVER_LIVE.md <= 180` lines across 5 sections, zero legacy Gold/Sniper/Receiver/secret/IP hits in Pass 2A files, and zero `round(..., 2)` on FX prices.

## 5. Open Risks, Known Limitations & Exact Next Step
- **Untouched Callers (Pending Passes 2B–2D & Phase 3):** `telegram_bridge.py` (2B), `watcher.py` & `autonomous_engine.py` (2C), `server.py` & `dashboard_ui.py` (2D), `cloud_brain/*` & `mql5/*` (Phase 3).
- **Forward Reminders for Passes 2B–2D:**
  - **2B:** Reuse `get_intermarket_snapshot()` (zero `^IRX`/`XAGUSD`), explicit `thinkingLevel` on every Gemini call, strip `<REDACTED_...>` from `GEMINI_API_KEY`, one consolidated `[NEXUS 4H DESK BRIEF]`.
  - **2C:** Use `cron_minute_offset` from `config/instruments.json` (else `5 + idx * 2`), read `NEXUS_BRAIN_URL or CLOUD_BRAIN_URL` (rejecting any URL containing `mt5-sniper-brain`), handle unset URL without crashing boot, and confirm `Magic == 0` portfolio open risk accounting.
  - **2D:** Trim `WEBHOOK_SECRET_TOKEN` verbatim, strip `<REDACTED_...>`, validate thinking levels against `{"LOW", "MEDIUM", "HIGH"}`, and guard against unchecked checkbox resets in `/api/update_settings`.
- **Exact Next Step:** Commit Pass 2A cleanly on `nexus-dev`, then request approval to execute **Pass 2B** (`local_node/telegram_bridge.py`).
