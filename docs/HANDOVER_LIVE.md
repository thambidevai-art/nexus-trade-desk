# Nexus Quant Desk — Living Handover (`docs/HANDOVER_LIVE.md`)

## 1. Current Phase, Milestone & Latest Git Commit Hash
- **Milestone:** Session 0 Complete & Synced with Verified VPS/Equiti Broker Baseline — *uncommitted, ready for commit*.
- **Repo / Branch:** `thambidevai-art/nexus-trade-desk` (`nexus-dev`), base HEAD `8273f94` (`8273f9436b87bcf570897836a555113f6270eb31`).
- **Isolation Check:** Zero upstream remote to `mt5-unified-sniper`; zero live Gold systems touched.
- **Next Gate:** Commit Session 0 cleanly, then open a fresh chat for **Pass 2** (single-node launcher, `local_node/logger.py`, `rclone` weekly audit script) → **Phase 1**.

## 2. Files Modified & Exact Behavior Delta
- **`ANTIGRAVITY_RULES.md`** *(new)*: Locks Zero-Disturbance Isolation, `C:\01-Nexus\` 8-folder layout, Discuss-Before-Coding Gate, Single-Node MVP, FX math invariants, `gemini-helium` routing, 4 Addendum upgrades, Do-Not-Touch invariants, and mandatory `HANDOVER_LIVE.md` refresh (`<= 180` lines).
- **`.gitignore` & `.antigravityignore`** *(updated/new, LF)*: Exclude `.env`, `__pycache__/`, `*.pyc`, `.pytest_cache/`, `.venv/`, `bot_state.json`, `watcher_state.json`, `auto_traps.json`, `virtual_traps.json`, `auto_circuit_state.json`, `macro_*.json`, `ff_calendar_cache.json`, `swarm_ledger.csv`, `decision_vault/`, `*.log`, `*.html`.
- **`deploy_from_repo.py`** *(refactored, LF)*: Single-node Nexus deployer (`01-Repo -> 03-Staging -> 02-Live & 05-MT5`), `[NEXUS]` logs, `08-Logs\deploy\`, protects `.env`/runtime state/`trailing_overrides.csv`/`ratchet_state.csv`/`macro_*.json`/`*_local.bat`/`.venv`, preserves existing `config\` (opt-in `--sync-config`), clears stale `03-Staging` + `sys.executable -m compileall`, zero-write `--dry-run`.
- **`tests/conftest.py` & `tests/test_symbol_fixtures.py`** *(synced to Equiti probe)*: Stdlib `MockMT5` for `EURUSD.sd`, `EURGBP.sd`, `USDJPY.sd`, `GBPUSD.sd` with exact `tick_val`/`tick_val_loss`, `vol_max` (`50.0` vs `150.0`), `stops=0`, `freeze=0`, `filling_mode=2`, currency triads; tests `trade_tick_value_loss` fallback, `filling_mode` bitmask (`2/1/3/0`), `volume_max` clamp, Python ATR/spread guard (`<= 0.22`), `rates[-2]` vs `rates[-1]`, and `Decimal(str(...))` + `ROUND_FLOOR` sizing.
- **Untouched:** `local_node/*`, `cloud_brain/*`, `mql5/*`, and archived Master Handover Pack.

## 3. Active Config, Verified VPS/Broker Baseline & Model Routing
- **VPS (`TIHE1XO10XWE369`):** Win Server 2022 Datacenter Build `20348` | **2 vCores** | **3.61 GB usable RAM** (`terminal64` ~196 MB) | 49.9 GB NVMe (`28.8 GB` free) | Pagefile `1408 MB`. Pure trading host (NO Antigravity; browsers closed).
- **CRITICAL Timezone Rule:** OS timezone is **`Pacific Standard Time` (PST)** — ALWAYS use timezone-aware `datetime.now(timezone.utc)` / `ZoneInfo("Asia/Dubai")` (never naive `datetime.now()`).
- **Toolchain & Layout (`C:\01-Nexus\`, `01-Repo`..`08-Logs`):** Python `3.12.10` (`C:\Python312\python.exe`), `pip 25.0.1`, `MetaTrader5 5.0.6231` (isolated venvs `01-Repo\.venv\` & `02-Live\.venv\`), Git `2.56.1.windows.2` (`core.autocrlf=false`), `rclone v1.76.1` (`--config=C:\01-Nexus\07-Tools\rclone\rclone.conf`, `rclone.conf` pending), `gcloud 596.0.2` (`--service nexus-trade-brain` only).
- **Network Timeouts & Firewall:** GitHub ~89 ms, Gemini ~49 ms, Yahoo v8 ~654 ms, Telegram ~1111 ms, Cloud Run `me-central1` ~1387 ms. Keep Cloud Brain timeout `>= 60s`, Telegram `>= 15–20s`. Inbound TCP `:8022` firewall rule not opened yet.
- **Env Vars (Names Only — Zero Values in Git):** Set & non-empty: `TELEGRAM_BOT_TOKEN` (`@nexus_quant_desk_bot`), `TELEGRAM_CHAT_ID`, `WEBHOOK_SECRET_TOKEN` (33-char custom trim-only → Cloud Run `SECRET_TOKEN`), `GEMINI_API_KEY`, `DASHBOARD_PASSPHRASE`, `MT5_PATH` (`C:\01-Nexus\05-MT5\terminal64.exe`). Intentionally unset: **`CLOUD_BRAIN_URL`** (fail closed on Cloud Brain calls without crashing Mode 1/Dashboard/Telegram). `VALID_TOKENS` fail-closed HTTP 401.
- **MT5 & Equiti Account:** MT5 Build `6416` (`portable_match=True`), `EquitiSecurities-Live` (`REAL`, `HEDGING`, `USD`, `1:500`, `limit_orders=500`, swap-free). **Safety Gate:** Keep **`trading_enabled: false`** by default on fresh configs until Demo/Micro validation sign-off.

| Canonical | Broker (`.sd`) | Status / Style | Digits | `tick_val` / `tick_val_loss` | `vol` (min/step/max) | `stops`/`freeze` | `fill_mask` | Ccy Triad |
| :--- | :--- | :--- | :---: | :--- | :--- | :---: | :---: | :--- |
| `EURUSD` (`eu`) | `EURUSD.sd` | ACTIVE (`TREND_AND_PULLBACK`) | 5 | `1.0` / `1.0` | `0.01 / 0.01 / 50.0` | `0 / 0` | `2` (IOC) | `EUR/USD/EUR` |
| `EURGBP` (`eg`) | `EURGBP.sd` | ACTIVE (`MEAN_REVERSION_PREFERRED`) | 5 | `1.27814` / `1.27962` | `0.01 / 0.01 / 50.0` | `0 / 0` | `2` (IOC) | `EUR/GBP/EUR` |
| `USDJPY` (`uj`) | `USDJPY.sd` | DISABLED (pytest-covered) | 3 | `0.61724585` / `0.61772627` | `0.01 / 0.01 / 150.0` | `0 / 0` | `2` (IOC) | `USD/JPY/USD` |
| `GBPUSD` (`gu`) | `GBPUSD.sd` | Conversion Cross | 5 | `1.0` / `1.0` | `0.01 / 0.01 / 50.0` | `0 / 0` | `2` (IOC) | `GBP/USD/GBP` |

- **Broker-Driven Rules:** (1) `fill_mask=2` → **`ORDER_FILLING_IOC` only** (inspect bitmask dynamically: `bit 2 -> IOC`, `bit 1 -> FOK`, else `RETURN`); (2) use `trade_tick_value_loss` (fallback `trade_tick_value`) + `Decimal(str(...))` + `ROUND_FLOOR`; (3) `stops=0`/`freeze=0` → enforce `1.0x–1.25x M15_ATR` SL and `MAX_SPREAD_TO_ATR_RATIO <= 0.22` in Python.
- **Intermarket Feed Map (Configurable in `config/instruments.json`, `[STALE]` on fallback):** `NDX`: `UT100Roll` / Yahoo `^NDX` | `VIX`: `VIXRoll` / Yahoo `^VIX` | `WTI`: `USOILRoll` / Yahoo `CL=F` | `DXY`: Yahoo `DX-Y.NYB` (`broker_symbol: null`) | `US10Y`: Yahoo `^TNX` | `US02Y`/`DE10Y`/`JP10Y`: Grounded Search Macro Lenses (never `^IRX`).
- **Model Routing (Phase 3):** `gemini-helium` default (`LOW` macro / `MEDIUM` swarm / optional `HIGH` or `gemini-4-neon`), `maxOutputTokens: 8192`, `thoughtsTokenCount`, `groundingMetadata`, prefix-cached `SYSTEM_PROMPT + GLOBAL_SPINE`.
- **4 Addendum Audit Hooks:** `risk_manager.py` (82 lines, `L136-141`, `L305-408`) | `cloud_swarm.py` (`desk_verdict` `L66`, `L173`, `L291`) | `telegram_bridge.py` (prompt `L781-813`) | `watcher.py` (`L306-371`) & `bookkeeper.py` (`L12`, `L26`).

## 4. Offline & VPS Verification Proof
- **Compile Check:** `python -m compileall -q -f deploy_from_repo.py local_node cloud_brain tests` → **exit 0** (0 syntax errors).
- **Offline FX Unit Tests:** `.venv\Scripts\python.exe -m pytest -q tests\test_symbol_fixtures.py` → **`25 passed in 0.15s`**.
- **Prior Verified Checks:** `deploy_from_repo.py` (`--help` exit 0, `DRY_RUN_ZERO_WRITE_OK`, `REAL_DEPLOY_OK`, `CONFIG_SYNC_POLICY_OK`); Pass 0B audit (`141` Receiver / `50` `round(...,2)` / `137` Gold constants / `132` legacy strings).
- **Encoding & Secret Scan:** All 7 Session 0 files verified **BOM-free UTF-8 + LF (`\n`)**, `HANDOVER_LIVE.md` = **47 lines** (`<= 180`), and **zero secrets, chat IDs, logins, IPs, RDP ports, or hardware IDs** (`ALL_ENCODING_AND_SECRET_CHECKS_PASSED`).

## 5. Open Risks, Known Limitations & Exact Next Step
- **Open Risks:** Legacy Gold/`v10`/Receiver (`:8013`) code remains in `local_node/`, `cloud_brain/`, `mql5/` until Phases 1–3; VPS runs `REAL` server (enforce `trading_enabled: false` default); VPS OS is PST (ban naive `datetime.now()`); `rclone.conf` pending; keep RAM lean (`3.61 GB` usable).
- **Exact Next Step:**
  1. Commit the 7 Session 0 files on `nexus-dev` locally (`.venv/` ignored).
  2. Fresh chat for **Pass 2**: single-node `02-Live\.venv` `.bat` launcher, `local_node/logger.py` (`[NEXUS]` + `08-Logs\runtime\` + UTC/GST timestamps), and `rclone` weekly audit snapshot script (`--config=C:\01-Nexus\07-Tools\rclone\rclone.conf`).
  3. **Phase 1**: `config/instruments.json` (`.sd` + intermarket map + `trading_enabled: false`), `instrument_registry.py`, and `Decimal` / `IOC` / `stops=0` refactor of `risk_manager.py` & `execution.py`.
