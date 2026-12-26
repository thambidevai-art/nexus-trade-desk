import os
import csv
import glob
import json
import datetime
from logger import log_info, log_warning, log_error

LEDGER_FILE = "swarm_ledger.csv"
VAULT_DIR = "decision_vault"
GST_OFFSET = datetime.timedelta(hours=4)

LEDGER_HEADERS = [
    "Timestamp_GST", "Source", "Trigger_Reason", "Event_Type", "Scenario_Name",
    "Symbol", "Order_Type", "Entry", "SL", "TP", "Lot_Size", "Confidence",
    "Risk_Pct", "RR_Ratio", "Realized_PnL_USD", "Reason", "Magic"
]


def ensure_ledger_initialized():
    if not os.path.exists(LEDGER_FILE):
        with open(LEDGER_FILE, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(LEDGER_HEADERS)


def log_ledger_entry(
    source: str,
    event_type: str,
    scenario_name: str,
    symbol: str = "XAUUSD.micro",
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
    trigger_reason: str = "SCHEDULED_OR_MANUAL"
):
    ensure_ledger_initialized()
    now_gst = (datetime.datetime.now(datetime.timezone.utc) + GST_OFFSET).strftime("%Y-%m-%d %H:%M:%S")
    row = [
        now_gst,
        str(source),
        str(trigger_reason),
        str(event_type),
        str(scenario_name),
        str(symbol),
        str(order_type),
        round(float(entry or 0.0), 2),
        round(float(sl or 0.0), 2),
        round(float(tp or 0.0), 2),
        round(float(lot_size or 0.0), 2),
        int(confidence or 0),
        round(float(risk_pct or 0.0), 2),
        round(float(rr_ratio or 0.0), 2),
        round(float(realized_pnl_usd or 0.0), 2),
        str(reason).replace("\n", " ").strip(),
        int(magic or 0)
    ]
    try:
        with open(LEDGER_FILE, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(row)
    except Exception as e:
        log_error(f"Failed writing to {LEDGER_FILE}: {e}")


def log_decision_context(
    magic_id: int = 0,
    source: str = "AUTO_SWARM",
    trigger_reason: str = "SCHEDULED",
    market_context: dict = None,
    raw_ai_response=None,
    python_gate_verdicts: list = None,
    node_role: str = "SENDER_MASTER",
    magic: int = None
) -> str:
    os.makedirs(VAULT_DIR, exist_ok=True)
    eff_magic = int(magic if magic is not None else magic_id)
    now_dt = datetime.datetime.now(datetime.timezone.utc) + GST_OFFSET
    ts_str = now_dt.strftime("%Y%m%d_%H%M%S")
    human_ts = now_dt.strftime("%Y-%m-%d %H:%M:%S GST")
    safe_source = str(source).upper().replace(" ", "_")
    filename = f"context_{safe_source}_{eff_magic}_{ts_str}.json"
    filepath = os.path.join(VAULT_DIR, filename)

    payload = {
        "version": "v10.5",
        "magic_id": eff_magic,
        "timestamp_gst": human_ts,
        "node_role": node_role,
        "source": safe_source,
        "trigger_reason": trigger_reason,
        "market_context": market_context or {},
        "raw_ai_response": raw_ai_response if raw_ai_response is not None else [],
        "python_gate_verdicts": python_gate_verdicts or [],
        "trade_execution_results": []
    }
    try:
        tmp_path = f"{filepath}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp_path, filepath)
        log_info(f"🗄️ [DECISION VAULT v10.5] Saved forensic context -> {filepath}")
        return filepath
    except Exception as e:
        log_error(f"Decision vault write error: {e}")
        return ""


def link_closed_trade_to_vault(
    magic: int,
    ticket: int,
    realized_pnl: float,
    exit_price: float,
    close_reason: str = "MT5_DEAL_OUT"
):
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
            now_gst = (datetime.datetime.now(datetime.timezone.utc) + GST_OFFSET).strftime("%Y-%m-%d %H:%M:%S GST")
            results.append({
                "ticket": int(ticket),
                "closed_at_gst": now_gst,
                "exit_price": round(float(exit_price), 2),
                "realized_pnl_usd": round(float(realized_pnl), 2),
                "outcome": "WIN" if float(realized_pnl) >= 0 else "LOSS",
                "close_reason": close_reason
            })
            data["trade_execution_results"] = results
            tmp_path = f"{target_file}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp_path, target_file)
            log_info(f"🔗 [VAULT LINKED] Ticket #{ticket} (${round(float(realized_pnl), 2)}) linked to {os.path.basename(target_file)}")
    except Exception as e:
        log_warning(f"Vault outcome link warning: {e}")


def link_trade_outcome_to_vault(magic_id: int, ticket: int, realized_pnl: float, close_price: float):
    link_closed_trade_to_vault(magic=magic_id, ticket=ticket, realized_pnl=realized_pnl, exit_price=close_price)


def get_latest_vault_debate() -> dict:
    if not os.path.exists(VAULT_DIR):
        return {}
    files = sorted(glob.glob(os.path.join(VAULT_DIR, "context_*.json")), key=os.path.getmtime, reverse=True)
    if not files:
        return {}
    try:
        with open(files[0], "r", encoding="utf-8") as f:
            data = json.load(f)
        data["filename"] = os.path.basename(files[0])
        return data
    except Exception:
        return {}


def generate_telegram_report(days: int = 7, symbol: str = "XAUUSD.micro") -> str:
    """
    v10.5 Institutional Telegram Audit Report (/report [days]):
    Provides Win Rate, Profit Factor, Gross Profit/Loss, Avg Win vs Avg Loss,
    Payoff Ratio, Channel Breakdown, Directional Split (SHORT vs LONG), and Last 5 Closed Trades.
    """
    ensure_ledger_initialized()
    days = max(1, int(days))
    cutoff = (datetime.datetime.now(datetime.timezone.utc) + GST_OFFSET) - datetime.timedelta(days=days)

    executed = 0
    rejected = 0
    invalidated = 0
    win_pnls = []
    loss_pnls = []
    recent_closed = []

    by_source = {
        "AUTO_SWARM": {"wins": 0, "losses": 0, "pnl": 0.0},
        "TELEGRAM_DASHBOARD": {"wins": 0, "losses": 0, "pnl": 0.0},
        "MANUAL_MT5": {"wins": 0, "losses": 0, "pnl": 0.0}
    }
    by_dir = {
        "SHORT": {"wins": 0, "losses": 0, "pnl": 0.0},
        "LONG": {"wins": 0, "losses": 0, "pnl": 0.0}
    }

    try:
        with open(LEDGER_FILE, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts_raw = row.get("Timestamp_GST", "")
                try:
                    dt = datetime.datetime.strptime(ts_raw, "%Y-%m-%d %H:%M:%S")
                except Exception:
                    continue
                if dt < cutoff.replace(tzinfo=None):
                    continue

                ev = str(row.get("Event_Type", "")).strip()
                src = str(row.get("Source", "AUTO_SWARM")).strip()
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
                    ot = str(row.get("Order_Type", "")).upper()
                    d_key = "SHORT" if "SHORT" in ot or "SELL" in ot else "LONG"

                    by_source[src]["pnl"] += pnl
                    by_dir[d_key]["pnl"] += pnl

                    if pnl >= 0:
                        win_pnls.append(pnl)
                        by_source[src]["wins"] += 1
                        by_dir[d_key]["wins"] += 1
                    else:
                        loss_pnls.append(pnl)
                        by_source[src]["losses"] += 1
                        by_dir[d_key]["losses"] += 1

                    recent_closed.append({
                        "ts": ts_raw[5:16],
                        "dir": d_key,
                        "lot": row.get("Lot_Size", "0.1"),
                        "price": row.get("Entry", "0"),
                        "pnl": pnl,
                        "src": src.replace("TELEGRAM_DASHBOARD", "PLAYBOOK").replace("AUTO_SWARM", "AUTO").replace("MANUAL_MT5", "MANUAL"),
                        "scen": str(row.get("Scenario_Name", ""))[-10:]
                    })
    except Exception as e:
        return f"⚠️ Error reading ledger: {e}"

    n_wins = len(win_pnls)
    n_losses = len(loss_pnls)
    total_closed = n_wins + n_losses
    win_rate = round((n_wins / total_closed) * 100.0, 1) if total_closed > 0 else 0.0

    gross_profit = round(sum(win_pnls), 2)
    gross_loss = round(sum(loss_pnls), 2)
    net_pnl = round(gross_profit + gross_loss, 2)
    pf = round(gross_profit / abs(gross_loss), 2) if gross_loss < 0 else (99.9 if gross_profit > 0 else 0.0)

    avg_win = round(gross_profit / n_wins, 2) if n_wins > 0 else 0.0
    avg_loss = round(gross_loss / n_losses, 2) if n_losses > 0 else 0.0
    payoff = round(avg_win / abs(avg_loss), 2) if avg_loss < 0 else 0.0

    best_trade = round(max(win_pnls), 2) if win_pnls else 0.0
    worst_trade = round(min(loss_pnls), 2) if loss_pnls else 0.0

    lines = [
        f"📊 [SNIPER v10.5 PERFORMANCE AUDIT — LAST {days}D]",
        f"• Symbol: {symbol} | Executed: {executed} | Closed: {total_closed} (Rej: {rejected} | Inv: {invalidated})",
        f"• Win / Loss: {n_wins}W / {n_losses}L ({win_rate}% WR) | Profit Factor: {pf}",
        f"• Net PnL: ${net_pnl:+.2f} (Gross: +${gross_profit:.2f} / ${gross_loss:.2f})",
        f"• Avg Win: +${avg_win:.2f} | Avg Loss: ${avg_loss:.2f} | Payoff: {payoff}x",
        f"• Best: +${best_trade:.2f} | Worst: ${worst_trade:.2f}",
        "",
        "🧭 Directional Split:"
    ]

    for d_key in ["SHORT", "LONG"]:
        dv = by_dir[d_key]
        dtot = dv["wins"] + dv["losses"]
        dwr = round((dv["wins"] / dtot) * 100.0, 1) if dtot > 0 else 0.0
        lines.append(f"  - {d_key}: {dv['wins']}W/{dv['losses']}L ({dwr}%) | PnL: ${dv['pnl']:+.2f}")

    lines.append("")
    lines.append("🔹 Channel Breakdown:")
    for k, v in by_source.items():
        c_tot = v["wins"] + v["losses"]
        if c_tot == 0 and k not in ["AUTO_SWARM", "TELEGRAM_DASHBOARD", "MANUAL_MT5"]:
            continue
        c_wr = round((v["wins"] / c_tot) * 100.0, 1) if c_tot > 0 else 0.0
        lines.append(f"  - {k}: {v['wins']}W/{v['losses']}L ({c_wr}%) | PnL: ${v['pnl']:+.2f}")

    if recent_closed:
        lines.append("")
        lines.append("🧾 Last 5 Closed Deals:")
        for rc in recent_closed[-5:]:
            icon = "🟢" if rc["pnl"] >= 0 else "🔴"
            lines.append(
                f"  {icon} [{rc['ts']}] {rc['src']} {rc['dir']} {rc['lot']}L @ ${rc['price']} -> ${rc['pnl']:+.2f}"
            )

    return "\n".join(lines)