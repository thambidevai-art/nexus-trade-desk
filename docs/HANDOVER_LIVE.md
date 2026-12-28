# Nexus Quant Desk — Living Handover (`docs/HANDOVER_LIVE.md`)

## 1. Current Phase, Milestone & Latest Git Commit Hash
- **Milestone:** **Phase 3 Complete** — Pass 3A (`cloud_brain/*` for `nexus-trade-brain`, committed at `caf9dc6`) + Pass 3B (`mql5/NexusGuard_EA.mq5`, legacy `PositionManager_V10.mq5` removed, `tests/test_phase3b_nexusguard_ea.py`, `docs/HANDOVER_LIVE.md`) completed — *Pass 3B uncommitted, ready for commit & `phase-3-complete` tag*.
- **Repo / Branch:** `thambidevai-art/nexus-trade-desk` (`nexus-dev`), base HEAD `caf9dc6` (Pass 3A; prior `phase-2-complete` and `phase-1-complete`).
- **Isolation Check:** Zero upstream remote to `mt5-unified-sniper`; zero live Gold systems touched; `cloud_brain/deploy_cloud_run.ps1` hardcodes `--service nexus-trade-brain --region me-central1 --project mt5-sniper-v7-513912` and blocks `mt5-sniper-brain`; zero Receiver `:8013` code.
- **Explicitly Deferred:** `rclone` / Google Drive weekly audit snapshot script (`nexus_weekly_snapshot.md` / `Quant_Audit_Inbox/`) remains paused until requested later.
- **Next Gate:** Commit Pass 3B on `nexus-dev`, tag `phase-3-complete`, deploy `nexus-trade-brain` to Cloud Run (`me-central1`), promote code to VPS `02-Live\` & `05-MT5\`, compile `NexusGuard_EA.mq5` -> `.ex5` in MetaEditor, and begin **Phase 4 / Demo Validation**.

## 2. Files Modified & Exact Behavior Delta
- **`cloud_brain/cloud_swarm.py`** *(Pass 3A, `caf9dc6`, BOM-free UTF-8, LF)*: Isolated FX Cloud Brain (`nexus-trade-brain`, `nexus-v1`) matching Pass 2C `autonomous_engine.py`. Enforces constant-time `hmac.compare_digest` HTTP 401 auth strictly against Cloud Run `SECRET_TOKEN` (custom non-hex supported; zero `DASHBOARD_PASSPHRASE`), model routing locked to `{"gemini-helium", "gemini-4-neon"}` (default `gemini-helium`), validated `thinking_level` (`LOW | MEDIUM | HIGH`, default `MEDIUM`) sent explicitly in every Gemini payload (`maxOutputTokens: 8192`, `x-goog-api-key` header, `finishReason == "MAX_TOKENS"` fail-closed), and `usageMetadata.thoughtsTokenCount` logging/return. Enforces byte-identical prefix caching (`UNIFIED_SYSTEM_PROMPT` + `<UNTRUSTED_MACRO_DATA>` `GLOBAL_MACRO_SPINE` strictly before `regional_lens`, `style_bias`, `intervention_ceiling`, and telemetry), prompt-injection & event-vs-publication time rules, exact broker-digit `Decimal` FX quantization (`5` FX / `3` JPY; zero `round(..., 2)` or `$` prefixes), `spread_to_atr_ratio > 0.22` pre-call block, and irreversible `desk_verdict` precedence (`SKIP > BLOCKED > WAIT > READY`).
- **`cloud_brain/Dockerfile`, `cloud_brain/requirements.txt`, `cloud_brain/deploy_cloud_run.ps1`** *(Pass 3A, `caf9dc6`)*: `python:3.12-slim` honoring Cloud Run `$PORT` (default `8080`), lean 4-package deps (no `httpx`), and pure-ASCII fail-closed deploy helper (`--service nexus-trade-brain --region me-central1 --project mt5-sniper-v7-513912 --min-instances 0 --timeout 120 --allow-unauthenticated`; reads `GEMINI_API_KEY` & `SECRET_TOKEN` from env only).
- **`mql5/NexusGuard_EA.mq5`** *(Pass 3B, new, BOM-free UTF-8, LF; `mql5/PositionManager_V10.mq5` deleted)*: Lightweight 1-EA-per-chart symbol-agnostic FX companion EA (`#property strict`, `[NEXUS]` branding, strict `_Symbol` filter). Computes dynamic `pipSize`, closed-bar M15 ATR (`CopyBuffer(..., 1, 1)`), `stops_level == 0`-safe `minStopDist`, `SYMBOL_VOLUME_STEP` partial-close quantization, and `SYMBOL_FILLING_MODE` bitmask (`IOC`/`FOK`/`RETURN`). Preserves Option A Manual Auto-Armor (`ACCOUNT_BALANCE`-anchored, `SYMBOL_TRADE_TICK_VALUE_LOSS`, acts ONLY on `Magic == 0` when `curSL <= 0.0`), 4-stage Profit Ratchet + `trailing_overrides.csv` (`LOCK_BE`, `TRAIL_ATR`, `TRAIL_PIPS`, `CLEAR_TRAIL`), multi-chart-safe `cmd_screenshot.txt` (match-only delete on field 5 + dual `chart_sync_<SYM>.png` & `chart_sync.png`), and `nexus_ratchet_<SYM>.csv` + 5-attempt retry/merge `ratchet_state.csv` in `MQL5\Files\`.
- **`tests/test_phase3a_cloud_brain.py` (9 tests) & `tests/test_phase3b_nexusguard_ea.py` (6 tests)**: Offline `TestClient` + MQL5 static/contract + `deploy_from_repo.py --dry-run` verification.
- **Untouched in Phase 3:** `local_node/*`, `config/*`, `deploy_from_repo.py`, root `requirements.txt`.

## 3. Active Config, Verified VPS/Broker Baseline & Model Routing
- **VPS (`TIHE1XO10XWE369`):** Win Server 2022 Datacenter Build `20348` | **2 vCores** | **3.61 GB usable RAM** | 49.9 GB NVMe | OS timezone **`PST`** -> ALWAYS use timezone-aware UTC / `GST_TZ`.
- **Toolchain & Layout (`C:\01-Nexus\`, `01-Repo`..`08-Logs`):** Python `3.12.10`, `MetaTrader5 5.0.6231` (`01-Repo\.venv\` & `02-Live\.venv\`), Git `2.56.1.windows.2` (`core.autocrlf=false`), `rclone v1.76.1` (deferred), `gcloud 596.0.2` (`--service nexus-trade-brain` only).
- **Cloud Run Target (Ready to Deploy):** `nexus-trade-brain` | `me-central1` | `mt5-sniper-v7-513912` via `cloud_brain/deploy_cloud_run.ps1`.
- **Env Vars (Names Only — Zero Values in Git):** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `WEBHOOK_SECRET_TOKEN`, `GEMINI_API_KEY`, `DASHBOARD_PASSPHRASE`, `MT5_PATH`, `SECRET_TOKEN` (Cloud Run), `NEXUS_BRAIN_URL` (set on VPS after Cloud Run deploy).
- **Safety Defaults (`config/instruments.json`):** `default_trading_enabled: false`, `default_outbound_copy_enabled: false`, `max_spread_to_atr_ratio: 0.22`, `min_sl_atr_multiplier: 1.0`, `max_min_lot_risk_multiplier: 1.5`, `default_commission_per_lot_usd: 7.0`, `max_portfolio_open_risk_pct: 6.0`, `max_same_direction_per_currency: 1`.
- **MT5 & Equiti Account:** MT5 Build `6416` (`portable_match=True`), `EquitiSecurities-Live` (`REAL`, `HEDGING`, `USD`, `1:500`, swap-free — keep `trading_enabled: false` until Demo switch / sign-off).

| Canonical | Broker (`.sd`) | Status / Role / Style | Digits | `pip_size` / `min_ladder_pips` | `tick_val` / `loss` | `vol` (min/step/max) | `fill_mask` | Cron / Lenses |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `EURUSD` (`eu`) | `EURUSD.sd` | ACTIVE / `TRADING` / `TREND_AND_PULLBACK` | 5 | `0.0001` / `15.0` | `1.0` / `1.0` | `0.01 / 0.01 / 50.0` | `2` (IOC) | `:05` / `EU_ECB` |
| `EURGBP` (`eg`) | `EURGBP.sd` | ACTIVE / `TRADING` / `MEAN_REVERSION_PREFERRED` | 5 | `0.0001` / `12.0` | `1.27814` / `1.27962` | `0.01 / 0.01 / 50.0` | `2` (IOC) | `:07` / `EU_ECB`, `UK_BOE` |
| `USDJPY` (`uj`) | `USDJPY.sd` | DISABLED / `TRADING` / ceiling `162.0` | 3 | `0.01` / `20.0` | `0.61724585` / `0.61772627` | `0.01 / 0.01 / 150.0` | `2` (IOC) | `:09` / `JP_BOJ_CARRY` |
| `GBPUSD` (`gu`) | `GBPUSD.sd` | DISABLED / `CONVERSION_CROSS` | 5 | `0.0001` / `15.0` | `1.0` / `1.0` | `0.01 / 0.01 / 50.0` | `2` (IOC) | *(none)* |

- **Model Routing (End-to-End Wired):** `MACRO_MODEL=gemini-helium` (`LOW`), `SWARM_MODEL=gemini-helium` (`MEDIUM`), `HIGH_CONVICTION_MODEL=gemini-4-neon` (`HIGH` optional).

## 4. Offline & VPS Verification Proof
- **Compile Check:** `.venv\Scripts\python.exe -m compileall -q -f local_node cloud_brain tests` -> **exit 0** (`COMPILEALL_EXIT=0`).
- **Offline Unit Tests:** `.venv\Scripts\python.exe -m pytest -q` -> **`151 passed`** (`PYTEST_EXIT=0`: 86 Phase 1 + 50 Phase 2 + 9 Pass 3A + 6 Pass 3B tests).
- **Deploy Dry-Run (Temp Dirs):** `deploy_from_repo.py --dry-run` exits `0` with `0` files written; selects `mql5/NexusGuard_EA.mq5` (`is_legacy_ea=False`).
- **Cloud Run Deploy Helper Dry-Run:** `cloud_brain/deploy_cloud_run.ps1 -DryRun` exits `0` (pure ASCII, targets `nexus-trade-brain` in `me-central1`).
- **Encoding & Hygiene Scan:** All Phase 3 files verified **BOM-free UTF-8 + LF (`\n`)**, `HANDOVER_LIVE.md <= 180` lines across 5 sections, zero Gold/Sniper/`v10`/`v11`/`:8013`/Receiver/`ZoneInfo`/`FILE_COMMON`/`round(..., 2)` FX price hits.

## 5. Open Risks, Known Limitations & Exact Next Step
- **MetaEditor Compilation Required on VPS:** After promoting `NexusGuard_EA.mq5` to `C:\01-Nexus\05-MT5\MQL5\Experts\`, compile `NexusGuard_EA.mq5` -> `NexusGuard_EA.ex5` in MetaEditor (F7 -> 0 errors, 0 warnings) before attaching 1 EA per active chart (`EURUSD.sd`, `EURGBP.sd`).
- **VPS Safety Reminder:** VPS MT5 is currently logged into a **REAL** Equiti account (`EquitiSecurities-Live`); keep `trading_enabled: false` until Demo account switch and end-to-end Phase 4 validation.
- **Exact Next Step:** Commit Pass 3B on `nexus-dev`, tag `phase-3-complete`, deploy `nexus-trade-brain` via `cloud_brain/deploy_cloud_run.ps1`, set `NEXUS_BRAIN_URL` on VPS, promote via `deploy_from_repo.py`, compile `NexusGuard_EA.mq5` in MetaEditor, and run **Phase 4 / Demo Validation**.
