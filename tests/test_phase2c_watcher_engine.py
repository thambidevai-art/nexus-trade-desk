"""Offline unit tests for Phase 2C: watcher.py and autonomous_engine.py."""

from __future__ import annotations

import csv
import datetime
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest

from local_node import autonomous_engine as ae
from local_node import bookkeeper
from local_node import execution
from local_node import risk_manager
from local_node import telegram_bridge as tb
from local_node import watcher
from tests.conftest import FX_PROFILES, _build_deterministic_bars


REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeMT5:
    TIMEFRAME_M15 = 15
    TIMEFRAME_H1 = 60
    TIMEFRAME_H4 = 240
    TIMEFRAME_D1 = 1440
    POSITION_TYPE_BUY = 0
    POSITION_TYPE_SELL = 1
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2
    ORDER_TIME_GTC = 0
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    TRADE_RETCODE_DONE = 10009
    DEAL_ENTRY_IN = 0
    DEAL_ENTRY_OUT = 1
    DEAL_TYPE_BUY = 0
    DEAL_TYPE_SELL = 1
    DEAL_REASON_SL = 4
    DEAL_REASON_TP = 5

    def __init__(self, data_path: Path) -> None:
        self._data_path = data_path
        self._profiles = {p.broker_symbol: p for p in FX_PROFILES.values()}
        self.positions: list[Any] = []
        self.deals: list[Any] = []
        self.sent_orders: list[dict[str, Any]] = []
        self.balance = 1000.0
        self.equity = 1000.0

    def initialize(self, path: str = "") -> bool:
        return True

    def last_error(self) -> tuple[int, str]:
        return (1, "OK")

    def symbol_select(self, symbol: str, enable: bool = True) -> bool:
        return symbol in self._profiles

    def symbol_info(self, symbol: str) -> Any:
        return self._profiles.get(symbol)

    def symbol_info_tick(self, symbol: str) -> Any:
        p = self._profiles.get(symbol)
        if not p:
            return None
        return SimpleNamespace(bid=p.bid, ask=p.ask, time=int(time.time()))

    def terminal_info(self) -> Any:
        return SimpleNamespace(data_path=str(self._data_path))

    def account_info(self) -> Any:
        return SimpleNamespace(
            balance=self.balance,
            equity=self.equity,
            margin_level=900.0,
            margin_free=self.equity,
        )

    def positions_get(self, symbol: str | None = None) -> list[Any]:
        if symbol is None:
            return list(self.positions)
        return [p for p in self.positions if p.symbol == symbol]

    def orders_get(self, symbol: str | None = None) -> list[Any]:
        return []

    def history_deals_get(self, *args: Any, **kwargs: Any) -> list[Any]:
        pos_id = kwargs.get("position")
        if pos_id is not None:
            return [d for d in self.deals if int(getattr(d, "position_id", 0)) == int(pos_id)]
        return list(self.deals)

    def order_send(self, req: dict[str, Any]) -> Any:
        self.sent_orders.append(dict(req))
        return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=55555)

    def copy_rates_from_pos(self, symbol: str, timeframe: int, start_pos: int, count: int) -> list[dict]:
        prof = self._profiles.get(symbol)
        if prof is None:
            return []
        step = 0.08 if prof.digits == 3 else 0.0005
        rng = 0.24 if prof.digits == 3 else 0.0018
        return _build_deterministic_bars(
            base_price=prof.bid,
            step_price=step,
            range_price=rng,
            digits=prof.digits,
            count=max(count, 20),
        )[-count:]


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, _FakeMT5]:
    monkeypatch.chdir(tmp_path)
    mt5_dir = tmp_path / "mt5_data"
    (mt5_dir / "MQL5" / "Files").mkdir(parents=True)
    fake_mt5 = _FakeMT5(mt5_dir)

    for mod in (watcher, ae, risk_manager, execution, tb):
        monkeypatch.setattr(mod, "mt5", fake_mt5)
    monkeypatch.setattr(watcher, "initialize_isolated_mt5", lambda explicit_path="": True)
    monkeypatch.setattr(ae, "initialize_isolated_mt5", lambda explicit_path="": True)
    monkeypatch.setattr(risk_manager, "BOT_STATE_FILE", str(tmp_path / "bot_state.json"))
    monkeypatch.setattr(watcher, "WATCHER_STATE_FILE", str(tmp_path / "watcher_state.json"))
    monkeypatch.setattr(watcher, "CALENDAR_CACHE_FILE", str(tmp_path / "ff_calendar_cache.json"))
    monkeypatch.setattr(ae, "CALENDAR_CACHE_FILE", str(tmp_path / "ff_calendar_cache.json"))
    monkeypatch.setattr(bookkeeper, "LEDGER_FILE", str(tmp_path / "swarm_ledger.csv"))
    monkeypatch.setattr(bookkeeper, "VAULT_DIR", str(tmp_path / "decision_vault"))
    monkeypatch.setattr(execution, "VIRTUAL_TRAPS_FILE", str(tmp_path / "virtual_traps.json"))
    monkeypatch.setattr(execution, "AUTO_TRAPS_FILE", str(tmp_path / "auto_traps.json"))
    monkeypatch.setattr(execution, "LIVE_POSITIONS_CACHE_FILE", str(tmp_path / "live_positions_cache.json"))
    monkeypatch.setattr(watcher, "VIRTUAL_TRAPS_FILE", str(tmp_path / "virtual_traps.json"))
    monkeypatch.setattr(watcher, "AUTO_TRAPS_FILE", str(tmp_path / "auto_traps.json"))
    monkeypatch.setattr(watcher, "LIVE_POSITIONS_CACHE_FILE", str(tmp_path / "live_positions_cache.json"))
    monkeypatch.setattr(ae, "AUTO_TRAPS_FILE", str(tmp_path / "auto_traps.json"))
    monkeypatch.setattr(watcher, "send_telegram_alert", lambda _txt: None)
    monkeypatch.setattr(ae, "send_telegram_alert", lambda _txt: None)
    monkeypatch.setattr(
        watcher,
        "get_intermarket_snapshot",
        lambda key: {"price": 16.5, "chg_pct": 0.1, "stale": False},
    )
    return tmp_path, fake_mt5


# ---------------------------------------------------------------------------
# 1. Flat 02-Live Subprocess Imports for watcher.py & autonomous_engine.py
# ---------------------------------------------------------------------------


def test_flat_live_subprocess_imports_watcher_and_engine(tmp_path: Path) -> None:
    live_dir = tmp_path / "02-Live"
    cfg_dir = live_dir / "config"
    cfg_dir.mkdir(parents=True)
    for fname in (
        "logger.py",
        "instrument_registry.py",
        "risk_manager.py",
        "execution.py",
        "bookkeeper.py",
        "outbound_broadcaster.py",
        "telegram_bridge.py",
        "watcher.py",
        "autonomous_engine.py",
    ):
        shutil.copy2(REPO_ROOT / "local_node" / fname, live_dir / fname)
    shutil.copy2(REPO_ROOT / "config" / "instruments.json", cfg_dir / "instruments.json")

    script = (
        "import watcher, autonomous_engine\n"
        "assert watcher.WATCHER_STATE_FILE == 'watcher_state.json'\n"
        "assert autonomous_engine.DEFAULT_SWARM_MODEL == 'gemini-helium'\n"
        "sched = autonomous_engine.compute_staggered_cron_schedule()\n"
        "assert [(c.canonical, m) for c, m in sched] == [('EURUSD', 5), ('EURGBP', 7)]\n"
        "print('FLAT_2C_OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(live_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"STDERR: {proc.stderr}\nSTDOUT: {proc.stdout}"
    assert "FLAT_2C_OK" in proc.stdout


# ---------------------------------------------------------------------------
# 2. watcher_state.json Isolation & Two-Tier Circuit Breaker
# ---------------------------------------------------------------------------


def test_watcher_state_isolation_zero_bot_state_writes_on_normal_tick(
    isolated_env: tuple[Path, _FakeMT5],
) -> None:
    tmp_path, fake_mt5 = isolated_env
    bot_path = tmp_path / "bot_state.json"
    seed = {"trading_enabled": False, "MACRO_MODEL": "gemini-helium", "SWARM_MODEL": "gemini-helium"}
    bot_path.write_text(json.dumps(seed, indent=2), encoding="utf-8")
    before_bytes = bot_path.read_bytes()

    now_ts = int(time.time())
    fake_mt5.deals = [
        SimpleNamespace(
            ticket=1001,
            position_id=501,
            symbol="EURUSD.sd",
            entry=fake_mt5.DEAL_ENTRY_OUT,
            type=fake_mt5.DEAL_TYPE_SELL,
            price=1.08850,
            volume=0.10,
            profit=25.0,
            swap=0.0,
            commission=-0.70,
            magic=7700001,
            time=now_ts,
            reason=fake_mt5.DEAL_REASON_TP,
            comment="tp hit",
        )
    ]

    watcher.run_watcher_tick()

    # bot_state.json MUST NOT be touched on normal watcher ticks
    assert bot_path.read_bytes() == before_bytes
    # watcher_state.json holds the volatile cursor
    ws = json.loads((tmp_path / "watcher_state.json").read_text(encoding="utf-8"))
    assert ws["last_processed_deal_ticket"] == 1001


def test_two_tier_circuit_breaker_scratch_neutral_and_atomic_kill_switch(
    isolated_env: tuple[Path, _FakeMT5],
) -> None:
    tmp_path, fake_mt5 = isolated_env
    bot_path = tmp_path / "bot_state.json"
    bot_path.write_text(
        json.dumps(
            {
                "trading_enabled": True,
                "kill_switch": False,
                "MACRO_MODEL": "gemini-helium",
                "SWARM_MODEL": "gemini-4-neon",
                "max_consecutive_losses": 3,
                "max_daily_losses": 5,
                "max_daily_loss_pct": 10.0,
                "auto_swarm_risk_pct": 2.0,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    # Seed cursor so deals > 100 are processed
    watcher.save_watcher_state({**watcher.default_watcher_state(), "last_processed_deal_ticket": 100})

    now_ts = int(time.time())
    # 1R on $1000 @ 2% = $20 -> SCRATCH band is [-$4.00, +$5.00]
    def _mk_deal(ticket: int, sym: str, profit: float, reason: int = 4) -> Any:
        return SimpleNamespace(
            ticket=ticket,
            position_id=ticket + 5000,
            symbol=sym,
            entry=fake_mt5.DEAL_ENTRY_OUT,
            type=fake_mt5.DEAL_TYPE_SELL,
            price=0.85100 if "GBP" in sym else 1.08500,
            volume=0.10,
            profit=profit,
            swap=0.0,
            commission=-0.70,
            magic=7700100 + ticket,
            time=now_ts,
            reason=reason,
            comment="",
        )

    # Tier 1: EURGBP has LOSS, LOSS, SCRATCH (+$1.00 neutral), LOSS -> 3 consec losses pauses EURGBP ONLY
    fake_mt5.deals = [
        _mk_deal(101, "EURGBP.sd", -15.0),
        _mk_deal(102, "EURGBP.sd", -15.0),
        _mk_deal(103, "EURGBP.sd", 1.0),  # SCRATCH (net = +0.30, neutral!)
        _mk_deal(104, "EURGBP.sd", -15.0),
    ]
    watcher.monitor_closed_deals_and_circuit_breaker()

    eg_paused, _ = watcher.is_symbol_cb_paused("EURGBP")
    eu_paused, _ = watcher.is_symbol_cb_paused("EURUSD")
    assert eg_paused is True
    assert eu_paused is False
    # Global kill switch NOT tripped yet (3 < 5 losses, -$46.80 > -$100 cap)
    assert risk_manager.load_bot_state()["kill_switch"] is False

    # Tier 2: Add 2 more losses -> 5 total daily losses trips global kill switch atomically
    fake_mt5.deals.extend(
        [
            _mk_deal(105, "EURUSD.sd", -20.0),
            _mk_deal(106, "EURUSD.sd", -20.0),
        ]
    )
    watcher.monitor_closed_deals_and_circuit_breaker()

    st_after = risk_manager.load_bot_state()
    assert st_after["kill_switch"] is True
    assert st_after["trading_enabled"] is False
    # Concurrent dashboard model settings preserved untouched!
    assert st_after["MACRO_MODEL"] == "gemini-helium"
    assert st_after["SWARM_MODEL"] == "gemini-4-neon"


# ---------------------------------------------------------------------------
# 3. Option A Manual Auto-Armor, Fill Variance & Trap Gating
# ---------------------------------------------------------------------------


def test_option_a_manual_auto_armor_preserves_manual_sl_and_injects_fx_sl(
    isolated_env: tuple[Path, _FakeMT5],
) -> None:
    _, fake_mt5 = isolated_env
    fake_mt5.positions = [
        # Manual position WITH SL > 0 -> MUST remain untouched
        SimpleNamespace(
            ticket=701,
            symbol="EURUSD.sd",
            type=fake_mt5.POSITION_TYPE_BUY,
            volume=0.10,
            price_open=1.08500,
            price_current=1.08520,
            sl=1.08200,
            tp=1.09100,
            profit=2.0,
            magic=0,
            comment="",
        ),
        # Manual position WITHOUT SL (sl == 0) -> MUST receive exact 5-digit FX SL + 1.8R TP
        SimpleNamespace(
            ticket=702,
            symbol="EURUSD.sd",
            type=fake_mt5.POSITION_TYPE_BUY,
            volume=0.10,
            price_open=1.08500,
            price_current=1.08500,
            sl=0.0,
            tp=0.0,
            profit=0.0,
            magic=0,
            comment="",
        ),
    ]

    watcher.audit_and_armor_manual_mt5_positions()

    sltp_reqs = [r for r in fake_mt5.sent_orders if r.get("action") == fake_mt5.TRADE_ACTION_SLTP]
    assert len(sltp_reqs) == 1
    assert sltp_reqs[0]["position"] == 702
    assert 0.0 < sltp_reqs[0]["sl"] < 1.08500
    assert sltp_reqs[0]["tp"] > 1.08500
    # Verify Ticket 701 was NEVER modified
    assert all(r.get("position") != 701 for r in sltp_reqs)


def test_closed_deal_fill_variance_journaling_into_bookkeeper(
    isolated_env: tuple[Path, _FakeMT5],
) -> None:
    tmp_path, fake_mt5 = isolated_env
    watcher.save_watcher_state({**watcher.default_watcher_state(), "last_processed_deal_ticket": 200})

    now_ts = int(time.time())
    fake_mt5.deals = [
        SimpleNamespace(
            ticket=201,
            position_id=888,
            symbol="EURUSD.sd",
            entry=fake_mt5.DEAL_ENTRY_IN,
            type=fake_mt5.DEAL_TYPE_BUY,
            price=1.08515,
            price_order=1.08512,
            volume=0.10,
            profit=0.0,
            swap=0.0,
            commission=-0.35,
            magic=7700888,
            time=now_ts - 600,
            reason=0,
            comment="",
        ),
        SimpleNamespace(
            ticket=202,
            position_id=888,
            symbol="EURUSD.sd",
            entry=fake_mt5.DEAL_ENTRY_OUT,
            type=fake_mt5.DEAL_TYPE_SELL,
            price=1.08905,
            volume=0.10,
            profit=39.00,
            swap=-0.20,
            commission=-0.70,
            magic=7700888,
            time=now_ts,
            reason=fake_mt5.DEAL_REASON_TP,
            comment="tp hit",
        ),
    ]

    watcher.monitor_closed_deals_and_circuit_breaker()

    with open(tmp_path / "swarm_ledger.csv", "r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    assert rows[0]["Symbol"] == "EURUSD.sd"
    assert rows[0]["Entry"] == "1.08512"
    assert rows[0]["Actual_Fill_Price"] == "1.08905"
    assert rows[0]["Slippage_Pts"] == "3.00"
    assert rows[0]["Spread_Comm_Drag_USD"] == "0.90"
    assert rows[0]["Exit_Reason"] == "TP"


def test_trading_enabled_false_blocks_dispatch_and_metric_normalization_and_calendar_ccy(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path, _ = isolated_env

    # Metric normalization: both canonical SYMBOL_M15_CANDLE and legacy EURUSD_M15_CANDLE
    t_canon = watcher.normalize_trap_condition_metrics(
        {"execution_conditions": [{"metric": "SYMBOL_M15_CANDLE", "operator": "CLOSES_ABOVE_ZONE", "target_value": 1.08500}]},
        "EURUSD",
    )
    assert t_canon["execution_conditions"][0]["metric"] == "EURUSD_M15_CANDLE"

    # Calendar currencies: GBP High news blocks EURGBP, NOT EURUSD
    now_iso = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=15)).isoformat()
    (tmp_path / "ff_calendar_cache.json").write_text(
        json.dumps([{"country": "GBP", "impact": "High", "title": "BoE Rate Decision", "date": now_iso}]),
        encoding="utf-8",
    )
    eg_blk, _ = watcher.is_in_tier1_no_trade_zone(("EUR", "GBP"))
    eu_blk, _ = watcher.is_in_tier1_no_trade_zone(("EUR", "USD"))
    assert eg_blk is True
    assert eu_blk is False

    # trading_enabled: false blocks trap dispatch even when conditions are met
    (tmp_path / "bot_state.json").write_text(json.dumps({"trading_enabled": False}), encoding="utf-8")
    (tmp_path / "auto_traps.json").write_text(
        json.dumps(
            [
                {
                    "symbol": "EURUSD.sd",
                    "scenario_name": "EU_Long",
                    "order_type": "BUY_LIMIT",
                    "entry_price": 1.08500,
                    "stop_loss": 1.08200,
                    "chosen_tp": 1.09100,
                    "lot_size": 0.10,
                    "magic": 7700999,
                    "created_at": time.time(),
                    "execution_conditions": [],
                }
            ]
        ),
        encoding="utf-8",
    )
    dispatched: list[Any] = []
    monkeypatch.setattr(watcher, "are_all_conditions_met", lambda *a, **kw: True)
    monkeypatch.setattr(watcher, "check_trap_invalidation", lambda *a, **kw: (False, ""))
    monkeypatch.setattr(watcher, "dispatch_scenario_order", lambda **kw: (dispatched.append(kw) or True, "OK"))

    watcher.process_trap_file(str(tmp_path / "auto_traps.json"), "AUTO_SWARM")
    assert dispatched == []


# ---------------------------------------------------------------------------
# 4. Cloud Brain URL Guard, Staggered Cron, desk_verdict & Model Forwarding
# ---------------------------------------------------------------------------


def test_cloud_brain_url_blocks_legacy_gold_and_handles_unset_nonfatally(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http_called: list[str] = []
    monkeypatch.setattr(ae, "requests", SimpleNamespace(post=lambda *a, **kw: http_called.append("CALLED")))

    monkeypatch.setenv("NEXUS_BRAIN_URL", "https://mt5-sniper-brain-456794560741.me-central1.run.app/analyze_market")
    url, status = ae.get_cloud_brain_url()
    assert url == "" and status == "FORBIDDEN_LEGACY_URL"
    assert ae.call_cloud_brain("TEST", "EURUSD.sd", "telem", 1.08500) == {}
    assert http_called == []

    monkeypatch.delenv("NEXUS_BRAIN_URL", raising=False)
    monkeypatch.delenv("CLOUD_BRAIN_URL", raising=False)
    url2, status2 = ae.get_cloud_brain_url()
    assert url2 == "" and status2 == "UNSET_URL"
    # Non-fatal skip without crashing
    ae.run_swarm_analysis("2H_SCHEDULED_SYNC", dry_run=False, symbol="EURUSD.sd")
    assert http_called == []


def test_staggered_cron_registration_and_per_symbol_dedup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs: list[dict[str, Any]] = []

    class _FakeSched:
        def add_job(self, func: Any, trigger: str, **kwargs: Any) -> None:
            jobs.append({"func": func, "trigger": trigger, **kwargs})

    monkeypatch.delenv("SWARM_CRON_HOURS_GST", raising=False)
    reg = ae.register_swarm_cron_jobs(_FakeSched(), state={})
    assert reg == [("EURUSD", 5), ("EURGBP", 7)]
    assert jobs[0]["day_of_week"] == "mon-fri"
    assert jobs[0]["hour"] == "11,16"
    assert jobs[0]["minute"] == 5 and jobs[0]["timezone"] == ae.GST_TZ
    assert jobs[1]["hour"] == "11,16"
    assert jobs[1]["minute"] == 7 and jobs[1]["timezone"] == ae.GST_TZ
    assert ae.get_debate_dedup_filepath("EURUSD") == "last_swarm_debate_ts_EURUSD.txt"
    assert ae.get_debate_dedup_filepath("EURGBP") == "last_swarm_debate_ts_EURGBP.txt"

    # Default SWARM_THINKING_LEVEL is LOW; HIGH_CONVICTION_MODEL stays gemini-4-neon
    m_def, lvl_def = ae.get_swarm_model_config("SESSION_SCHEDULED_SYNC_EURUSD", state={})
    assert m_def == "gemini-helium"
    assert lvl_def == "LOW"
    m_hc, _ = ae.get_swarm_model_config("MANUAL_HIGH_CONVICTION", state={})
    assert m_hc == "gemini-4-neon"

    # Configurable SWARM_CRON_HOURS_GST: list, CSV, env, and safe fallback on invalid inputs
    assert ae.get_swarm_cron_hours_gst({"SWARM_CRON_HOURS_GST": [19, 11, 15]}) == (11, 15, 19)
    assert ae.get_swarm_cron_hours_gst({"SWARM_CRON_HOURS_GST": "11,15,19"}) == (11, 15, 19)
    monkeypatch.setenv("SWARM_CRON_HOURS_GST", "10,16,20")
    assert ae.get_swarm_cron_hours_gst({}) == (10, 16, 20)
    monkeypatch.delenv("SWARM_CRON_HOURS_GST", raising=False)
    for bad in ([25], [-1], [True], "abc", "", 11):
        assert ae.get_swarm_cron_hours_gst({"SWARM_CRON_HOURS_GST": bad}) == (11, 16)

    jobs_3x: list[dict[str, Any]] = []

    class _FakeSched3x:
        def add_job(self, func: Any, trigger: str, **kwargs: Any) -> None:
            jobs_3x.append({"func": func, "trigger": trigger, **kwargs})

    ae.register_swarm_cron_jobs(_FakeSched3x(), state={"SWARM_CRON_HOURS_GST": [11, 15, 19]})
    assert jobs_3x[0]["hour"] == "11,15,19"
    assert jobs_3x[1]["hour"] == "11,15,19"


def test_pre_dispatch_cost_gate_skips_scheduled_compressed_spread_but_allows_manual_cloud_sync(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path, _ = isolated_env
    monkeypatch.setenv("NEXUS_BRAIN_URL", "https://nexus-trade-brain.me-central1.run.app/analyze_market")
    monkeypatch.setenv("WEBHOOK_SECRET_TOKEN", "test-secret")
    monkeypatch.setattr(ae, "is_weekend_or_pre_monday_8am_gst", lambda: (False, "OK"))
    monkeypatch.setattr(ae, "is_circuit_breaker_locked", lambda *a, **kw: (False, "OK"))
    monkeypatch.setattr(ae, "is_77_entry_blackout", lambda _cfg: (False, "OK"))
    monkeypatch.setattr(ae, "get_intraday_poc_and_vwap", lambda _sym: (1.08500, 1.08510))
    # EURUSD spread is 0.00012; tiny ATR 0.00040 -> spread/ATR = 0.30 > 0.22
    monkeypatch.setattr(ae, "get_m15_atr", lambda _sym, _p=14: 0.00040)
    monkeypatch.setattr(
        ae,
        "assemble_macro_context_for_symbol",
        lambda *a, **kw: ("MACRO", {"global_spine": {"summary": "S"}, "lens_keys": [], "lenses": {}}),
    )
    monkeypatch.setattr(ae, "build_headless_telemetry", lambda *a, **kw: "TELEM")

    http_calls: list[str] = []
    monkeypatch.setattr(
        ae,
        "call_cloud_swarm_with_retry",
        lambda trig, sym, *a, **kw: (http_calls.append(trig) or {}),
    )

    # Scheduled run skips Cloud Brain HTTP dispatch cleanly
    ae.run_swarm_analysis("SESSION_SCHEDULED_SYNC_EURUSD", dry_run=False, symbol="EURUSD.sd")
    assert http_calls == []

    # Manual /cloud_sync bypasses spread/ATR pre-dispatch cost gate and runs immediately
    ae.run_swarm_analysis("TELEGRAM_MANUAL_SWARM", dry_run=False, symbol="EURUSD.sd")
    assert http_calls == ["TELEGRAM_MANUAL_SWARM"]

    # Bank holiday / blackout skips scheduled run with zero HTTP calls
    http_calls.clear()
    monkeypatch.setattr(ae, "get_m15_atr", lambda _sym, _p=14: 0.00150)
    monkeypatch.setattr(ae, "is_77_entry_blackout", lambda _cfg: (True, "USD Bank Holiday"))
    ae.run_swarm_analysis("SESSION_SCHEDULED_SYNC_EURUSD", dry_run=False, symbol="EURUSD.sd")
    assert http_calls == []

    # Circuit breaker pause skips scheduled run with zero HTTP calls
    monkeypatch.setattr(ae, "is_77_entry_blackout", lambda _cfg: (False, "OK"))
    monkeypatch.setattr(ae, "is_circuit_breaker_locked", lambda *a, **kw: (True, "EURUSD paused"))
    ae.run_swarm_analysis("SESSION_SCHEDULED_SYNC_EURUSD", dry_run=False, symbol="EURUSD.sd")
    assert http_calls == []


def test_desk_verdict_fail_closed_and_thoughts_token_logging(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert ae.evaluate_desk_verdict({"desk_verdict": "READY"}) == (True, "READY")
    assert ae.evaluate_desk_verdict({"desk_verdict": "SKIP"})[0] is False
    assert ae.evaluate_desk_verdict({"desk_verdict": "BLOCKED"})[0] is False
    assert ae.evaluate_desk_verdict({"desk_verdict": "WAIT"})[0] is False
    assert ae.evaluate_desk_verdict({"desk_verdict": "MAYBE"})[0] is False
    # Backward-compat when omitted until Phase 3
    assert ae.evaluate_desk_verdict({"playbook": {}}) == (True, "OMITTED_COMPAT")

    monkeypatch.setenv("NEXUS_BRAIN_URL", "https://nexus-trade-brain.me-central1.run.app/analyze_market")
    monkeypatch.setenv("WEBHOOK_SECRET_TOKEN", "test-secret")
    captured: list[dict[str, Any]] = []
    logged: list[str] = []

    def _fake_post(url: str, json: dict[str, Any], headers: dict[str, str], timeout: int) -> Any:
        captured.append({"url": url, "body": json, "timeout": timeout})
        return SimpleNamespace(
            status_code=200,
            text="{}",
            json=lambda: {
                "desk_verdict": "READY",
                "usageMetadata": {"thoughtsTokenCount": 144},
                "playbook": {"scenarios": {}},
            },
        )

    monkeypatch.setattr(ae, "requests", SimpleNamespace(post=_fake_post))
    monkeypatch.setattr(ae, "log_info", lambda msg: logged.append(str(msg)))

    resp = ae.call_cloud_brain(
        "MANUAL_HIGH_CONVICTION",
        "EURUSD.sd",
        "telemetry",
        1.08500,
        global_spine="SPINE",
        regional_lens="EU_LENS",
        state={
            "SWARM_MODEL": "gemini-helium",
            "HIGH_CONVICTION_MODEL": "gemini-4-neon",
            "SWARM_THINKING_LEVEL": "MEDIUM",
        },
    )
    assert resp["desk_verdict"] == "READY"
    assert captured[0]["timeout"] >= 60
    assert captured[0]["body"]["model_name"] == "gemini-4-neon"
    assert captured[0]["body"]["thinking_level"] == "MEDIUM"
    assert captured[0]["body"]["global_spine"] == "SPINE"
    assert captured[0]["body"]["regional_lens"] == "EU_LENS"
    assert any("thoughtsTokenCount=144" in line for line in logged)


# ---------------------------------------------------------------------------
# 5. Universal Currency Bucket & 6.0% Portfolio Open Risk Cap
# ---------------------------------------------------------------------------


def test_universal_currency_bucket_blocks_correlated_long_eur(
    isolated_env: tuple[Path, _FakeMT5],
) -> None:
    _, fake_mt5 = isolated_env
    # Existing open Manual Magic 0 Long EURUSD (+EUR, -USD)
    open_pos = [
        SimpleNamespace(
            ticket=901,
            symbol="EURUSD.sd",
            type=fake_mt5.POSITION_TYPE_BUY,
            volume=0.10,
            price_open=1.08500,
            sl=1.08200,
            magic=0,
        )
    ]

    # Candidate Long EURGBP (+EUR, -GBP) -> collides on +EUR (max_same_direction_per_currency=1)
    ok_long_eg, rsn = ae.check_universal_currency_bucket(
        "EURGBP.sd",
        is_buy=True,
        open_positions=open_pos,
        armed_traps=[],
    )
    assert ok_long_eg is False
    assert "CURRENCY_BUCKET_CAP" in rsn and "EUR" in rsn

    # Candidate Short EURGBP (-EUR, +GBP) -> opposite EUR leg, allowed!
    ok_short_eg, _ = ae.check_universal_currency_bucket(
        "EURGBP.sd",
        is_buy=False,
        open_positions=open_pos,
        armed_traps=[],
    )
    assert ok_short_eg is True

    # Armed pending trap Long EURUSD also counts toward +EUR cap
    ok_from_trap, _ = ae.check_universal_currency_bucket(
        "EURGBP.sd",
        is_buy=True,
        open_positions=[],
        armed_traps=[{"symbol": "EURUSD.sd", "order_type": "BUY_LIMIT"}],
    )
    assert ok_from_trap is False


def test_portfolio_open_risk_cap_and_unprotected_manual_magic_0_block(
    isolated_env: tuple[Path, _FakeMT5],
) -> None:
    _, fake_mt5 = isolated_env
    # Safe equity $1000 -> 6.0% cap = $60.00
    # Existing EURUSD Long 0.10 lot, entry 1.08500, SL 1.08000 (50 pips * $1/pip = $50 risk)
    open_pos = [
        SimpleNamespace(
            ticket=910,
            symbol="EURUSD.sd",
            type=fake_mt5.POSITION_TYPE_BUY,
            volume=0.10,
            price_open=1.08500,
            sl=1.08000,
            magic=7700910,
        )
    ]

    # Adding $15 risk -> $65 > $60 cap -> BLOCKED
    ok_over, rsn_over = ae.check_portfolio_open_risk_cap(
        "EURGBP.sd",
        candidate_risk_usd=15.0,
        open_positions=open_pos,
        safe_equity_usd=1000.0,
    )
    assert ok_over is False
    assert "PORTFOLIO_OPEN_RISK_CAP" in rsn_over

    # Adding $8 risk -> $58 <= $60 cap -> ALLOWED
    ok_under, _ = ae.check_portfolio_open_risk_cap(
        "EURGBP.sd",
        candidate_risk_usd=8.0,
        open_positions=open_pos,
        safe_equity_usd=1000.0,
    )
    assert ok_under is True

    # Unprotected Magic == 0 manual position (SL == 0) MUST fail closed conservatively
    unprotected_manual = [
        SimpleNamespace(
            ticket=911,
            symbol="EURUSD.sd",
            type=fake_mt5.POSITION_TYPE_BUY,
            volume=0.10,
            price_open=1.08500,
            sl=0.0,
            magic=0,
        )
    ]
    ok_unprot, rsn_unprot = ae.check_portfolio_open_risk_cap(
        "EURGBP.sd",
        candidate_risk_usd=5.0,
        open_positions=unprotected_manual,
        safe_equity_usd=1000.0,
    )
    assert ok_unprot is False
    assert "UNPROTECTED_MANUAL_POSITION_OPEN" in rsn_unprot
