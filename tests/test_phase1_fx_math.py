"""Offline Phase 1B FX math & execution safety tests (`risk_manager.py` + `execution.py`)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
import json
from pathlib import Path
import sys
import types
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_NODE_DIR = REPO_ROOT / "local_node"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(LOCAL_NODE_DIR) not in sys.path:
    sys.path.insert(0, str(LOCAL_NODE_DIR))

from local_node import instrument_registry as ir  # noqa: E402
from local_node import risk_manager as rm  # noqa: E402
from local_node import execution as ex  # noqa: E402
from conftest import MockMT5, MockSymbolInfo, FX_PROFILES, DEFAULT_BAR_SPECS, _build_deterministic_bars  # noqa: E402


@dataclass
class MockAccountInfo:
    balance: float = 5000.0
    equity: float = 5000.0
    margin_free: float = 4500.0


@dataclass
class MockPosition:
    ticket: int
    symbol: str
    magic: int
    type: int
    volume: float
    price_open: float
    price_current: float
    sl: float
    tp: float


@dataclass
class MockOrderResult:
    retcode: int = 10009
    order: int = 90001
    price: float = 0.0
    comment: str = "Done"


@dataclass
class MockIntermarketInfo:
    name: str
    digits: int
    bid: float
    ask: float
    visible: bool = True


class RichMockMT5(MockMT5):
    POSITION_TYPE_BUY = 0
    POSITION_TYPE_SELL = 1
    ORDER_TYPE_BUY_LIMIT = 2
    ORDER_TYPE_SELL_LIMIT = 3
    ORDER_TYPE_BUY_STOP = 4
    ORDER_TYPE_SELL_STOP = 5
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_PENDING = 5
    TRADE_ACTION_SLTP = 6
    TRADE_ACTION_REMOVE = 8
    ORDER_TIME_GTC = 0
    TRADE_RETCODE_DONE = 10009
    TRADE_RETCODE_PLACED = 10008
    TRADE_RETCODE_INVALID_FILL = 10030

    def __init__(
        self,
        profiles: dict[str, MockSymbolInfo],
        bars_by_symbol: dict[str, list[dict]],
        *,
        account: MockAccountInfo | None = None,
        positions: list[MockPosition] | None = None,
        margin_per_lot: float = 200.0,
        intermarket_infos: dict[str, MockIntermarketInfo] | None = None,
    ) -> None:
        super().__init__(profiles, bars_by_symbol)
        self.account = account or MockAccountInfo()
        self.positions = list(positions or [])
        self.margin_per_lot = margin_per_lot
        self.intermarket_infos = dict(intermarket_infos or {})
        self.sent_requests: list[dict] = []
        self.selected_symbols: list[str] = []

    def symbol_select(self, symbol: str, enable: bool = True) -> bool:
        if enable:
            self.selected_symbols.append(symbol)
        if symbol in self.intermarket_infos:
            self.intermarket_infos[symbol].visible = enable
            return True
        return self._resolve(symbol) is not None

    def symbol_info(self, symbol: str):
        if symbol in self.intermarket_infos:
            return self.intermarket_infos[symbol]
        return super().symbol_info(symbol)

    def account_info(self) -> MockAccountInfo:
        return self.account

    def positions_get(self, symbol: str | None = None) -> list[MockPosition]:
        if symbol is None:
            return list(self.positions)
        return [p for p in self.positions if p.symbol == symbol]

    def orders_get(self, symbol: str | None = None) -> list:
        del symbol
        return []

    def order_calc_margin(self, action: int, symbol: str, volume: float, price: float) -> float:
        del action, symbol, price
        return float(volume) * self.margin_per_lot

    def order_send(self, request: dict) -> MockOrderResult:
        self.sent_requests.append(dict(request))
        price = float(request.get("price", 0.0))
        return MockOrderResult(retcode=self.TRADE_RETCODE_DONE, order=90000 + len(self.sent_requests), price=price)


def _make_rich_mt5(**kwargs) -> RichMockMT5:
    profiles = dict(kwargs.pop("profiles", FX_PROFILES))
    bars = kwargs.pop("bars_by_symbol", None)
    if bars is None:
        bars = {
            sym: _build_deterministic_bars(*DEFAULT_BAR_SPECS[sym], profiles[sym].digits)
            for sym in ("EURUSD", "EURGBP", "USDJPY", "GBPUSD")
        }
    return RichMockMT5(profiles, bars, **kwargs)


def _make_flat_range_bars(base: float, rng: float, digits: int, count: int = 20, start_ts: int = 1766700000) -> list[dict]:
    """Build deterministic constant-TR bars so closed-bar ATR == exact `rng`."""
    out: list[dict] = []
    half = rng / 2.0
    for i in range(count):
        out.append(
            {
                "time": start_ts + i * 900,
                "open": round(base, digits),
                "high": round(base + half, digits),
                "low": round(base - half, digits),
                "close": round(base, digits),
                "tick_volume": 200,
            }
        )
    return out


@pytest.fixture
def isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state_file = tmp_path / "bot_state.json"
    monkeypatch.setattr(rm, "BOT_STATE_FILE", str(state_file))
    monkeypatch.setattr(ex, "_INTERMARKET_CACHE", {})
    monkeypatch.setattr(ex, "log_ledger_entry", lambda **kwargs: None)
    monkeypatch.setattr(ex, "send_telegram_alert", lambda text: None)
    return state_file


def test_compat_shims_and_dual_layout_imports() -> None:
    assert rm.ADDITIONAL_SL_BUFFER_USD == 0.0
    assert callable(rm.get_usd_per_dollar_move_per_lot)

    res = rm.SizingResult({"lot_size": 0.45, "buffered_sl": 1.08236})
    lot, b_sl = res
    assert lot == 0.45
    assert b_sl == 1.08236

    # Verify flat import layout (02-Live\) also resolves cleanly in an isolated subprocess
    import subprocess
    res_flat = subprocess.run(
        [sys.executable, "-c", "import risk_manager, execution; assert risk_manager.ADDITIONAL_SL_BUFFER_USD == 0.0; assert execution.VERSION_TAG == 'nexus-v1'"],
        cwd=str(LOCAL_NODE_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_flat.returncode == 0, res_flat.stderr


def test_load_bot_state_reads_config_seed_defaults(isolated_state: Path) -> None:
    state = rm.load_bot_state()
    assert state["version"] == "nexus-v1"
    assert state["node_role"] == "NEXUS_MASTER"
    assert state["trading_enabled"] is False
    assert state["outbound_copy_enabled"] is False
    assert "receiver_sizing_mode" not in state
    assert "replicate_to_receiver" not in state

    # Saved bot_state.json overrides seed defaults cleanly
    isolated_state.write_text(
        json.dumps({"trading_enabled": True, "configured_symbol": "EURUSD.sd"}),
        encoding="utf-8",
    )
    loaded = rm.load_bot_state()
    assert loaded["trading_enabled"] is True
    assert loaded["outbound_copy_enabled"] is False
    assert loaded["configured_symbol"] == "EURUSD.sd"


@pytest.mark.parametrize("bad_sym", ["", "   ", "AUTO", "XAUUSD", "US500"])
def test_resolve_active_symbol_fails_closed(isolated_state: Path, bad_sym: str) -> None:
    with pytest.raises(ir.UnknownInstrumentError):
        rm.resolve_active_symbol(bad_sym)


@pytest.mark.parametrize(
    "symbol,digits,base,atr,spread,entry_raw,ot,expected_pad,expected_adj",
    [
        ("EURUSD.sd", 5, 1.08500, 0.00080, 0.00012, 1.08500, "BUY_LIMIT", 0.00064, 1.08512),
        ("EURGBP.sd", 5, 0.85200, 0.00070, 0.00014, 0.85200, "SELL_LIMIT", 0.00067, 0.85186),
        ("USDJPY.sd", 3, 154.000, 0.090, 0.015, 154.000, "BUY_STOP", 0.077, 154.015),
    ],
)
def test_fx_pads_entry_adjustment_poc_vwap_and_legacy_buffer_ignored(
    isolated_state: Path,
    monkeypatch: pytest.MonkeyPatch,
    symbol: str,
    digits: int,
    base: float,
    atr: float,
    spread: float,
    entry_raw: float,
    ot: str,
    expected_pad: float,
    expected_adj: float,
) -> None:
    canonical = symbol.replace(".sd", "")
    profiles = dict(FX_PROFILES)
    bars = {canonical: _make_flat_range_bars(base, atr, digits)}
    mock = _make_rich_mt5(profiles=profiles, bars_by_symbol=bars)
    monkeypatch.setattr(rm, "mt5", mock)
    monkeypatch.setattr(ex, "mt5", mock)

    # Even if a legacy caller passes non-zero additional_buffer_usd, it must NOT add Gold dollars!
    pad, live_spread, m15_atr = rm.compute_adaptive_sl_pad(symbol, additional_buffer_usd=1.80)
    assert pad == pytest.approx(expected_pad)
    assert live_spread == pytest.approx(spread)
    assert m15_atr == pytest.approx(atr)

    adj_entry, sprd_out = rm.adjust_entry_for_spread(symbol, entry_raw, ot)
    assert adj_entry == pytest.approx(expected_adj)
    assert sprd_out == pytest.approx(spread)

    poc, vwap = rm.get_intraday_poc_and_vwap(symbol)
    assert poc == pytest.approx(base)
    assert vwap == pytest.approx(base)


def test_spread_to_atr_exact_boundary_and_stops_level_zero_floor(
    isolated_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # EURUSD.sd spread = 0.00012; ATR = 0.00012 / 0.22 = 0.00054545... (use exact 5-digit multiple)
    profiles = dict(FX_PROFILES)
    # Set spread=0.00022, ATR=0.00100 -> exact ratio 0.22 PASSES
    profiles["EURUSD"] = replace(FX_PROFILES["EURUSD"], bid=1.08500, ask=1.08522, spread=22)
    bars_exact = {"EURUSD": _make_flat_range_bars(1.08500, 0.00100, 5)}
    mock_exact = _make_rich_mt5(profiles=profiles, bars_by_symbol=bars_exact)
    monkeypatch.setattr(rm, "mt5", mock_exact)
    monkeypatch.setattr(ex, "mt5", mock_exact)

    ok_eq, reason_eq, _sprd_p, ratio_eq = ex.check_spread_and_atr("EURUSD.sd")
    assert ok_eq is True and reason_eq == "OK"
    assert ratio_eq == pytest.approx(0.22)

    # Set spread=0.00023, ATR=0.00100 -> ratio 0.23 > 0.22 FAILS
    profiles["EURUSD"] = replace(FX_PROFILES["EURUSD"], bid=1.08500, ask=1.08523, spread=23)
    mock_over = _make_rich_mt5(profiles=profiles, bars_by_symbol=bars_exact)
    monkeypatch.setattr(rm, "mt5", mock_over)
    monkeypatch.setattr(ex, "mt5", mock_over)

    ok_over, reason_over, _, _ = ex.check_spread_and_atr("EURUSD.sd")
    assert ok_over is False and reason_over == "SPREAD_COMPRESSED"

    # Sizing must also reject SPREAD_COMPRESSED
    rej_comp = rm.calculate_dynamic_position_size("EURUSD.sd", 1.08500, 1.08300, is_buy=True, risk_pct=2.0)
    assert rej_comp["accepted"] is False
    assert rej_comp["lot_size"] == 0.0
    assert rej_comp["reject_reason"] == "SPREAD_COMPRESSED"

    # stops_level==0: valid spread, too-tight raw SL + pad < 1.0x ATR (0.00100) rejected
    profiles["EURUSD"] = replace(FX_PROFILES["EURUSD"], bid=1.08500, ask=1.08512, spread=12)
    mock_tight = _make_rich_mt5(profiles=profiles, bars_by_symbol=bars_exact)
    monkeypatch.setattr(rm, "mt5", mock_tight)
    monkeypatch.setattr(ex, "mt5", mock_tight)

    rej_sl = rm.calculate_dynamic_position_size(
        "EURUSD.sd", 1.08500, 1.08490, is_buy=True, risk_pct=2.0, atr_multiplier=0.0
    )
    assert rej_sl["accepted"] is False
    assert rej_sl["reject_reason"] == "SL_TOO_TIGHT"


def test_dynamic_position_size_decimal_cross_pairs_no_cap_and_spread_flag(
    isolated_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bars = {
        "EURUSD": _make_flat_range_bars(1.08500, 0.00080, 5),
        "EURGBP": _make_flat_range_bars(0.85200, 0.00070, 5),
        "USDJPY": _make_flat_range_bars(154.000, 0.090, 3),
    }
    mock = _make_rich_mt5(
        account=MockAccountInfo(balance=5000.0, equity=5000.0, margin_free=4500.0),
        bars_by_symbol=bars,
    )
    monkeypatch.setattr(rm, "mt5", mock)
    monkeypatch.setattr(ex, "mt5", mock)

    # 2% of $5,000 = $100 target risk
    # Use raw_sl wide enough to hit pre-padded branch (EU: 0.00176 -> pad = 2*0.00012 = 0.00024 -> buffered SL = 1.08300, dist=0.00200)
    eu_inc = rm.calculate_dynamic_position_size(
        "EURUSD.sd", 1.08500, 1.08324, is_buy=True, risk_pct=2.0, include_spread=True
    )
    assert eu_inc["accepted"] is True
    assert eu_inc["buffered_sl"] == pytest.approx(1.08300)
    assert eu_inc["per_lot_risk_usd"] == 219.0
    assert eu_inc["lot_size"] == 0.45
    assert eu_inc["spread_included"] is True

    eu_exc = rm.calculate_dynamic_position_size(
        "EURUSD.sd", 1.08500, 1.08324, is_buy=True, risk_pct=2.0, include_spread=False
    )
    assert eu_exc["accepted"] is True
    assert eu_exc["per_lot_risk_usd"] == 207.0
    assert eu_exc["lot_size"] == 0.48
    assert eu_exc["spread_included"] is False

    # EURGBP.sd (GBP-quoted cross, loss tick val 1.27962): buffered_sl = 0.85000 -> 0.35 lots
    eg = rm.calculate_dynamic_position_size(
        "EURGBP.sd", 0.85200, 0.85028, is_buy=True, risk_pct=2.0, include_spread=True
    )
    assert eg["accepted"] is True
    assert eg["buffered_sl"] == pytest.approx(0.85000)
    assert eg["lot_size"] == 0.35

    # USDJPY.sd (3-digit JPY, loss tick val 0.61772627): buffered_sl = 153.800 -> 0.71 lots
    uj = rm.calculate_dynamic_position_size(
        "USDJPY.sd", 154.000, 153.830, is_buy=True, risk_pct=2.0, include_spread=True
    )
    assert uj["accepted"] is True
    assert uj["buffered_sl"] == pytest.approx(153.800)
    assert uj["lot_size"] == 0.71

    # Small account ($100 balance, 2% = $2 risk) with tight SL must NOT hit legacy 0.20 lot cap;
    # and tiny target risk ($1.00) must hard-reject MIN_LOT_RISK_EXCEEDS_CAP.
    mock.account = MockAccountInfo(balance=50.0, equity=50.0, margin_free=45.0)
    rej = rm.calculate_dynamic_position_size("EURUSD.sd", 1.08500, 1.08324, is_buy=True, risk_pct=2.0)
    assert rej["accepted"] is False
    assert rej["lot_size"] == 0.0
    assert rej["reject_reason"] == "MIN_LOT_RISK_EXCEEDS_CAP"

    # volume_max clamping: 50.0 for EURUSD/EURGBP vs 150.0 for USDJPY (zero artificial lot cap!)
    mock.account = MockAccountInfo(balance=2500000.0, equity=2500000.0, margin_free=2000000.0)
    assert rm.calculate_dynamic_position_size("EURUSD.sd", 1.08500, 1.08324, is_buy=True, risk_pct=2.0)["lot_size"] == 50.0
    assert rm.calculate_dynamic_position_size("EURGBP.sd", 0.85200, 0.85028, is_buy=True, risk_pct=2.0)["lot_size"] == 50.0
    assert rm.calculate_dynamic_position_size("USDJPY.sd", 154.000, 153.830, is_buy=True, risk_pct=2.0)["lot_size"] == 150.0

    # Zero artificial 0.20 cap on a $100 account when risk math allows 0.25+ lots? Wait: test EURUSD with lot_override=0.35 on $100 balance
    mock.account = MockAccountInfo(balance=100.0, equity=100.0, margin_free=90.0)
    ov = rm.calculate_dynamic_position_size("EURUSD.sd", 1.08500, 1.08324, is_buy=True, lot_override=0.35)
    assert ov["accepted"] is True and ov["lot_size"] == 0.35


@pytest.mark.parametrize("mask,expected", [(2, 1), (1, 0), (3, 1), (0, 2)])
def test_execution_supported_filling_mode_bitmask(
    isolated_state: Path,
    monkeypatch: pytest.MonkeyPatch,
    mask: int,
    expected: int,
) -> None:
    profiles = dict(FX_PROFILES)
    profiles["EURUSD"] = replace(FX_PROFILES["EURUSD"], filling_mode=mask)
    mock = _make_rich_mt5(profiles=profiles)
    monkeypatch.setattr(rm, "mt5", mock)
    monkeypatch.setattr(ex, "mt5", mock)
    assert ex.get_supported_filling_mode("EURUSD.sd") == expected


def test_closed_candle_wick_trigger_and_proximity_gate(
    isolated_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bars_eu = _make_flat_range_bars(1.08500, 0.00080, 5, count=20)
    # Closed bar rates[-2]: strong bullish lower-wick rejection at 1.08460 (low=1.08440, close=1.08500 -> wick=0.00060 >= 0.00012)
    bars_eu[-2] = {"time": 1766716200, "open": 1.08490, "high": 1.08505, "low": 1.08440, "close": 1.08500, "tick_volume": 400}
    # Forming bar rates[-1]: huge fake bearish spike that MUST be ignored
    bars_eu[-1] = {"time": 1766717100, "open": 1.08500, "high": 1.08510, "low": 1.07000, "close": 1.07100, "tick_volume": 50}
    mock = _make_rich_mt5(bars_by_symbol={"EURUSD": bars_eu})
    monkeypatch.setattr(rm, "mt5", mock)
    monkeypatch.setattr(ex, "mt5", mock)

    cond = {"metric": "SYMBOL_M15_CANDLE", "operator": "WICK_REJECTION_AT_ZONE", "target_value": 1.08460}

    # Historical closed bar (created_at_mt5_bar_ts == closed_bar.time) MUST NOT trigger
    stale_trap = {"entry_price": 1.08500, "order_type": "BUY_LIMIT", "created_at_mt5_bar_ts": 1766716200}
    assert ex.evaluate_single_condition("EURUSD.sd", cond, is_sell=False, trap=stale_trap) is False

    # New closed bar (created_at_mt5_bar_ts < closed_bar.time) triggers cleanly
    fresh_trap = {"entry_price": 1.08500, "order_type": "BUY_LIMIT", "created_at_mt5_bar_ts": 1766715300}
    assert ex.evaluate_single_condition("EURUSD.sd", cond, is_sell=False, trap=fresh_trap) is True
    assert ex.are_all_conditions_met("EURUSD.sd", [cond], is_sell=False, trap=fresh_trap) is True

    # Spot far from entry (> 0.35 * ATR = 0.00028) is gated out virtually
    far_trap = {"entry_price": 1.08400, "order_type": "BUY_LIMIT", "created_at_mt5_bar_ts": 1766715300}
    assert ex.are_all_conditions_met("EURUSD.sd", [cond], is_sell=False, trap=far_trap) is False


@pytest.mark.parametrize("bad_flag", [False, None, "true", 1])
def test_trading_enabled_strict_bool_blocks_dispatch(
    isolated_state: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_flag,
) -> None:
    isolated_state.write_text(json.dumps({"trading_enabled": bad_flag}), encoding="utf-8")
    mock = _make_rich_mt5(bars_by_symbol={"EURUSD": _make_flat_range_bars(1.08500, 0.00080, 5)})
    monkeypatch.setattr(rm, "mt5", mock)
    monkeypatch.setattr(ex, "mt5", mock)

    ok_s, msg_s, _ = ex.send_mt5_order("EURUSD.sd", "BUY", 0.10, 1.08512, 1.08300, 1.08900, 1300001)
    assert ok_s is False and "trading_enabled" in msg_s
    ok_d, msg_d = ex.dispatch_scenario_order("EURUSD.sd", "BUY", 1.08512, 1.08300, 1.08900, 0.10, 1300001)
    assert ok_d is False and "trading_enabled" in msg_d
    assert mock.sent_requests == []


def test_dispatch_guards_margin_ioc_and_dormant_copy(
    isolated_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_state.write_text(
        json.dumps({"trading_enabled": True, "outbound_copy_enabled": False}),
        encoding="utf-8",
    )
    mock = _make_rich_mt5(
        bars_by_symbol={"EURUSD": _make_flat_range_bars(1.08500, 0.00080, 5)},
        account=MockAccountInfo(balance=5000.0, equity=5000.0, margin_free=400.0),
        margin_per_lot=2000.0,  # 0.10 lot -> $200 req margin -> 2.5x = $500 > $400 free margin
    )
    http_calls: list[str] = []
    monkeypatch.setattr(rm, "mt5", mock)
    monkeypatch.setattr(ex, "mt5", mock)
    monkeypatch.setattr(ex, "requests", types.SimpleNamespace(post=lambda url, **kw: http_calls.append(url)))

    # Zero lot blocked
    ok_z, _ = ex.dispatch_scenario_order("EURUSD.sd", "BUY", 1.08512, 1.08300, 1.08900, 0.0, 1300001)
    assert ok_z is False and mock.sent_requests == []

    # 2.5x Free-Margin guard blocks order
    ok_m, msg_m = ex.dispatch_scenario_order("EURUSD.sd", "BUY", 1.08512, 1.08300, 1.08900, 0.10, 1300001)
    assert ok_m is False and "10019 Shield" in msg_m
    assert mock.sent_requests == []

    # Raise free margin -> executes cleanly with ORDER_FILLING_IOC (1), zero outbound HTTP copy calls
    mock.account = MockAccountInfo(balance=5000.0, equity=5000.0, margin_free=4500.0)
    ok_go, msg_go = ex.dispatch_scenario_order("EURUSD.sd", "BUY", 1.08512, 1.08300, 1.08900, 0.10, 1300001)
    assert ok_go is True and "Ticket #" in msg_go
    assert len(mock.sent_requests) == 1
    assert mock.sent_requests[0]["type_filling"] == 1  # IOC
    assert mock.sent_requests[0]["symbol"] == "EURUSD.sd"
    assert http_calls == []


def test_option_a_manual_auto_armor_uses_fx_tick_value_loss_and_respects_manual_sl(
    isolated_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    positions = [
        # Unprotected manual EURGBP.sd BUY: 0.10 lot, balance=$1000, 30%=$300 max risk
        # usd_per_unit = 1.27962 / 1e-5 = 127962.0 -> denom = 12796.2 -> dist = 300 / 12796.2 = 0.02344446 -> SL = 0.82856
        MockPosition(101, "EURGBP.sd", 0, 0, 0.10, 0.85200, 0.85200, 0.0, 0.0),
        # Manual EURUSD.sd with SL > 0 MUST be 100% untouched
        MockPosition(102, "EURUSD.sd", 0, 0, 0.10, 1.08500, 1.08500, 1.08000, 0.0),
        # Bot position (magic != 0) MUST be ignored
        MockPosition(103, "USDJPY.sd", 7700001, 0, 0.10, 154.000, 154.000, 0.0, 0.0),
        # Unprotected manual USDJPY.sd SELL: 0.10 lot, balance=$1000, 30%=$300 max risk
        # usd_per_unit = 0.61772627 / 0.001 = 617.72627 -> denom = 61.772627 -> dist = 300 / 61.772627 = 4.85652 -> SL = 158.857
        MockPosition(104, "USDJPY.sd", 0, 1, 0.10, 154.000, 154.000, 0.0, 0.0),
    ]
    mock = _make_rich_mt5(
        account=MockAccountInfo(balance=1000.0, equity=1000.0, margin_free=900.0),
        positions=positions,
    )
    monkeypatch.setattr(rm, "mt5", mock)

    actions = rm.enforce_manual_30pct_loss_cap()
    assert len(actions) == 2
    by_ticket = {r["position"]: r for r in mock.sent_requests}
    assert set(by_ticket.keys()) == {101, 104}
    assert by_ticket[101]["sl"] == pytest.approx(0.82856)
    assert by_ticket[104]["sl"] == pytest.approx(158.857)


def test_intermarket_snapshot_broker_first_and_null_broker_fallback(
    isolated_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ex_src = (LOCAL_NODE_DIR / "execution.py").read_text(encoding="utf-8")
    assert "^IRX" not in ex_src
    assert "XAGUSD" not in ex_src

    mock = _make_rich_mt5(
        intermarket_infos={"UT100Roll": MockIntermarketInfo("UT100Roll", 2, 21000.0, 21002.0, visible=False)}
    )
    monkeypatch.setattr(rm, "mt5", mock)
    monkeypatch.setattr(ex, "mt5", mock)

    # Broker-first MT5 hit on NDX (auto-selects UT100Roll if invisible)
    ndx_mt5 = ex.get_intermarket_snapshot("NDX")
    assert ndx_mt5["source"] == "MT5"
    assert ndx_mt5["stale"] is False
    assert ndx_mt5["price"] == pytest.approx(21001.0)
    assert "UT100Roll" in mock.selected_symbols

    # Remove UT100Roll -> falls back to Yahoo ^NDX with stale=True
    mock.intermarket_infos.clear()
    ex._INTERMARKET_CACHE.clear()
    requested_urls: list[str] = []

    def fake_get(url: str, **kwargs):
        requested_urls.append(url)
        return types.SimpleNamespace(
            status_code=200,
            json=lambda: {
                "chart": {
                    "result": [
                        {
                            "meta": {"regularMarketPrice": 108.50, "chartPreviousClose": 108.00},
                            "indicators": {"quote": [{"high": [108.7], "low": [107.9]}]},
                        }
                    ]
                }
            },
        )

    monkeypatch.setattr(ex, "requests", types.SimpleNamespace(get=fake_get))

    ndx_fb = ex.get_intermarket_snapshot("NDX")
    assert ndx_fb["source"] == "YAHOO_FALLBACK"
    assert ndx_fb["stale"] is True
    assert any("%5ENDX" in u for u in requested_urls)

    # Null broker symbol (DXY -> DX-Y.NYB) skips MT5 cleanly and is fresh (stale=False)
    dxy = ex.get_intermarket_snapshot("DXY")
    assert dxy["source"] == "YAHOO"
    assert dxy["stale"] is False
    assert dxy["price"] == pytest.approx(108.5)
    assert any("DX-Y.NYB" in u for u in requested_urls)

    # SEARCH_MACRO_LENS (US02Y) never hits Yahoo ^IRX and returns stale=True
    before = len(requested_urls)
    us02y = ex.get_intermarket_snapshot("US02Y")
    assert us02y["source"] == "SEARCH_MACRO_LENS"
    assert us02y["stale"] is True
    assert len(requested_urls) == before


def test_telegram_nexus_tag_and_fail_closed_env(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ex.get_node_tag() == "[NEXUS]"
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("ALLOWED_CHAT_ID", raising=False)

    posted: list[dict] = []
    monkeypatch.setattr(ex, "requests", types.SimpleNamespace(post=lambda url, **kw: posted.append({"url": url, **kw})))
    ex.send_telegram_alert("hello")
    assert posted == []
