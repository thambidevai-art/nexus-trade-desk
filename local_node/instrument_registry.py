"""[NEXUS] Symbol-agnostic FX instrument registry and deterministic Decimal math core.

Pure Python stdlib module (zero top-level MetaTrader5 import) so offline pytest
runs cleanly on both local PC and the 3.61 GB usable RAM VPS. MetaTrader5 is
imported lazily only inside `InstrumentRegistry.hydrate()` when no `mt5_client`
is injected.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_HALF_UP
import json
import numbers
import os
from pathlib import Path
from typing import Any, Mapping, Sequence


ORDER_FILLING_FOK = 0
ORDER_FILLING_IOC = 1
ORDER_FILLING_RETURN = 2

SYMBOL_FILLING_FOK = 1
SYMBOL_FILLING_IOC = 2

ENV_INSTRUMENTS_PATH = "NEXUS_INSTRUMENTS_PATH"

DEFAULT_MAX_SPREAD_TO_ATR_RATIO = Decimal("0.22")
DEFAULT_MIN_SL_ATR_MULTIPLIER = Decimal("1.0")
DEFAULT_MAX_MIN_LOT_RISK_MULTIPLIER = Decimal("1.5")


class InstrumentRegistryError(ValueError):
    """Base fail-closed error for Nexus instrument registry operations."""


class UnknownInstrumentError(InstrumentRegistryError):
    """Raised when a symbol or alias is empty, whitespace, or not registered."""


class InstrumentConfigError(InstrumentRegistryError):
    """Raised when instruments.json fails schema or invariant validation."""


def to_decimal(value: Any, *, field_name: str = "value") -> Decimal:
    """Convert numeric input (including NumPy scalars) to a finite Decimal."""
    if (
        isinstance(value, bool)
        or (type(value).__module__ == "numpy" and type(value).__name__ in ("bool_", "bool"))
        or value is None
    ):
        raise ValueError(f"Invalid numeric value for {field_name}: {value!r}")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, numbers.Integral):
        dec = Decimal(int(value))
    elif isinstance(value, numbers.Real):
        dec = Decimal(str(float(value)))
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(f"Empty numeric string for {field_name}")
        try:
            dec = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(f"Cannot parse Decimal for {field_name}: {value!r}") from exc
    else:
        raise ValueError(f"Unsupported type for {field_name}: {type(value).__name__}")

    if not dec.is_finite():
        raise ValueError(f"Non-finite Decimal for {field_name}: {value!r}")
    return dec


def _require_positive_decimal(value: Any, field_name: str) -> Decimal:
    dec = to_decimal(value, field_name=field_name)
    if dec <= Decimal("0"):
        raise InstrumentConfigError(f"{field_name} must be > 0, got {dec}")
    return dec


def _require_non_negative_decimal(value: Any, field_name: str) -> Decimal:
    dec = to_decimal(value, field_name=field_name)
    if dec < Decimal("0"):
        raise InstrumentConfigError(f"{field_name} must be >= 0, got {dec}")
    return dec


def _require_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise InstrumentConfigError(f"{field_name} must be a boolean, got {value!r}")
    return value


def resolve_instruments_config_path(explicit_path: str | Path | None = None) -> Path:
    """Resolve instruments.json strictly without silent fallback on explicit paths.

    Precedence:
      1. `explicit_path` (if provided and non-empty; fail closed if missing)
      2. `NEXUS_INSTRUMENTS_PATH` env var (if set and non-empty; fail closed if missing)
      3. `Path(__file__).resolve().parent / "config" / "instruments.json"` (02-Live layout)
      4. `Path(__file__).resolve().parent.parent / "config" / "instruments.json"` (01-Repo layout)
    """
    if explicit_path is not None and str(explicit_path).strip():
        candidate = Path(str(explicit_path).strip())
        if not candidate.is_file():
            raise FileNotFoundError(
                f"[NEXUS] Explicit instruments config not found: {candidate}"
            )
        return candidate

    env_path = os.getenv(ENV_INSTRUMENTS_PATH, "").strip()
    if env_path:
        candidate = Path(env_path)
        if not candidate.is_file():
            raise FileNotFoundError(
                f"[NEXUS] {ENV_INSTRUMENTS_PATH} points to missing file: {candidate}"
            )
        return candidate

    module_dir = Path(__file__).resolve().parent
    candidates = [
        module_dir / "config" / "instruments.json",
        module_dir.parent / "config" / "instruments.json",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    checked = ", ".join(str(p) for p in candidates)
    raise FileNotFoundError(
        f"[NEXUS] Could not locate config/instruments.json. Checked: {checked}"
    )


def resolve_filling_mode(filling_mask: int) -> int:
    """Resolve MT5 order filling mode dynamically from broker bitmask.

    Precedence: IOC (bit 2) -> FOK (bit 1) -> RETURN (2).
    """
    if isinstance(filling_mask, bool) or not isinstance(filling_mask, int):
        raise ValueError(f"filling_mask must be an integer, got {filling_mask!r}")
    if filling_mask & SYMBOL_FILLING_IOC:
        return ORDER_FILLING_IOC
    if filling_mask & SYMBOL_FILLING_FOK:
        return ORDER_FILLING_FOK
    return ORDER_FILLING_RETURN


def select_conservative_tick_value(
    trade_tick_value_loss: Any,
    trade_tick_value: Any,
) -> Decimal:
    """Prefer `trade_tick_value_loss` when `> 0`; fallback to `trade_tick_value`."""
    loss_tv = to_decimal(trade_tick_value_loss, field_name="trade_tick_value_loss")
    if loss_tv > Decimal("0"):
        return loss_tv
    base_tv = to_decimal(trade_tick_value, field_name="trade_tick_value")
    if base_tv > Decimal("0"):
        return base_tv
    raise ValueError(
        f"Invalid tick value: loss={loss_tv}, base={base_tv} (at least one must be > 0)"
    )


def round_price(price: Any, digits: int) -> Decimal:
    """Quantize a price to exact broker `digits` using ROUND_HALF_UP."""
    if isinstance(digits, bool) or not isinstance(digits, int) or digits < 0:
        raise ValueError(f"digits must be an integer >= 0, got {digits!r}")
    dec = to_decimal(price, field_name="price")
    quantum = Decimal("1").scaleb(-digits)
    return dec.quantize(quantum, rounding=ROUND_HALF_UP)


def _extract_bar_field(bar: Any, key: str) -> Any:
    if isinstance(bar, Mapping):
        return bar[key]
    try:
        return bar[key]
    except Exception:
        return getattr(bar, key)


def compute_atr_decimal(rates: Sequence[Any] | None, period: int = 14) -> Decimal:
    """Compute exact Decimal ATR strictly over closed bars (excluding forming `rates[-1]`).

    Fails closed with ValueError if `period <= 0`, `rates is None`,
    `len(rates) < period + 2`, or computed ATR is `<= 0`.
    """
    if isinstance(period, bool) or not isinstance(period, int) or period <= 0:
        raise ValueError(f"INVALID_PERIOD: period must be > 0, got {period!r}")
    if rates is None:
        raise ValueError(f"INSUFFICIENT_BARS: rates is None (need >= {period + 2})")
    bar_list = list(rates)
    if len(bar_list) < period + 2:
        raise ValueError(
            f"INSUFFICIENT_BARS: need >= {period + 2} bars for closed-bar ATR({period}), got {len(bar_list)}"
        )

    closed = bar_list[:-1]
    window = closed[-(period + 1) :]
    trs: list[Decimal] = []
    for idx in range(1, len(window)):
        high = to_decimal(_extract_bar_field(window[idx], "high"), field_name="bar.high")
        low = to_decimal(_extract_bar_field(window[idx], "low"), field_name="bar.low")
        prev_close = to_decimal(
            _extract_bar_field(window[idx - 1], "close"),
            field_name="bar.prev_close",
        )
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)

    atr = sum(trs, Decimal("0")) / Decimal(period)
    if atr <= Decimal("0"):
        raise ValueError(f"INVALID_ATR: computed ATR must be > 0, got {atr}")
    return atr


def validate_spread_to_atr(
    live_spread: Any,
    m15_atr: Any,
    max_ratio: Decimal = DEFAULT_MAX_SPREAD_TO_ATR_RATIO,
) -> tuple[bool, str, Decimal | None]:
    """Fail-closed spread-to-ATR compression check (`ratio <= max_ratio` passes)."""
    spread_dec = to_decimal(live_spread, field_name="live_spread")
    atr_dec = to_decimal(m15_atr, field_name="m15_atr")
    cap_dec = to_decimal(max_ratio, field_name="max_ratio")

    if cap_dec <= Decimal("0"):
        return False, "INVALID_RATIO_CAP", None
    if spread_dec < Decimal("0"):
        return False, "INVALID_SPREAD", None
    if atr_dec <= Decimal("0"):
        return False, "INVALID_ATR", None

    ratio = spread_dec / atr_dec
    if ratio > cap_dec:
        return False, "SPREAD_COMPRESSED", ratio
    return True, "OK", ratio


@dataclass(frozen=True)
class InstrumentConfig:
    canonical: str
    broker_symbol: str
    alias: str
    enabled: bool
    role: str
    style_bias: str
    digits: int
    pip_size: Decimal
    min_ladder_pips: Decimal
    round_handle_steps: tuple[Decimal, ...]
    max_spread_pips: Decimal
    commission_per_lot_usd: Decimal
    currency_base: str
    currency_quote: str
    currency_signs: Mapping[str, int]
    session_window_gst: Mapping[str, str]
    macro_lenses: tuple[str, ...]
    calendar_currencies: tuple[str, ...]
    intervention_ceiling: Decimal | None = None
    cron_minute_offset: int | None = None

    @property
    def is_tradable(self) -> bool:
        """True only for enabled TRADING pairs (excludes CONVERSION_CROSS)."""
        return self.enabled and self.role.upper() == "TRADING"


@dataclass(frozen=True)
class IntermarketFeedConfig:
    key: str
    source_priority: tuple[str, ...]
    broker_symbol: str | None
    yahoo_symbol: str | None
    stale_on_fallback: bool


@dataclass(frozen=True)
class HydratedInstrument:
    config: InstrumentConfig
    broker_symbol: str
    digits: int
    point: Decimal
    pip_size: Decimal
    trade_tick_size: Decimal
    trade_tick_value: Decimal
    trade_tick_value_loss: Decimal
    trade_contract_size: Decimal
    stops_level: int
    freeze_level: int
    filling_mode_mask: int
    filling_mode: int
    volume_min: Decimal
    volume_step: Decimal
    volume_max: Decimal
    bid: Decimal
    ask: Decimal
    spread_price: Decimal
    spread_pips: Decimal
    currency_base: str
    currency_profit: str
    currency_margin: str

    @property
    def conservative_tick_value(self) -> Decimal:
        return select_conservative_tick_value(
            self.trade_tick_value_loss,
            self.trade_tick_value,
        )

    @property
    def usd_per_price_unit_per_lot(self) -> Decimal:
        return self.conservative_tick_value / self.trade_tick_size

    @property
    def usd_per_pip_per_lot(self) -> Decimal:
        return (self.pip_size / self.trade_tick_size) * self.conservative_tick_value


@dataclass(frozen=True)
class DecimalSizingOutcome:
    accepted: bool
    lots: Decimal
    per_lot_risk_usd: Decimal
    min_lot_risk_usd: Decimal
    target_risk_usd: Decimal
    actual_risk_usd: Decimal
    sl_distance: Decimal
    spread_included: bool
    spread_price: Decimal
    commission_per_lot_usd: Decimal
    reject_reason: str


@dataclass(frozen=True)
class GuardCheckResult:
    passed: bool
    reason: str
    spread_to_atr_ratio: Decimal | None
    m15_atr: Decimal | None
    live_spread: Decimal


def validate_sl_and_spread_guard(
    hydrated: HydratedInstrument,
    entry_price: Any,
    stop_loss: Any,
    *,
    m15_atr: Any | None = None,
    bars: Sequence[Any] | None = None,
    atr_period: int = 14,
    max_spread_to_atr_ratio: Decimal = DEFAULT_MAX_SPREAD_TO_ATR_RATIO,
    min_sl_atr_multiplier: Decimal = DEFAULT_MIN_SL_ATR_MULTIPLIER,
    check_max_spread_pips: bool = False,
) -> GuardCheckResult:
    """Enforce Python-side spread-to-ATR and minimum SL floor (critical when stops_level==0)."""
    live_spread = hydrated.spread_price
    if m15_atr is None:
        if bars is None or len(bars) < atr_period + 2:
            return GuardCheckResult(
                passed=False,
                reason="INSUFFICIENT_BARS",
                spread_to_atr_ratio=None,
                m15_atr=None,
                live_spread=live_spread,
            )
        try:
            atr_dec = compute_atr_decimal(bars, period=atr_period)
        except ValueError as exc:
            reason = "INVALID_ATR" if "INVALID_ATR" in str(exc) else "INSUFFICIENT_BARS"
            return GuardCheckResult(
                passed=False,
                reason=reason,
                spread_to_atr_ratio=None,
                m15_atr=None,
                live_spread=live_spread,
            )
    else:
        atr_dec = to_decimal(m15_atr, field_name="m15_atr")
        if atr_dec <= Decimal("0"):
            return GuardCheckResult(
                passed=False,
                reason="INVALID_ATR",
                spread_to_atr_ratio=None,
                m15_atr=atr_dec,
                live_spread=live_spread,
            )

    ratio_ok, ratio_reason, ratio = validate_spread_to_atr(
        live_spread,
        atr_dec,
        max_ratio=max_spread_to_atr_ratio,
    )
    if not ratio_ok:
        return GuardCheckResult(
            passed=False,
            reason=ratio_reason,
            spread_to_atr_ratio=ratio,
            m15_atr=atr_dec,
            live_spread=live_spread,
        )

    if check_max_spread_pips and hydrated.spread_pips > hydrated.config.max_spread_pips:
        return GuardCheckResult(
            passed=False,
            reason="SPREAD_EXCEEDS_MAX_PIPS",
            spread_to_atr_ratio=ratio,
            m15_atr=atr_dec,
            live_spread=live_spread,
        )

    entry_dec = to_decimal(entry_price, field_name="entry_price")
    sl_dec = to_decimal(stop_loss, field_name="stop_loss")
    min_atr_mult = to_decimal(min_sl_atr_multiplier, field_name="min_sl_atr_multiplier")
    if min_atr_mult <= Decimal("0"):
        return GuardCheckResult(
            passed=False,
            reason="INVALID_SL_MULTIPLIER",
            spread_to_atr_ratio=ratio,
            m15_atr=atr_dec,
            live_spread=live_spread,
        )

    sl_dist = abs(entry_dec - sl_dec)
    broker_min_dist = Decimal(max(0, hydrated.stops_level)) * hydrated.point
    min_sl_dist = max(min_atr_mult * atr_dec, broker_min_dist)
    if sl_dist < min_sl_dist:
        return GuardCheckResult(
            passed=False,
            reason="SL_TOO_TIGHT",
            spread_to_atr_ratio=ratio,
            m15_atr=atr_dec,
            live_spread=live_spread,
        )

    return GuardCheckResult(
        passed=True,
        reason="OK",
        spread_to_atr_ratio=ratio,
        m15_atr=atr_dec,
        live_spread=live_spread,
    )


def compute_decimal_lot_size(
    hydrated: HydratedInstrument,
    target_risk_usd: Any,
    entry_price: Any,
    stop_loss: Any,
    *,
    include_spread: bool = True,
    commission_per_lot_usd: Any | None = None,
    max_min_lot_risk_multiplier: Decimal = DEFAULT_MAX_MIN_LOT_RISK_MULTIPLIER,
) -> DecimalSizingOutcome:
    """Compute deterministic Decimal + ROUND_FLOOR lot size in broker `volume_step` multiples.

    Uses `conservative_tick_value / trade_tick_size`, optional spread accounting
    (`include_spread=True` by default so callers never double-count), round-trip
    commission, hard `min_lot_risk <= 1.5x target_risk` rejection, and zero
    artificial small-account lot caps.
    """
    target = to_decimal(target_risk_usd, field_name="target_risk_usd")
    entry = to_decimal(entry_price, field_name="entry_price")
    sl = to_decimal(stop_loss, field_name="stop_loss")
    max_mult = to_decimal(
        max_min_lot_risk_multiplier,
        field_name="max_min_lot_risk_multiplier",
    )
    spread_price = hydrated.spread_price if include_spread else Decimal("0")
    commission = (
        to_decimal(commission_per_lot_usd, field_name="commission_per_lot_usd")
        if commission_per_lot_usd is not None
        else hydrated.config.commission_per_lot_usd
    )
    sl_dist = abs(entry - sl)

    def _reject(reason: str, per_lot: Decimal = Decimal("0"), min_lot_risk: Decimal = Decimal("0")) -> DecimalSizingOutcome:
        return DecimalSizingOutcome(
            accepted=False,
            lots=Decimal("0"),
            per_lot_risk_usd=per_lot,
            min_lot_risk_usd=min_lot_risk,
            target_risk_usd=target,
            actual_risk_usd=Decimal("0"),
            sl_distance=sl_dist,
            spread_included=include_spread,
            spread_price=spread_price,
            commission_per_lot_usd=commission,
            reject_reason=reason,
        )

    if target <= Decimal("0"):
        return _reject("INVALID_TARGET_RISK")
    if sl_dist <= Decimal("0"):
        return _reject("INVALID_SL_DISTANCE")
    if max_mult <= Decimal("0"):
        return _reject("INVALID_MIN_LOT_MULTIPLIER")
    if commission < Decimal("0"):
        return _reject("INVALID_COMMISSION")
    if hydrated.trade_tick_size <= Decimal("0"):
        return _reject("INVALID_TICK_SIZE")
    if (
        hydrated.volume_min <= Decimal("0")
        or hydrated.volume_step <= Decimal("0")
        or hydrated.volume_max < hydrated.volume_min
    ):
        return _reject("INVALID_VOLUME_SPEC")

    try:
        tick_value = hydrated.conservative_tick_value
    except ValueError:
        return _reject("INVALID_TICK_VALUE")

    total_price_risk = sl_dist + spread_price
    per_lot_risk = ((total_price_risk / hydrated.trade_tick_size) * tick_value) + commission
    if per_lot_risk <= Decimal("0"):
        return _reject("INVALID_PER_LOT_RISK", per_lot=per_lot_risk)

    min_lot_risk = hydrated.volume_min * per_lot_risk
    if min_lot_risk > (max_mult * target):
        return _reject(
            "MIN_LOT_RISK_EXCEEDS_CAP",
            per_lot=per_lot_risk,
            min_lot_risk=min_lot_risk,
        )

    floored_steps = (target / per_lot_risk / hydrated.volume_step).to_integral_value(
        rounding=ROUND_FLOOR
    )
    lots = floored_steps * hydrated.volume_step

    if lots < hydrated.volume_min:
        lots = hydrated.volume_min
    if lots > hydrated.volume_max:
        max_steps = (hydrated.volume_max / hydrated.volume_step).to_integral_value(
            rounding=ROUND_FLOOR
        )
        lots = max_steps * hydrated.volume_step

    lots = lots.quantize(hydrated.volume_step, rounding=ROUND_FLOOR)
    actual_risk = lots * per_lot_risk
    return DecimalSizingOutcome(
        accepted=True,
        lots=lots,
        per_lot_risk_usd=per_lot_risk,
        min_lot_risk_usd=min_lot_risk,
        target_risk_usd=target,
        actual_risk_usd=actual_risk,
        sl_distance=sl_dist,
        spread_included=include_spread,
        spread_price=spread_price,
        commission_per_lot_usd=commission,
        reject_reason="",
    )


def _get_default_dec(defaults: Mapping[str, Any] | None, key: str, fallback: str) -> Decimal:
    if defaults is not None and key in defaults:
        return to_decimal(defaults[key], field_name=f"defaults.{key}")
    return Decimal(fallback)


def compute_adaptive_sl_pad_decimal(
    hydrated: HydratedInstrument,
    m15_atr: Any,
    *,
    raw_risk_dist: Any = Decimal("0"),
    is_auto_swarm: bool = False,
    defaults: Mapping[str, Any] | None = None,
) -> Decimal:
    """Compute ATR- and spread-normalized SL pad quantized to symbol digits."""
    atr_dec = to_decimal(m15_atr, field_name="m15_atr")
    if atr_dec <= Decimal("0"):
        raise ValueError(f"INVALID_ATR: m15_atr must be > 0, got {atr_dec}")
    raw_dist = to_decimal(raw_risk_dist, field_name="raw_risk_dist")
    if raw_dist < Decimal("0"):
        raise ValueError(f"raw_risk_dist must be >= 0, got {raw_dist}")

    spread = hydrated.spread_price
    pre_spread_mult = _get_default_dec(defaults, "pre_padded_spread_multiplier", "2.0")
    pad_spread_mult = _get_default_dec(defaults, "sl_pad_spread_multiplier", "3.0")

    if is_auto_swarm:
        auto_pre_thr = _get_default_dec(defaults, "auto_swarm_pre_padded_atr_threshold", "1.5")
        auto_sweep_mult = _get_default_dec(defaults, "auto_swarm_sweep_floor_atr_multiplier", "0.25")
        auto_pad_mult = _get_default_dec(defaults, "auto_swarm_sl_pad_atr_multiplier", "0.5")
        if raw_dist > Decimal("0") and raw_dist >= (auto_pre_thr * atr_dec):
            pad = (pre_spread_mult * spread) + (auto_sweep_mult * atr_dec)
        else:
            pad = (pad_spread_mult * spread) + (auto_pad_mult * atr_dec)
    else:
        pre_thr = _get_default_dec(defaults, "pre_padded_atr_threshold", "1.15")
        pad_atr_mult = _get_default_dec(defaults, "sl_pad_atr_multiplier", "0.35")
        if raw_dist > Decimal("0") and raw_dist >= (pre_thr * atr_dec):
            pad = pre_spread_mult * spread
        else:
            pad = (pad_spread_mult * spread) + (pad_atr_mult * atr_dec)

    return round_price(pad, hydrated.digits)


def compute_wick_thresholds(
    hydrated: HydratedInstrument,
    m15_atr: Any,
    *,
    defaults: Mapping[str, Any] | None = None,
) -> dict[str, Decimal]:
    """Compute ATR-normalized wick-rejection thresholds quantized to symbol digits."""
    atr_dec = to_decimal(m15_atr, field_name="m15_atr")
    if atr_dec <= Decimal("0"):
        raise ValueError(f"INVALID_ATR: m15_atr must be > 0, got {atr_dec}")

    zone_mult = _get_default_dec(defaults, "wick_zone_tol_atr_multiplier", "0.3")
    min_wick_mult = _get_default_dec(defaults, "wick_min_size_atr_multiplier", "0.15")
    close_buf_mult = _get_default_dec(defaults, "wick_close_buffer_atr_multiplier", "0.1")

    return {
        "zone_tol": round_price(zone_mult * atr_dec, hydrated.digits),
        "min_wick_size": round_price(min_wick_mult * atr_dec, hydrated.digits),
        "close_buffer": round_price(close_buf_mult * atr_dec, hydrated.digits),
    }


def compute_proximity_gate(
    hydrated: HydratedInstrument,
    m15_atr: Any,
    *,
    defaults: Mapping[str, Any] | None = None,
) -> Decimal:
    """Compute ATR-normalized virtual trap proximity gate quantized to symbol digits."""
    atr_dec = to_decimal(m15_atr, field_name="m15_atr")
    if atr_dec <= Decimal("0"):
        raise ValueError(f"INVALID_ATR: m15_atr must be > 0, got {atr_dec}")
    prox_mult = _get_default_dec(defaults, "virtual_proximity_atr_multiplier", "0.35")
    return round_price(prox_mult * atr_dec, hydrated.digits)


def compute_pending_to_market_band(
    hydrated: HydratedInstrument,
    m15_atr: Any,
    *,
    defaults: Mapping[str, Any] | None = None,
) -> Decimal:
    """Compute ATR-normalized pending-to-market conversion band quantized to symbol digits."""
    atr_dec = to_decimal(m15_atr, field_name="m15_atr")
    if atr_dec <= Decimal("0"):
        raise ValueError(f"INVALID_ATR: m15_atr must be > 0, got {atr_dec}")
    band_mult = _get_default_dec(defaults, "pending_to_market_atr_multiplier", "0.2")
    return round_price(band_mult * atr_dec, hydrated.digits)


def compute_ladder_min_spacing(
    hydrated: HydratedInstrument,
    m15_atr: Any,
    *,
    defaults: Mapping[str, Any] | None = None,
) -> Decimal:
    """Compute structural ladder minimum spacing: max(mult * ATR, min_ladder_pips * pip_size)."""
    atr_dec = to_decimal(m15_atr, field_name="m15_atr")
    if atr_dec <= Decimal("0"):
        raise ValueError(f"INVALID_ATR: m15_atr must be > 0, got {atr_dec}")
    spacing_mult = _get_default_dec(defaults, "ladder_min_spacing_atr_multiplier", "0.75")
    atr_spacing = spacing_mult * atr_dec
    pip_floor = hydrated.config.min_ladder_pips * hydrated.pip_size
    return round_price(max(atr_spacing, pip_floor), hydrated.digits)


class InstrumentRegistry:
    """Declarative registry backed by config/instruments.json and live MT5 symbol specs."""

    def __init__(
        self,
        *,
        config_path: Path,
        schema_version: str,
        desk_name: str,
        defaults: dict[str, Any],
        instruments: dict[str, InstrumentConfig],
        intermarket_feeds: dict[str, IntermarketFeedConfig],
    ) -> None:
        self.config_path = config_path
        self.schema_version = schema_version
        self.desk_name = desk_name
        self.defaults = defaults
        self._instruments = instruments
        self._intermarket_feeds = intermarket_feeds
        self._lookup: dict[str, str] = {}
        for canonical, cfg in instruments.items():
            self._lookup[canonical.upper()] = canonical
            self._lookup[cfg.broker_symbol.upper()] = canonical
            self._lookup[cfg.alias.upper()] = canonical

    @classmethod
    def load(cls, config_path: str | Path | None = None) -> "InstrumentRegistry":
        resolved = resolve_instruments_config_path(config_path)
        try:
            raw = json.loads(resolved.read_text(encoding="utf-8"))
        except Exception as exc:
            raise InstrumentConfigError(
                f"[NEXUS] Failed to parse instruments config {resolved}: {exc}"
            ) from exc

        if not isinstance(raw, dict):
            raise InstrumentConfigError("instruments.json root must be a JSON object")

        defaults_raw = raw.get("defaults")
        instruments_raw = raw.get("instruments")
        feeds_raw = raw.get("intermarket_feeds", {})
        if not isinstance(defaults_raw, dict):
            raise InstrumentConfigError("instruments.json missing valid 'defaults' object")
        if not isinstance(instruments_raw, dict) or not instruments_raw:
            raise InstrumentConfigError("instruments.json missing non-empty 'instruments' object")
        if not isinstance(feeds_raw, dict):
            raise InstrumentConfigError("instruments.json 'intermarket_feeds' must be an object")

        # Validate critical global safety & sizing defaults
        default_trading_enabled = _require_bool(
            defaults_raw.get("default_trading_enabled"),
            "defaults.default_trading_enabled",
        )
        default_outbound_copy_enabled = _require_bool(
            defaults_raw.get("default_outbound_copy_enabled"),
            "defaults.default_outbound_copy_enabled",
        )
        max_spread_to_atr_ratio = _require_positive_decimal(
            defaults_raw.get("max_spread_to_atr_ratio"),
            "defaults.max_spread_to_atr_ratio",
        )
        min_sl_atr_multiplier = _require_positive_decimal(
            defaults_raw.get("min_sl_atr_multiplier"),
            "defaults.min_sl_atr_multiplier",
        )
        max_min_lot_risk_multiplier = _require_positive_decimal(
            defaults_raw.get("max_min_lot_risk_multiplier"),
            "defaults.max_min_lot_risk_multiplier",
        )
        default_commission = _require_non_negative_decimal(
            defaults_raw.get("default_commission_per_lot_usd"),
            "defaults.default_commission_per_lot_usd",
        )

        validated_defaults = dict(defaults_raw)
        validated_defaults["default_trading_enabled"] = default_trading_enabled
        validated_defaults["default_outbound_copy_enabled"] = default_outbound_copy_enabled
        validated_defaults["max_spread_to_atr_ratio"] = max_spread_to_atr_ratio
        validated_defaults["min_sl_atr_multiplier"] = min_sl_atr_multiplier
        validated_defaults["max_min_lot_risk_multiplier"] = max_min_lot_risk_multiplier
        validated_defaults["default_commission_per_lot_usd"] = default_commission

        seen_keys: set[str] = set()
        instruments: dict[str, InstrumentConfig] = {}

        for key, item in instruments_raw.items():
            if not isinstance(item, dict):
                raise InstrumentConfigError(f"Instrument '{key}' must be an object")

            canonical = str(item.get("canonical") or key).strip().upper()
            broker_symbol = str(item.get("broker_symbol") or "").strip()
            alias = str(item.get("alias") or "").strip().lower()
            role = str(item.get("role") or "TRADING").strip().upper()
            style_bias = str(item.get("style_bias") or "TREND_AND_PULLBACK").strip().upper()
            enabled = _require_bool(item.get("enabled"), f"{canonical}.enabled")

            if not canonical or not broker_symbol or not alias:
                raise InstrumentConfigError(
                    f"Instrument '{key}' requires non-empty canonical, broker_symbol, and alias"
                )
            for token in (canonical.upper(), broker_symbol.upper(), alias.upper()):
                if token in seen_keys:
                    raise InstrumentConfigError(
                        f"Duplicate instrument identifier '{token}' in {resolved}"
                    )
                seen_keys.add(token)

            digits = item.get("digits")
            if isinstance(digits, bool) or not isinstance(digits, int) or digits < 0:
                raise InstrumentConfigError(f"{canonical}.digits must be integer >= 0")

            pip_size = _require_positive_decimal(item.get("pip_size"), f"{canonical}.pip_size")
            min_ladder_pips = _require_positive_decimal(
                item.get("min_ladder_pips"),
                f"{canonical}.min_ladder_pips",
            )
            max_spread_pips = _require_positive_decimal(
                item.get("max_spread_pips"),
                f"{canonical}.max_spread_pips",
            )

            raw_steps = item.get("round_handle_steps")
            if not isinstance(raw_steps, list) or not raw_steps:
                raise InstrumentConfigError(
                    f"{canonical}.round_handle_steps must be a non-empty list"
                )
            round_handle_steps = tuple(
                _require_positive_decimal(s, f"{canonical}.round_handle_steps[]")
                for s in raw_steps
            )

            raw_comm = item.get("commission_per_lot_usd")
            commission = (
                default_commission
                if raw_comm is None
                else _require_non_negative_decimal(
                    raw_comm,
                    f"{canonical}.commission_per_lot_usd",
                )
            )

            raw_ceiling = item.get("intervention_ceiling")
            intervention_ceiling = (
                None
                if raw_ceiling is None
                else _require_positive_decimal(
                    raw_ceiling,
                    f"{canonical}.intervention_ceiling",
                )
            )

            raw_cron = item.get("cron_minute_offset")
            cron_offset: int | None
            if raw_cron is None:
                cron_offset = None
            elif isinstance(raw_cron, bool) or not isinstance(raw_cron, int) or not (0 <= raw_cron <= 59):
                raise InstrumentConfigError(
                    f"{canonical}.cron_minute_offset must be int 0..59 or null"
                )
            else:
                cron_offset = raw_cron

            macro_lenses = tuple(str(x).strip() for x in item.get("macro_lenses", []) if str(x).strip())
            calendar_currencies = tuple(
                str(x).strip().upper()
                for x in item.get("calendar_currencies", [])
                if str(x).strip()
            )
            currency_signs_raw = item.get("currency_signs", {})
            if not isinstance(currency_signs_raw, dict):
                raise InstrumentConfigError(f"{canonical}.currency_signs must be an object")
            currency_signs = {str(k).upper(): int(v) for k, v in currency_signs_raw.items()}

            session_window_raw = item.get("session_window_gst", {})
            if not isinstance(session_window_raw, dict):
                raise InstrumentConfigError(f"{canonical}.session_window_gst must be an object")
            session_window_gst = {str(k): str(v) for k, v in session_window_raw.items()}

            instruments[canonical] = InstrumentConfig(
                canonical=canonical,
                broker_symbol=broker_symbol,
                alias=alias,
                enabled=enabled,
                role=role,
                style_bias=style_bias,
                digits=digits,
                pip_size=pip_size,
                min_ladder_pips=min_ladder_pips,
                round_handle_steps=round_handle_steps,
                max_spread_pips=max_spread_pips,
                commission_per_lot_usd=commission,
                currency_base=str(item.get("currency_base") or "").upper(),
                currency_quote=str(item.get("currency_quote") or "").upper(),
                currency_signs=currency_signs,
                session_window_gst=session_window_gst,
                macro_lenses=macro_lenses,
                calendar_currencies=calendar_currencies,
                intervention_ceiling=intervention_ceiling,
                cron_minute_offset=cron_offset,
            )

        intermarket_feeds: dict[str, IntermarketFeedConfig] = {}
        for feed_key, feed_item in feeds_raw.items():
            if not isinstance(feed_item, dict):
                raise InstrumentConfigError(f"intermarket_feeds.{feed_key} must be an object")
            fk = str(feed_key).strip().upper()
            priority_raw = feed_item.get("source_priority", [])
            if not isinstance(priority_raw, list) or not priority_raw:
                raise InstrumentConfigError(
                    f"intermarket_feeds.{fk}.source_priority must be a non-empty list"
                )
            broker_sym = feed_item.get("broker_symbol")
            yahoo_sym = feed_item.get("yahoo_symbol")
            intermarket_feeds[fk] = IntermarketFeedConfig(
                key=fk,
                source_priority=tuple(str(p).strip().upper() for p in priority_raw),
                broker_symbol=str(broker_sym).strip() if broker_sym is not None and str(broker_sym).strip() else None,
                yahoo_symbol=str(yahoo_sym).strip() if yahoo_sym is not None and str(yahoo_sym).strip() else None,
                stale_on_fallback=bool(feed_item.get("stale_on_fallback", True)),
            )

        return cls(
            config_path=resolved,
            schema_version=str(raw.get("schema_version") or "1.0"),
            desk_name=str(raw.get("desk_name") or "NEXUS"),
            defaults=validated_defaults,
            instruments=instruments,
            intermarket_feeds=intermarket_feeds,
        )

    @property
    def default_trading_enabled(self) -> bool:
        return bool(self.defaults["default_trading_enabled"])

    @property
    def default_outbound_copy_enabled(self) -> bool:
        return bool(self.defaults["default_outbound_copy_enabled"])

    @property
    def max_spread_to_atr_ratio(self) -> Decimal:
        return self.defaults["max_spread_to_atr_ratio"]

    @property
    def min_sl_atr_multiplier(self) -> Decimal:
        return self.defaults["min_sl_atr_multiplier"]

    @property
    def max_min_lot_risk_multiplier(self) -> Decimal:
        return self.defaults["max_min_lot_risk_multiplier"]

    @property
    def default_commission_per_lot_usd(self) -> Decimal:
        return self.defaults["default_commission_per_lot_usd"]

    def get_seed_bot_state_defaults(self) -> dict[str, bool]:
        """Seed-only defaults for fresh bot_state.json (never live override)."""
        return {
            "trading_enabled": self.default_trading_enabled,
            "outbound_copy_enabled": self.default_outbound_copy_enabled,
        }

    def resolve(self, symbol_or_alias: str | None) -> InstrumentConfig:
        """Resolve canonical symbol, broker symbol, or alias. Fails closed on empty/unknown."""
        if not isinstance(symbol_or_alias, str):
            raise UnknownInstrumentError(
                f"[NEXUS] Unknown or invalid instrument identifier: {symbol_or_alias!r}"
            )
        token = symbol_or_alias.strip().upper()
        if not token:
            raise UnknownInstrumentError("[NEXUS] Empty instrument identifier is forbidden")
        canonical = self._lookup.get(token)
        if canonical is None:
            raise UnknownInstrumentError(
                f"[NEXUS] Instrument '{symbol_or_alias}' is not registered in {self.config_path.name}"
            )
        return self._instruments[canonical]

    def resolve_tradable(self, symbol_or_alias: str | None) -> InstrumentConfig:
        """Resolve only enabled TRADING instruments (rejects disabled and CONVERSION_CROSS)."""
        cfg = self.resolve(symbol_or_alias)
        if not cfg.is_tradable:
            raise InstrumentRegistryError(
                f"[NEXUS] Instrument '{cfg.canonical}' is not tradable "
                f"(enabled={cfg.enabled}, role={cfg.role})"
            )
        return cfg

    def get_enabled_instruments(self) -> list[InstrumentConfig]:
        return [cfg for cfg in self._instruments.values() if cfg.is_tradable]

    def get_all_instruments(self) -> list[InstrumentConfig]:
        return list(self._instruments.values())

    def get_active_macro_lenses(self) -> list[str]:
        """Return unique ordered macro lenses strictly for enabled TRADING instruments."""
        lenses: list[str] = []
        seen: set[str] = set()
        for cfg in self.get_enabled_instruments():
            for lens in cfg.macro_lenses:
                if lens not in seen:
                    seen.add(lens)
                    lenses.append(lens)
        return lenses

    def get_intermarket_feed(self, key: str) -> IntermarketFeedConfig:
        token = str(key or "").strip().upper()
        if token not in self._intermarket_feeds:
            raise UnknownInstrumentError(
                f"[NEXUS] Unknown intermarket feed key: {key!r}"
            )
        return self._intermarket_feeds[token]

    def get_all_intermarket_feeds(self) -> dict[str, IntermarketFeedConfig]:
        return dict(self._intermarket_feeds)

    def hydrate(
        self,
        symbol_or_alias: str | None,
        mt5_client: Any | None = None,
    ) -> HydratedInstrument:
        """Hydrate declarative config with live MT5 symbol_info() specs.

        Allows disabled pairs and CONVERSION_CROSS instruments (e.g. GBPUSD)
        so conversion math and offline tests work seamlessly. Fails closed on
        unknown symbols or invalid broker contract fields.
        """
        cfg = self.resolve(symbol_or_alias)
        client = mt5_client
        if client is None:
            import MetaTrader5 as client  # type: ignore[no-redef]

        info = client.symbol_info(cfg.broker_symbol)
        if info is None:
            raise InstrumentRegistryError(
                f"[NEXUS] MT5 symbol_info('{cfg.broker_symbol}') returned None for {cfg.canonical}"
            )

        digits = int(info.digits)
        if digits < 0:
            raise InstrumentRegistryError(f"{cfg.broker_symbol}: invalid digits={digits}")

        point = to_decimal(info.point, field_name=f"{cfg.broker_symbol}.point")
        tick_size = to_decimal(
            info.trade_tick_size,
            field_name=f"{cfg.broker_symbol}.trade_tick_size",
        )
        tick_value = to_decimal(
            info.trade_tick_value,
            field_name=f"{cfg.broker_symbol}.trade_tick_value",
        )
        tick_value_loss = to_decimal(
            getattr(info, "trade_tick_value_loss", 0),
            field_name=f"{cfg.broker_symbol}.trade_tick_value_loss",
        )
        contract_size = to_decimal(
            info.trade_contract_size,
            field_name=f"{cfg.broker_symbol}.trade_contract_size",
        )
        vol_min = to_decimal(info.volume_min, field_name=f"{cfg.broker_symbol}.volume_min")
        vol_step = to_decimal(info.volume_step, field_name=f"{cfg.broker_symbol}.volume_step")
        vol_max = to_decimal(info.volume_max, field_name=f"{cfg.broker_symbol}.volume_max")
        bid = to_decimal(info.bid, field_name=f"{cfg.broker_symbol}.bid")
        ask = to_decimal(info.ask, field_name=f"{cfg.broker_symbol}.ask")

        if point <= Decimal("0"):
            raise InstrumentRegistryError(f"{cfg.broker_symbol}: point must be > 0, got {point}")
        if tick_size <= Decimal("0"):
            raise InstrumentRegistryError(
                f"{cfg.broker_symbol}: trade_tick_size must be > 0, got {tick_size}"
            )
        # Validate conservative tick value fails closed if both loss & base are <= 0
        select_conservative_tick_value(tick_value_loss, tick_value)

        if vol_min <= Decimal("0"):
            raise InstrumentRegistryError(
                f"{cfg.broker_symbol}: volume_min must be > 0, got {vol_min}"
            )
        if vol_step <= Decimal("0"):
            raise InstrumentRegistryError(
                f"{cfg.broker_symbol}: volume_step must be > 0, got {vol_step}"
            )
        if vol_max < vol_min:
            raise InstrumentRegistryError(
                f"{cfg.broker_symbol}: volume_max ({vol_max}) < volume_min ({vol_min})"
            )
        if bid <= Decimal("0"):
            raise InstrumentRegistryError(f"{cfg.broker_symbol}: bid must be > 0, got {bid}")
        if ask < bid:
            raise InstrumentRegistryError(
                f"{cfg.broker_symbol}: ask ({ask}) < bid ({bid})"
            )

        filling_mask = int(getattr(info, "filling_mode", 0))
        stops_level = int(getattr(info, "stops_level", 0))
        freeze_level = int(getattr(info, "freeze_level", 0))
        spread_price = ask - bid
        spread_pips = spread_price / cfg.pip_size

        return HydratedInstrument(
            config=cfg,
            broker_symbol=str(getattr(info, "name", cfg.broker_symbol) or cfg.broker_symbol),
            digits=digits,
            point=point,
            pip_size=cfg.pip_size,
            trade_tick_size=tick_size,
            trade_tick_value=tick_value,
            trade_tick_value_loss=tick_value_loss,
            trade_contract_size=contract_size,
            stops_level=stops_level,
            freeze_level=freeze_level,
            filling_mode_mask=filling_mask,
            filling_mode=resolve_filling_mode(filling_mask),
            volume_min=vol_min,
            volume_step=vol_step,
            volume_max=vol_max,
            bid=bid,
            ask=ask,
            spread_price=spread_price,
            spread_pips=spread_pips,
            currency_base=str(getattr(info, "currency_base", cfg.currency_base) or cfg.currency_base).upper(),
            currency_profit=str(getattr(info, "currency_profit", cfg.currency_quote) or cfg.currency_quote).upper(),
            currency_margin=str(getattr(info, "currency_margin", cfg.currency_base) or cfg.currency_base).upper(),
        )
