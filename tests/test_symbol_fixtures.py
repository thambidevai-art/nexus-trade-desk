"""Offline FX fixture & deterministic Decimal sizing contract tests (Session 0C).

Grounded in verified EquitiSecurities-Live `.sd` contract specs. No live MT5 terminal,
network, or local_node imports are required here. These tests lock the Phase 1 contract
for EURUSD.sd, EURGBP.sd, USDJPY.sd, and conversion cross GBPUSD.sd.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal, ROUND_FLOOR
import pytest

from conftest import (
    MT5_ORDER_FILLING_FOK,
    MT5_ORDER_FILLING_IOC,
    MT5_ORDER_FILLING_RETURN,
    SYMBOL_FILLING_FOK,
    SYMBOL_FILLING_IOC,
    MockMT5,
    MockSymbolInfo,
)


MAX_SPREAD_TO_ATR_RATIO = Decimal("0.22")
MIN_SL_ATR_MULTIPLIER = Decimal("1.0")
MAX_MIN_LOT_RISK_MULTIPLIER = Decimal("1.5")


def resolve_filling_mode(filling_mask: int) -> int:
    """Resolve MT5 filling mode dynamically from broker `filling_mode` bitmask.

    Prefers IOC (bit 2) when set (Equiti `.sd` sets bit 2 only), then FOK (bit 1),
    else RETURN (0).
    """
    if filling_mask & SYMBOL_FILLING_IOC:
        return MT5_ORDER_FILLING_IOC
    if filling_mask & SYMBOL_FILLING_FOK:
        return MT5_ORDER_FILLING_FOK
    return MT5_ORDER_FILLING_RETURN


def select_conservative_tick_value(info: MockSymbolInfo) -> Decimal:
    """Prefer `trade_tick_value_loss` when `> 0`; fallback to `trade_tick_value`."""
    loss_tv = Decimal(str(info.trade_tick_value_loss))
    if loss_tv > Decimal("0"):
        return loss_tv
    return Decimal(str(info.trade_tick_value))


def compute_atr(bars: list[dict], period: int = 14) -> Decimal:
    """Compute simple ATR over closed bars excluding forming bar `bars[-1]`."""
    closed = bars[:-1]
    window = closed[-(period + 1) :]
    trs: list[Decimal] = []
    for i in range(1, len(window)):
        h = Decimal(str(window[i]["high"]))
        l = Decimal(str(window[i]["low"]))
        pc = Decimal(str(window[i - 1]["close"]))
        tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
    return sum(trs, Decimal("0")) / Decimal(str(len(trs)))


def validate_python_sl_and_spread_guard(
    info: MockSymbolInfo,
    bars: list[dict],
    entry_price: str | float | Decimal,
    stop_loss: str | float | Decimal,
    min_atr_mult: Decimal = MIN_SL_ATR_MULTIPLIER,
) -> tuple[bool, str]:
    """Enforce Python-side spread-to-ATR and minimum SL guards (critical when stops_level==0)."""
    live_spread = Decimal(str(info.ask)) - Decimal(str(info.bid))
    m15_atr = compute_atr(bars, period=14)
    if m15_atr <= Decimal("0"):
        return False, "INVALID_ATR"
    if (live_spread / m15_atr) > MAX_SPREAD_TO_ATR_RATIO:
        return False, "SPREAD_COMPRESSED"
    sl_dist = abs(Decimal(str(entry_price)) - Decimal(str(stop_loss)))
    if sl_dist < (min_atr_mult * m15_atr):
        return False, "SL_TOO_TIGHT"
    return True, "OK"


def compute_decimal_lot_size(
    info: MockSymbolInfo,
    target_risk_usd: str | Decimal,
    entry_price: str | float | Decimal,
    stop_loss: str | float | Decimal,
    include_spread: bool = True,
    commission_per_lot_usd: str | float | Decimal | None = None,
) -> tuple[Decimal, Decimal, bool]:
    """Reference Phase 1 sizing contract (`trade_tick_value_loss` + `Decimal(str(...))` + `ROUND_FLOOR`).

    Returns `(lots, per_lot_risk_usd, accepted)`.
    Rejects with `(Decimal("0"), per_lot_risk_usd, False)` if `min_lot_risk > 1.5x target_risk`.
    """
    target = Decimal(str(target_risk_usd))
    entry = Decimal(str(entry_price))
    sl = Decimal(str(stop_loss))
    tick_size = Decimal(str(info.trade_tick_size))
    tick_value = select_conservative_tick_value(info)
    vol_min = Decimal(str(info.volume_min))
    vol_max = Decimal(str(info.volume_max))
    vol_step = Decimal(str(info.volume_step))

    live_spread = (Decimal(str(info.ask)) - Decimal(str(info.bid))) if include_spread else Decimal("0")
    commission = Decimal(str(info.commission_per_lot_usd if commission_per_lot_usd is None else commission_per_lot_usd))

    sl_dist = abs(entry - sl)
    total_price_risk = sl_dist + live_spread
    per_lot_risk_usd = ((total_price_risk / tick_size) * tick_value) + commission

    if per_lot_risk_usd <= Decimal("0") or target <= Decimal("0"):
        return Decimal("0"), per_lot_risk_usd, False

    min_lot_risk = vol_min * per_lot_risk_usd
    if min_lot_risk > MAX_MIN_LOT_RISK_MULTIPLIER * target:
        return Decimal("0"), per_lot_risk_usd, False

    raw_steps = target / per_lot_risk_usd / vol_step
    floored_steps = raw_steps.to_integral_value(rounding=ROUND_FLOOR)
    lots = floored_steps * vol_step

    if lots < vol_min:
        lots = vol_min
    if lots > vol_max:
        lots = (vol_max / vol_step).to_integral_value(rounding=ROUND_FLOOR) * vol_step

    return lots.quantize(vol_step), per_lot_risk_usd, True


@pytest.mark.parametrize(
    "canonical,broker_symbol,alias,enabled,digits,point,pip_size,vol_max,ccy_triad,expected_pip_val,style_bias",
    [
        ("EURUSD", "EURUSD.sd", "eu", True, 5, 1e-05, 0.0001, 50.0, ("EUR", "USD", "EUR"), Decimal("10.0"), "TREND_AND_PULLBACK"),
        ("EURGBP", "EURGBP.sd", "eg", True, 5, 1e-05, 0.0001, 50.0, ("EUR", "GBP", "EUR"), Decimal("12.7814"), "MEAN_REVERSION_PREFERRED"),
        ("USDJPY", "USDJPY.sd", "uj", False, 3, 0.001, 0.01, 150.0, ("USD", "JPY", "USD"), Decimal("6.1724585"), "TREND_AND_PULLBACK"),
        ("GBPUSD", "GBPUSD.sd", "gu", False, 5, 1e-05, 0.0001, 50.0, ("GBP", "USD", "GBP"), Decimal("10.0"), "CONVERSION_CROSS"),
    ],
)
def test_symbol_info_equiti_specs_and_native_pip_value(
    mock_mt5: MockMT5,
    canonical: str,
    broker_symbol: str,
    alias: str,
    enabled: bool,
    digits: int,
    point: float,
    pip_size: float,
    vol_max: float,
    ccy_triad: tuple[str, str, str],
    expected_pip_val: Decimal,
    style_bias: str,
) -> None:
    info = mock_mt5.symbol_info(canonical)
    info_sd = mock_mt5.symbol_info(broker_symbol)
    assert info is not None and info_sd == info
    assert info.broker_symbol == broker_symbol
    assert info.alias == alias
    assert info.enabled is enabled
    assert info.digits == digits
    assert info.point == point
    assert info.pip_size == pip_size
    assert info.volume_min == 0.01
    assert info.volume_step == 0.01
    assert info.volume_max == vol_max
    assert info.stops_level == 0
    assert info.freeze_level == 0
    assert info.filling_mode == 2
    assert (info.currency_base, info.currency_profit, info.currency_margin) == ccy_triad
    assert info.style_bias == style_bias

    # Verify native account-currency USD pip value per 1.00 standard lot
    pip_value = (Decimal(str(info.pip_size)) / Decimal(str(info.trade_tick_size))) * Decimal(str(info.trade_tick_value))
    assert pip_value == expected_pip_val

    # Cross-check against mocked order_calc_profit for a 10-pip BUY move on 1.00 lot
    ten_pips = Decimal(str(info.pip_size)) * Decimal("10")
    price_open = Decimal(str(info.ask))
    price_close = price_open + ten_pips
    profit = mock_mt5.order_calc_profit(mock_mt5.ORDER_TYPE_BUY, broker_symbol, 1.0, float(price_open), float(price_close))
    assert profit is not None
    assert Decimal(str(profit)).quantize(Decimal("0.0001")) == (expected_pip_val * Decimal("10")).quantize(Decimal("0.0001"))


@pytest.mark.parametrize(
    "mask,expected_mode",
    [
        (2, MT5_ORDER_FILLING_IOC),     # Equiti .sd live bitmask (IOC only)
        (1, MT5_ORDER_FILLING_FOK),     # FOK only
        (3, MT5_ORDER_FILLING_IOC),     # Both bits set -> prefer IOC
        (0, MT5_ORDER_FILLING_RETURN),  # Neither bit set -> RETURN fallback
    ],
)
def test_dynamic_filling_mode_bitmask_resolution(mask: int, expected_mode: int) -> None:
    assert resolve_filling_mode(mask) == expected_mode


@pytest.mark.parametrize("symbol", ["EURUSD.sd", "EURGBP.sd", "USDJPY.sd", "GBPUSD.sd"])
def test_all_equiti_profiles_resolve_to_ioc(mock_mt5: MockMT5, symbol: str) -> None:
    info = mock_mt5.symbol_info(symbol)
    assert info is not None
    assert resolve_filling_mode(info.filling_mode) == MT5_ORDER_FILLING_IOC


@pytest.mark.parametrize("symbol", ["EURUSD.sd", "EURGBP.sd", "USDJPY.sd"])
def test_ohlcv_bars_and_closed_vs_forming_separation(mock_mt5: MockMT5, symbol: str) -> None:
    bars = mock_mt5.copy_rates_from_pos(symbol, mock_mt5.TIMEFRAME_M15, 0, 30)
    assert bars is not None
    assert len(bars) == 30

    for i, bar in enumerate(bars):
        assert bar["low"] <= bar["open"] <= bar["high"]
        assert bar["low"] <= bar["close"] <= bar["high"]
        assert bar["tick_volume"] > 0
        if i > 0:
            assert bar["time"] > bars[i - 1]["time"]

    closed_bar = bars[-2]
    forming_bar = bars[-1]
    assert forming_bar["time"] - closed_bar["time"] == 900
    assert closed_bar["close"] > closed_bar["open"]     # Closed bar is bullish wick rejection
    assert forming_bar["close"] < forming_bar["open"]   # Forming bar is opposite spike
    assert forming_bar["tick_volume"] < closed_bar["tick_volume"]

    closed_only = mock_mt5.copy_rates_from_pos(symbol, mock_mt5.TIMEFRAME_M15, 1, 15)
    assert closed_only is not None
    assert len(closed_only) == 15
    assert closed_only[-1]["time"] == closed_bar["time"]


@pytest.mark.parametrize(
    "symbol,entry,valid_sl,tight_sl",
    [
        ("EURUSD.sd", "1.08500", "1.08350", "1.08460"),  # ~8p ATR: 15p ok, 4p too tight
        ("EURGBP.sd", "0.85200", "0.85080", "0.85170"),  # ~7p ATR: 12p ok, 3p too tight
        ("USDJPY.sd", "154.000", "153.850", "153.960"),  # ~9p ATR: 15p ok, 4p too tight
    ],
)
def test_zero_stops_level_python_atr_and_spread_guards(
    mock_mt5: MockMT5,
    symbol: str,
    entry: str,
    valid_sl: str,
    tight_sl: str,
) -> None:
    info = mock_mt5.symbol_info(symbol)
    bars = mock_mt5.copy_rates_from_pos(symbol, mock_mt5.TIMEFRAME_M15, 0, 30)
    assert info is not None and bars is not None
    assert info.stops_level == 0 and info.freeze_level == 0

    ok_valid, reason_valid = validate_python_sl_and_spread_guard(info, bars, entry, valid_sl)
    assert ok_valid is True and reason_valid == "OK"

    ok_tight, reason_tight = validate_python_sl_and_spread_guard(info, bars, entry, tight_sl)
    assert ok_tight is False and reason_tight == "SL_TOO_TIGHT"

    # Simulated narrow compressed regime must fail the 0.22 ratio gate
    live_spread = Decimal(str(info.ask)) - Decimal(str(info.bid))
    compressed_atr = live_spread * Decimal("4")  # ratio = 0.25 > 0.22
    assert (live_spread / compressed_atr) > MAX_SPREAD_TO_ATR_RATIO
    tight_info = replace(info, ask=float(Decimal(str(info.bid)) + (compute_atr(bars, 14) * Decimal("0.25"))))
    ok_comp, reason_comp = validate_python_sl_and_spread_guard(tight_info, bars, entry, valid_sl)
    assert ok_comp is False and reason_comp == "SPREAD_COMPRESSED"


def test_decimal_round_floor_sizing_uses_tick_value_loss_and_spread_commission(mock_mt5: MockMT5) -> None:
    target_risk = Decimal("100.00")

    # EURUSD.sd: 20p + 1.2p = 212 ticks * 1.0 + $7 = $219.00/lot -> floor(100/219) = 0.45
    eu = mock_mt5.symbol_info("EURUSD.sd")
    assert eu is not None
    eu_lots, eu_per_lot, eu_ok = compute_decimal_lot_size(eu, target_risk, "1.08500", "1.08300")
    assert eu_ok is True
    assert eu_per_lot == Decimal("219.00")
    assert eu_lots == Decimal("0.45")
    assert eu_lots * eu_per_lot <= target_risk

    # EURGBP.sd: 20p + 1.4p = 214 ticks * 1.27962 (loss) + $7 = $280.83868/lot -> 0.35
    eg = mock_mt5.symbol_info("EURGBP.sd")
    assert eg is not None
    eg_lots, eg_per_lot, eg_ok = compute_decimal_lot_size(eg, target_risk, "0.85200", "0.85000")
    assert eg_ok is True
    assert eg_per_lot == Decimal("280.83868")
    assert eg_lots == Decimal("0.35")
    assert eg_lots * eg_per_lot <= target_risk
    assert eg_lots < eu_lots  # GBP-quoted cross sizes smaller than EURUSD for equal pip SL

    # USDJPY.sd: 20p (0.200) + 1.5p (0.015) = 215 ticks * 0.61772627 (loss) + $7 = $139.81114805/lot -> 0.71
    uj = mock_mt5.symbol_info("USDJPY.sd")
    assert uj is not None
    uj_lots, uj_per_lot, uj_ok = compute_decimal_lot_size(uj, target_risk, "154.000", "153.800")
    assert uj_ok is True
    assert uj_per_lot == Decimal("139.81114805")
    assert uj_lots == Decimal("0.71")
    assert uj_lots * uj_per_lot <= target_risk


@pytest.mark.parametrize("bad_loss_tv", [0.0, -0.5])
def test_tick_value_loss_fallback_to_trade_tick_value(mock_mt5: MockMT5, bad_loss_tv: float) -> None:
    eg = mock_mt5.symbol_info("EURGBP.sd")
    assert eg is not None
    eg_fallback = replace(eg, trade_tick_value_loss=bad_loss_tv)

    # Falls back to trade_tick_value (1.27814): 214 * 1.27814 + $7 = $280.52196/lot -> 0.35
    assert select_conservative_tick_value(eg_fallback) == Decimal("1.27814")
    lots, per_lot, ok = compute_decimal_lot_size(eg_fallback, "100.00", "0.85200", "0.85000")
    assert ok is True
    assert per_lot == Decimal("280.52196")
    assert lots == Decimal("0.35")


@pytest.mark.parametrize(
    "symbol,entry,sl,expected_cap",
    [
        ("EURUSD.sd", "1.08500", "1.08300", Decimal("50.00")),
        ("EURGBP.sd", "0.85200", "0.85000", Decimal("50.00")),
        ("USDJPY.sd", "154.000", "153.800", Decimal("150.00")),
    ],
)
def test_volume_max_clamping_per_equiti_symbol(
    mock_mt5: MockMT5,
    symbol: str,
    entry: str,
    sl: str,
    expected_cap: Decimal,
) -> None:
    info = mock_mt5.symbol_info(symbol)
    assert info is not None
    lots, _, ok = compute_decimal_lot_size(info, "50000.00", entry, sl)
    assert ok is True
    assert lots == expected_cap


def test_decimal_sizing_rejects_oversized_min_lot_and_avoids_float_drift(mock_mt5: MockMT5) -> None:
    eu = mock_mt5.symbol_info("EURUSD.sd")
    assert eu is not None

    # Tiny target risk ($1.00): min_lot_risk = 0.01 * $219.00 = $2.19 > 1.5 * $1.00 ($1.50) -> HARD REJECT
    lots_rej, per_lot_rej, ok_rej = compute_decimal_lot_size(eu, "1.00", "1.08500", "1.08300")
    assert ok_rej is False
    assert lots_rej == Decimal("0")
    assert per_lot_rej == Decimal("219.00")

    # Binary float trap: 0.29 / 0.01 in IEEE-754 float -> 28.999999999999996 (math.floor = 28, wrong!)
    lots_exact, per_lot_exact, ok_exact = compute_decimal_lot_size(
        eu, "29.00", "1.08500", "1.08400", include_spread=False, commission_per_lot_usd="0.00"
    )
    assert ok_exact is True
    assert per_lot_exact == Decimal("100.00")
    assert lots_exact == Decimal("0.29")

    # 1.5x boundary: min_lot_risk = $3.00 == 1.5 * $2.00 -> accepted at vol_min (0.01)
    lots_edge, _, ok_edge = compute_decimal_lot_size(
        eu, "2.00", "1.08500", "1.08200", include_spread=False, commission_per_lot_usd="0.00"
    )
    assert ok_edge is True
    assert lots_edge == Decimal("0.01")
