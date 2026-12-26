---

## v10.6.2 - v10.6.3 Function Map Delta (2026-12-18 GST)
- **`local_node/server.py`:** `VALID_TOKENS` (fail-closed env loader, strips `<REDACTED...>`), `api_update_settings()` (default `tp_preference="TP2_DIRECT"`), `/api/copy_deal` (honors Master `stop_loss`), `/api/replicate_traps` (skips whenever `exec_mode != "REPLICATE_TRAPS"`).
- **`local_node/risk_manager.py`:** `initialize_isolated_mt5()` (strict fail-closed, no unisolated fallback), `calculate_resulting_equity()` (`max(0.0, safe_eq)` true Safe Equity floor).
- **`local_node/watcher.py`:** `monitor_closed_deals_and_circuit_breaker()` (startup skips only `d.ticket <= last_processed_deal_ticket`), `main_loop()` (gates Receiver `VIRTUAL_TRAPS_FILE` to `REPLICATE_TRAPS` only), `update_live_positions_cache()` (ignores stale `stage_code == 9` / `Override Trail` in `ratchet_state.csv` when `trailing_overrides.csv` is empty).
- **`local_node/execution.py`:** `get_intermarket_snapshot()` (adds `"stale": True` on Yahoo v8 fallback), `are_all_conditions_met()` (`WICK_REJECTION_AT_ZONE` strictly uses `closed_wick` on `rates[-2]`).
- **`local_node/telegram_bridge.py`:** `get_structural_extremes_and_ladders()` (`>= $3.00` spacing, de-noised), `build_headless_telemetry()` (`M15_RSI(14)`, `EMA20`/`EMA50`, top-of-payload `v10.6_Regime_Guards`, `[FORMING]` tags), `poll_telegram_updates()` (`timeout=(10, 32)` + `/bot<REDACTED>/` token masking).
- **`cloud_brain/cloud_swarm.py`:** `CLOUD_RESPONSE_SCHEMA` (native Gemini JSON schema), `call_gemini_unified()` (POC/VWAP veto, strong-trend `scenario_b` redirect, chop/coil veto).
- **`deploy_from_repo.py`:** `DEFAULT_RECEIVER_EXPERTS_DIR` updated to `Thambi` AppData MT5 `MQL5\Experts` path.
