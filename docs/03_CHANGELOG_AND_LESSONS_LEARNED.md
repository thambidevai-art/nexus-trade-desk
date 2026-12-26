---

## [2026-12-13 GST] v10.6.2 ? Auth Fail-Closed, Phase 0 Restore, TP2_DIRECT, Restart-Proof Ledger & Cloud Schema

### Files & Nodes Touched
- `local_node/server.py`, `risk_manager.py`, `watcher.py`, `execution.py` ? Master (`:8022`) & Receiver (`:8013`)
- `local_node/telegram_bridge.py` ? Master (`Administrator`) Only
- `cloud_brain/cloud_swarm.py` ? Google Cloud Run (`mt5-sniper-brain-00017-jrf`, `me-central1`)
- `mql5/PositionManager_V10.mq5` ? Master & Receiver MT5 Charts
- `deploy_from_repo.py` ? Repository deployment script

### What Changed
- **Auth Fail-Closed & Receiver Cleanup:** Built `VALID_TOKENS` strictly from non-empty Windows Machine env vars (`DASHBOARD_PASSPHRASE`, `SECRET_TOKEN`), stripping `<REDACTED_...>` placeholders so endpoints fail closed (`HTTP 401`). Removed stale `telegram_bridge.py` and `autonomous_engine.py` from Receiver.
- **Phase 0 Restore (`risk_manager.py`):** Restored fail-closed `initialize_isolated_mt5()` (no silent `mt5.initialize()` fallback) and true Safe Equity floor `max(0.0, safe_eq)` (removed `$10.00` floor).
- **TP2_DIRECT & SL Parity (`server.py`):** Switched both nodes and `api_update_settings()` default fallback to `TP2_DIRECT`; updated `/api/copy_deal` to honor Master's exact valid `stop_loss` in `INSTANT_DEAL_COPY` mode.
- **Restart-Proof Ledger (`watcher.py`):** Startup deal check skips only `d.ticket <= last_processed_deal_ticket` so deals closing during a restart still log to `swarm_ledger.csv` and `decision_vault/`.
- **Telemetry & Polling Hardening (`execution.py`, `telegram_bridge.py`):** Added `[STALE]` Yahoo v8 fallback flag and `TECH_MARGIN_CALL_RISK` fix (`ndx_chg <= -1.0`, `vix >= 20.0`); added `$3.00+` de-noised ladders, `M15_RSI(14)` / `EMA20` / `EMA50`, top-of-payload `v10.6_Regime_Guards`, `[FORMING]` candle labels, and Telegram polling `timeout=(10, 32)` with `/bot<REDACTED>/` token masking.
- **Cloud Brain Schema & Vetoes (`cloud_swarm.py`):** Added native `CLOUD_RESPONSE_SCHEMA` JSON schema, POC/VWAP positional veto, strong-trend `scenario_b` pullback redirect, and chop/coil veto.
- **Unified MQL5 EA (`PositionManager_V10.mq5`, `deploy_from_repo.py`):** Standardized chart EA to `PositionManager_V10` (`50%->+25% | 75%->+50% | 90%->+75% Floor + 1.5x ATR`) and updated `DEFAULT_RECEIVER_EXPERTS_DIR` for `Thambi`.

### Lessons Learned / New Invariants
- Never commit real secrets to Git (even private repos or scanner regexes); keep all secrets in Windows Machine env vars (`setx /M`) and Cloud Run env vars.
- Deploying `PositionManager_V10.mq5` (underscore) does not auto-replace an already-attached `PositionManager V10` (space) EA on open MT5 charts?always verify the chart HUD ratchet line after updates.
- Keep Antigravity offline-only on laptop for edits/audits and Git sync; hold `chart_sync.png` dispatch until 15-20 live `v10.6.2+` trades; never plot algorithmic trendlines/H&S patterns in MQL5.

---

## [2026-12-18 GST] v10.6.3 ? Strict Closed-Candle Confirmation, Receiver Trap Suppression & Trailing Badge Reset Fix

### Files & Nodes Touched
- `local_node/execution.py`, `local_node/server.py`, `local_node/watcher.py` ? Master (`:8022`) & Receiver (`:8013`)
- `Thambi` Windows Session ? Machine-to-Process environment variable reload

### What Changed
- **Strict Previous-Closed-Candle Confirmation (`execution.py`):** Removed forming-candle `live_wick` (`rates[-1]`) evaluation from `WICK_REJECTION_AT_ZONE` so triggers require strictly closed candle (`rates[-2]` + `is_new_closed_bar`).
- **Receiver `INSTANT_DEAL_COPY` Trap Suppression (`server.py`, `watcher.py`):** Blocked `/api/replicate_traps` whenever `exec_mode != "REPLICATE_TRAPS"`, gated Receiver `VIRTUAL_TRAPS_FILE` (`13XXXXX`) processing to `REPLICATE_TRAPS` only, and purged stale traps on `:8013`.
- **Stale Trailing-Override Badge Fix (`watcher.py`):** Added `r_state.get("stage_code") != 9 and "Override Trail" not in str(r_state.get("status_text", ""))` guard on the `ratchet_state.csv` fallback so clicking **Reset** (which clears `trailing_overrides.csv`) immediately reverts the dashboard badge to the live 4-stage ratchet status within 3 seconds.
- **Receiver Auth Resolution (`Thambi`):** Reloaded Machine env vars into `Thambi` process environment before launching `start_v10_receiver.bat`, clearing both `REPLICATION HTTP 401` and Receiver Dashboard `401 Unauthorized`.

### Lessons Learned / New Invariants
- In Python `copy_rates_from_pos` chronological arrays, `rates[-1]` is the forming candle (MT5 bar `0`) and `rates[-2]` is the previous closed candle (MT5 bar `1`).
- Already-logged-in Windows sessions (`Thambi` / `Administrator`) do not inherit new `setx /M` Machine Environment Variables until Explorer signs out and back in?double-clicking `.bat` files before signing out/in triggers fail-closed `401 Unauthorized`.
- `trailing_overrides.csv` is the single source of truth for active manual trailing overrides; never fall back to a stale `stage_code == 9` (`Override Trail`) line in `ratchet_state.csv` when `trailing_overrides.csv` is empty.
