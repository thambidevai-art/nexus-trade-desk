"""Offline unit tests for Phase 2A: bookkeeper.py, outbound_broadcaster.py, and root requirements.txt."""

from __future__ import annotations

import csv
import datetime
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from local_node import bookkeeper
from local_node import outbound_broadcaster
from local_node import risk_manager


REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def isolated_workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect ledger, vault, and bot_state paths into an isolated temporary directory."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(bookkeeper, "LEDGER_FILE", str(tmp_path / "swarm_ledger.csv"))
    monkeypatch.setattr(bookkeeper, "VAULT_DIR", str(tmp_path / "decision_vault"))
    monkeypatch.setattr(risk_manager, "BOT_STATE_FILE", str(tmp_path / "bot_state.json"))
    return tmp_path


# ---------------------------------------------------------------------------
# 1. Dormant Outbound Broadcaster Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_flag",
    [False, "true", "True", "false", "1", 1, 0, None, [], {}],
)
def test_outbound_broadcaster_rejects_non_strict_true_flags(bad_flag) -> None:
    state = {"outbound_copy_enabled": bad_flag}
    assert outbound_broadcaster.is_outbound_copy_enabled(state) is False

    res_traps = outbound_broadcaster.broadcast_traps(
        [{"scenario_name": "EU_Long", "magic": 77001}],
        source_tag="AUTO_SWARM",
        state=state,
    )
    assert res_traps["dispatched"] is False
    assert res_traps["status"] == "dormant_disabled"
    assert res_traps["trap_count"] == 1

    res_deal = outbound_broadcaster.broadcast_deal(
        symbol="EURUSD.sd",
        order_type="BUY",
        fill_price=1.08512,
        sl=1.08350,
        tp=1.08900,
        raw_sl=1.08370,
        sender_lot=0.10,
        magic=77001,
        scenario_name="EU_Long",
        confidence=80,
        risk_pct=2.0,
        source_label="AUTO_SWARM",
        state=state,
    )
    assert res_deal["dispatched"] is False
    assert res_deal["status"] == "dormant_disabled"

    res_close = outbound_broadcaster.broadcast_position_close(
        symbol="EURUSD.sd",
        ticket=1001,
        magic=77001,
        close_price=1.08900,
        volume=0.10,
        realized_pnl_usd=38.80,
        exit_reason="TP",
        state=state,
    )
    assert res_close["dispatched"] is False
    assert res_close["status"] == "dormant_disabled"


def test_outbound_broadcaster_missing_key_and_default_state_disabled(isolated_workdir: Path) -> None:
    assert outbound_broadcaster.is_outbound_copy_enabled({}) is False
    assert outbound_broadcaster.is_outbound_copy_enabled(None) is False
    res = outbound_broadcaster.broadcast_traps([{"magic": 1}], state={})
    assert res["dispatched"] is False
    assert res["status"] == "dormant_disabled"


def test_outbound_broadcaster_strict_true_is_mvp_noop_with_zero_network_imports() -> None:
    src_text = (REPO_ROOT / "local_node" / "outbound_broadcaster.py").read_text(encoding="utf-8")
    for forbidden in ("import requests", "import socket", "import urllib", "http.client"):
        assert forbidden not in src_text

    state = {"outbound_copy_enabled": True}
    assert outbound_broadcaster.is_outbound_copy_enabled(state) is True

    res_empty = outbound_broadcaster.broadcast_traps([], state=state)
    assert res_empty["dispatched"] is False
    assert res_empty["status"] == "noop_empty"

    res_traps = outbound_broadcaster.broadcast_traps([{"magic": 77001}], state=state)
    assert res_traps["dispatched"] is False
    assert res_traps["status"] == "dormant_mvp_noop"

    res_deal = outbound_broadcaster.broadcast_deal(
        symbol="EURGBP.sd",
        order_type="SELL",
        fill_price=0.85214,
        sl=0.85400,
        tp=0.84800,
        raw_sl=0.85380,
        sender_lot=0.10,
        magic=77002,
        scenario_name="EG_Short",
        confidence=75,
        risk_pct=2.0,
        source_label="AUTO_SWARM",
        state=state,
    )
    assert res_deal["dispatched"] is False
    assert res_deal["status"] == "dormant_mvp_noop"

    res_close = outbound_broadcaster.broadcast_position_close(
        symbol="EURGBP.sd",
        ticket=2002,
        magic=77002,
        close_price=0.84810,
        volume=0.10,
        realized_pnl_usd=51.20,
        exit_reason="tp",
        state=state,
    )
    assert res_close["dispatched"] is False
    assert res_close["status"] == "dormant_mvp_noop"
    assert res_close["exit_reason"] == "TP"


# ---------------------------------------------------------------------------
# 2. Bookkeeper Fail-Closed Symbol, Exact FX Digits & Fill Variance Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_sym", ["", "   ", None])
def test_bookkeeper_fails_closed_on_missing_symbol(isolated_workdir: Path, bad_sym) -> None:
    with pytest.raises(ValueError, match="symbol"):
        bookkeeper.log_ledger_entry(
            source="AUTO_SWARM",
            event_type="ORDER_EXECUTED",
            scenario_name="NoSym",
            symbol=bad_sym,  # type: ignore[arg-type]
        )


def test_bookkeeper_fails_closed_on_empty_report_symbol_filter(isolated_workdir: Path) -> None:
    with pytest.raises(ValueError, match="symbol"):
        bookkeeper.generate_telegram_report(days=7, symbol="   ")


def test_bookkeeper_exact_fx_digits_and_fill_variance_columns(isolated_workdir: Path) -> None:
    bookkeeper.log_ledger_entry(
        source="AUTO_SWARM",
        event_type="TRADE_CLOSED",
        scenario_name="EU_Pullback_Long",
        symbol="EURUSD.sd",
        order_type="CLOSE_LONG",
        entry=1.08512,
        sl=1.08350,
        tp=1.08900,
        lot_size=0.12,
        confidence=82,
        risk_pct=2.0,
        rr_ratio=2.40,
        realized_pnl_usd=42.55,
        reason="TP hit",
        magic=7710001,
        actual_fill_price=1.08515,
        slippage_pts=3.0,
        spread_comm_drag_usd=1.56,
        exit_reason="tp",
    )
    bookkeeper.log_ledger_entry(
        source="TELEGRAM_DASHBOARD",
        event_type="TRADE_CLOSED",
        scenario_name="EG_MeanRev_Short",
        symbol="EURGBP.sd",
        order_type="CLOSE_SHORT",
        entry=0.85214,
        sl=0.85410,
        tp=0.84850,
        lot_size=0.10,
        confidence=78,
        risk_pct=1.5,
        rr_ratio=1.86,
        realized_pnl_usd=-19.25,
        reason="SL hit",
        magic=1310002,
        actual_fill_price=0.85211,
        slippage_pts=-3.0,
        spread_comm_drag_usd=1.42,
        exit_reason="SL",
    )
    bookkeeper.log_ledger_entry(
        source="MANUAL_MT5",
        event_type="TRADE_CLOSED",
        scenario_name="UJ_Trend_Long",
        symbol="USDJPY.sd",
        order_type="CLOSE_LONG",
        entry=154.015,
        sl=153.500,
        tp=155.250,
        lot_size=0.15,
        confidence=100,
        risk_pct=2.0,
        rr_ratio=2.40,
        realized_pnl_usd=31.10,
        reason="Ratchet exit",
        magic=0,
        actual_fill_price=154.020,
        slippage_pts=5.0,
        spread_comm_drag_usd=1.85,
        exit_reason="RATCHET",
    )

    with open(bookkeeper.LEDGER_FILE, "r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    assert len(rows) == 3
    # Verify exact 5-digit and 3-digit FX precision (zero round(..., 2) truncation)
    assert rows[0]["Entry"] == "1.08512"
    assert rows[0]["SL"] == "1.08350"
    assert rows[0]["TP"] == "1.08900"
    assert rows[0]["Actual_Fill_Price"] == "1.08515"
    assert rows[0]["Slippage_Pts"] == "3.00"
    assert rows[0]["Spread_Comm_Drag_USD"] == "1.56"
    assert rows[0]["Exit_Reason"] == "TP"
    assert rows[0]["Realized_PnL_USD"] == "42.55"

    assert rows[1]["Entry"] == "0.85214"
    assert rows[1]["Actual_Fill_Price"] == "0.85211"
    assert rows[1]["Exit_Reason"] == "SL"

    assert rows[2]["Entry"] == "154.015"
    assert rows[2]["SL"] == "153.500"
    assert rows[2]["TP"] == "155.250"
    assert rows[2]["Actual_Fill_Price"] == "154.020"
    assert rows[2]["Exit_Reason"] == "RATCHET"

    # Multi-symbol report
    report = bookkeeper.generate_telegram_report(days=7)
    assert "[NEXUS PERFORMANCE AUDIT" in report
    assert "SNIPER" not in report.upper()
    assert "ALL SYMBOLS" in report
    assert "EURUSD.sd" in report
    assert "EURGBP.sd" in report
    assert "USDJPY.sd" in report
    assert "Fill Variance:" in report
    # Zero '$' prefix on FX prices; exact digits preserved
    assert "@ 1.08515 [TP]" in report
    assert "@ 0.85211 [SL]" in report
    assert "@ 154.020 [RATCHET]" in report
    assert "@ $" not in report
    # USD cash keeps '$'
    assert "$+54.40" in report or "Net PnL: $+54.40" in report

    # Filtered by 2-letter alias 'eu' -> resolves to EURUSD.sd
    eu_report = bookkeeper.generate_telegram_report(days=7, symbol="eu")
    assert "Scope: EURUSD.sd" in eu_report
    assert "EURUSD.sd" in eu_report
    assert "EURGBP.sd" not in eu_report
    assert "USDJPY.sd" not in eu_report


def test_bookkeeper_reads_legacy_17_col_csv_without_keyerror_and_upgrades_cleanly(
    isolated_workdir: Path,
) -> None:
    now_gst_str = (
        datetime.datetime.now(datetime.timezone.utc)
        .astimezone(bookkeeper.GST_TZ)
        .strftime("%Y-%m-%d %H:%M:%S")
    )
    with open(bookkeeper.LEDGER_FILE, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(bookkeeper.LEGACY_LEDGER_HEADERS)
        writer.writerow(
            [
                now_gst_str,
                "AUTO_SWARM",
                "2H_SYNC",
                "TRADE_CLOSED",
                "Legacy_EU",
                "EURUSD.sd",
                "CLOSE_LONG",
                "1.08512",
                "1.08350",
                "1.08900",
                "0.10",
                "75",
                "2.0",
                "2.4",
                "18.50",
                "Legacy row",
                "7700001",
            ]
        )

    # Reading a legacy 17-column CSV directly must succeed with zero KeyError
    report = bookkeeper.generate_telegram_report(days=7)
    assert "EURUSD.sd" in report
    assert "@ 1.08512" in report
    assert "1W / 0L" in report

    # Appending a new row upgrades the header cleanly to 21 columns while preserving row 1
    bookkeeper.log_ledger_entry(
        source="AUTO_SWARM",
        event_type="TRADE_CLOSED",
        scenario_name="New_EG",
        symbol="EURGBP.sd",
        order_type="CLOSE_SHORT",
        entry=0.85214,
        realized_pnl_usd=11.50,
        magic=7700002,
        actual_fill_price=0.85210,
        slippage_pts=4.0,
        spread_comm_drag_usd=1.20,
        exit_reason="TP",
    )

    with open(bookkeeper.LEDGER_FILE, "r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert rows[0]["Symbol"] == "EURUSD.sd"
    assert rows[0]["Actual_Fill_Price"] == ""
    assert rows[1]["Symbol"] == "EURGBP.sd"
    assert rows[1]["Actual_Fill_Price"] == "0.85210"
    assert rows[1]["Exit_Reason"] == "TP"


def test_bookkeeper_decision_vault_nexus_branding_and_exact_digits(isolated_workdir: Path) -> None:
    vault_path = bookkeeper.log_decision_context(
        magic_id=7712345,
        source="AUTO_SWARM",
        trigger_reason="2H_SCHEDULED_SYNC",
        market_context={"symbol": "EURUSD.sd", "spot": 1.08512},
        raw_ai_response=[{"agent": "Macro", "content": "ok"}],
        python_gate_verdicts=["A: Accepted"],
    )
    assert vault_path and Path(vault_path).is_file()

    bookkeeper.link_closed_trade_to_vault(
        magic=7712345,
        ticket=9001,
        realized_pnl=27.45,
        exit_price=1.08905,
        actual_fill_price=1.08515,
        slippage_pts=3.0,
        spread_comm_drag_usd=1.40,
        exit_reason="TP",
    )

    latest = bookkeeper.get_latest_vault_debate()
    assert latest["version"] == "nexus-v1"
    assert latest["node_role"] == "NEXUS_MASTER"
    assert len(latest["trade_execution_results"]) == 1
    rec = latest["trade_execution_results"][0]
    assert rec["exit_price"] == 1.08905
    assert rec["exit_price_formatted"] == "1.08905"
    assert rec["actual_fill_price"] == 1.08515
    assert rec["exit_reason"] == "TP"

    raw_bytes = Path(vault_path).read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in raw_bytes


# ---------------------------------------------------------------------------
# 3. Dual-Layout Flat 02-Live Import & Root requirements.txt Tests
# ---------------------------------------------------------------------------


def test_dual_layout_flat_live_imports_for_bookkeeper_and_broadcaster(tmp_path: Path) -> None:
    live_dir = tmp_path / "02-Live"
    cfg_dir = live_dir / "config"
    cfg_dir.mkdir(parents=True)

    for fname in (
        "logger.py",
        "instrument_registry.py",
        "risk_manager.py",
        "bookkeeper.py",
        "outbound_broadcaster.py",
    ):
        shutil.copy2(REPO_ROOT / "local_node" / fname, live_dir / fname)
    shutil.copy2(REPO_ROOT / "config" / "instruments.json", cfg_dir / "instruments.json")

    script = (
        "import bookkeeper, outbound_broadcaster\n"
        "assert bookkeeper.resolve_symbol_digits('EURUSD.sd') == 5\n"
        "assert bookkeeper.resolve_symbol_digits('USDJPY.sd') == 3\n"
        "assert outbound_broadcaster.is_outbound_copy_enabled({'outbound_copy_enabled': 'true'}) is False\n"
        "res = outbound_broadcaster.broadcast_traps([{'magic': 1}], state={'outbound_copy_enabled': False})\n"
        "assert res['status'] == 'dormant_disabled'\n"
        "print('FLAT_IMPORT_OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(live_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"STDERR: {proc.stderr}\nSTDOUT: {proc.stdout}"
    assert "FLAT_IMPORT_OK" in proc.stdout


def test_root_requirements_txt_lean_and_complete() -> None:
    req_path = REPO_ROOT / "requirements.txt"
    assert req_path.is_file()
    pkg_lines = [
        line.strip().lower()
        for line in req_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    joined = "\n".join(pkg_lines)
    for needed in ("requests", "metatrader5", "fastapi", "uvicorn", "python-multipart", "apscheduler"):
        assert needed in joined, f"Missing required package {needed} in root requirements.txt"
    for bloat in ("tzdata", "numpy", "pandas", "scipy", "torch", "tensorflow", "scikit-learn"):
        assert bloat not in joined, f"Unexpected bloat package {bloat} in root requirements.txt"
