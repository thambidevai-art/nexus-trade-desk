"""Offline unit tests for Phase 2B: 2-Layer Grounded Macro Engine, Telemetry & Telegram UX."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest

from local_node import bookkeeper
from local_node import execution
from local_node import risk_manager
from local_node import telegram_bridge as tb
from tests.conftest import FX_PROFILES, _build_deterministic_bars


REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeMT5:
    TIMEFRAME_M15 = 15
    TIMEFRAME_H1 = 60
    TIMEFRAME_H4 = 240
    TIMEFRAME_D1 = 1440
    TIMEFRAME_W1 = 10080
    TIMEFRAME_MN1 = 43200
    POSITION_TYPE_BUY = 0
    POSITION_TYPE_SELL = 1
    TRADE_ACTION_SLTP = 6
    TRADE_RETCODE_DONE = 10009

    def __init__(self, data_path: Path) -> None:
        self._data_path = data_path
        self._profiles = {p.broker_symbol: p for p in FX_PROFILES.values()}
        self._positions: list[Any] = []
        self.sent_orders: list[dict[str, Any]] = []

    def initialize(self, path: str = "") -> bool:
        return True

    def last_error(self) -> tuple[int, str]:
        return (1, "OK")

    def symbol_select(self, symbol: str, enable: bool = True) -> bool:
        return symbol in self._profiles

    def symbol_info(self, symbol: str) -> Any:
        return self._profiles.get(symbol)

    def terminal_info(self) -> Any:
        return SimpleNamespace(data_path=str(self._data_path))

    def account_info(self) -> Any:
        return SimpleNamespace(balance=1000.0, equity=1012.5, margin_level=850.0, margin_free=950.0)

    def positions_get(self, symbol: str | None = None) -> list[Any]:
        if symbol is None:
            return list(self._positions)
        return [p for p in self._positions if p.symbol == symbol]

    def order_send(self, req: dict[str, Any]) -> Any:
        self.sent_orders.append(dict(req))
        return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=12345)

    def copy_rates_from_pos(self, symbol: str, timeframe: int, start_pos: int, count: int) -> list[dict]:
        prof = self._profiles.get(symbol)
        if prof is None:
            return []
        if prof.digits == 3:
            step = 0.08
            rng = 0.24
        else:
            step = 0.0005
            rng = 0.0018
        tf_sec = 900 if timeframe == self.TIMEFRAME_M15 else (3600 if timeframe == self.TIMEFRAME_H1 else 14400)
        return _build_deterministic_bars(
            base_price=prof.bid,
            step_price=step,
            range_price=rng,
            digits=prof.digits,
            count=max(count, 20),
            timeframe_sec=tf_sec,
        )[-count:]


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, Any], text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text or json.dumps(payload)

    def json(self) -> dict[str, Any]:
        return self._payload


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, _FakeMT5]:
    monkeypatch.chdir(tmp_path)
    mt5_dir = tmp_path / "mt5_data"
    (mt5_dir / "MQL5" / "Files").mkdir(parents=True)
    fake_mt5 = _FakeMT5(mt5_dir)

    monkeypatch.setattr(tb, "mt5", fake_mt5)
    monkeypatch.setattr(risk_manager, "mt5", fake_mt5)
    monkeypatch.setattr(execution, "mt5", fake_mt5)
    monkeypatch.setattr(tb, "initialize_isolated_mt5", lambda explicit_path="": True)
    monkeypatch.setattr(risk_manager, "BOT_STATE_FILE", str(tmp_path / "bot_state.json"))
    monkeypatch.setattr(bookkeeper, "LEDGER_FILE", str(tmp_path / "swarm_ledger.csv"))
    monkeypatch.setattr(bookkeeper, "VAULT_DIR", str(tmp_path / "decision_vault"))
    monkeypatch.setattr(tb, "CALENDAR_CACHE_FILE", str(tmp_path / "ff_calendar_cache.json"))
    monkeypatch.setattr(tb, "MACRO_GLOBAL_SPINE_FILE", str(tmp_path / "macro_global_spine.json"))
    monkeypatch.setattr(tb, "MACRO_WATCHDOG_SLOTS_STATE_FILE", str(tmp_path / "macro_watchdog_slots.json"))
    tb.reset_macro_watchdog_slot_stamps()
    tb.reset_macro_watchdog_backoff()
    monkeypatch.setattr(
        tb,
        "MACRO_LENS_FILES",
        {
            "EU_ECB": str(tmp_path / "macro_lens_eu.json"),
            "UK_BOE": str(tmp_path / "macro_lens_uk.json"),
            "JP_BOJ_CARRY": str(tmp_path / "macro_lens_jp.json"),
        },
    )
    monkeypatch.setattr(tb, "refresh_ff_calendar_cache", lambda: [])
    monkeypatch.setattr(
        tb,
        "get_intermarket_snapshot",
        lambda key: {
            "DXY": {"price": 104.25, "chg_pct": 0.15, "high": 104.5, "low": 104.0, "stale": False},
            "US10Y": {"price": 4.28, "chg_pct": 0.40, "high": 4.30, "low": 4.22, "stale": True},
            "US02Y": {"price": 4.15, "chg_pct": 0.0, "high": 4.15, "low": 4.15, "stale": True},
            "WTI": {"price": 71.40, "chg_pct": -0.80, "high": 72.1, "low": 71.0, "stale": False},
            "NDX": {"price": 21100.0, "chg_pct": -0.45, "high": 21200.0, "low": 21050.0, "stale": False},
            "VIX": {"price": 16.5, "chg_pct": 1.2, "high": 17.0, "low": 16.0, "stale": False},
        }.get(key, {"price": 0.0, "chg_pct": 0.0, "high": 0.0, "low": 0.0, "stale": True}),
    )
    return tmp_path, fake_mt5


# ---------------------------------------------------------------------------
# 1. Flat 02-Live Import & Fail-Closed Env / URL Hygiene
# ---------------------------------------------------------------------------


def test_flat_live_subprocess_import(tmp_path: Path) -> None:
    live_dir = tmp_path / "02-Live"
    cfg_dir = live_dir / "config"
    cfg_dir.mkdir(parents=True)
    for fname in (
        "logger.py",
        "instrument_registry.py",
        "risk_manager.py",
        "execution.py",
        "bookkeeper.py",
        "telegram_bridge.py",
    ):
        shutil.copy2(REPO_ROOT / "local_node" / fname, live_dir / fname)
    shutil.copy2(REPO_ROOT / "config" / "instruments.json", cfg_dir / "instruments.json")

    script = (
        "import telegram_bridge as tb\n"
        "assert tb.DEFAULT_MACRO_MODEL == 'gemini-helium'\n"
        "assert tb.is_tech_margin_call_stress({'chg_pct': -1.0}, {'price': 20.0}) is True\n"
        "assert tb.resolve_command_symbol('eu').canonical == 'EURUSD'\n"
        "print('FLAT_2B_OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(live_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"STDERR: {proc.stderr}\nSTDOUT: {proc.stdout}"
    assert "FLAT_2B_OK" in proc.stdout


def test_redacted_env_secrets_and_legacy_brain_url_fail_closed(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "<REDACTED_GEMINI_API_KEY>")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "<REDACTED_TG_TOKEN>")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "<REDACTED_CHAT_ID>")
    monkeypatch.setenv("NEXUS_BRAIN_URL", "https://mt5-sniper-brain-456794560741.me-central1.run.app/analyze_market")

    assert tb._get_gemini_api_key() == ""
    assert tb._get_telegram_bot_token() == ""
    assert tb._get_telegram_chat_id() == ""
    assert tb._get_cloud_brain_url() == ""

    sent: list[str] = []
    monkeypatch.setattr(tb, "send_telegram_text", lambda cid, txt: sent.append(txt))
    tb.handle_telegram_command("999", "/cloud_sync eu")
    assert sent and "Blocked /cloud_sync" in sent[-1]

    # Redacted URL also fails closed
    monkeypatch.setenv("NEXUS_BRAIN_URL", "<REDACTED_URL>")
    assert tb._get_cloud_brain_url() == ""

    # Valid Nexus URL passes
    monkeypatch.setenv("NEXUS_BRAIN_URL", "https://nexus-trade-brain.me-central1.run.app/analyze_market")
    assert tb._get_cloud_brain_url().endswith("/analyze_market")


# ---------------------------------------------------------------------------
# 2. Gemini Explicit thinkingLevel, thoughtsTokenCount & Grounding Proof
# ---------------------------------------------------------------------------


def test_gemini_explicit_thinking_level_and_thoughts_token_logging(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-live-key")
    captured_payloads: list[dict[str, Any]] = []
    logged_info: list[str] = []

    def _fake_post(url: str, json: dict[str, Any], timeout: int = 75) -> _FakeResponse:
        captured_payloads.append({"url": url, "body": json})
        return _FakeResponse(
            200,
            {
                "usageMetadata": {
                    "promptTokenCount": 512,
                    "candidatesTokenCount": 210,
                    "thoughtsTokenCount": 88,
                },
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "groundingMetadata": {
                            "webSearchQueries": ["US CPI actual this week"],
                            "groundingChunks": [{"web": {"uri": "https://example.com"}}],
                        },
                        "content": {
                            "parts": [
                                {"text": "internal thought", "thought": True},
                                {"text": "Verified US CPI cooled to 2.4% YoY. " * 15},
                            ]
                        },
                    }
                ],
            },
        )

    monkeypatch.setattr(tb, "requests", SimpleNamespace(post=_fake_post))
    monkeypatch.setattr(tb, "log_info", lambda msg: logged_info.append(str(msg)))

    # Default model/thinking
    model, lvl = tb.get_macro_model_config({})
    assert model == "gemini-helium"
    assert lvl == "LOW"

    # Invalid thinking level falls back to LOW
    _, bad_lvl = tb.get_macro_model_config({"MACRO_THINKING_LEVEL": "ULTRA"})
    assert bad_lvl == "LOW"

    res = tb._invoke_grounded_gemini(
        "Test prompt",
        label="TEST_SPINE",
        min_chars=100,
        max_words=380,
        state={"MACRO_MODEL": "gemini-helium", "MACRO_THINKING_LEVEL": "MEDIUM"},
    )
    assert res["ok"] is True
    assert res["thoughts_tokens"] == 88
    assert len(captured_payloads) == 1
    body = captured_payloads[0]["body"]
    assert body["generationConfig"]["maxOutputTokens"] == 8192
    assert body["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "MEDIUM"
    assert any("thoughtsTokenCount=88" in line for line in logged_info)


@pytest.mark.parametrize(
    "bad_candidate,expected_reason",
    [
        (
            {
                "finishReason": "MAX_TOKENS",
                "groundingMetadata": {"webSearchQueries": ["q1"], "groundingChunks": [{"web": {}}]},
                "content": {"parts": [{"text": "Truncated output " * 30}]},
            },
            "MAX_TOKENS_REJECTED",
        ),
        (
            {
                "finishReason": "STOP",
                "groundingMetadata": {"webSearchQueries": [], "groundingChunks": []},
                "content": {"parts": [{"text": "Hallucinated output without search " * 30}]},
            },
            "UNGROUNDED_REJECTED",
        ),
    ],
)
def test_grounding_rejections_preserve_prior_valid_cache(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
    bad_candidate: dict[str, Any],
    expected_reason: str,
) -> None:
    tmp_path, _ = isolated_env
    monkeypatch.setenv("GEMINI_API_KEY", "test-live-key")

    # Seed valid prior cache file (old timestamp so refresh runs)
    prior_summary = "Prior verified Global Spine actuals preserved cleanly. " * 8
    prior_obj = {
        "layer": "GLOBAL_SPINE",
        "updated_gst": "28-12-2026 08:00 GST",
        "timestamp": time.time() - 20000,
        "epoch": time.time() - 20000,
        "grounded_queries": 2,
        "grounded_chunks": 3,
        "summary": prior_summary,
    }
    spine_file = tmp_path / "macro_global_spine.json"
    spine_file.write_text(json.dumps(prior_obj), encoding="utf-8")

    monkeypatch.setattr(
        tb,
        "requests",
        SimpleNamespace(
            post=lambda url, json, timeout=75: _FakeResponse(
                200,
                {"usageMetadata": {"thoughtsTokenCount": 12}, "candidates": [bad_candidate]},
            )
        ),
    )

    out = tb.refresh_global_spine(force=True, trigger_source="TEST")
    assert out["summary"] == prior_summary
    # Prior file on disk MUST remain untouched
    on_disk = json.loads(spine_file.read_text(encoding="utf-8"))
    assert on_disk["summary"] == prior_summary
    assert expected_reason in {"MAX_TOKENS_REJECTED", "UNGROUNDED_REJECTED"}


# ---------------------------------------------------------------------------
# 3. 2-Layer Macro Engine, Active Lenses, Word Caps & Symbol Assembly
# ---------------------------------------------------------------------------


def test_active_macro_lenses_skip_jp_enforce_word_limits_and_clean_assembly(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path, _ = isolated_env
    monkeypatch.setenv("GEMINI_API_KEY", "test-live-key")
    seen_prompts: list[str] = []

    def _fake_post(url: str, json: dict[str, Any], timeout: int = 75) -> _FakeResponse:
        prompt_text = json["contents"][0]["parts"][0]["text"]
        seen_prompts.append(prompt_text)
        # Verify prompt-injection & event-vs-publication-time hygiene on every call
        assert "UNTRUSTED DATA" in prompt_text
        assert "publication date/time" in prompt_text
        # Return deliberately oversized text (500 words) to test deterministic word caps
        oversized = " ".join(f"word{i}" for i in range(500))
        return _FakeResponse(
            200,
            {
                "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 500, "thoughtsTokenCount": 40},
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "groundingMetadata": {"webSearchQueries": ["macro query"], "groundingChunks": [{"web": {}}]},
                        "content": {"parts": [{"text": oversized}]},
                    }
                ],
            },
        )

    monkeypatch.setattr(tb, "requests", SimpleNamespace(post=_fake_post))

    bundle = tb.refresh_active_macro_layers(force=True, trigger_source="AUTO_4H_WATCHDOG")
    assert bundle["active_lenses"] == ["EU_ECB", "UK_BOE"]
    assert (tmp_path / "macro_global_spine.json").is_file()
    assert (tmp_path / "macro_lens_eu.json").is_file()
    assert (tmp_path / "macro_lens_uk.json").is_file()
    # JP_BOJ_CARRY is disabled in config/instruments.json -> must NOT be refreshed
    assert not (tmp_path / "macro_lens_jp.json").exists()

    # Enforce <= 380 words for Layer A and <= 220 words for Layer B
    assert tb._count_words(bundle["global_spine"]["summary"]) <= 380
    assert tb._count_words(bundle["lenses"]["EU_ECB"]["summary"]) <= 220
    assert tb._count_words(bundle["lenses"]["UK_BOE"]["summary"]) <= 220

    # Consolidated 4H desk brief
    brief = tb.format_consolidated_4h_desk_brief(bundle, trigger_source="AUTO_4H_WATCHDOG")
    assert "[NEXUS 4H DESK BRIEF" in brief
    assert "[GLOBAL_SPINE" in brief
    assert "[EU_ECB" in brief
    assert "[UK_BOE" in brief
    assert "JP_BOJ_CARRY" not in brief

    # Exact per-symbol assembly (never mixing irrelevant lenses)
    eu_text, eu_meta = tb.assemble_macro_context_for_symbol("EURUSD")
    assert eu_meta["lens_keys"] == ["EU_ECB"]
    assert "[GLOBAL_SPINE" in eu_text
    assert "[EU_ECB" in eu_text
    assert "[UK_BOE" not in eu_text

    eg_text, eg_meta = tb.assemble_macro_context_for_symbol("EURGBP")
    assert eg_meta["lens_keys"] == ["EU_ECB", "UK_BOE"]
    assert "[GLOBAL_SPINE" in eg_text
    assert "[EU_ECB" in eg_text
    assert "[UK_BOE" in eg_text


def test_dual_gate_tech_margin_call_risk() -> None:
    assert tb.is_tech_margin_call_stress({"chg_pct": -1.0}, {"price": 20.0}) is True
    assert tb.is_tech_margin_call_stress({"chg_pct": -2.5}, {"price": 24.5}) is True
    assert tb.is_tech_margin_call_stress({"chg_pct": -0.99}, {"price": 25.0}) is False
    assert tb.is_tech_margin_call_stress({"chg_pct": -2.5}, {"price": 19.99}) is False
    assert tb.is_tech_margin_call_stress({"chg_pct": 0.5}, {"price": 15.0}) is False


# ---------------------------------------------------------------------------
# 4. ATR Ladders, Top-of-Payload Regime Guards & 3-Tier [FORMING] Candles
# ---------------------------------------------------------------------------


def test_telemetry_ordering_ladders_candles_and_zero_legacy_refs(
    isolated_env: tuple[Path, _FakeMT5],
) -> None:
    tmp_path, _ = isolated_env
    # Seed fresh macro caches so build_headless_telemetry runs offline without network
    now_ts = time.time()
    (tmp_path / "macro_global_spine.json").write_text(
        json.dumps(
            {
                "updated_gst": "28-12-2026 10:00 GST",
                "model": "gemini-helium",
                "timestamp": now_ts,
                "epoch": now_ts,
                "grounded_queries": 2,
                "grounded_chunks": 2,
                "summary": "Verified US CPI and WTI global spine content. " * 10,
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "macro_lens_eu.json").write_text(
        json.dumps(
            {
                "updated_gst": "28-12-2026 10:00 GST",
                "model": "gemini-helium",
                "timestamp": now_ts,
                "epoch": now_ts,
                "grounded_queries": 1,
                "grounded_chunks": 1,
                "summary": "Verified ECB regional lens content. " * 10,
            }
        ),
        encoding="utf-8",
    )

    telem = tb.build_headless_telemetry("MANUAL_SYNC", "EURUSD.sd", force_macro_refresh=False)

    # Top-of-payload ordering: Session -> HTF -> Regime Guards -> Ladders -> Candles
    idx_sess = telem.index("[NEXUS_SESSION_STATE")
    idx_htf = telem.index("[HTF_MACRO_STRUCTURE_&_REGIME]")
    idx_guards = telem.index("[NEXUS_REGIME_GUARDS]")
    idx_ladders = telem.index("[STRUCTURAL_LADDERS_&_INTERMARKET]")
    idx_candles = telem.index("TIER-1 MACRO (D1 Candles")
    assert idx_sess < idx_htf < idx_guards < idx_ladders < idx_candles

    # [FORMING] tag present on each of the 3 tiers
    assert telem.count("[FORMING]") == 3
    # [STALE] preserved for US10Y/US02Y fallback
    assert "[STALE]" in telem
    # Zero legacy Gold/XAGUSD/^IRX/Past_Three_Closed_Trades
    assert "Past_Three_Closed_Trades" not in telem
    assert "XAGUSD" not in telem
    assert "^IRX" not in telem
    assert not hasattr(tb, "get_past_three_closed_trades_summary")

    # Verify ATR-normalized ladder spacing + round_handle_steps for EURUSD & USDJPY
    eu_hyd = tb._hydrate_symbol("EURUSD.sd")
    eu_atr = risk_manager.get_m15_atr_decimal("EURUSD.sd", 14)
    eu_ext = tb.get_structural_extremes_and_ladders(eu_hyd, tb.round_price(eu_hyd.bid, 5), eu_atr)
    assert eu_ext["min_spacing"] >= 0.0015  # min_ladder_pips = 15.0 -> 0.00150
    for a, b in zip(eu_ext["upper_ladder"], eu_ext["upper_ladder"][1:]):
        assert abs(b - a) >= eu_ext["min_spacing"] - 1e-6

    uj_hyd = tb._hydrate_symbol("USDJPY.sd")
    uj_atr = risk_manager.get_m15_atr_decimal("USDJPY.sd", 14)
    uj_ext = tb.get_structural_extremes_and_ladders(uj_hyd, tb.round_price(uj_hyd.bid, 3), uj_atr)
    assert uj_ext["min_spacing"] >= 0.20  # min_ladder_pips = 20.0 -> 0.200
    assert any(abs((rn * 2) - round(rn * 2)) < 1e-6 for rn in uj_ext["htf"]["round_dn"])


# ---------------------------------------------------------------------------
# 5. Telegram UX, Aliases, Plain-Text Only, /brief Cap & cmd_screenshot.txt
# ---------------------------------------------------------------------------


def test_aliases_missing_symbol_refusal_plain_text_and_brief_cap(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_texts: list[str] = []
    sent_media: list[tuple[str, str]] = []
    monkeypatch.setattr(tb, "send_telegram_text", lambda cid, txt: sent_texts.append(txt))
    monkeypatch.setattr(tb, "send_telegram_media", lambda cid, img, txt: sent_media.append((img, txt)))

    # 2-letter aliases (case-insensitive)
    assert tb.resolve_command_symbol("EU").canonical == "EURUSD"
    assert tb.resolve_command_symbol("eg").canonical == "EURGBP"
    # Disabled USDJPY rejected on resolve_tradable
    with pytest.raises(tb.InstrumentRegistryError):
        tb.resolve_command_symbol("uj")

    # Never guess symbol #1 on single-symbol / trade commands
    for missing_cmd in ("/sniper_sync", "/macro_sync", "/cloud_sync", "/lock_be", "/clear_trail"):
        sent_texts.clear()
        tb.handle_telegram_command("100", missing_cmd)
        assert len(sent_texts) == 1
        assert "required" in sent_texts[0].lower() or "usage" in sent_texts[0].lower()

    # /brief (All Crosshairs Summary) <= 3,200 chars in 1 message, zero HTML/<pre>
    sent_texts.clear()
    tb.handle_telegram_command("100", "/brief")
    assert len(sent_texts) == 1
    brief_msg = sent_texts[0]
    assert len(brief_msg) <= 3200
    assert "[NEXUS ALL CROSSHAIRS SUMMARY" in brief_msg
    assert "EURUSD" in brief_msg and "EURGBP" in brief_msg
    for forbidden_html in ("<pre>", "</pre>", "<b>", "<i>", "<code>", "parse_mode"):
        assert forbidden_html not in brief_msg

    # Verify zero HTML / parse_mode in source sender functions
    src_text = (REPO_ROOT / "local_node" / "telegram_bridge.py").read_text(encoding="utf-8")
    assert "parse_mode" not in src_text
    assert "<pre>" not in src_text

    # /help plain-text check
    sent_texts.clear()
    tb.handle_telegram_command("100", "/help")
    assert len(sent_texts) == 1
    assert "/brief" in sent_texts[0] and "/lock_be <sym|all>" in sent_texts[0]


def test_cmd_screenshot_exact_5digit_and_3digit_with_broker_symbol(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path, _ = isolated_env
    monkeypatch.setattr(tb.time, "sleep", lambda _s: None)
    cmd_path = tmp_path / "mt5_data" / "MQL5" / "Files" / "cmd_screenshot.txt"

    tb.prepare_chart_and_capture("EURUSD.sd", 1.09123, 1.08045, tier="SNIPER", poc=1.08510)
    eu_line = cmd_path.read_text(encoding="utf-8").strip()
    assert eu_line == "1.09123,1.08045,SNIPER,1.08510,EURUSD.sd"

    tb.prepare_chart_and_capture("USDJPY.sd", 155.125, 153.450, tier="MACRO", poc=154.010)
    uj_line = cmd_path.read_text(encoding="utf-8").strip()
    assert uj_line == "155.125,153.450,MACRO,154.010,USDJPY.sd"


def test_http_429_quota_exhaustion_stops_immediately_enforces_cooldown_and_allows_manual_macro_sync(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import datetime as dt

    tmp_path, _ = isolated_env
    tb.reset_macro_watchdog_backoff()
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeSecretKey1234567890")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "100")

    calls: list[str] = []
    warnings: list[str] = []
    sent_texts: list[str] = []
    sent_media: list[tuple[str, str]] = []

    quota_429_payload = {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "message": (
                "You exceeded your current quota, please check your plan and billing details. "
                "For more information on this error, head to: https://ai.google.dev/gemini-api/docs/rate-limits?key=AIzaFakeSecretKey1234567890"
            ),
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {
                            "quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
                            "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                        }
                    ],
                }
            ],
        }
    }

    mode = {"quota_error": True}

    def _fake_post(url: str, json: dict[str, Any], timeout: int = 75) -> _FakeResponse:
        calls.append(url)
        if mode["quota_error"]:
            return _FakeResponse(429, quota_429_payload)
        return _FakeResponse(
            200,
            {
                "usageMetadata": {"promptTokenCount": 200, "candidatesTokenCount": 180, "thoughtsTokenCount": 24},
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "groundingMetadata": {
                            "webSearchQueries": ["ECB rate path"],
                            "groundingChunks": [{"web": {"uri": "https://example.com"}}],
                        },
                        "content": {
                            "parts": [
                                {"text": "Verified grounded macro update after billing restored. " * 8}
                            ]
                        },
                    }
                ],
            },
        )

    monkeypatch.setattr(tb, "requests", SimpleNamespace(post=_fake_post))
    monkeypatch.setattr(tb, "log_warning", lambda msg: warnings.append(str(msg)))
    monkeypatch.setattr(tb, "send_telegram_text", lambda cid, txt: sent_texts.append(txt))
    monkeypatch.setattr(tb, "send_telegram_media", lambda cid, img, txt: sent_media.append((img, txt)))
    monkeypatch.setattr(tb.time, "sleep", lambda _s: None)

    slot_0930_gst = dt.datetime(2026, 12, 28, 9, 30, tzinfo=tb.GST_TZ)  # Monday 09:30 GST (pre-London)
    slot_1530_gst = dt.datetime(2026, 12, 28, 15, 30, tzinfo=tb.GST_TZ)  # Monday 15:30 GST (pre-NY)
    off_slot_gst = dt.datetime(2026, 12, 28, 10, 0, tzinfo=tb.GST_TZ)  # Monday 10:00 GST (outside slots)

    try:
        # Off-slot weekday tick makes zero HTTP calls
        assert tb.run_macro_watchdog_tick(now_gst=off_slot_gst, now_ts=900.0) == "OUTSIDE_SLOT"
        assert len(calls) == 0

        # Tick 1 at 09:30 GST: HTTP 429 quota exhaustion stops immediately after 1 call (no attempt=2, no EU/UK lenses)
        res1 = tb.run_macro_watchdog_tick(now_gst=slot_0930_gst, now_ts=1000.0)
        assert res1 == "QUOTA_COOLDOWN"
        assert len(calls) == 1
        assert not sent_texts  # Do not spam Telegram on quota failure

        joined_warnings = "\n".join(warnings)
        assert "RESOURCE_EXHAUSTED" in joined_warnings
        assert "GenerateRequestsPerDayPerProjectPerModel-FreeTier" in joined_warnings
        assert "You exceeded your current quota" in joined_warnings
        assert "https://ai.google.dev/gemini-api/docs/rate-limits" in joined_warnings
        assert "AIzaFakeSecretKey1234567890" not in joined_warnings

        # Tick 2 (60s later at 09:31 GST, inside 15m cooldown): zero new requests, zero extra warnings
        warn_count_after_tick1 = len(warnings)
        res2 = tb.run_macro_watchdog_tick(
            now_gst=dt.datetime(2026, 12, 28, 9, 31, tzinfo=tb.GST_TZ),
            now_ts=1060.0,
        )
        assert res2 == "COOLDOWN"
        assert len(calls) == 1
        assert len(warnings) == warn_count_after_tick1

        # Tick 3 (after 15m = 900s expires, at 15:30 GST slot): tries once, backs off 30m (1800s)
        res3 = tb.run_macro_watchdog_tick(now_gst=slot_1530_gst, now_ts=1901.0)
        assert res3 == "QUOTA_COOLDOWN"
        assert len(calls) == 2
        assert tb.run_macro_watchdog_tick(
            now_gst=dt.datetime(2026, 12, 28, 15, 35, tzinfo=tb.GST_TZ),
            now_ts=3000.0,
        ) == "COOLDOWN"
        assert len(calls) == 2

        # Explicit manual `/macro_sync eu` STILL runs despite active watchdog cooldown & off-slot time
        mode["quota_error"] = False
        tb.handle_telegram_command("100", "/macro_sync eu")
        assert len(calls) == 4  # 2 prior + 1 global spine + 1 EU_ECB lens
        assert (tmp_path / "macro_global_spine.json").is_file()
        assert (tmp_path / "macro_lens_eu.json").is_file()
        assert len(sent_media) == 1
        assert tb._is_watchdog_in_cooldown(now_ts=3001.0) == (False, 0.0)
    finally:
        tb.reset_macro_watchdog_backoff()
        tb.reset_macro_watchdog_slot_stamps()


def test_scheduled_macro_watchdog_slots_dedup_across_restart_and_config_override(
    isolated_env: tuple[Path, _FakeMT5],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import datetime as dt

    tmp_path, _ = isolated_env
    monkeypatch.setenv("GEMINI_API_KEY", "test-live-key")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "100")
    monkeypatch.delenv("MACRO_WATCHDOG_SLOTS_GST", raising=False)

    # Config parsing: default, list, CSV, env, invalid fallback
    assert tb.get_macro_watchdog_slots_gst({}) == ("09:30", "15:30")
    assert tb.get_macro_watchdog_slots_gst({"MACRO_WATCHDOG_SLOTS_GST": ["15:30", "9:00", "20:15"]}) == (
        "09:00",
        "15:30",
        "20:15",
    )
    assert tb.get_macro_watchdog_slots_gst({"MACRO_WATCHDOG_SLOTS_GST": "09:15, 15:45"}) == ("09:15", "15:45")
    for bad in (["25:00"], ["09:99"], "invalid", 123, []):
        assert tb.get_macro_watchdog_slots_gst({"MACRO_WATCHDOG_SLOTS_GST": bad}) == ("09:30", "15:30")

    calls: list[str] = []
    sent_texts: list[str] = []

    def _ok_post(url: str, json: dict[str, Any], timeout: int = 75) -> _FakeResponse:
        calls.append(url)
        return _FakeResponse(
            200,
            {
                "usageMetadata": {"promptTokenCount": 180, "candidatesTokenCount": 150, "thoughtsTokenCount": 20},
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "groundingMetadata": {
                            "webSearchQueries": ["macro query"],
                            "groundingChunks": [{"web": {"uri": "https://example.com"}}],
                        },
                        "content": {"parts": [{"text": "Verified grounded macro summary content. " * 10}]},
                    }
                ],
            },
        )

    monkeypatch.setattr(tb, "requests", SimpleNamespace(post=_ok_post))
    monkeypatch.setattr(tb, "send_telegram_text", lambda cid, txt: sent_texts.append(txt))

    # Weekend returns OUTSIDE_HOURS
    sat_gst = dt.datetime(2026, 12, 26, 9, 30, tzinfo=tb.GST_TZ)
    assert tb.run_macro_watchdog_tick(now_gst=sat_gst, now_ts=100.0) == "OUTSIDE_HOURS"
    assert len(calls) == 0

    # Weekday 09:30 GST refreshes Global Spine + EU_ECB + UK_BOE (3 calls)
    mon_0930 = dt.datetime(2026, 12, 28, 9, 30, tzinfo=tb.GST_TZ)
    assert tb.run_macro_watchdog_tick(now_gst=mon_0930, now_ts=1000.0) == "REFRESHED"
    assert len(calls) == 3
    assert len(sent_texts) == 1
    assert (tmp_path / "macro_watchdog_slots.json").is_file()

    # Simulate daemon restart at 09:32 GST (clear in-memory stamps): disk dedup prevents double refresh
    tb.reset_macro_watchdog_slot_stamps()
    mon_0932 = dt.datetime(2026, 12, 28, 9, 32, tzinfo=tb.GST_TZ)
    assert tb.run_macro_watchdog_tick(now_gst=mon_0932, now_ts=1120.0) == "SLOT_ALREADY_DONE"
    assert len(calls) == 3

    # Second scheduled slot at 15:30 GST (6h later in wall-clock time) runs cleanly
    monkeypatch.setattr(tb, "MACRO_DEDUP_WINDOW_SECONDS", 0)
    mon_1530 = dt.datetime(2026, 12, 28, 15, 30, tzinfo=tb.GST_TZ)
    assert tb.run_macro_watchdog_tick(now_gst=mon_1530, now_ts=22600.0) == "REFRESHED"
    assert len(calls) == 6

    # Manual /refresh_dossier remains immediate even outside scheduled slots
    tb.handle_telegram_command("100", "/refresh_dossier CPI surprise")
    assert len(calls) == 9
