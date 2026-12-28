"""Offline tests for Pass 2D: local_node/server.py and local_node/dashboard_ui.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from local_node import dashboard_ui, risk_manager, server


REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_NODE_DIR = REPO_ROOT / "local_node"
CONFIG_PATH = REPO_ROOT / "config" / "instruments.json"

CUSTOM_WEBHOOK_TOKEN = "Nexus!Custom-NonHex_Token#2026"
CUSTOM_DASH_PASS = "DeskPass@FX-Live!99"


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NEXUS_INSTRUMENTS_PATH", str(CONFIG_PATH))
    monkeypatch.setenv("WEBHOOK_SECRET_TOKEN", CUSTOM_WEBHOOK_TOKEN)
    monkeypatch.setenv("DASHBOARD_PASSPHRASE", CUSTOM_DASH_PASS)
    monkeypatch.delenv("SECRET_TOKEN", raising=False)
    monkeypatch.delenv("NEXUS_BRAIN_URL", raising=False)
    monkeypatch.delenv("CLOUD_BRAIN_URL", raising=False)

    risk_manager._REGISTRY_CACHE = None
    server.refresh_valid_tokens()
    monkeypatch.setattr(server, "mt5", None)
    monkeypatch.setattr(server, "send_telegram_alert", lambda msg: None)
    return tmp_path


class _FakeMT5:
    POSITION_TYPE_BUY = 0
    POSITION_TYPE_SELL = 1
    TRADE_ACTION_SLTP = 6
    TRADE_ACTION_DEAL = 1
    TRADE_RETCODE_DONE = 10009
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TIME_GTC = 0
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2

    def __init__(self, positions=None, data_path: str = ""):
        self._positions = list(positions or [])
        self.sent_orders: list[dict] = []
        self._data_path = data_path

    def initialize(self, path: str = "") -> bool:
        return True

    def terminal_info(self):
        return SimpleNamespace(data_path=self._data_path) if self._data_path else None

    def account_info(self):
        return SimpleNamespace(balance=10000.0, equity=10000.0, margin_free=9500.0)

    def symbol_select(self, sym: str, enable: bool = True) -> bool:
        return True

    def symbol_info(self, sym: str):
        if "EURGBP" in sym:
            return SimpleNamespace(
                digits=5,
                point=0.00001,
                bid=0.85500,
                ask=0.85512,
                trade_tick_size=0.00001,
                trade_tick_value=1.27814,
                trade_tick_value_loss=1.27962,
                trade_contract_size=100000.0,
                trade_stops_level=0,
                trade_freeze_level=0,
                filling_mode=2,
                volume_min=0.01,
                volume_step=0.01,
                volume_max=50.0,
                currency_base="EUR",
                currency_profit="GBP",
                currency_margin="EUR",
            )
        return SimpleNamespace(
            digits=5,
            point=0.00001,
            bid=1.08500,
            ask=1.08510,
            trade_tick_size=0.00001,
            trade_tick_value=1.0,
            trade_tick_value_loss=1.0,
            trade_contract_size=100000.0,
            trade_stops_level=0,
            trade_freeze_level=0,
            filling_mode=2,
            volume_min=0.01,
            volume_step=0.01,
            volume_max=50.0,
            currency_base="EUR",
            currency_profit="USD",
            currency_margin="EUR",
        )

    def positions_get(self, ticket: int | None = None):
        if ticket is not None:
            return [p for p in self._positions if int(p.ticket) == int(ticket)]
        return list(self._positions)

    def order_send(self, req: dict):
        self.sent_orders.append(dict(req))
        return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE)

    def history_deals_get(self, *args, **kwargs):
        return []


def test_flat_02_live_subprocess_imports(tmp_path: Path):
    """Both server.py and dashboard_ui.py import cleanly in flattened 02-Live\\ layout."""
    live_dir = tmp_path / "02-Live"
    live_dir.mkdir()
    (live_dir / "config").mkdir()
    shutil.copy2(CONFIG_PATH, live_dir / "config" / "instruments.json")

    for py_name in (
        "logger.py",
        "instrument_registry.py",
        "risk_manager.py",
        "bookkeeper.py",
        "outbound_broadcaster.py",
        "execution.py",
        "dashboard_ui.py",
        "server.py",
    ):
        shutil.copy2(LOCAL_NODE_DIR / py_name, live_dir / py_name)

    env = dict(os.environ)
    env["PYTHONPATH"] = str(live_dir)
    env["WEBHOOK_SECRET_TOKEN"] = CUSTOM_WEBHOOK_TOKEN
    code = (
        "import dashboard_ui, server; "
        "assert server.VERSION_TAG == 'nexus-v1'; "
        "assert hasattr(dashboard_ui, 'render_full_dashboard_html'); "
        "print('FLAT_IMPORT_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(live_dir),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    assert "FLAT_IMPORT_OK" in proc.stdout


def test_auth_fail_closed_and_custom_non_hex_tokens(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    client = TestClient(server.app)

    # Missing or wrong token -> 401
    assert client.get("/api/live_state").status_code == 401
    assert client.get("/api/live_state?token=wrong-token").status_code == 401
    assert client.get("/").status_code == 401

    # Redacted placeholder in env -> stripped -> fail closed 401
    monkeypatch.setenv("WEBHOOK_SECRET_TOKEN", "<REDACTED_WEBHOOK_TOKEN>")
    monkeypatch.setenv("DASHBOARD_PASSPHRASE", "   <REDACTED_PASS>  ")
    server.refresh_valid_tokens()
    assert server.VALID_TOKENS == set()
    assert client.get("/api/live_state?token=<REDACTED_WEBHOOK_TOKEN>").status_code == 401

    # Restore custom non-hex tokens -> 200 on both tokens
    monkeypatch.setenv("WEBHOOK_SECRET_TOKEN", f"  {CUSTOM_WEBHOOK_TOKEN}  ")
    monkeypatch.setenv("DASHBOARD_PASSPHRASE", CUSTOM_DASH_PASS)
    server.refresh_valid_tokens()
    r1 = client.get("/api/live_state", params={"token": CUSTOM_WEBHOOK_TOKEN})
    assert r1.status_code == 200
    r2 = client.get("/api/live_state", headers={"X-Nexus-Token": CUSTOM_DASH_PASS})
    assert r2.status_code == 200


def test_receiver_routes_removed(isolated_env: Path):
    client = TestClient(server.app)
    r1 = client.post("/api/replicate_traps", json={"secret_token": CUSTOM_WEBHOOK_TOKEN})
    r2 = client.post("/api/copy_deal", json={"secret_token": CUSTOM_WEBHOOK_TOKEN})
    assert r1.status_code in (404, 405)
    assert r2.status_code in (404, 405)


def test_update_settings_strict_bools_models_thinking_and_atomic_kill_switch(isolated_env: Path):
    # Pre-seed bot_state.json with a concurrent watcher kill_switch trip
    bot_state_path = isolated_env / "bot_state.json"
    bot_state_path.write_text(
        json.dumps({"kill_switch": True, "risk_pct": 1.5}, indent=2) + "\n",
        encoding="utf-8",
    )

    client = TestClient(server.app)

    # Reject invalid thinking level
    bad_think = client.post(
        "/api/update_settings",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"SWARM_THINKING_LEVEL": "ULTRA"},
    )
    assert bad_think.status_code == 400

    # Reject empty / redacted / control-char model strings
    for bad_model in ("", "   ", "<REDACTED_MODEL>", "gemini-helium\nrm"):
        bad_m = client.post(
            "/api/update_settings",
            headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
            json={"MACRO_MODEL": bad_model},
        )
        assert bad_m.status_code == 400

    # Reject invalid boolean string (never allow bool("maybe") == True)
    bad_bool = client.post(
        "/api/update_settings",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"trading_enabled": "maybe"},
    )
    assert bad_bool.status_code == 400

    # Valid update with explicit string "false" -> False, exact 5 model/thinking keys, preserving kill_switch
    ok_resp = client.post(
        "/api/update_settings",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={
            "trading_enabled": "false",
            "outbound_copy_enabled": "0",
            "MACRO_MODEL": "gemini-helium",
            "SWARM_MODEL": "gemini-2.5-pro",
            "HIGH_CONVICTION_MODEL": "gemini-4-neon",
            "MACRO_THINKING_LEVEL": "high",
            "SWARM_THINKING_LEVEL": "LOW",
        },
    )
    assert ok_resp.status_code == 200
    saved = json.loads(bot_state_path.read_text(encoding="utf-8"))
    assert saved["trading_enabled"] is False
    assert saved["outbound_copy_enabled"] is False
    assert saved["MACRO_MODEL"] == "gemini-helium"
    assert saved["SWARM_MODEL"] == "gemini-2.5-pro"
    assert saved["HIGH_CONVICTION_MODEL"] == "gemini-4-neon"
    assert saved["MACRO_THINKING_LEVEL"] == "HIGH"
    assert saved["SWARM_THINKING_LEVEL"] == "LOW"
    # Concurrent kill_switch from watcher.py MUST be preserved!
    assert saved["kill_switch"] is True


def test_deploy_playbook_symbol_validation_sizing_gate_and_5_digit_arming(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    client = TestClient(server.app)
    valid_playbook = json.dumps(
        {
            "confidence_score": 82,
            "scenarios": {
                "scenario_a": {
                    "name": "EURUSD_Trend_Pullback",
                    "order_type": "BUY_LIMIT",
                    "entry_price": 1.08450,
                    "stop_loss": 1.08250,
                    "take_profit_1": 1.08900,
                    "take_profit_2": 1.09200,
                    "execution_conditions": [
                        {
                            "metric": "SYMBOL_M15_CANDLE",
                            "operator": "WICK_REJECTION_AT_ZONE",
                            "target_value": 1.08450,
                        }
                    ],
                }
            },
        }
    )

    # 1. Missing symbol -> 400
    r_missing = client.post(
        "/deploy_playbook",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"playbook_json": valid_playbook},
    )
    assert r_missing.status_code == 400

    # 2. Disabled USDJPY -> 400
    r_usdjpy = client.post(
        "/deploy_playbook",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"symbol": "USDJPY", "playbook_json": valid_playbook},
    )
    assert r_usdjpy.status_code == 400

    # 3. CONVERSION_CROSS GBPUSD -> 400
    r_gbpusd = client.post(
        "/deploy_playbook",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"symbol": "GBPUSD", "playbook_json": valid_playbook},
    )
    assert r_gbpusd.status_code == 400

    # 4. Sizing rejected (accepted=False) -> fail closed 400
    monkeypatch.setattr(server, "adjust_entry_for_spread", lambda sym, entry, ot: (entry, 0.0))
    monkeypatch.setattr(server, "get_last_closed_m15_bar_ts", lambda sym: 1700000000)
    monkeypatch.setattr(
        server,
        "calculate_dynamic_position_size",
        lambda **kwargs: {
            "accepted": False,
            "lot_size": 0.0,
            "buffered_sl": 1.08240,
            "effective_risk_pct": 2.0,
            "pad_price": 0.00010,
            "spread_to_atr_ratio": 0.30,
            "reject_reason": "SPREAD_COMPRESSED",
        },
    )
    r_rej = client.post(
        "/deploy_playbook",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"symbol": "eu", "playbook_json": valid_playbook},
    )
    assert r_rej.status_code == 400
    assert "SPREAD_COMPRESSED" in r_rej.json()["error"]

    # 5. Sizing accepted -> arms 5-digit EURUSD.sd trap cleanly via alias 'eu'
    monkeypatch.setattr(
        server,
        "calculate_dynamic_position_size",
        lambda **kwargs: {
            "accepted": True,
            "lot_size": 0.45,
            "buffered_sl": 1.08235,
            "effective_risk_pct": 2.0,
            "pad_price": 0.00015,
            "spread_to_atr_ratio": 0.11,
            "reject_reason": "",
        },
    )
    r_ok = client.post(
        "/deploy_playbook",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"symbol": "eu", "playbook_json": valid_playbook},
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["symbol"] == "EURUSD.sd"
    assert body["digits"] == 5
    assert body["armed_count"] == 1
    trap = body["traps"][0]
    assert trap["entry_price"] == 1.0845
    assert trap["stop_loss"] == 1.08235
    assert trap["execution_conditions"][0]["metric"] == "EURUSD_M15_CANDLE"

    # Also verify EURGBP via alias 'eg'
    eg_playbook = json.dumps(
        {
            "confidence_score": 80,
            "scenarios": {
                "scenario_a": {
                    "name": "EURGBP_Reversion",
                    "order_type": "SELL_LIMIT",
                    "entry_price": 0.85650,
                    "stop_loss": 0.85850,
                    "take_profit_1": 0.85200,
                    "take_profit_2": 0.85000,
                }
            },
        }
    )
    monkeypatch.setattr(
        server,
        "calculate_dynamic_position_size",
        lambda **kwargs: {
            "accepted": True,
            "lot_size": 0.35,
            "buffered_sl": 0.85865,
            "effective_risk_pct": 2.0,
            "pad_price": 0.00015,
            "spread_to_atr_ratio": 0.12,
            "reject_reason": "",
        },
    )
    r_eg = client.post(
        "/deploy_playbook",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"symbol": "eg", "playbook_json": eg_playbook},
    )
    assert r_eg.status_code == 200
    assert r_eg.json()["symbol"] == "EURGBP.sd"
    assert r_eg.json()["traps"][0]["stop_loss"] == 0.85865


def test_set_trailing_fx_breakeven_and_symbol_routing(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    pos_eu = SimpleNamespace(
        ticket=101,
        symbol="EURUSD.sd",
        type=_FakeMT5.POSITION_TYPE_BUY,
        volume=0.20,
        price_open=1.08500,
        price_current=1.08700,
        sl=1.08300,
        tp=1.09000,
        profit=40.0,
        magic=7700001,
    )
    pos_eg = SimpleNamespace(
        ticket=102,
        symbol="EURGBP.sd",
        type=_FakeMT5.POSITION_TYPE_SELL,
        volume=0.15,
        price_open=0.85500,
        price_current=0.85300,
        sl=0.85700,
        tp=0.85000,
        profit=38.0,
        magic=7700002,
    )
    fake_mt5 = _FakeMT5(positions=[pos_eu, pos_eg], data_path=str(isolated_env))
    monkeypatch.setattr(server, "mt5", fake_mt5)
    monkeypatch.setattr(server, "initialize_isolated_mt5", lambda: True)

    client = TestClient(server.app)

    # LOCK_BE for alias 'eu' -> exact 5-digit FX offset (0.00010, NOT +$0.25!)
    r_eu = client.post(
        "/api/set_trailing",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"symbol": "eu", "mode": "LOCK_BE"},
    )
    assert r_eu.status_code == 200
    upd_eu = r_eu.json()["updated"]
    assert len(upd_eu) == 1
    assert upd_eu[0]["ticket"] == 101
    assert upd_eu[0]["be_sl"] == 1.0851
    assert upd_eu[0]["be_sl_formatted"] == "1.08510"
    assert abs(upd_eu[0]["be_sl"] - 1.08500) < 0.001  # Never Gold $0.25

    # LOCK_BE for 'eg' -> SELL moves SL below open by spread (0.00012 > 1 pip)
    r_eg = client.post(
        "/api/set_trailing",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"symbol": "eg", "mode": "LOCK_BE"},
    )
    assert r_eg.status_code == 200
    upd_eg = r_eg.json()["updated"]
    assert len(upd_eg) == 1
    assert upd_eg[0]["ticket"] == 102
    assert upd_eg[0]["be_sl"] == 0.85488

    # TRAIL_ATR & CLEAR_TRAIL for 'all'
    r_atr = client.post(
        "/api/set_trailing",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"symbol": "all", "mode": "TRAIL_ATR", "value": 1.25},
    )
    assert r_atr.status_code == 200
    assert sorted(r_atr.json()["updated_tickets"]) == [101, 102]
    ov_file = isolated_env / "MQL5" / "Files" / "trailing_overrides.csv"
    assert ov_file.exists()
    content = ov_file.read_text(encoding="utf-8")
    assert "101,ATR,1.25" in content
    assert "102,ATR,1.25" in content

    r_clr = client.post(
        "/api/set_trailing",
        headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN},
        json={"symbol": "all", "mode": "CLEAR_TRAIL"},
    )
    assert r_clr.status_code == 200
    assert ov_file.read_text(encoding="utf-8").strip() == ""


def test_live_state_multi_symbol_buckets_readonly_watcher_and_zero_secrets(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # Write read-only watcher_state.json with Two-Tier CB state
    ws_path = isolated_env / "watcher_state.json"
    ws_payload = {
        "version": "nexus-v1",
        "symbol_cb": {
            "EURGBP": {
                "date_gst": server.get_now_gst().strftime("%Y-%m-%d"),
                "consecutive_losses": 3,
                "paused": True,
                "pause_reason": "3 consecutive losses on EURGBP",
            }
        },
        "daily_portfolio_cb": {
            "date_gst": server.get_now_gst().strftime("%Y-%m-%d"),
            "daily_losses": 3,
            "daily_realized_pnl_usd": -120.5,
            "tripped": False,
            "trip_reason": "",
        },
    }
    ws_raw = json.dumps(ws_payload, indent=2) + "\n"
    ws_path.write_text(ws_raw, encoding="utf-8")

    # Seed fresh live_positions_cache.json with an unprotected Magic==0 manual position
    cache_payload = {
        "updated_at": 9999999999.0,
        "balance": 10000.0,
        "equity": 10000.0,
        "safe_equity": 9800.0,
        "symbols": {
            "EURUSD.sd": {
                "digits": 5,
                "spot": 1.08515,
                "spread_pips": 1.0,
                "poc": 1.08480,
                "vwap": 1.08495,
                "m15_atr": 0.00120,
            },
            "EURGBP.sd": {
                "digits": 5,
                "spot": 0.85505,
                "spread_pips": 1.2,
                "poc": 0.85490,
                "vwap": 0.85500,
                "m15_atr": 0.00080,
            },
        },
        "positions": [
            {
                "ticket": 555,
                "symbol": "EURUSD.sd",
                "digits": 5,
                "type": "BUY",
                "volume": 0.10,
                "price_open": 1.08500,
                "price_current": 1.08515,
                "sl": 0.0,
                "tp": 0.0,
                "profit": 1.50,
                "magic": 0,
            }
        ],
    }
    (isolated_env / "live_positions_cache.json").write_text(
        json.dumps(cache_payload), encoding="utf-8"
    )
    monkeypatch.setenv("NEXUS_BRAIN_URL", "https://mt5-sniper-brain-xyz.run.app/analyze")

    client = TestClient(server.app)
    resp = client.get("/api/live_state", headers={"X-Nexus-Token": CUSTOM_WEBHOOK_TOKEN})
    assert resp.status_code == 200
    data = resp.json()
    raw_text = resp.text

    # Zero secrets and zero legacy URL leak
    assert CUSTOM_WEBHOOK_TOKEN not in raw_text
    assert CUSTOM_DASH_PASS not in raw_text
    assert "mt5-sniper-brain" not in raw_text
    assert data["cloud_brain"]["status"] == "BLOCKED_LEGACY_URL"

    # Multi-symbol partition & exact 5-digit formatting
    assert set(data["enabled_symbols"]) == {"EURUSD.sd", "EURGBP.sd"}
    assert data["symbols"]["EURUSD.sd"]["spot_formatted"] == "1.08515"
    assert data["symbols"]["EURGBP.sd"]["cb_paused"] is True
    assert data["symbols"]["EURUSD.sd"]["cb_paused"] is False

    # Currency Bucket & unprotected Magic==0 flagging
    pr = data["portfolio_risk"]
    assert pr["currency_buckets"]["EUR"]["long"] == 1
    assert pr["currency_buckets"]["USD"]["short"] == 1
    assert pr["max_portfolio_open_risk_pct"] == 6.0
    assert pr["has_unprotected_manual"] is True
    assert pr["unprotected_manual_positions"][0]["ticket"] == 555

    # watcher_state.json MUST remain strictly untouched
    assert ws_path.read_text(encoding="utf-8") == ws_raw


def test_dashboard_html_nexus_branding_controls_and_hygiene(isolated_env: Path):
    client = TestClient(server.app)
    resp = client.get(f"/?token={CUSTOM_DASH_PASS}")
    assert resp.status_code == 200
    html_text = resp.text

    # Required [NEXUS] UI elements
    for required in (
        "[NEXUS]",
        "MACRO_MODEL",
        "SWARM_MODEL",
        "HIGH_CONVICTION_MODEL",
        "MACRO_THINKING_LEVEL",
        "SWARM_THINKING_LEVEL",
        "trading_enabled",
        "outbound_copy_enabled",
        "playbook_symbol_select",
        "Currency Bucket",
        "Two-Tier Circuit Breaker",
        "EURUSD",
        "EURGBP",
    ):
        assert required in html_text, f"Missing expected dashboard element: {required}"

    # Zero legacy strings and zero raw secret tokens
    for forbidden in (
        "XAUUSD",
        "XAGUSD",
        "^IRX",
        "Sniper",
        "sniper",
        "v10",
        "v11",
        ":8013",
        "RECEIVER",
        CUSTOM_DASH_PASS,
        CUSTOM_WEBHOOK_TOKEN,
    ):
        assert forbidden not in html_text, f"Forbidden string leaked into HTML: {forbidden}"

    # Verify HttpOnly session cookie allows follow-up /api/live_state without raw token
    r_cookie = client.get("/api/live_state")
    assert r_cookie.status_code == 200
