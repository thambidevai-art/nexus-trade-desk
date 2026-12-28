"""[NEXUS] Forensic trade ledger, decision vault, and multi-symbol performance bookkeeper.

Pure stdlib + InstrumentRegistry precision (zero top-level MetaTrader5 import).
Supports dual-layout imports (`local_node.*` in 01-Repo and bare imports in
flattened `02-Live\\`), timezone-aware UTC/GST timestamps, exact broker-digit
FX price quantization, and Planned-vs-Actual fill-variance journaling.
"""

from __future__ import annotations

import csv
import datetime
from decimal import Decimal
import glob
import json
import os
from typing import Any

try:
    from local_node.instrument_registry import (
        InstrumentRegistry,
        UnknownInstrumentError,
        round_price,
        to_decimal,
    )
    from local_node.logger import log_error, log_info, log_warning
except ImportError:
    from instrument_registry import (  # type: ignore[no-redef]
        InstrumentRegistry,
        UnknownInstrumentError,
        round_price,
        to_decimal,
    )
    from logger import log_error, log_info, log_warning  # type: ignore[no-redef]


LEDGER_FILE = "swarm_ledger.csv"
VAULT_DIR = "decision_vault"
GST_OFFSET = datetime.timedelta(hours=4)
GST_TZ = datetime.timezone(GST_OFFSET)

LEGACY_LEDGER_HEADERS = [
    "Timestamp_GST",
    "Source",
    "Trigger_Reason",
    "Event_Type",
    "Scenario_Name",
    "Symbol",
    "Order_Type",
    "Entry",
    "SL",
    "TP",
    "Lot_Size",
    "Confidence",
    "Risk_Pct",
    "RR_Ratio",
    "Realized_PnL_USD",
    "Reason",
    "Magic",
]

FILL_VARIANCE_HEADERS = [
    "Actual_Fill_Price",
    "Slippage_Pts",
    "Spread_Comm_Drag_USD",
    "Exit_Reason",
]

LEDGER_HEADERS = LEGACY_LEDGER_HEADERS + FILL_VARIANCE_HEADERS

DEFAULT_FX_FALLBACK_DIGITS = 5
_REGISTRY_CACHE: InstrumentRegistry | None = None


def _now_gst() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).astimezone(GST_TZ)


def _get_registry() -> InstrumentRegistry | None:
    global _REGISTRY_CACHE
    if _REGISTRY_CACHE is None:
        try:
            _REGISTRY_CACHE = InstrumentRegistry.load()
        except Exception:
            return None
    return _REGISTRY_CACHE


def _require_symbol(symbol: str | None) -> str:
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("[NEXUS] Missing or empty symbol is forbidden (fail closed)")
    return symbol.strip()


def resolve_symbol_digits(symbol: str | None, digits: int | None = None) -> int:
    """Resolve exact broker digits for a symbol without ever defaulting to Gold 2-decimal."""
    if digits is not None:
        if isinstance(digits, bool) or not isinstance(digits, int) or digits < 0:
            raise ValueError(f"[NEXUS] Invalid digits value: {digits!r}")
        return digits
    if isinstance(symbol, str) and symbol.strip():
        reg = _get_registry()
        if reg is not None:
            try:
                return reg.resolve(symbol.strip()).digits
            except UnknownInstrumentError:
                pass
    return DEFAULT_FX_FALLBACK_DIGITS


def format_fx_price(value: Any, digits: int) -> str:
    """Quantize and format an FX price to exact broker `digits` using Decimal."""
    quantized = round_price(value, digits)
    return f"{quantized:.{digits}f}"


def _format_optional_fx_price(value: Any, digits: int) -> str:
    if value is None or value == "":
        return ""
    return format_fx_price(value, digits)


def _format_optional_decimal(value: Any, places: int = 2) -> str:
    if value is None or value == "":
        return ""
    dec = to_decimal(value, field_name="metric")
    quantum = Decimal("1").scaleb(-places)
    return f"{dec.quantize(quantum):.{places}f}"


def _format_usd_cash(value: Any) -> str:
    dec = to_decimal(0.0 if (value is None or value == "") else value, field_name="usd")
    return f"{dec.quantize(Decimal('0.01')):.2f}"


def ensure_ledger_initialized() -> None:
    """Ensure `swarm_ledger.csv` exists with the full 21-column NEXUS schema."""
    if not os.path.exists(LEDGER_FILE):
        with open(LEDGER_FILE, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(LEDGER_HEADERS)
        return

    try:
        with open(LEDGER_FILE, "r", newline="", encoding="utf-8") as f:
            rows = list(csv.reader(f))
        if not rows:
            with open(LEDGER_FILE, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f, lineterminator="\n")
                writer.writerow(LEDGER_HEADERS)
            return
        header = [h.strip() for h in rows[0]]
        if header == LEGACY_LEDGER_HEADERS:
            pad_len = len(FILL_VARIANCE_HEADERS)
            tmp_path = f"{LEDGER_FILE}.tmp.{os.getpid()}"
            with open(tmp_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f, lineterminator="\n")
                writer.writerow(LEDGER_HEADERS)
                for row in rows[1:]:
                    if len(row) < len(LEDGER_HEADERS):
                        row = row + [""] * (len(LEDGER_HEADERS) - len(row))
                    writer.writerow(row[: len(LEDGER_HEADERS)])
            os.replace(tmp_path, LEDGER_FILE)
            log_info(
                f"[NEXUS] Upgraded {LEDGER_FILE} header with {pad_len} fill-variance columns"
            )
    except Exception as exc:
        log_warning(f"[NEXUS] Ledger schema inspection warning: {exc}")


def log_ledger_entry(
    source: str,
    event_type: str,
    scenario_name: str,
    symbol: str = "",
    order_type: str = "N/A",
    entry: float = 0.0,
    sl: float = 0.0,
    tp: float = 0.0,
    lot_size: float = 0.0,
    confidence: int = 0,
    risk_pct: float = 0.0,
    rr_ratio: float = 0.0,
    realized_pnl_usd: float = 0.0,
    reason: str = "",
    magic: int = 0,
    trigger_reason: str = "SCHEDULED_OR_MANUAL",
    *,
    actual_fill_price: float | None = None,
    slippage_pts: float | None = None,
    spread_comm_drag_usd: float | None = None,
    exit_reason: str = "",
    digits: int | None = None,
) -> None:
    """Append a normalized trade/audit event to `swarm_ledger.csv` (fail closed on empty symbol)."""
    sym = _require_symbol(symbol)
    px_digits = resolve_symbol_digits(sym, digits=digits)
    ensure_ledger_initialized()

    now_gst_str = _now_gst().strftime("%Y-%m-%d %H:%M:%S")
    clean_exit_reason = str(exit_reason or "").strip().upper()
    row = [
        now_gst_str,
        str(source),
        str(trigger_reason),
        str(event_type),
        str(scenario_name),
        sym,
        str(order_type),
        format_fx_price(entry or 0.0, px_digits),
        format_fx_price(sl or 0.0, px_digits),
        format_fx_price(tp or 0.0, px_digits),
        round(float(lot_size or 0.0), 2),
        int(confidence or 0),
        round(float(risk_pct or 0.0), 2),
        round(float(rr_ratio or 0.0), 2),
        _format_usd_cash(realized_pnl_usd),
        str(reason).replace("\n", " ").strip(),
        int(magic or 0),
        _format_optional_fx_price(actual_fill_price, px_digits),
        _format_optional_decimal(slippage_pts, places=2),
        _format_optional_decimal(spread_comm_drag_usd, places=2),
        clean_exit_reason,
    ]
    try:
        with open(LEDGER_FILE, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(row)
    except Exception as exc:
        log_error(f"[NEXUS] Failed writing to {LEDGER_FILE}: {exc}")


def log_decision_context(
    magic_id: int = 0,
    source: str = "AUTO_SWARM",
    trigger_reason: str = "SCHEDULED",
    market_context: dict[str, Any] | None = None,
    raw_ai_response: Any = None,
    python_gate_verdicts: list[str] | None = None,
    node_role: str = "NEXUS_MASTER",
    magic: int | None = None,
) -> str:
    """Persist atomic forensic decision context JSON to `decision_vault/`."""
    os.makedirs(VAULT_DIR, exist_ok=True)
    eff_magic = int(magic if magic is not None else magic_id)
    now_dt = _now_gst()
    ts_str = now_dt.strftime("%Y%m%d_%H%M%S")
    human_ts = now_dt.strftime("%Y-%m-%d %H:%M:%S GST")
    safe_source = str(source).upper().replace(" ", "_")
    filename = f"context_{safe_source}_{eff_magic}_{ts_str}.json"
    filepath = os.path.join(VAULT_DIR, filename)

    payload = {
        "version": "nexus-v1",
        "magic_id": eff_magic,
        "timestamp_gst": human_ts,
        "node_role": node_role,
        "source": safe_source,
        "trigger_reason": trigger_reason,
        "market_context": market_context or {},
        "raw_ai_response": raw_ai_response if raw_ai_response is not None else [],
        "python_gate_verdicts": python_gate_verdicts or [],
        "trade_execution_results": [],
    }
    try:
        tmp_path = f"{filepath}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, indent=2)
            f.write("\n")
        os.replace(tmp_path, filepath)
        log_info(f"[NEXUS] [DECISION VAULT] Saved forensic context -> {filepath}")
        return filepath
    except Exception as exc:
        log_error(f"[NEXUS] Decision vault write error: {exc}")
        return ""


def link_closed_trade_to_vault(
    magic: int,
    ticket: int,
    realized_pnl: float,
    exit_price: float,
    close_reason: str = "MT5_DEAL_OUT",
    *,
    symbol: str = "",
    digits: int | None = None,
    actual_fill_price: float | None = None,
    slippage_pts: float | None = None,
    spread_comm_drag_usd: float | None = None,
    exit_reason: str = "",
) -> None:
    """Link a closed MT5 deal back to its forensic decision vault JSON with exact FX digits."""
    if not magic or int(magic) <= 0 or not os.path.exists(VAULT_DIR):
        return
    pattern = os.path.join(VAULT_DIR, f"context_*_{int(magic)}_*.json")
    matches = sorted(glob.glob(pattern))
    if not matches:
        return

    target_file = matches[-1]
    try:
        with open(target_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        results = data.get("trade_execution_results", [])
        if not any(int(r.get("ticket", 0)) == int(ticket) for r in results):
            vault_sym = symbol.strip() or str(
                (data.get("market_context") or {}).get("symbol", "")
            ).strip()
            px_digits = resolve_symbol_digits(vault_sym, digits=digits)
            now_gst = _now_gst().strftime("%Y-%m-%d %H:%M:%S GST")
            entry_rec: dict[str, Any] = {
                "ticket": int(ticket),
                "symbol": vault_sym,
                "closed_at_gst": now_gst,
                "exit_price": float(round_price(exit_price, px_digits)),
                "exit_price_formatted": format_fx_price(exit_price, px_digits),
                "realized_pnl_usd": round(float(realized_pnl), 2),
                "outcome": "WIN" if float(realized_pnl) >= 0 else "LOSS",
                "close_reason": close_reason,
            }
            if actual_fill_price is not None:
                entry_rec["actual_fill_price"] = float(
                    round_price(actual_fill_price, px_digits)
                )
            if slippage_pts is not None:
                entry_rec["slippage_pts"] = round(float(slippage_pts), 2)
            if spread_comm_drag_usd is not None:
                entry_rec["spread_comm_drag_usd"] = round(
                    float(spread_comm_drag_usd), 2
                )
            if exit_reason:
                entry_rec["exit_reason"] = str(exit_reason).strip().upper()

            results.append(entry_rec)
            data["trade_execution_results"] = results
            tmp_path = f"{target_file}.tmp.{os.getpid()}"
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f, indent=2)
                f.write("\n")
            os.replace(tmp_path, target_file)
            log_info(
                f"[NEXUS] [VAULT LINKED] Ticket #{ticket} "
                f"(${round(float(realized_pnl), 2):+.2f}) linked to {os.path.basename(target_file)}"
            )
    except Exception as exc:
        log_warning(f"[NEXUS] Vault outcome link warning: {exc}")


def link_trade_outcome_to_vault(
    magic_id: int,
    ticket: int,
    realized_pnl: float,
    close_price: float,
    *,
    symbol: str = "",
    digits: int | None = None,
) -> None:
    link_closed_trade_to_vault(
        magic=magic_id,
        ticket=ticket,
        realized_pnl=realized_pnl,
        exit_price=close_price,
        symbol=symbol,
        digits=digits,
    )


def get_latest_vault_debate() -> dict[str, Any]:
    if not os.path.exists(VAULT_DIR):
        return {}
    files = sorted(
        glob.glob(os.path.join(VAULT_DIR, "context_*.json")),
        key=os.path.getmtime,
        reverse=True,
    )
    if not files:
        return {}
    try:
        with open(files[0], "r", encoding="utf-8") as f:
            data = json.load(f)
        data["filename"] = os.path.basename(files[0])
        return data
    except Exception:
        return {}


def _resolve_filter_symbols(symbol: str | None) -> tuple[set[str] | None, str]:
    """Return `(allowed_symbol_tokens, display_label)`. Fail closed on empty string."""
    if symbol is None:
        return None, "ALL SYMBOLS"
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("[NEXUS] Empty symbol filter is forbidden (pass None for all symbols)")
    token = symbol.strip()
    reg = _get_registry()
    if reg is not None:
        try:
            cfg = reg.resolve(token)
            return {
                cfg.canonical.upper(),
                cfg.broker_symbol.upper(),
                cfg.alias.upper(),
            }, cfg.broker_symbol
        except UnknownInstrumentError:
            pass
    return {token.upper()}, token


def generate_telegram_report(days: int = 7, symbol: str | None = None) -> str:
    """Plain-text multi-symbol NEXUS performance audit (`/report [days]`).

    Uses header-aware `csv.DictReader` so legacy 17-column rows missing
    fill-variance columns read cleanly without `KeyError`. Formats FX prices
    with exact digits and zero `$` prefix (reserving `$` strictly for USD cash).
    """
    filter_tokens, scope_label = _resolve_filter_symbols(symbol)
    days = max(1, int(days))
    cutoff = _now_gst() - datetime.timedelta(days=days)

    if not os.path.exists(LEDGER_FILE):
        ensure_ledger_initialized()

    executed = 0
    rejected = 0
    invalidated = 0
    win_pnls: list[float] = []
    loss_pnls: list[float] = []
    slippage_samples: list[float] = []
    total_drag_usd = 0.0
    drag_samples = 0
    recent_closed: list[dict[str, Any]] = []

    by_symbol: dict[str, dict[str, Any]] = {}
    by_source: dict[str, dict[str, Any]] = {
        "AUTO_SWARM": {"wins": 0, "losses": 0, "pnl": 0.0},
        "TELEGRAM_DASHBOARD": {"wins": 0, "losses": 0, "pnl": 0.0},
        "MANUAL_MT5": {"wins": 0, "losses": 0, "pnl": 0.0},
    }
    by_dir: dict[str, dict[str, Any]] = {
        "SHORT": {"wins": 0, "losses": 0, "pnl": 0.0},
        "LONG": {"wins": 0, "losses": 0, "pnl": 0.0},
    }

    try:
        with open(LEDGER_FILE, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts_raw = str(row.get("Timestamp_GST") or "").strip()
                try:
                    dt = datetime.datetime.strptime(ts_raw, "%Y-%m-%d %H:%M:%S").replace(
                        tzinfo=GST_TZ
                    )
                except Exception:
                    continue
                if dt < cutoff:
                    continue

                row_sym = str(row.get("Symbol") or "").strip()
                if filter_tokens is not None and row_sym.upper() not in filter_tokens:
                    continue

                ev = str(row.get("Event_Type") or "").strip()
                src = str(row.get("Source") or "AUTO_SWARM").strip()
                if src not in by_source:
                    by_source[src] = {"wins": 0, "losses": 0, "pnl": 0.0}

                if ev == "ORDER_EXECUTED":
                    executed += 1
                elif ev == "PYTHON_REJECTED":
                    rejected += 1
                elif ev == "TRAP_INVALIDATED":
                    invalidated += 1
                elif ev == "TRADE_CLOSED":
                    pnl = float(row.get("Realized_PnL_USD") or 0.0)
                    ot = str(row.get("Order_Type") or "").upper()
                    d_key = "SHORT" if ("SHORT" in ot or "SELL" in ot) else "LONG"

                    sym_key = row_sym or "UNKNOWN"
                    if sym_key not in by_symbol:
                        by_symbol[sym_key] = {"wins": 0, "losses": 0, "pnl": 0.0}

                    by_symbol[sym_key]["pnl"] += pnl
                    by_source[src]["pnl"] += pnl
                    by_dir[d_key]["pnl"] += pnl

                    if pnl >= 0:
                        win_pnls.append(pnl)
                        by_symbol[sym_key]["wins"] += 1
                        by_source[src]["wins"] += 1
                        by_dir[d_key]["wins"] += 1
                    else:
                        loss_pnls.append(pnl)
                        by_symbol[sym_key]["losses"] += 1
                        by_source[src]["losses"] += 1
                        by_dir[d_key]["losses"] += 1

                    raw_slip = str(row.get("Slippage_Pts") or "").strip()
                    if raw_slip:
                        try:
                            slippage_samples.append(float(raw_slip))
                        except ValueError:
                            pass

                    raw_drag = str(row.get("Spread_Comm_Drag_USD") or "").strip()
                    if raw_drag:
                        try:
                            total_drag_usd += float(raw_drag)
                            drag_samples += 1
                        except ValueError:
                            pass

                    fill_px_raw = str(row.get("Actual_Fill_Price") or "").strip()
                    display_px_raw = fill_px_raw or str(row.get("Entry") or "0").strip()
                    try:
                        px_digits = resolve_symbol_digits(row_sym)
                        display_px = format_fx_price(display_px_raw, px_digits)
                    except Exception:
                        display_px = display_px_raw

                    exit_rsn = str(row.get("Exit_Reason") or "").strip().upper()
                    recent_closed.append(
                        {
                            "ts": ts_raw[5:16],
                            "symbol": sym_key,
                            "dir": d_key,
                            "lot": str(row.get("Lot_Size") or "0.01").strip(),
                            "price": display_px,
                            "pnl": pnl,
                            "exit_reason": exit_rsn,
                            "src": src.replace("TELEGRAM_DASHBOARD", "PLAYBOOK")
                            .replace("AUTO_SWARM", "AUTO")
                            .replace("MANUAL_MT5", "MANUAL"),
                        }
                    )
    except Exception as exc:
        return f"[NEXUS] Error reading ledger: {exc}"

    n_wins = len(win_pnls)
    n_losses = len(loss_pnls)
    total_closed = n_wins + n_losses
    win_rate = round((n_wins / total_closed) * 100.0, 1) if total_closed > 0 else 0.0

    gross_profit = round(sum(win_pnls), 2)
    gross_loss = round(sum(loss_pnls), 2)
    net_pnl = round(gross_profit + gross_loss, 2)
    pf = (
        round(gross_profit / abs(gross_loss), 2)
        if gross_loss < 0
        else (99.9 if gross_profit > 0 else 0.0)
    )

    avg_win = round(gross_profit / n_wins, 2) if n_wins > 0 else 0.0
    avg_loss = round(gross_loss / n_losses, 2) if n_losses > 0 else 0.0
    payoff = round(avg_win / abs(avg_loss), 2) if avg_loss < 0 else 0.0

    best_trade = round(max(win_pnls), 2) if win_pnls else 0.0
    worst_trade = round(min(loss_pnls), 2) if loss_pnls else 0.0

    lines = [
        f"[NEXUS PERFORMANCE AUDIT — LAST {days}D]",
        f"- Scope: {scope_label} | Executed: {executed} | Closed: {total_closed} (Rej: {rejected} | Inv: {invalidated})",
        f"- Win / Loss: {n_wins}W / {n_losses}L ({win_rate}% WR) | Profit Factor: {pf}",
        f"- Net PnL: ${net_pnl:+.2f} (Gross: +${gross_profit:.2f} / ${gross_loss:.2f})",
        f"- Avg Win: +${avg_win:.2f} | Avg Loss: ${avg_loss:.2f} | Payoff: {payoff}x",
        f"- Best: +${best_trade:.2f} | Worst: ${worst_trade:.2f}",
    ]

    if slippage_samples or drag_samples:
        avg_slip = (
            f"{round(sum(slippage_samples) / len(slippage_samples), 2):+.2f} pts"
            if slippage_samples
            else "N/A"
        )
        drag_str = f"${round(total_drag_usd, 2):.2f}" if drag_samples else "N/A"
        lines.append(f"- Fill Variance: Avg Slippage {avg_slip} | Total Spread/Comm Drag: {drag_str}")

    if by_symbol:
        lines.append("")
        lines.append("By Symbol:")
        for sym_k in sorted(by_symbol.keys()):
            sv = by_symbol[sym_k]
            s_tot = sv["wins"] + sv["losses"]
            s_wr = round((sv["wins"] / s_tot) * 100.0, 1) if s_tot > 0 else 0.0
            lines.append(
                f"  - {sym_k}: {sv['wins']}W/{sv['losses']}L ({s_wr}%) | PnL: ${sv['pnl']:+.2f}"
            )

    lines.append("")
    lines.append("Directional Split:")
    for d_key in ("SHORT", "LONG"):
        dv = by_dir[d_key]
        dtot = dv["wins"] + dv["losses"]
        dwr = round((dv["wins"] / dtot) * 100.0, 1) if dtot > 0 else 0.0
        lines.append(
            f"  - {d_key}: {dv['wins']}W/{dv['losses']}L ({dwr}%) | PnL: ${dv['pnl']:+.2f}"
        )

    lines.append("")
    lines.append("Channel Breakdown:")
    for k, v in by_source.items():
        c_tot = v["wins"] + v["losses"]
        if c_tot == 0 and k not in ("AUTO_SWARM", "TELEGRAM_DASHBOARD", "MANUAL_MT5"):
            continue
        c_wr = round((v["wins"] / c_tot) * 100.0, 1) if c_tot > 0 else 0.0
        lines.append(
            f"  - {k}: {v['wins']}W/{v['losses']}L ({c_wr}%) | PnL: ${v['pnl']:+.2f}"
        )

    if recent_closed:
        lines.append("")
        lines.append("Last 5 Closed Deals:")
        for rc in recent_closed[-5:]:
            tag = "WIN" if rc["pnl"] >= 0 else "LOSS"
            rsn_part = f" [{rc['exit_reason']}]" if rc["exit_reason"] else ""
            lines.append(
                f"  - [{rc['ts']}] {rc['symbol']} {rc['src']} {rc['dir']} "
                f"{rc['lot']}L @ {rc['price']}{rsn_part} -> {tag} (${rc['pnl']:+.2f})"
            )

    return "\n".join(lines)
