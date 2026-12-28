"""[NEXUS] Symbol-agnostic FX risk manager with deterministic Decimal sizing.

Delegates instrument resolution, contract hydration, ATR/spread guards, and
ROUND_FLOOR lot-step math strictly to `instrument_registry.py`. Zero legacy
fixed-dollar offsets, zero artificial small-account lot caps, and strict
fail-closed defaults sourced from `config/instruments.json`.
"""

from __future__ import annotations

import datetime
from decimal import Decimal, ROUND_FLOOR
import json
import os
import time
from typing import Any

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None  # type: ignore[assignment]

try:
    from local_node.logger import log_error, log_info, log_warning
    from local_node.instrument_registry import (
        HydratedInstrument,
        InstrumentRegistry,
        InstrumentRegistryError,
        UnknownInstrumentError,
        compute_adaptive_sl_pad_decimal,
        compute_atr_decimal,
        compute_decimal_lot_size,
        round_price,
        select_conservative_tick_value,
        to_decimal,
        validate_sl_and_spread_guard,
    )
except ImportError:
    from logger import log_error, log_info, log_warning  # type: ignore[no-redef]
    from instrument_registry import (  # type: ignore[no-redef]
        HydratedInstrument,
        InstrumentRegistry,
        InstrumentRegistryError,
        UnknownInstrumentError,
        compute_adaptive_sl_pad_decimal,
        compute_atr_decimal,
        compute_decimal_lot_size,
        round_price,
        select_conservative_tick_value,
        to_decimal,
        validate_sl_and_spread_guard,
    )


BOT_STATE_FILE = "bot_state.json"
CIRCUIT_STATE_FILE = "auto_circuit_state.json"

# Backwards-compat shim ONLY: strictly 0.0 so untouched Phase 2/3 callers
# can never inject legacy fixed-dollar offsets onto FX prices.
ADDITIONAL_SL_BUFFER_USD = 0.0
MANUAL_MAX_RISK_CAP_PCT = 30.0
_UNPROTECTED_FALLBACK_PIPS = Decimal("30")
_GST_OFFSET = datetime.timedelta(hours=4)

_REGISTRY_CACHE: InstrumentRegistry | None = None


class SizingResult(dict):
    """Dict-compatible sizing response supporting `(lot_size, buffered_sl)` unpacking."""

    def __iter__(self):
        yield self.get("lot_size", 0.0)
        yield self.get("buffered_sl", 0.0)


def get_instrument_registry(force_reload: bool = False) -> InstrumentRegistry:
    """Return cached InstrumentRegistry loaded from config/instruments.json."""
    global _REGISTRY_CACHE
    if _REGISTRY_CACHE is None or force_reload:
        _REGISTRY_CACHE = InstrumentRegistry.load()
    return _REGISTRY_CACHE


def _read_seed_safety_defaults() -> dict[str, bool]:
    """Read seed-only safety booleans from config/instruments.json (fail closed)."""
    try:
        return get_instrument_registry().get_seed_bot_state_defaults()
    except Exception as exc:
        log_warning(f"[NEXUS] Could not read config seed defaults ({exc}); failing closed to False")
        return {
            "trading_enabled": False,
            "outbound_copy_enabled": False,
        }


def load_bot_state() -> dict[str, Any]:
    """Load runtime bot_state.json merged over single-source-of-truth config seed defaults."""
    seed = _read_seed_safety_defaults()
    default_state: dict[str, Any] = {
        "version": "nexus-v1",
        "node_role": os.getenv("NODE_ROLE", "NEXUS_MASTER"),
        "terminal_exe_path": os.getenv("MT5_PATH", "").strip(),
        "configured_symbol": "",
        "trading_enabled": bool(seed.get("trading_enabled", False)),
        "outbound_copy_enabled": bool(seed.get("outbound_copy_enabled", False)),
        "kill_switch": False,
        "circuit_reset_ts": 0.0,
        "last_processed_deal_ticket": 0,
        "risk_pct": 2.0,
        "auto_swarm_risk_pct": 2.0,
        "tp_preference": "TP2_DIRECT",
        "circuit_breaker_scope": "AUTO_ONLY_77XX",
        "max_consecutive_losses": 3,
        "max_daily_losses": 5,
        "max_daily_loss_pct": 10.0,
        "max_drawdown_pct": 20.0,
        "manual_max_loss_pct": MANUAL_MAX_RISK_CAP_PCT,
    }
    if os.path.exists(BOT_STATE_FILE):
        for _ in range(3):
            try:
                with open(BOT_STATE_FILE, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                if isinstance(saved, dict):
                    default_state.update(saved)
                break
            except Exception:
                time.sleep(0.03)
    return default_state


def save_bot_state(state: dict[str, Any]) -> None:
    """Persist bot_state.json atomically as BOM-free UTF-8 with LF line endings."""
    tmp = f"{BOT_STATE_FILE}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(state, f, indent=2)
            f.write("\n")
        for _ in range(5):
            try:
                os.replace(tmp, BOT_STATE_FILE)
                return
            except PermissionError:
                time.sleep(0.05)
        with open(BOT_STATE_FILE, "w", encoding="utf-8", newline="\n") as f:
            json.dump(state, f, indent=2)
            f.write("\n")
    except Exception as exc:
        log_warning(f"[NEXUS] save_bot_state notice: {exc}")
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass


def initialize_isolated_mt5(explicit_path: str = "") -> bool:
    """Fail-closed MT5 initializer enforcing explicit existing terminal_exe_path."""
    if mt5 is None:
        log_error("[NEXUS] [MT5 ISOLATION BLOCKED] MetaTrader5 package is unavailable")
        return False
    state = load_bot_state()
    target_path = (
        explicit_path
        or os.getenv("MT5_PATH", "")
        or str(state.get("terminal_exe_path") or "")
    ).strip()
    if not target_path or not os.path.exists(target_path):
        log_error(f"[NEXUS] [MT5 ISOLATION BLOCKED] Missing or invalid terminal_exe_path: '{target_path}'")
        return False
    ok = bool(mt5.initialize(path=target_path))
    if not ok:
        log_error(f"[NEXUS] [MT5 INIT FAILED] Path={target_path} | Error={mt5.last_error()}")
    return ok


def resolve_active_symbol(preferred: str = "") -> str:
    """Resolve explicit or configured FX symbol via registry. Never defaults silently."""
    candidate = str(preferred or "").strip()
    if not candidate:
        state = load_bot_state()
        cfg_sym = str(state.get("configured_symbol") or "").strip()
        if cfg_sym.upper() == "AUTO":
            cfg_sym = ""
        candidate = cfg_sym

    if not candidate:
        raise UnknownInstrumentError(
            "[NEXUS] Missing symbol identifier (empty/AUTO); refusing silent default"
        )

    registry = get_instrument_registry()
    cfg = registry.resolve(candidate)
    if mt5 is not None and hasattr(mt5, "symbol_select"):
        try:
            mt5.symbol_select(cfg.broker_symbol, True)
        except Exception:
            pass
    return cfg.broker_symbol


def _hydrate_symbol(symbol: str = "") -> HydratedInstrument:
    if mt5 is None:
        raise InstrumentRegistryError("[NEXUS] MetaTrader5 client is unavailable")
    resolved = resolve_active_symbol(symbol)
    return get_instrument_registry().hydrate(resolved, mt5_client=mt5)


def get_usd_per_dollar_move_per_lot(symbol: str = "") -> float:
    """Compat export: returns USD value per 1.0 price unit per 1.00 standard lot."""
    hydrated = _hydrate_symbol(symbol)
    return float(hydrated.usd_per_price_unit_per_lot)


def get_contract_size(symbol: str = "") -> float:
    """Return USD value per 1.0 price unit per 1.00 standard lot."""
    return get_usd_per_dollar_move_per_lot(symbol)


def get_m15_atr_decimal(symbol: str, period: int = 14) -> Decimal:
    """Compute exact closed-bar Decimal M15 ATR(period) excluding forming bar rates[-1]."""
    hydrated = _hydrate_symbol(symbol)
    rates = mt5.copy_rates_from_pos(hydrated.broker_symbol, mt5.TIMEFRAME_M15, 0, period + 2)
    return compute_atr_decimal(rates, period=period)


def get_m15_atr(symbol: str, period: int = 14) -> float:
    """Return closed-bar M15 ATR quantized strictly to broker `digits` (fails closed)."""
    hydrated = _hydrate_symbol(symbol)
    atr_dec = get_m15_atr_decimal(hydrated.broker_symbol, period=period)
    return float(round_price(atr_dec, hydrated.digits))


def get_intraday_poc_and_vwap(symbol: str) -> tuple[float, float]:
    """Compute intraday POC and VWAP quantized to broker `digits` using UTC/GST."""
    hydrated = _hydrate_symbol(symbol)
    rates = mt5.copy_rates_from_pos(hydrated.broker_symbol, mt5.TIMEFRAME_M15, 0, 96)
    if rates is None or len(rates) == 0:
        mid = round_price((hydrated.bid + hydrated.ask) / Decimal("2"), hydrated.digits)
        return float(mid), float(mid)

    now_gst = datetime.datetime.now(datetime.timezone.utc) + _GST_OFFSET
    today_date = now_gst.date()

    today_bars = []
    for bar in rates:
        bar_gst = (
            datetime.datetime.fromtimestamp(int(bar["time"]), datetime.timezone.utc)
            + _GST_OFFSET
        )
        if bar_gst.date() == today_date:
            today_bars.append(bar)

    if len(today_bars) < 4:
        today_bars = list(rates[-32:])

    pv_sum = Decimal("0")
    vol_sum = Decimal("0")
    buckets: dict[Decimal, Decimal] = {}
    bucket_size = hydrated.pip_size

    for bar in today_bars:
        high = to_decimal(bar["high"], field_name="bar.high")
        low = to_decimal(bar["low"], field_name="bar.low")
        close = to_decimal(bar["close"], field_name="bar.close")
        typical = (high + low + close) / Decimal("3")
        raw_vol = to_decimal(bar["tick_volume"], field_name="bar.tick_volume")
        vol = raw_vol if raw_vol > Decimal("0") else Decimal("1")
        pv_sum += typical * vol
        vol_sum += vol
        step_idx = (typical / bucket_size).to_integral_value()
        b_key = round_price(step_idx * bucket_size, hydrated.digits)
        buckets[b_key] = buckets.get(b_key, Decimal("0")) + vol

    if vol_sum > Decimal("0"):
        vwap_dec = round_price(pv_sum / vol_sum, hydrated.digits)
    else:
        vwap_dec = round_price(today_bars[-1]["close"], hydrated.digits)
    poc_dec = max(buckets.items(), key=lambda item: item[1])[0] if buckets else vwap_dec
    return float(poc_dec), float(vwap_dec)


def compute_adaptive_sl_pad(
    symbol: str,
    additional_buffer_usd: float = ADDITIONAL_SL_BUFFER_USD,
    raw_risk_dist: float = 0.0,
    is_auto_swarm: bool = False,
) -> tuple[float, float, float]:
    """Compute ATR- and spread-normalized SL pad quantized strictly to broker `digits`."""
    if additional_buffer_usd and float(additional_buffer_usd) != 0.0:
        log_warning(
            f"[NEXUS] Ignoring non-zero legacy additional_buffer_usd={additional_buffer_usd} "
            f"for {symbol}; using ATR/spread-normalized FX padding only"
        )
    registry = get_instrument_registry()
    hydrated = _hydrate_symbol(symbol)
    atr_dec = get_m15_atr_decimal(hydrated.broker_symbol)
    pad_dec = compute_adaptive_sl_pad_decimal(
        hydrated,
        atr_dec,
        raw_risk_dist=to_decimal(raw_risk_dist, field_name="raw_risk_dist"),
        is_auto_swarm=is_auto_swarm,
        defaults=registry.defaults,
    )
    spread_q = round_price(hydrated.spread_price, hydrated.digits)
    atr_q = round_price(atr_dec, hydrated.digits)
    return float(pad_dec), float(spread_q), float(atr_q)


def adjust_entry_for_spread(
    symbol: str,
    raw_entry: Any,
    order_type: Any = None,
) -> tuple[float, float]:
    """Adjust pending order entry by live broker spread using Decimal and exact `digits`."""
    hydrated = _hydrate_symbol(symbol)
    if isinstance(raw_entry, str) and not isinstance(order_type, str):
        raw_entry, order_type = order_type, raw_entry

    entry_dec = to_decimal(raw_entry, field_name="raw_entry")
    spread_dec = hydrated.spread_price
    ot = str(order_type or "").upper().strip()

    if ot in ("BUY_LIMIT", "BUY_STOP"):
        adjusted = entry_dec + spread_dec
    elif ot in ("SELL_LIMIT", "SELL_STOP"):
        adjusted = entry_dec - spread_dec
    else:
        adjusted = entry_dec

    return float(round_price(adjusted, hydrated.digits)), float(
        round_price(spread_dec, hydrated.digits)
    )


def _position_usd_per_unit(symbol: str, s_info: Any) -> tuple[Decimal, Decimal]:
    """Return `(usd_per_price_unit_per_lot, pip_size)` for an open position."""
    tick_size = to_decimal(s_info.trade_tick_size, field_name=f"{symbol}.trade_tick_size")
    tick_val = select_conservative_tick_value(
        getattr(s_info, "trade_tick_value_loss", 0),
        s_info.trade_tick_value,
    )
    usd_per_unit = tick_val / tick_size
    try:
        pip_size = get_instrument_registry().resolve(symbol).pip_size
    except UnknownInstrumentError:
        digits = int(getattr(s_info, "digits", 5))
        point = to_decimal(s_info.point, field_name=f"{symbol}.point")
        pip_size = point * Decimal("10") if digits in (3, 5) else point
    return usd_per_unit, pip_size


def calculate_resulting_equity(symbol: str = "") -> float:
    """Compute True Safe Equity `max(0.0, safe_eq)` using conservative FX tick value."""
    del symbol  # Portfolio-wide across all open positions.
    if mt5 is None:
        return 0.0
    acc = mt5.account_info()
    if not acc:
        return 0.0

    balance = to_decimal(acc.balance, field_name="account.balance")
    equity = to_decimal(acc.equity, field_name="account.equity")

    positions = mt5.positions_get()
    if not positions:
        return round(float(max(Decimal("0"), min(balance, equity))), 2)

    risk_from_current_equity = Decimal("0")
    net_sl_pnl_vs_balance = Decimal("0")

    for pos in positions:
        s_info = mt5.symbol_info(pos.symbol)
        if not s_info:
            continue
        usd_per_unit, pip_size = _position_usd_per_unit(pos.symbol, s_info)
        vol = to_decimal(pos.volume, field_name="position.volume")
        open_p = to_decimal(pos.price_open, field_name="position.price_open")
        cur_p = to_decimal(pos.price_current, field_name="position.price_current")
        sl_p = to_decimal(pos.sl, field_name="position.sl")
        is_buy = pos.type == mt5.POSITION_TYPE_BUY

        if sl_p > Decimal("0"):
            if is_buy:
                dist_from_cur = max(Decimal("0"), cur_p - sl_p)
                risk_from_current_equity += dist_from_cur * vol * usd_per_unit
                net_sl_pnl_vs_balance += (sl_p - open_p) * vol * usd_per_unit
            else:
                dist_from_cur = max(Decimal("0"), sl_p - cur_p)
                risk_from_current_equity += dist_from_cur * vol * usd_per_unit
                net_sl_pnl_vs_balance += (open_p - sl_p) * vol * usd_per_unit
        else:
            fallback_dist = _UNPROTECTED_FALLBACK_PIPS * pip_size
            fallback_risk = fallback_dist * vol * usd_per_unit
            risk_from_current_equity += fallback_risk
            net_sl_pnl_vs_balance -= fallback_risk

    eq_after_sl = equity - risk_from_current_equity
    bal_after_sl = balance + net_sl_pnl_vs_balance
    safe_eq = min(eq_after_sl, bal_after_sl)
    return round(float(max(Decimal("0"), safe_eq)), 2)


def calculate_dynamic_position_size(
    symbol: str,
    entry_price: float,
    raw_sl: float,
    is_buy: bool = True,
    risk_pct: float = 2.0,
    confidence_score: int = 75,
    atr_multiplier: float = 0.0,
    lot_override: float = 0.0,
    additional_buffer_usd: float = ADDITIONAL_SL_BUFFER_USD,
    base_risk_pct: float | None = None,
    sender_contract_size: float = 0.0,
    is_auto_swarm: bool = False,
    *,
    include_spread: bool = True,
    commission_per_lot_usd: float | None = None,
) -> SizingResult:
    """Compute FX position size via deterministic Decimal + ROUND_FLOOR and strict guards."""
    del sender_contract_size  # Receiver copier path removed in single-node MVP.
    if additional_buffer_usd and float(additional_buffer_usd) != 0.0:
        log_warning(
            f"[NEXUS] Ignoring non-zero legacy additional_buffer_usd={additional_buffer_usd} "
            f"for {symbol}; using ATR/spread-normalized FX padding only"
        )

    registry = get_instrument_registry()
    hydrated = _hydrate_symbol(symbol)

    active_risk_dec = to_decimal(
        base_risk_pct if base_risk_pct is not None else risk_pct,
        field_name="risk_pct",
    )
    eff_risk_dec = (
        round(active_risk_dec * Decimal("0.5"), 2)
        if int(confidence_score) < 60
        else round(active_risk_dec, 2)
    )
    eff_risk_float = float(eff_risk_dec)

    entry_dec = to_decimal(entry_price, field_name="entry_price")
    raw_sl_dec = to_decimal(raw_sl, field_name="raw_sl")

    def _rejected(
        reason: str,
        *,
        buffered_sl: Decimal = raw_sl_dec,
        pad_price: Decimal = Decimal("0"),
        per_lot_risk: Decimal = Decimal("0"),
        min_lot_risk: Decimal = Decimal("0"),
        spread_ratio: Decimal | None = None,
    ) -> SizingResult:
        return SizingResult(
            {
                "accepted": False,
                "lot_size": 0.0,
                "buffered_sl": float(round_price(buffered_sl, hydrated.digits)),
                "effective_risk_pct": eff_risk_float,
                "pad_price": float(round_price(pad_price, hydrated.digits)),
                "pad_usd": float(round_price(pad_price, hydrated.digits)),
                "per_lot_risk_usd": round(float(per_lot_risk), 2),
                "min_lot_risk_usd": round(float(min_lot_risk), 2),
                "actual_risk_usd": 0.0,
                "spread_included": include_spread,
                "spread_to_atr_ratio": float(spread_ratio) if spread_ratio is not None else None,
                "reject_reason": reason,
            }
        )

    try:
        atr_dec = get_m15_atr_decimal(hydrated.broker_symbol)
    except ValueError as exc:
        reason = "INVALID_ATR" if "INVALID_ATR" in str(exc) else "INSUFFICIENT_BARS"
        return _rejected(reason)

    raw_risk_dist = abs(entry_dec - raw_sl_dec)
    pad_dec = compute_adaptive_sl_pad_decimal(
        hydrated,
        atr_dec,
        raw_risk_dist=raw_risk_dist,
        is_auto_swarm=is_auto_swarm,
        defaults=registry.defaults,
    )
    if atr_multiplier and float(atr_multiplier) > 0:
        custom_pad = round_price(
            to_decimal(atr_multiplier, field_name="atr_multiplier") * atr_dec,
            hydrated.digits,
        )
        pad_dec = max(pad_dec, custom_pad)

    buffered_sl_dec = (
        round_price(raw_sl_dec - pad_dec, hydrated.digits)
        if is_buy
        else round_price(raw_sl_dec + pad_dec, hydrated.digits)
    )

    guard = validate_sl_and_spread_guard(
        hydrated,
        entry_dec,
        buffered_sl_dec,
        m15_atr=atr_dec,
        max_spread_to_atr_ratio=registry.max_spread_to_atr_ratio,
        min_sl_atr_multiplier=registry.min_sl_atr_multiplier,
    )
    if not guard.passed:
        return _rejected(
            guard.reason,
            buffered_sl=buffered_sl_dec,
            pad_price=pad_dec,
            spread_ratio=guard.spread_to_atr_ratio,
        )

    comm_dec = (
        to_decimal(commission_per_lot_usd, field_name="commission_per_lot_usd")
        if commission_per_lot_usd is not None
        else hydrated.config.commission_per_lot_usd
    )
    spread_for_risk = hydrated.spread_price if include_spread else Decimal("0")
    sl_distance = abs(entry_dec - buffered_sl_dec)

    if lot_override and float(lot_override) > 0:
        override_dec = to_decimal(lot_override, field_name="lot_override")
        floored_steps = (override_dec / hydrated.volume_step).to_integral_value(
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
        per_lot_risk = (
            ((sl_distance + spread_for_risk) / hydrated.trade_tick_size)
            * hydrated.conservative_tick_value
        ) + comm_dec
        min_lot_risk = hydrated.volume_min * per_lot_risk
        actual_risk = lots * per_lot_risk
        return SizingResult(
            {
                "accepted": True,
                "lot_size": float(lots),
                "buffered_sl": float(buffered_sl_dec),
                "effective_risk_pct": eff_risk_float,
                "pad_price": float(pad_dec),
                "pad_usd": float(pad_dec),
                "per_lot_risk_usd": round(float(per_lot_risk), 2),
                "min_lot_risk_usd": round(float(min_lot_risk), 2),
                "actual_risk_usd": round(float(actual_risk), 2),
                "spread_included": include_spread,
                "spread_to_atr_ratio": float(guard.spread_to_atr_ratio)
                if guard.spread_to_atr_ratio is not None
                else None,
                "reject_reason": "",
            }
        )

    safe_equity = to_decimal(calculate_resulting_equity(hydrated.broker_symbol), field_name="safe_equity")
    target_risk_usd = safe_equity * (eff_risk_dec / Decimal("100"))

    outcome = compute_decimal_lot_size(
        hydrated,
        target_risk_usd,
        entry_dec,
        buffered_sl_dec,
        include_spread=include_spread,
        commission_per_lot_usd=comm_dec,
        max_min_lot_risk_multiplier=registry.max_min_lot_risk_multiplier,
    )
    if not outcome.accepted:
        return _rejected(
            outcome.reject_reason,
            buffered_sl=buffered_sl_dec,
            pad_price=pad_dec,
            per_lot_risk=outcome.per_lot_risk_usd,
            min_lot_risk=outcome.min_lot_risk_usd,
            spread_ratio=guard.spread_to_atr_ratio,
        )

    return SizingResult(
        {
            "accepted": True,
            "lot_size": float(outcome.lots),
            "buffered_sl": float(buffered_sl_dec),
            "effective_risk_pct": eff_risk_float,
            "pad_price": float(pad_dec),
            "pad_usd": float(pad_dec),
            "per_lot_risk_usd": round(float(outcome.per_lot_risk_usd), 2),
            "min_lot_risk_usd": round(float(outcome.min_lot_risk_usd), 2),
            "actual_risk_usd": round(float(outcome.actual_risk_usd), 2),
            "spread_included": outcome.spread_included,
            "spread_to_atr_ratio": float(guard.spread_to_atr_ratio)
            if guard.spread_to_atr_ratio is not None
            else None,
            "reject_reason": "",
        }
    )


def enforce_manual_30pct_loss_cap(
    symbol: str = "",
    max_loss_pct: float = MANUAL_MAX_RISK_CAP_PCT,
) -> list[str]:
    """Option A Manual Auto-Armor (Magic == 0): balance-anchored SL ONLY when curSL == 0.

    100% respects any manual position that already has `SL > 0` (never overwrites
    or force-closes). Computes risk per lot strictly from live FX
    `trade_tick_value_loss` / `trade_tick_size`.
    """
    del symbol  # Applies to all unprotected manual positions across the account.
    if mt5 is None:
        return []
    state = load_bot_state()
    cap_pct = to_decimal(
        state.get("manual_max_loss_pct", max_loss_pct or MANUAL_MAX_RISK_CAP_PCT),
        field_name="manual_max_loss_pct",
    )
    acc = mt5.account_info()
    if not acc:
        return []
    balance = to_decimal(acc.balance, field_name="account.balance")
    if balance <= Decimal("0"):
        return []

    max_risk_usd = balance * (cap_pct / Decimal("100"))
    positions = mt5.positions_get()
    actions: list[str] = []

    for pos in positions or []:
        if int(pos.magic) != 0:
            continue
        if pos.sl and to_decimal(pos.sl, field_name="position.sl") > Decimal("0"):
            continue

        s_info = mt5.symbol_info(pos.symbol)
        if not s_info:
            continue
        try:
            usd_per_unit, _ = _position_usd_per_unit(pos.symbol, s_info)
        except ValueError:
            log_warning(f"[NEXUS] [MANUAL AUTO-ARMOR] Invalid tick value for {pos.symbol}; skipping #{pos.ticket}")
            continue

        denom = to_decimal(pos.volume, field_name="position.volume") * usd_per_unit
        if denom <= Decimal("0"):
            continue

        digits = int(s_info.digits)
        max_sl_dist = max_risk_usd / denom
        open_p = to_decimal(pos.price_open, field_name="position.price_open")
        is_buy = pos.type == mt5.POSITION_TYPE_BUY
        emergency_sl_dec = (
            round_price(open_p - max_sl_dist, digits)
            if is_buy
            else round_price(open_p + max_sl_dist, digits)
        )
        emergency_sl = float(emergency_sl_dec)

        mod_req = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": pos.ticket,
            "symbol": pos.symbol,
            "sl": emergency_sl,
            "tp": pos.tp,
        }
        res = mt5.order_send(mod_req)
        if res and res.retcode == mt5.TRADE_RETCODE_DONE:
            msg = (
                f"Injected initial {float(cap_pct)}% balance-anchored SL "
                f"({emergency_sl:.{digits}f}) on unprotected Manual Ticket #{pos.ticket} ({pos.symbol})"
            )
            log_info(f"[NEXUS] [MANUAL AUTO-ARMOR] {msg}")
            actions.append(msg)

    return actions
