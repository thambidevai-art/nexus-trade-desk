# Nexus Quant Desk — Living Handover (`docs/HANDOVER_LIVE.md`)

## 1. Current Phase, Milestone & Latest Git Commit Hash
- **Milestone:** Pass 2 Complete (Single-Node Launcher & Rotating Runtime Logger) — *uncommitted, ready for commit*.
- **Repo / Branch:** `thambidevai-art/nexus-trade-desk` (`nexus-dev`), base HEAD `369df05` (prior `8273f94`).
- **Isolation Check:** Zero upstream remote to `mt5-unified-sniper`; zero live Gold systems touched.
- **Explicitly Deferred:** `rclone` / Google Drive weekly audit snapshot script (`nexus_weekly_snapshot.md` / `Quant_Audit_Inbox/`) remains paused until requested later.
- **Next Gate:** Commit Pass 2 cleanly on `nexus-dev`, then proceed to **Phase 1**.

## 2. Files Modified & Exact Behavior Delta
- **`local_node/start_nexus_desk.bat`** *(new, pure ASCII, BOM-free, CRLF `\r\n`)*: Single-node launcher (`C:\01-Nexus\02-Live\`) using `02-Live\.venv\Scripts\python.exe` (fails closed if venv/dir/scripts missing; never falls back to global `python`), `DisableDelayedExpansion` + quoted `set` + `chcp 65001` + `PYTHONUTF8=1`/`PYTHONIOENCODING=utf-8`. Non-echoing Python pre-flight checks required Machine env vars (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `WEBHOOK_SECRET_TOKEN`, `GEMINI_API_KEY`, `DASHBOARD_PASSPHRASE`, `MT5_PATH`) and treats unset `CLOUD_BRAIN_URL` as non-fatal warning. Logs UTC launcher events to `08-Logs\runtime\launcher_startup.log` and per-daemon stderr to `<component>_stderr.log` (rotated to `.1` at >2 MiB on boot). Launches only 4 `[NEXUS]` daemons with 2s stagger (`watcher.py`, `server.py` `:8022`, `telegram_bridge.py`, `autonomous_engine.py`).
- **`local_node/start_v10_master.bat` & `local_node/start_v10_receiver.bat`** *(retired/deleted)*: Confirmed flat `02-Live\<script>.py` promotion layout in `deploy_from_repo.py` before removing legacy Sniper `v10.0` / Receiver `:8013` launchers.
- **`local_node/logger.py`** *(refactored, BOM-free UTF-8, LF)*: Stdlib-only `[NEXUS]` rotating logger (zero `v10.0`/Sniper tags, zero external deps). Formats every record with explicit UTC (plus optional `Asia/Dubai` GST `UTC+04:00` via `ZoneInfo` with stdlib fallback when `tzdata` is absent). Console handler explicitly targets `sys.stdout` (never `sys.stderr`) with `UnicodeEncodeError` fallback. Uses per-daemon `RotatingFileHandler` (`delay=True`, UTF-8, default `5 MiB × 5` backups, sanitized `NEXUS_LOG_NAME` -> `nexus_<component>.log`). Pytest auto-detection (`PYTEST_CURRENT_TEST` or `"pytest" in sys.modules`) forces stdout-only so tests never touch `C:\01-Nexus\`.
- **`tests/test_logger.py`** *(new, BOM-free UTF-8, LF)*: 15 offline tests covering `[NEXUS]` branding, `sys.stdout` vs `sys.stderr`, UTC/GST date-rollover formatting, `NEXUS_LOG_INCLUDE_GST=0`, `NEXUS_LOG_NAME` trimming/sanitization, rotation cap + UTF-8 emoji integrity, pytest/offline fallback safety, and unwritable-dir degradation.
- **Untouched:** `local_node/risk_manager.py`, `execution.py`, `server.py`, `telegram_bridge.py`, `watcher.py`, `autonomous_engine.py`, `cloud_brain/*`, `mql5/*`, and `deploy_from_repo.py`.

## 3. Active Config, Verified VPS/Broker Baseline & Model Routing
- **VPS (`TIHE1XO10XWE369`):** Win Server 2022 Datacenter Build `20348` | **2 vCores** | **3.61 GB usable RAM** (`terminal64` ~196 MB) | 49.9 GB NVMe (`28.8 GB` free) | Pagefile `1408 MB`. Pure trading host (NO Antigravity; browsers closed).
- **CRITICAL Timezone Rule:** OS timezone is **`Pacific Standard Time` (PST)** — ALWAYS use timezone-aware `datetime.now(timezone.utc)` / `GST_TZ` (never naive `datetime.now()`).
- **Toolchain & Layout (`C:\01-Nexus\`, `01-Repo`..`08-Logs`):** Python `3.12.10` (`C:\Python312\python.exe`), `pip 25.0.1`, `MetaTrader5 5.0.6231` (isolated venvs `01-Repo\.venv\` & `02-Live\.venv\`), Git `2.56.1.windows.2` (`core.autocrlf=false`), `rclone v1.76.1` (deferred; `rclone.conf` pending), `gcloud 596.0.2` (`--service nexus-trade-brain` only).
- **Runtime Logging Layout (`C:\01-Nexus\08-Logs\runtime\`):** `launcher_startup.log` (+ `.1`), `<component>_stderr.log` (+ `.1`), and `nexus_<component>.log` (default `5 MiB`, `backupCount=5`, worst-case ~120 MiB across 4 daemons; configurable via `NEXUS_LOG_DIR`, `NEXUS_LOG_NAME`, `NEXUS_LOG_MAX_BYTES`, `NEXUS_LOG_BACKUP_COUNT`, `NEXUS_LOG_INCLUDE_GST`).
- **Network Timeouts & Firewall:** GitHub ~89 ms, Gemini ~49 ms, Yahoo v8 ~654 ms, Telegram ~1111 ms, Cloud Run `me-central1` ~1387 ms. Keep Cloud Brain timeout `>= 60s`, Telegram `>= 15–20s`. Inbound TCP `:8022` firewall rule not opened yet.
- **Env Vars (Names Only — Zero Values in Git):** Set & non-empty: `TELEGRAM_BOT_TOKEN` (`@nexus_quant_desk_bot`), `TELEGRAM_CHAT_ID`, `WEBHOOK_SECRET_TOKEN` (33-char custom trim-only → Cloud Run `SECRET_TOKEN`), `GEMINI_API_KEY`, `DASHBOARD_PASSPHRASE`, `MT5_PATH` (`C:\01-Nexus\05-MT5\terminal64.exe`). Intentionally unset: **`CLOUD_BRAIN_URL`** (non-fatal warning in launcher; Mode 1/Dashboard/Telegram still boot, Cloud Brain fail-closed). `VALID_TOKENS` fail-closed HTTP 401.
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
- **Compile Check:** `.venv\Scripts\python.exe -m compileall -q -f local_node cloud_brain tests` → **exit 0** (`COMPILEALL_OK`).
- **Offline Unit Tests:** `.venv\Scripts\python.exe -m pytest -q tests\test_symbol_fixtures.py tests\test_logger.py` → **`40 passed in 0.29s`** (25 FX fixture + 15 logger tests; zero writes to `C:\01-Nexus\`).
- **Deploy Promotion Sandbox:** `deploy_from_repo.py --dry-run` against temp dirs → **exit 0** (`DEPLOY_DRY_RUN_SANDBOX_OK`): includes `start_nexus_desk.bat`, excludes retired `start_v10_master.bat` & `start_v10_receiver.bat`, zero writes inside temp dirs.
- **Launcher Pre-Flight (`cmd.exe` Sandbox):** Extracted exact pre-flight/completion lines from `start_nexus_desk.bat` → **exit 1** when required vars missing, **exit 0** when set with cmd-hostile chars (`&|^!"`), `CLOUD_BRAIN_URL` unset = non-fatal warning, zero secret leakage (`BAT_PREFLIGHT_CMD_TEST_OK`).
- **Encoding & Secret Scan:** `local_node/logger.py`, `tests/test_logger.py`, `docs/HANDOVER_LIVE.md` verified **BOM-free UTF-8 + LF (`\n`)**; `local_node/start_nexus_desk.bat` verified **pure ASCII, BOM-free, CRLF (`\r\n`)**; `HANDOVER_LIVE.md <= 180` lines across 5 sections; zero secrets, chat IDs, logins, IPs, RDP ports, or hardware IDs.

## 5. Open Risks, Known Limitations & Exact Next Step
- **One-Time Manual VPS Cleanup:** If `start_v10_master.bat` was previously deployed to `C:\01-Nexus\02-Live\`, delete it manually on VPS once (deploy script promotes new files without pruning removed files).
- **Deferred Item:** `rclone` weekly audit snapshot scripting (`nexus_weekly_snapshot.md` / `Quant_Audit_Inbox/`) is intentionally deferred until requested later (`rclone.conf` pending).
- **Minor Future Cleanup (`deploy_from_repo.py`, untouched in Pass 2):** (1) backup folder stamp uses naive `datetime.datetime.now()` instead of UTC; (2) `RETIRED_BAT_NAMES` only lists `start_v10_receiver.bat` (add `start_v10_master.bat` in a later maintenance pass).
- **Open Risks:** Legacy Gold/`v10`/Receiver (`:8013`) code remains in `local_node/`, `cloud_brain/`, `mql5/` until Phases 1–3; VPS runs `REAL` server (enforce `trading_enabled: false` default); VPS OS is PST (ban naive `datetime.now()`); keep RAM lean (`3.61 GB` usable).
- **Exact Next Step:**
  1. Commit Pass 2 (`local_node/start_nexus_desk.bat`, `local_node/logger.py`, `tests/test_logger.py`, `docs/HANDOVER_LIVE.md`, deletions of `start_v10_master.bat` & `start_v10_receiver.bat`) on `nexus-dev`.
  2. **Phase 1**: `config/instruments.json` (`.sd` + intermarket map + `trading_enabled: false`), `instrument_registry.py`, and `Decimal` / `IOC` / `stops=0` refactor of `risk_manager.py` & `execution.py`.
