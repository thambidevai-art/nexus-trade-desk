# Read-Only Reconciliation Report
- Generated: 2026-12-18 09:46:33
- Non-patch hash/presence drift items: **18**
- Secret findings: **3**
- MT5 `out` deals missing from `swarm_ledger.csv`: **0**

## Drift (Exclude PowerShell-patched files if intentionally held)
- `master/phase0_audit_readonly.py` -> MISSING_IN_REPO (live=2026-12-02 11:48:36)
- `master/phase0_stage.py` -> MISSING_IN_REPO (live=2026-12-02 11:53:51)
- `master/phase1_stage.py` -> MISSING_IN_REPO (live=2026-12-02 12:04:30)
- `master/phase2_stage.py` -> MISSING_IN_REPO (live=2026-12-02 12:11:25)
- `master/phase3_stage.py` -> MISSING_IN_REPO (live=2026-12-02 12:50:13)
- `master/PositionManagerV10.txt` -> MISSING_IN_REPO (live=2026-11-10 10:18:50)
- `master/start_V10_master.bat` -> MISSING_IN_REPO (live=2026-11-17 17:14:55)
- `master/stepA1_stage.py` -> MISSING_IN_REPO (live=2026-12-02 13:48:34)
- `master/stepA_stage.py` -> MISSING_IN_REPO (live=2026-12-02 13:29:21)
- `master/stepB_cloud_stage.py` -> MISSING_IN_REPO (live=2026-12-02 13:57:09)
- `master/stepB_local_sl_stage.py` -> MISSING_IN_REPO (live=2026-12-02 13:55:26)
- `master/v1062_phase1_stage.py` -> MISSING_IN_REPO (live=2026-12-13 12:08:08)
- `master/v1062_phase2_stage.py` -> MISSING_IN_REPO (live=2026-12-13 12:13:22)
- `master/v1062_phase3_stage.py` -> MISSING_IN_REPO (live=2026-12-13 12:15:31)
- `receiver/phase0_audit_readonly.py` -> MISSING_IN_REPO (live=2026-12-02 11:45:13)
- `receiver/PositionManagerV10.txt` -> MISSING_IN_REPO (live=2026-11-10 10:18:50)
- `receiver/start_v10_receiver.bat` -> HASH_MISMATCH (live=2026-11-17 17:14:55)
- `cloud/requirements.txt` -> HASH_MISMATCH (live=2026-11-08 12:46:25)

## Deals Present in HTML Report but Missing in Ledger
- None (or HTML/ledger path not supplied).

## Secret Scan Findings
- `repo/reconcile_sniper_state.py` -> DASHBOARD_PASSPHRASE
- `master/reconcile_sniper_state.py` -> DASHBOARD_PASSPHRASE
- `master/stepB_cloud_stage.py` -> DASHBOARD_PASSPHRASE, WEBHOOK_SECRET_TOKEN
