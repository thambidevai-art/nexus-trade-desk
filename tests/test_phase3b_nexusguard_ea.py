"""Offline Pass 3B contract & hygiene tests for `mql5/NexusGuard_EA.mq5`."""

from __future__ import annotations

from pathlib import Path
import re

import deploy_from_repo

REPO_ROOT = Path(__file__).resolve().parent.parent
EA_PATH = REPO_ROOT / "mql5" / "NexusGuard_EA.mq5"
LEGACY_EA_PATH = REPO_ROOT / "mql5" / "PositionManager_V10.mq5"


def _strip_mql5_comments_and_strings(src: str) -> str:
    """Strip // comments, /* */ comments, and double-quoted strings for brace/paren checks."""
    out: list[str] = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        nxt = src[i + 1] if (i + 1) < n else ""
        if c == "/" and nxt == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if c == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                i += 1
            i += 2
            continue
        if c == '"':
            i += 1
            while i < n:
                if src[i] == "\\" and (i + 1) < n:
                    i += 2
                    continue
                if src[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def test_legacy_ea_deleted_and_nexusguard_encoding_and_syntax_balance() -> None:
    assert not LEGACY_EA_PATH.exists(), "Legacy PositionManager_V10.mq5 should be removed from mql5/"
    assert EA_PATH.is_file()

    raw = EA_PATH.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "NexusGuard_EA.mq5 must be BOM-free UTF-8"
    assert b"\r\n" not in raw, "NexusGuard_EA.mq5 must use LF line endings"
    assert raw.endswith(b"\n"), "NexusGuard_EA.mq5 must end with LF"

    src = raw.decode("utf-8")
    assert "#property strict" in src
    for handler in ("int OnInit()", "void OnDeinit(", "void OnTick()", "void OnTimer()"):
        assert handler in src

    stripped = _strip_mql5_comments_and_strings(src)
    assert stripped.count("{") == stripped.count("}"), "Unbalanced curly braces in NexusGuard_EA.mq5"
    assert stripped.count("(") == stripped.count(")"), "Unbalanced parentheses in NexusGuard_EA.mq5"


def test_fx_precision_filling_stops_and_volume_quantization() -> None:
    src = EA_PATH.read_text(encoding="utf-8")

    # Dynamic FX pipSize & closed-bar M15 ATR
    assert "(_Digits == 3 || _Digits == 5) ? (10.0 * _Point) : _Point" in src
    assert "CopyBuffer(g_atrHandle, 0, 1, 1, buf)" in src

    # stops_level == 0 safe (no Gold 0.25 floor)
    assert "SYMBOL_TRADE_STOPS_LEVEL" in src
    assert "SYMBOL_TRADE_FREEZE_LEVEL" in src
    assert "0.25)" not in src

    # Volume step quantization (no NormalizeDouble(halfVol, 2))
    assert "SYMBOL_VOLUME_STEP" in src
    assert "SYMBOL_VOLUME_MIN" in src
    assert "SYMBOL_VOLUME_MAX" in src
    assert "NormalizeDouble(halfVol, 2)" not in src

    # Dynamic filling mode bitmask
    assert "SYMBOL_FILLING_MODE" in src
    assert "ORDER_FILLING_IOC" in src
    assert "ORDER_FILLING_FOK" in src
    assert "ORDER_FILLING_RETURN" in src

    # No Gold dollar constants or 2-decimal price truncation
    assert "g_pyAtr = 6.0" not in src
    assert "dist <= 0.10" not in src
    assert "MathMax(0.10," not in src
    assert "MathMax(5.00," not in src
    assert "DoubleToString(finalSL, 2)" not in src
    assert "$%.2f" not in src


def test_option_a_auto_armor_and_ratchet_overrides_contract() -> None:
    src = EA_PATH.read_text(encoding="utf-8")

    # Strict _Symbol filter + Option A Magic == 0 & curSL > 0.0 preservation
    assert "PositionGetString(POSITION_SYMBOL) != _Symbol" in src
    assert "PositionGetInteger(POSITION_MAGIC) != 0" in src
    assert "if(curSL > 0.0)" in src
    assert "ACCOUNT_BALANCE" in src
    assert "SYMBOL_TRADE_TICK_VALUE_LOSS" in src
    assert "SYMBOL_TRADE_TICK_VALUE" in src
    assert "TRADE_RETCODE_MARKET_CLOSED" in src
    assert "TRADE_RETCODE_INVALID_STOPS" in src

    # Trailing override modes & min modify threshold
    for mode in ("LOCK_BE", "TRAIL_ATR", "TRAIL_PIPS", "CLEAR_TRAIL"):
        assert mode in src
    assert "MathMax(_Point, 0.5 * pipSize)" in src


def test_multi_chart_ipc_screenshot_and_ratchet_merge_contract() -> None:
    src = EA_PATH.read_text(encoding="utf-8")

    # MQL5\Files\ only (no FILE_COMMON)
    assert "FILE_COMMON" not in src
    for fname in (
        "cmd_screenshot.txt",
        "chart_sync.png",
        "chart_sync_",
        "trailing_overrides.csv",
        "ratchet_state.csv",
        "nexus_ratchet_",
        "bot_hud_state.txt",
    ):
        assert fname in src

    # Match-only delete on cmd_screenshot.txt (match check precedes FileDelete)
    match_pos = src.find("if(StringLen(targetSym) > 0 && !SymbolMatchesCurrent(targetSym))")
    del_pos = src.find('FileDelete("cmd_screenshot.txt")')
    assert 0 < match_pos < del_pos

    # NEXUS chart objects + dual PNG write
    for obj in ("NEXUS_PDH", "NEXUS_PDL", "NEXUS_POC"):
        assert obj in src
    assert "ChartScreenShot(0, symImg," in src
    assert "ChartScreenShot(0, mainImg," in src

    # Retry/backoff merge loop on ratchet_state.csv
    assert "for(int attempt = 1; attempt <= 5; attempt++)" in src
    assert "FileMove(tmpFile, 0, \"ratchet_state.csv\", FILE_REWRITE)" in src


def test_hygiene_zero_legacy_gold_sniper_receiver_tokens() -> None:
    src = EA_PATH.read_text(encoding="utf-8")
    forbidden = [
        "XAUUSD",
        "XAGUSD",
        "Sniper",
        "v10",
        "v11",
        ":8013",
        "RECEIVER",
        "ENUM_NODE_ROLE",
        "ROLE_SENDER_MASTER",
        "ROLE_RECEIVER_SLAVE",
        "mt5-sniper-brain",
        "SNIPER_PDH",
        "SNIPER_PDL",
        "SNIPER_POC",
    ]
    low = src.lower()
    for tok in forbidden:
        assert tok.lower() not in low, f"Forbidden legacy token '{tok}' found in NexusGuard_EA.mq5"
    assert not re.search(r"\$%\.2f", src)


def test_deploy_from_repo_prefers_nexusguard_ea_with_zero_writes_in_dry_run(tmp_path: Path) -> None:
    ea_path, is_legacy = deploy_from_repo.resolve_ea_source(REPO_ROOT)
    assert ea_path == EA_PATH
    assert is_legacy is False

    live_dir = tmp_path / "02-Live"
    staging_dir = tmp_path / "03-Staging"
    mt5_experts = tmp_path / "05-MT5" / "MQL5" / "Experts"
    backup_root = tmp_path / "04-Backups"
    log_dir = tmp_path / "08-Logs"
    for d in (live_dir, staging_dir, mt5_experts, backup_root, log_dir):
        d.mkdir(parents=True, exist_ok=True)

    rc = deploy_from_repo.main(
        [
            "--dry-run",
            "--live-dir",
            str(live_dir),
            "--staging-dir",
            str(staging_dir),
            "--mt5-experts",
            str(mt5_experts),
            "--backup-root",
            str(backup_root),
            "--log-dir",
            str(log_dir),
        ]
    )
    assert rc == 0
    # Zero disk writes in dry-run
    for d in (live_dir, staging_dir, mt5_experts, backup_root, log_dir):
        assert list(d.iterdir()) == []
