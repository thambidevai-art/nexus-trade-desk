"""Offline MT5 mock fixtures for Nexus Quant Desk FX unit tests.

Grounded in verified EquitiSecurities-Live broker contract probes:
- EURUSD.sd (eu, enabled): 5 digits, USD-quoted, vol_max=50.0, fill_mask=2 (IOC)
- EURGBP.sd (eg, enabled, MEAN_REVERSION_PREFERRED): 5 digits, GBP-quoted, vol_max=50.0, fill_mask=2 (IOC)
- USDJPY.sd (uj, enabled=False): 3 digits, JPY-quoted, vol_max=150.0, fill_mask=2 (IOC)
- GBPUSD.sd (gu, conversion cross): 5 digits, USD-quoted, vol_max=50.0, fill_mask=2 (IOC)

Pure Python stdlib (zero numpy/MetaTrader5 runtime dependency) so tests stay fast
on both local PC and the 3.61 GB usable RAM VPS.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import pytest


MT5_ORDER_TYPE_BUY = 0
MT5_ORDER_TYPE_SELL = 1

MT5_ORDER_FILLING_FOK = 0
MT5_ORDER_FILLING_IOC = 1
MT5_ORDER_FILLING_RETURN = 2

SYMBOL_FILLING_FOK = 1
SYMBOL_FILLING_IOC = 2

MT5_TIMEFRAME_M15 = 15
MT5_TIMEFRAME_H1 = 60
MT5_TIMEFRAME_H4 = 240
MT5_TIMEFRAME_D1 = 1440


@dataclass(frozen=True)
class MockSymbolInfo:
    canonical: str
    broker_symbol: str
    name: str
    digits: int
    point: float
    trade_tick_size: float
    trade_tick_value: float
    trade_tick_value_loss: float
    trade_contract_size: float
    stops_level: int
    freeze_level: int
    filling_mode: int
    volume_min: float
    volume_step: float
    volume_max: float
    bid: float
    ask: float
    spread: int
    currency_base: str
    currency_profit: str
    currency_margin: str
    # Nexus declarative FX metadata
    alias: str
    enabled: bool
    pip_size: float
    commission_per_lot_usd: float
    style_bias: str = "TREND_AND_PULLBACK"


@dataclass(frozen=True)
class MockTick:
    bid: float
    ask: float
    last: float
    time: int


def _build_deterministic_bars(
    base_price: float,
    step_price: float,
    range_price: float,
    digits: int,
    count: int = 30,
    start_ts: int = 1766700000,
    timeframe_sec: int = 900,
) -> list[dict]:
    """Build deterministic OHLCV bars with distinct closed `rates[-2]` and forming `rates[-1]`."""
    bars: list[dict] = []
    for i in range(count):
        drift = step_price * ((i % 5) - 2)
        o = round(base_price + drift, digits)
        if i == count - 2:
            # Clearly distinguishable CLOSED bar (rates[-2]): bullish wick rejection
            c = round(o + range_price * 0.40, digits)
            h = round(c + range_price * 0.25, digits)
            l = round(o - range_price * 0.90, digits)
            vol = 420
        elif i == count - 1:
            # Clearly distinguishable FORMING bar (rates[-1]): extreme unclosed spike
            c = round(o - range_price * 1.10, digits)
            h = round(o + range_price * 0.15, digits)
            l = round(c - range_price * 0.85, digits)
            vol = 77
        else:
            direction = 1.0 if i % 2 == 0 else -1.0
            c = round(o + direction * range_price * 0.35, digits)
            h = round(max(o, c) + range_price * 0.30, digits)
            l = round(min(o, c) - range_price * 0.30, digits)
            vol = 200 + (i * 5)

        bars.append(
            {
                "time": start_ts + (i * timeframe_sec),
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "tick_volume": vol,
            }
        )
    return bars


FX_PROFILES: dict[str, MockSymbolInfo] = {
    "EURUSD": MockSymbolInfo(
        canonical="EURUSD",
        broker_symbol="EURUSD.sd",
        name="EURUSD.sd",
        digits=5,
        point=1e-05,
        trade_tick_size=1e-05,
        trade_tick_value=1.0,
        trade_tick_value_loss=1.0,
        trade_contract_size=100000.0,
        stops_level=0,
        freeze_level=0,
        filling_mode=2,
        volume_min=0.01,
        volume_step=0.01,
        volume_max=50.0,
        bid=1.08500,
        ask=1.08512,
        spread=12,
        currency_base="EUR",
        currency_profit="USD",
        currency_margin="EUR",
        alias="eu",
        enabled=True,
        pip_size=0.0001,
        commission_per_lot_usd=7.00,
        style_bias="TREND_AND_PULLBACK",
    ),
    "EURGBP": MockSymbolInfo(
        canonical="EURGBP",
        broker_symbol="EURGBP.sd",
        name="EURGBP.sd",
        digits=5,
        point=1e-05,
        trade_tick_size=1e-05,
        trade_tick_value=1.27814,
        trade_tick_value_loss=1.27962,
        trade_contract_size=100000.0,
        stops_level=0,
        freeze_level=0,
        filling_mode=2,
        volume_min=0.01,
        volume_step=0.01,
        volume_max=50.0,
        bid=0.85200,
        ask=0.85214,
        spread=14,
        currency_base="EUR",
        currency_profit="GBP",
        currency_margin="EUR",
        alias="eg",
        enabled=True,
        pip_size=0.0001,
        commission_per_lot_usd=7.00,
        style_bias="MEAN_REVERSION_PREFERRED",
    ),
    "USDJPY": MockSymbolInfo(
        canonical="USDJPY",
        broker_symbol="USDJPY.sd",
        name="USDJPY.sd",
        digits=3,
        point=0.001,
        trade_tick_size=0.001,
        trade_tick_value=0.61724585,
        trade_tick_value_loss=0.61772627,
        trade_contract_size=100000.0,
        stops_level=0,
        freeze_level=0,
        filling_mode=2,
        volume_min=0.01,
        volume_step=0.01,
        volume_max=150.0,
        bid=154.000,
        ask=154.015,
        spread=15,
        currency_base="USD",
        currency_profit="JPY",
        currency_margin="USD",
        alias="uj",
        enabled=False,
        pip_size=0.01,
        commission_per_lot_usd=7.00,
        style_bias="TREND_AND_PULLBACK",
    ),
    "GBPUSD": MockSymbolInfo(
        canonical="GBPUSD",
        broker_symbol="GBPUSD.sd",
        name="GBPUSD.sd",
        digits=5,
        point=1e-05,
        trade_tick_size=1e-05,
        trade_tick_value=1.0,
        trade_tick_value_loss=1.0,
        trade_contract_size=100000.0,
        stops_level=0,
        freeze_level=0,
        filling_mode=2,
        volume_min=0.01,
        volume_step=0.01,
        volume_max=50.0,
        bid=1.27800,
        ask=1.27812,
        spread=12,
        currency_base="GBP",
        currency_profit="USD",
        currency_margin="GBP",
        alias="gu",
        enabled=False,
        pip_size=0.0001,
        commission_per_lot_usd=7.00,
        style_bias="CONVERSION_CROSS",
    ),
}

DEFAULT_BAR_SPECS: dict[str, tuple[float, float, float]] = {
    # (base_price, step_price, range_price) -> realistic M15 bar ranges
    "EURUSD": (1.08500, 0.00020, 0.00080),  # ~8.0 pips M15 ATR
    "EURGBP": (0.85200, 0.00015, 0.00070),  # ~7.0 pips M15 ATR
    "USDJPY": (154.000, 0.020, 0.090),      # ~9.0 pips M15 ATR
    "GBPUSD": (1.27800, 0.00020, 0.00085),  # ~8.5 pips M15 ATR
}


class MockMT5:
    """Drop-in offline fake for MT5 functions accepting canonical or broker `.sd` names."""

    ORDER_TYPE_BUY = MT5_ORDER_TYPE_BUY
    ORDER_TYPE_SELL = MT5_ORDER_TYPE_SELL
    ORDER_FILLING_FOK = MT5_ORDER_FILLING_FOK
    ORDER_FILLING_IOC = MT5_ORDER_FILLING_IOC
    ORDER_FILLING_RETURN = MT5_ORDER_FILLING_RETURN
    TIMEFRAME_M15 = MT5_TIMEFRAME_M15
    TIMEFRAME_H1 = MT5_TIMEFRAME_H1
    TIMEFRAME_H4 = MT5_TIMEFRAME_H4
    TIMEFRAME_D1 = MT5_TIMEFRAME_D1

    def __init__(self, profiles: dict[str, MockSymbolInfo], bars_by_symbol: dict[str, list[dict]]) -> None:
        self._profiles = profiles
        self._bars = bars_by_symbol
        self._alias_map: dict[str, str] = {}
        for canonical, info in profiles.items():
            self._alias_map[canonical] = canonical
            self._alias_map[info.broker_symbol] = canonical

    def _resolve(self, symbol: str) -> str | None:
        return self._alias_map.get(symbol)

    def symbol_info(self, symbol: str) -> MockSymbolInfo | None:
        key = self._resolve(symbol)
        return self._profiles.get(key) if key is not None else None

    def symbol_info_tick(self, symbol: str) -> MockTick | None:
        info = self.symbol_info(symbol)
        if info is None:
            return None
        bars = self._bars.get(info.canonical, [])
        ts = int(bars[-1]["time"]) if bars else 1766700000
        return MockTick(bid=info.bid, ask=info.ask, last=info.bid, time=ts)

    def copy_rates_from_pos(self, symbol: str, timeframe: int, start_pos: int, count: int) -> list[dict] | None:
        key = self._resolve(symbol)
        bars = self._bars.get(key) if key is not None else None
        if bars is None or count <= 0:
            return None
        if start_pos == 0:
            return list(bars[-count:])
        end_idx = len(bars) - start_pos
        if end_idx <= 0:
            return []
        return list(bars[max(0, end_idx - count) : end_idx])

    def order_calc_profit(
        self,
        action: int,
        symbol: str,
        volume: float,
        price_open: float,
        price_close: float,
    ) -> float | None:
        info = self.symbol_info(symbol)
        if info is None:
            return None
        p_open = Decimal(str(price_open))
        p_close = Decimal(str(price_close))
        tick_size = Decimal(str(info.trade_tick_size))
        tick_value = Decimal(str(info.trade_tick_value))
        vol = Decimal(str(volume))
        delta = (p_close - p_open) if action == MT5_ORDER_TYPE_BUY else (p_open - p_close)
        profit = (delta / tick_size) * tick_value * vol
        return float(profit)


@pytest.fixture
def fx_symbol_profiles() -> dict[str, MockSymbolInfo]:
    return dict(FX_PROFILES)


@pytest.fixture
def eurusd_bars() -> list[dict]:
    base, step, rng = DEFAULT_BAR_SPECS["EURUSD"]
    return _build_deterministic_bars(base, step, rng, FX_PROFILES["EURUSD"].digits)


@pytest.fixture
def eurgbp_bars() -> list[dict]:
    base, step, rng = DEFAULT_BAR_SPECS["EURGBP"]
    return _build_deterministic_bars(base, step, rng, FX_PROFILES["EURGBP"].digits)


@pytest.fixture
def usdjpy_bars() -> list[dict]:
    base, step, rng = DEFAULT_BAR_SPECS["USDJPY"]
    return _build_deterministic_bars(base, step, rng, FX_PROFILES["USDJPY"].digits)


@pytest.fixture
def gbpusd_bars() -> list[dict]:
    base, step, rng = DEFAULT_BAR_SPECS["GBPUSD"]
    return _build_deterministic_bars(base, step, rng, FX_PROFILES["GBPUSD"].digits)


@pytest.fixture
def mock_mt5(
    fx_symbol_profiles: dict[str, MockSymbolInfo],
    eurusd_bars: list[dict],
    eurgbp_bars: list[dict],
    usdjpy_bars: list[dict],
    gbpusd_bars: list[dict],
) -> MockMT5:
    return MockMT5(
        profiles=fx_symbol_profiles,
        bars_by_symbol={
            "EURUSD": eurusd_bars,
            "EURGBP": eurgbp_bars,
            "USDJPY": usdjpy_bars,
            "GBPUSD": gbpusd_bars,
        },
    )
