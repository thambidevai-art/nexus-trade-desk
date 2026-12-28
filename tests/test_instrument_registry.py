"""Offline unit tests for config/instruments.json and local_node/instrument_registry.py (Pass 1A)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import json
from pathlib import Path
import sys
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_NODE_DIR = REPO_ROOT / "local_node"
if str(LOCAL_NODE_DIR) not in sys.path:
    sys.path.insert(0, str(LOCAL_NODE_DIR))

import instrument_registry as ir  # noqa: E402
from conftest import MockMT5  # noqa: E402


@pytest.fixture
def registry() -> ir.InstrumentRegistry:
    return ir.InstrumentRegistry.load()


def test_config_schema_and_seed_only_safety_defaults(registry: ir.InstrumentRegistry) -> None:
    assert registry.schema_version == "1.0"
    assert registry.desk_name == "NEXUS"
    assert registry.default_trading_enabled is False
    assert registry.default_outbound_copy_enabled is False
    assert registry.get_seed_bot_state_defaults() == {
        "trading_enabled": False,
        "outbound_copy_enabled": False,
    }
    assert registry.max_spread_to_atr_ratio == Decimal("0.22")
    assert registry.min_sl_atr_multiplier == Decimal("1.0")
    assert registry.max_min_lot_risk_multiplier == Decimal("1.5")
    assert registry.default_commission_per_lot_usd == Decimal("7.0")


def test_instrument_metadata_round_handles_and_commission_fallback(
    registry: ir.InstrumentRegistry,
    tmp_path: Path,
) -> None:
    eu = registry.resolve("eu")
    assert eu.canonical == "EURUSD"
    assert eu.broker_symbol == "EURUSD.sd"
    assert eu.enabled is True
    assert eu.is_tradable is True
    assert eu.digits == 5
    assert eu.pip_size == Decimal("0.0001")
    assert eu.min_ladder_pips == Decimal("15.0")
    assert eu.round_handle_steps == (Decimal("0.005"), Decimal("0.01"))
    assert eu.commission_per_lot_usd == Decimal("7.0")
    assert eu.style_bias == "TREND_AND_PULLBACK"

    eg = registry.resolve("EURGBP.sd")
    assert eg.canonical == "EURGBP"
    assert eg.alias == "eg"
    assert eg.is_tradable is True
    assert eg.pip_size == Decimal("0.0001")
    assert eg.min_ladder_pips == Decimal("12.0")
    assert eg.round_handle_steps == (Decimal("0.005"), Decimal("0.01"))
    assert eg.style_bias == "MEAN_REVERSION_PREFERRED"

    uj = registry.resolve("UJ")
    assert uj.canonical == "USDJPY"
    assert uj.enabled is False
    assert uj.is_tradable is False
    assert uj.digits == 3
    assert uj.pip_size == Decimal("0.01")
    assert uj.min_ladder_pips == Decimal("20.0")
    assert uj.round_handle_steps == (Decimal("0.5"), Decimal("1.0"))
    assert uj.intervention_ceiling == Decimal("162.0")

    gu = registry.resolve("gu")
    assert gu.canonical == "GBPUSD"
    assert gu.role == "CONVERSION_CROSS"
    assert gu.enabled is False
    assert gu.is_tradable is False
    assert gu.commission_per_lot_usd == Decimal("7.0")  # fell back from null

    # Custom temp config verifies per-instrument override vs null fallback
    raw = json.loads((REPO_ROOT / "config" / "instruments.json").read_text(encoding="utf-8"))
    raw["defaults"]["default_commission_per_lot_usd"] = 9.5
    raw["instruments"]["EURUSD"]["commission_per_lot_usd"] = 5.25
    raw["instruments"]["GBPUSD"]["commission_per_lot_usd"] = None
    custom_cfg = tmp_path / "instruments_custom.json"
    custom_cfg.write_text(json.dumps(raw), encoding="utf-8", newline="\n")

    custom_reg = ir.InstrumentRegistry.load(custom_cfg)
    assert custom_reg.resolve("eu").commission_per_lot_usd == Decimal("5.25")
    assert custom_reg.resolve("gu").commission_per_lot_usd == Decimal("9.5")


def test_gbpusd_conversion_cross_isolation(
    registry: ir.InstrumentRegistry,
    mock_mt5: MockMT5,
) -> None:
    assert registry.resolve("gu").canonical == "GBPUSD"
    assert registry.resolve("GBPUSD").canonical == "GBPUSD"
    assert registry.resolve("GBPUSD.sd").canonical == "GBPUSD"

    hydrated_gu = registry.hydrate("gu", mt5_client=mock_mt5)
    assert hydrated_gu.broker_symbol == "GBPUSD.sd"
    assert hydrated_gu.usd_per_pip_per_lot == Decimal("10.0")

    with pytest.raises(ir.InstrumentRegistryError):
        registry.resolve_tradable("GBPUSD")
    with pytest.raises(ir.InstrumentRegistryError):
        registry.resolve_tradable("USDJPY")

    enabled = [c.canonical for c in registry.get_enabled_instruments()]
    assert enabled == ["EURUSD", "EURGBP"]
    assert registry.get_active_macro_lenses() == ["EU_ECB", "UK_BOE"]


@pytest.mark.parametrize("bad_symbol", ["", "   ", None, "XAUUSD", "US500", "AUDUSD", "GOLD"])
def test_fail_closed_unknown_or_empty_symbol(
    registry: ir.InstrumentRegistry,
    bad_symbol: str | None,
) -> None:
    with pytest.raises(ir.UnknownInstrumentError):
        registry.resolve(bad_symbol)


def test_config_path_resolution_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Build synthetic 01-Repo\local_node\layout
    repo_root = tmp_path / "repo"
    live_module_dir = repo_root / "local_node"
    repo_cfg = repo_root / "config" / "instruments.json"
    live_cfg = live_module_dir / "config" / "instruments.json"
    env_cfg = tmp_path / "override_instruments.json"

    repo_cfg.parent.mkdir(parents=True)
    live_cfg.parent.mkdir(parents=True)
    repo_cfg.write_text("{}", encoding="utf-8")
    live_cfg.write_text("{}", encoding="utf-8")
    env_cfg.write_text("{}", encoding="utf-8")

    fake_module_file = live_module_dir / "instrument_registry.py"
    monkeypatch.setattr(ir, "__file__", str(fake_module_file))

    # 1. Env var takes top precedence
    monkeypatch.setenv(ir.ENV_INSTRUMENTS_PATH, str(env_cfg))
    assert ir.resolve_instruments_config_path() == env_cfg

    # Missing env var target fails closed
    missing_env = tmp_path / "does_not_exist.json"
    monkeypatch.setenv(ir.ENV_INSTRUMENTS_PATH, str(missing_env))
    with pytest.raises(FileNotFoundError):
        ir.resolve_instruments_config_path()

    # 2. parent/config/instruments.json beats parent.parent/config/instruments.json
    monkeypatch.delenv(ir.ENV_INSTRUMENTS_PATH, raising=False)
    assert ir.resolve_instruments_config_path() == live_cfg

    # 3. Fallback to parent.parent/config/instruments.json
    live_cfg.unlink()
    assert ir.resolve_instruments_config_path() == repo_cfg

    # 4. Neither exists -> fail closed
    repo_cfg.unlink()
    with pytest.raises(FileNotFoundError):
        ir.resolve_instruments_config_path()

    # Explicit missing path fails closed
    with pytest.raises(FileNotFoundError):
        ir.resolve_instruments_config_path(missing_env)


def test_intermarket_feeds_verified_and_no_irx(registry: ir.InstrumentRegistry) -> None:
    raw_text = (REPO_ROOT / "config" / "instruments.json").read_text(encoding="utf-8")
    assert "^IRX" not in raw_text
    assert "XAGUSD" not in raw_text

    ndx = registry.get_intermarket_feed("NDX")
    assert ndx.broker_symbol == "UT100Roll"
    assert ndx.yahoo_symbol == "^NDX"
    assert ndx.source_priority == ("MT5", "YAHOO")

    vix = registry.get_intermarket_feed("VIX")
    assert vix.broker_symbol == "VIXRoll"
    assert vix.yahoo_symbol == "^VIX"

    wti = registry.get_intermarket_feed("WTI")
    assert wti.broker_symbol == "USOILRoll"
    assert wti.yahoo_symbol == "CL=F"

    dxy = registry.get_intermarket_feed("DXY")
    assert dxy.broker_symbol is None
    assert dxy.yahoo_symbol == "DX-Y.NYB"

    us10y = registry.get_intermarket_feed("US10Y")
    assert us10y.broker_symbol is None
    assert us10y.yahoo_symbol == "^TNX"

    for key in ("US02Y", "DE10Y", "JP10Y"):
        feed = registry.get_intermarket_feed(key)
        assert feed.source_priority == ("SEARCH_MACRO_LENS",)
        assert feed.broker_symbol is None
        assert feed.yahoo_symbol is None


@pytest.mark.parametrize(
    "mask,expected",
    [
        (2, ir.ORDER_FILLING_IOC),
        (1, ir.ORDER_FILLING_FOK),
        (3, ir.ORDER_FILLING_IOC),
        (0, ir.ORDER_FILLING_RETURN),
    ],
)
def test_filling_mode_and_conservative_tick_value(mask: int, expected: int) -> None:
    assert ir.resolve_filling_mode(mask) == expected
    assert ir.select_conservative_tick_value(1.27962, 1.27814) == Decimal("1.27962")
    assert ir.select_conservative_tick_value(0.0, 1.27814) == Decimal("1.27814")
    assert ir.select_conservative_tick_value(-0.5, 1.27814) == Decimal("1.27814")
    with pytest.raises(ValueError):
        ir.select_conservative_tick_value(0.0, 0.0)


def test_round_price_and_closed_bar_atr_fail_closed(mock_mt5: MockMT5) -> None:
    assert ir.round_price("1.085005", 5) == Decimal("1.08501")
    assert ir.round_price("154.0124", 3) == Decimal("154.012")
    assert ir.round_price("154.0125", 3) == Decimal("154.013")

    bars = mock_mt5.copy_rates_from_pos("EURUSD.sd", mock_mt5.TIMEFRAME_M15, 0, 30)
    assert bars is not None
    atr_base = ir.compute_atr_decimal(bars, period=14)
    assert atr_base > Decimal("0")

    # Mutating forming bar rates[-1] must NOT change ATR
    mutated = list(bars)
    mutated[-1] = {**mutated[-1], "high": 99.0, "low": 0.001, "close": 50.0}
    assert ir.compute_atr_decimal(mutated, period=14) == atr_base

    # Boundary: period + 1 fails closed; period + 2 passes
    with pytest.raises(ValueError, match="INSUFFICIENT_BARS"):
        ir.compute_atr_decimal(bars[:15], period=14)
    assert ir.compute_atr_decimal(bars[:16], period=14) > Decimal("0")

    # Flat bars -> ATR == 0 fails closed
    flat_bars = [
        {"time": i * 900, "open": 1.085, "high": 1.085, "low": 1.085, "close": 1.085, "tick_volume": 100}
        for i in range(20)
    ]
    with pytest.raises(ValueError, match="INVALID_ATR"):
        ir.compute_atr_decimal(flat_bars, period=14)


def test_spread_to_atr_and_stops_level_zero_guard(
    registry: ir.InstrumentRegistry,
    mock_mt5: MockMT5,
) -> None:
    eu = registry.hydrate("EURUSD", mt5_client=mock_mt5)
    assert eu.stops_level == 0
    assert eu.filling_mode == ir.ORDER_FILLING_IOC

    # Exact 0.22 boundary passes (spread = 0.00012, atr = 0.00012 / 0.22)
    boundary_atr = eu.spread_price / Decimal("0.22")
    ok_b, reason_b, ratio_b = ir.validate_spread_to_atr(eu.spread_price, boundary_atr)
    assert ok_b is True and reason_b == "OK" and ratio_b == Decimal("0.22")

    # Slightly above 0.22 fails closed
    over_atr = eu.spread_price / Decimal("0.2201")
    ok_o, reason_o, _ = ir.validate_spread_to_atr(eu.spread_price, over_atr)
    assert ok_o is False and reason_o == "SPREAD_COMPRESSED"

    # ATR <= 0 fails closed
    bad_atr_res = ir.validate_sl_and_spread_guard(eu, "1.08500", "1.08300", m15_atr="0")
    assert bad_atr_res.passed is False and bad_atr_res.reason == "INVALID_ATR"

    # Insufficient bars fails closed
    bars = mock_mt5.copy_rates_from_pos("EURUSD.sd", mock_mt5.TIMEFRAME_M15, 0, 30)
    assert bars is not None
    insuff_res = ir.validate_sl_and_spread_guard(eu, "1.08500", "1.08300", bars=bars[:15])
    assert insuff_res.passed is False and insuff_res.reason == "INSUFFICIENT_BARS"

    # Valid SL passes; too-tight SL (< 1.0x ATR) rejected despite stops_level == 0
    valid_res = ir.validate_sl_and_spread_guard(eu, "1.08500", "1.08350", bars=bars)
    assert valid_res.passed is True and valid_res.reason == "OK"

    tight_res = ir.validate_sl_and_spread_guard(eu, "1.08500", "1.08460", bars=bars)
    assert tight_res.passed is False and tight_res.reason == "SL_TOO_TIGHT"


def test_decimal_lot_sizing_and_include_spread_flag(
    registry: ir.InstrumentRegistry,
    mock_mt5: MockMT5,
) -> None:
    eu = registry.hydrate("eu", mt5_client=mock_mt5)
    eg = registry.hydrate("eg", mt5_client=mock_mt5)
    uj = registry.hydrate("uj", mt5_client=mock_mt5)

    eu_out = ir.compute_decimal_lot_size(eu, "100.00", "1.08500", "1.08300")
    assert eu_out.accepted is True
    assert eu_out.per_lot_risk_usd == Decimal("219.00")
    assert eu_out.lots == Decimal("0.45")
    assert eu_out.spread_included is True
    assert eu_out.actual_risk_usd <= Decimal("100.00")

    # include_spread=False avoids double counting when entry already reflects spread
    eu_no_sprd = ir.compute_decimal_lot_size(
        eu, "100.00", "1.08500", "1.08300", include_spread=False
    )
    assert eu_no_sprd.accepted is True
    assert eu_no_sprd.spread_included is False
    assert eu_no_sprd.spread_price == Decimal("0")
    assert eu_no_sprd.per_lot_risk_usd == Decimal("207.00")
    assert eu_no_sprd.lots == Decimal("0.48")

    # EURGBP.sd (GBP-quoted cross using trade_tick_value_loss = 1.27962)
    eg_out = ir.compute_decimal_lot_size(eg, "100.00", "0.85200", "0.85000")
    assert eg_out.accepted is True
    assert eg_out.per_lot_risk_usd == Decimal("280.83868")
    assert eg_out.lots == Decimal("0.35")

    # USDJPY.sd (3-digit JPY using trade_tick_value_loss = 0.61772627)
    uj_out = ir.compute_decimal_lot_size(uj, "100.00", "154.000", "153.800")
    assert uj_out.accepted is True
    assert uj_out.per_lot_risk_usd == Decimal("139.81114805")
    assert uj_out.lots == Decimal("0.71")

    # Float drift trap: 0.29 / 0.01 must stay exact 0.29
    drift_out = ir.compute_decimal_lot_size(
        eu, "29.00", "1.08500", "1.08400", include_spread=False, commission_per_lot_usd="0.00"
    )
    assert drift_out.accepted is True and drift_out.lots == Decimal("0.29")

    # Hard reject when min_lot_risk > 1.5x target_risk
    rej_out = ir.compute_decimal_lot_size(eu, "1.00", "1.08500", "1.08300")
    assert rej_out.accepted is False
    assert rej_out.lots == Decimal("0")
    assert rej_out.reject_reason == "MIN_LOT_RISK_EXCEEDS_CAP"

    # Exact 1.5x boundary accepts volume_min (0.01)
    edge_out = ir.compute_decimal_lot_size(
        eu, "2.00", "1.08500", "1.08200", include_spread=False, commission_per_lot_usd="0.00"
    )
    assert edge_out.accepted is True and edge_out.lots == Decimal("0.01")

    # volume_max clamp (no artificial small-account lot cap)
    assert ir.compute_decimal_lot_size(eu, "50000.00", "1.08500", "1.08300").lots == Decimal("50.00")
    assert ir.compute_decimal_lot_size(uj, "50000.00", "154.000", "153.800").lots == Decimal("150.00")


def test_hydrate_fails_closed_on_missing_or_invalid_symbol_info(
    registry: ir.InstrumentRegistry,
    mock_mt5: MockMT5,
) -> None:
    class EmptyMT5:
        def symbol_info(self, _sym: str):
            return None

    with pytest.raises(ir.InstrumentRegistryError):
        registry.hydrate("eu", mt5_client=EmptyMT5())

    eu_info = mock_mt5.symbol_info("EURUSD.sd")
    assert eu_info is not None
    bad_info = replace(eu_info, trade_tick_value=0.0, trade_tick_value_loss=0.0)

    class BadMT5:
        def symbol_info(self, _sym: str):
            return bad_info

    with pytest.raises(ValueError):
        registry.hydrate("eu", mt5_client=BadMT5())


def test_atr_and_pip_normalized_helpers_scale_by_digits(
    registry: ir.InstrumentRegistry,
    mock_mt5: MockMT5,
) -> None:
    eu = registry.hydrate("eu", mt5_client=mock_mt5)
    uj = registry.hydrate("uj", mt5_client=mock_mt5)

    eu_atr = Decimal("0.00080")
    uj_atr = Decimal("0.090")

    eu_pad = ir.compute_adaptive_sl_pad_decimal(eu, eu_atr, defaults=registry.defaults)
    eu_pad_pre = ir.compute_adaptive_sl_pad_decimal(
        eu, eu_atr, raw_risk_dist=Decimal("0.00120"), defaults=registry.defaults
    )
    eu_pad_auto = ir.compute_adaptive_sl_pad_decimal(
        eu, eu_atr, is_auto_swarm=True, defaults=registry.defaults
    )
    assert eu_pad == Decimal("0.00064")      # 3 * 0.00012 + 0.35 * 0.00080
    assert eu_pad_pre == Decimal("0.00024")  # 2 * 0.00012
    assert eu_pad_auto == Decimal("0.00076") # 3 * 0.00012 + 0.50 * 0.00080

    uj_pad = ir.compute_adaptive_sl_pad_decimal(uj, uj_atr, defaults=registry.defaults)
    assert uj_pad == Decimal("0.077")        # 3 * 0.015 + 0.35 * 0.090 = 0.045 + 0.0315 -> 0.077 (ROUND_HALF_UP)

    eu_wicks = ir.compute_wick_thresholds(eu, eu_atr, defaults=registry.defaults)
    assert eu_wicks == {
        "zone_tol": Decimal("0.00024"),
        "min_wick_size": Decimal("0.00012"),
        "close_buffer": Decimal("0.00008"),
    }

    assert ir.compute_proximity_gate(eu, eu_atr, defaults=registry.defaults) == Decimal("0.00028")
    assert ir.compute_pending_to_market_band(uj, uj_atr, defaults=registry.defaults) == Decimal("0.018")
    # max(0.75 * 0.00080 = 0.00060, 15 * 0.0001 = 0.00150) -> pip floor dominates
    assert ir.compute_ladder_min_spacing(eu, eu_atr, defaults=registry.defaults) == Decimal("0.00150")
    # max(0.75 * 0.090 = 0.0675, 20 * 0.01 = 0.200) -> pip floor dominates
    assert ir.compute_ladder_min_spacing(uj, uj_atr, defaults=registry.defaults) == Decimal("0.200")


def test_to_decimal_numbers_abc_and_fail_closed_booleans() -> None:
    import numbers

    class _FakeUint64(numbers.Integral):
        def __init__(self, v: int) -> None:
            self._v = int(v)

        def __int__(self) -> int:
            return self._v

        # Minimal abstract methods required by numbers.Integral
        def __abs__(self): return abs(self._v)
        def __add__(self, o): return self._v + int(o)
        def __and__(self, o): return self._v & int(o)
        def __ceil__(self): return self._v
        def __eq__(self, o): return self._v == o
        def __floor__(self): return self._v
        def __floordiv__(self, o): return self._v // int(o)
        def __invert__(self): return ~self._v
        def __le__(self, o): return self._v <= o
        def __lshift__(self, o): return self._v << int(o)
        def __lt__(self, o): return self._v < o
        def __mod__(self, o): return self._v % int(o)
        def __mul__(self, o): return self._v * int(o)
        def __neg__(self): return -self._v
        def __or__(self, o): return self._v | int(o)
        def __pos__(self): return +self._v
        def __pow__(self, e, m=None): return pow(self._v, int(e), m)
        def __radd__(self, o): return int(o) + self._v
        def __rand__(self, o): return int(o) & self._v
        def __rfloordiv__(self, o): return int(o) // self._v
        def __rlshift__(self, o): return int(o) << self._v
        def __rmod__(self, o): return int(o) % self._v
        def __rmul__(self, o): return int(o) * self._v
        def __ror__(self, o): return int(o) | self._v
        def __round__(self, n=None): return round(self._v, n)
        def __rpow__(self, b, m=None): return pow(int(b), self._v, m)
        def __rrshift__(self, o): return int(o) >> self._v
        def __rshift__(self, o): return self._v >> int(o)
        def __rtruediv__(self, o): return int(o) / self._v
        def __rxor__(self, o): return int(o) ^ self._v
        def __truediv__(self, o): return self._v / int(o)
        def __trunc__(self): return self._v
        def __xor__(self, o): return self._v ^ int(o)

    class _FakeFloat32(numbers.Real):
        def __init__(self, v: float) -> None:
            self._v = float(v)

        def __float__(self) -> float:
            return self._v

        def __abs__(self): return abs(self._v)
        def __add__(self, o): return self._v + float(o)
        def __ceil__(self): return int(self._v)
        def __eq__(self, o): return self._v == o
        def __floor__(self): return int(self._v)
        def __floordiv__(self, o): return self._v // float(o)
        def __le__(self, o): return self._v <= o
        def __lt__(self, o): return self._v < o
        def __mod__(self, o): return self._v % float(o)
        def __mul__(self, o): return self._v * float(o)
        def __neg__(self): return -self._v
        def __pos__(self): return +self._v
        def __pow__(self, e): return self._v ** float(e)
        def __radd__(self, o): return float(o) + self._v
        def __rfloordiv__(self, o): return float(o) // self._v
        def __rmod__(self, o): return float(o) % self._v
        def __rmul__(self, o): return float(o) * self._v
        def __round__(self, n=None): return round(self._v, n)
        def __rpow__(self, b): return float(b) ** self._v
        def __rtruediv__(self, o): return float(o) / self._v
        def __truediv__(self, o): return self._v / float(o)
        def __trunc__(self): return int(self._v)

    FakeNumpyBool1x = type("bool_", (), {"__module__": "numpy"})
    FakeNumpyBool2x = type("bool", (), {"__module__": "numpy"})

    # Full 64-bit unsigned integer precision preserved without float rounding loss
    big_u64 = (1 << 63) + 12345
    assert ir.to_decimal(_FakeUint64(big_u64), field_name="bar.tick_volume") == Decimal(big_u64)
    assert ir.to_decimal(_FakeFloat32(1.08525), field_name="bar.close") == Decimal("1.08525")

    for bad in (
        True,
        False,
        None,
        FakeNumpyBool1x(),
        FakeNumpyBool2x(),
        _FakeFloat32(float("nan")),
        _FakeFloat32(float("inf")),
        _FakeFloat32(float("-inf")),
    ):
        with pytest.raises(ValueError):
            ir.to_decimal(bad, field_name="test_field")


def test_to_decimal_live_mt5_numpy_structured_dtype() -> None:
    np = pytest.importorskip("numpy")

    mt5_dtype = np.dtype(
        [
            ("time", "<i8"),
            ("open", "<f8"),
            ("high", "<f8"),
            ("low", "<f8"),
            ("close", "<f8"),
            ("tick_volume", "<u8"),
            ("spread", "<i4"),
            ("real_volume", "<u8"),
        ]
    )
    rows = [
        (
            1735300000 + i * 900,
            1.08500 + i * 0.0001,
            1.08620 + i * 0.0001,
            1.08440 + i * 0.0001,
            1.08560 + i * 0.0001,
            1200 + i,
            12,
            0,
        )
        for i in range(18)
    ]
    rates = np.array(rows, dtype=mt5_dtype)
    bar = rates[-2]

    assert ir.to_decimal(bar["time"], field_name="bar.time") == Decimal(int(bar["time"]))
    assert ir.to_decimal(bar["tick_volume"], field_name="bar.tick_volume") == Decimal(int(bar["tick_volume"]))
    assert ir.to_decimal(bar["real_volume"], field_name="bar.real_volume") == Decimal(0)
    assert ir.to_decimal(bar["spread"], field_name="bar.spread") == Decimal(12)
    assert ir.to_decimal(np.intc(15), field_name="spread_intc") == Decimal(15)
    assert ir.to_decimal(bar["high"], field_name="bar.high") > Decimal("1.08")
    assert ir.to_decimal(np.float32(1.085), field_name="f32") > Decimal("1.08")

    # Closed-bar ATR accepts structured numpy ndarray directly
    assert ir.compute_atr_decimal(rates, period=14) > Decimal("0")

    # Fail-closed rejections
    for bad in (
        True,
        False,
        np.bool_(True),
        np.bool_(False),
        np.float64("nan"),
        np.float64("inf"),
        np.float64("-inf"),
        None,
    ):
        with pytest.raises(ValueError):
            ir.to_decimal(bad, field_name="bad_numpy")
