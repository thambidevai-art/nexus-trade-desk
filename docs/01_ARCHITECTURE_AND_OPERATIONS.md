---

## v10.6.2 - v10.6.3 Operational & Architecture Updates (2026-12-18 GST)
- **4-Stage Profit Ratchet (`PositionManager_V10.mq5`):** `50%->+25% | 75%->+50% | 90%->+75% Floor + 1.5x ATR`. Exact chart EA name is `PositionManager_V10` (underscore) on both Master (`ROLE_SENDER_MASTER`) and Receiver (`ROLE_RECEIVER_SLAVE`).
- **Strict Closed-Candle Wick Trigger (`execution.py`):** `WICK_REJECTION_AT_ZONE` evaluates only the previous closed bar (`rates[-2]` + `is_new_closed_bar`); forming-candle `live_wick` (`rates[-1]`) is disabled.
- **Receiver `INSTANT_DEAL_COPY` Isolation (`server.py`, `watcher.py`):** When `receiver_execution_mode != "REPLICATE_TRAPS"`, `/api/replicate_traps` skips arming traps and `watcher.py` skips `VIRTUAL_TRAPS_FILE` (`13XXXXX`) execution. `/api/copy_deal` honors Master's exact valid `stop_loss` to prevent SL drift.
- **Trailing Override Source of Truth (`watcher.py`):** `trailing_overrides.csv` governs manual trailing overrides; stale `stage_code == 9` (`Override Trail`) entries in `ratchet_state.csv` are ignored once `trailing_overrides.csv` is cleared.
- **Fail-Closed Auth & Windows Session Inheritance (`server.py`):** `VALID_TOKENS` loads strictly from non-empty Windows Machine env vars (`DASHBOARD_PASSPHRASE`, `SECRET_TOKEN`). After any `setx /M` change, sign out/in of `Thambi` (and `Administrator`) once?or load `Machine` vars into `Process` via PowerShell before launching `start_v10_receiver.bat`.
