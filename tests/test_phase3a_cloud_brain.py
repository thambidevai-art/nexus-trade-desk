"""Offline Pass 3A tests for isolated FX Cloud Brain (`cloud_brain/cloud_swarm.py`)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
import pytest

from cloud_brain import cloud_swarm as cs

REPO_ROOT = Path(__file__).resolve().parent.parent
CLOUD_DIR = REPO_ROOT / "cloud_brain"

CUSTOM_NON_HEX_SECRET = "Nexus!FX#Desk_2026-CustomToken"


def _sample_gemini_json(
    *,
    desk_verdict: str = "READY",
    verdict_reason: str = "Clean aligned pullback",
    liquidation_regime: str = "NORMAL",
    entry: float = 1.08435,
    sl: float = 1.08115,
    tp1: float = 1.08915,
    tp2: float = 1.09135,
    metric: str = "EURUSD_M15_CANDLE",
) -> dict[str, Any]:
    return {
        "desk_verdict": desk_verdict,
        "verdict_reason": verdict_reason,
        "macro_summary": {
            "bias": "BULLISH",
            "macro_score": 68,
            "rubric_math": "+12 rates +6 prints",
            "three_print_summary": "Cooling US CPI + steady ECB hold",
            "rate_differential_bias": "SUPPORTIVE",
            "liquidation_regime": liquidation_regime,
            "tactical_directive": "Favor pullbacks into Daily POC",
        },
        "key_levels_table": [
            {"zone": "Daily_POC", "price": entry, "basis": "Session volume node"},
        ],
        "technical_blueprint": "Closed M15 pullback above POC with clean H4 shelf.",
        "scenarios": {
            "scenario_a": {
                "name": "POC_Pullback_Long",
                "confidence_score": 74,
                "order_type": "BUY_LIMIT",
                "entry_price": entry,
                "stop_loss": sl,
                "take_profit_1": tp1,
                "take_profit_2": tp2,
                "rationale": "Aligned with HTF trend and Daily POC.",
                "execution_conditions": [
                    {
                        "metric": metric,
                        "operator": "WICK_REJECTION_AT_ZONE",
                        "target_value": entry,
                    }
                ],
                "invalidation_conditions": [
                    {
                        "metric": metric,
                        "operator": "CLOSES_BELOW_ZONE",
                        "target_value": sl,
                    }
                ],
            },
            "scenario_b": {
                "name": "Deep_Shelf_Long",
                "confidence_score": 64,
                "order_type": "BUY_LIMIT",
                "entry_price": entry,
                "stop_loss": sl,
                "take_profit_1": tp1,
                "take_profit_2": tp2,
                "rationale": "Secondary shelf pullback.",
                "execution_conditions": [
                    {
                        "metric": metric,
                        "operator": "WICK_REJECTION_AT_ZONE",
                        "target_value": entry,
                    }
                ],
                "invalidation_conditions": [
                    {
                        "metric": metric,
                        "operator": "CLOSES_BELOW_ZONE",
                        "target_value": sl,
                    }
                ],
            },
        },
    }


class _FakeResponse:
    def __init__(self, status_code: int, body: dict[str, Any], text: str = ""):
        self.status_code = status_code
        self._body = body
        self.text = text or json.dumps(body)

    def json(self) -> dict[str, Any]:
        return self._body


def _make_gemini_http_response(
    payload_obj: dict[str, Any],
    *,
    finish_reason: str = "STOP",
    thoughts_tokens: int = 342,
    cached_tokens: int = 1200,
) -> _FakeResponse:
    return _FakeResponse(
        200,
        {
            "candidates": [
                {
                    "finishReason": finish_reason,
                    "content": {
                        "parts": [
                            {"text": "internal thought", "thought": True},
                            {"text": json.dumps(payload_obj)},
                        ]
                    },
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 2100,
                "candidatesTokenCount": 480,
                "thoughtsTokenCount": thoughts_tokens,
                "cachedContentTokenCount": cached_tokens,
            },
        },
    )


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("SECRET_TOKEN", CUSTOM_NON_HEX_SECRET)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key-12345")
    monkeypatch.delenv("DASHBOARD_PASSPHRASE", raising=False)
    return TestClient(cs.app)


def test_health_check_reports_nexus_trade_brain(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    data = r.json()
    assert data["service"] == "nexus-trade-brain"
    assert data["default_model"] == "gemini-helium"
    assert data["default_thinking_level"] == "MEDIUM"
    assert set(data["allowed_models"]) == {"gemini-helium", "gemini-4-neon"}


def test_auth_fail_closed_custom_non_hex_and_rejects_dashboard_passphrase(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"telemetry": "Spread_To_ATR_Ratio=0.10"}

    # Missing header -> 401
    assert client.post("/analyze_market", json=body).status_code == 401
    # Wrong token -> 401
    assert (
        client.post(
            "/analyze_market",
            json=body,
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 401
    )

    # DASHBOARD_PASSPHRASE must NEVER be accepted by cloud_brain
    monkeypatch.setenv("DASHBOARD_PASSPHRASE", "dash-pass-999")
    assert (
        client.post(
            "/analyze_market",
            json=body,
            headers={"Authorization": "Bearer dash-pass-999"},
        ).status_code
        == 401
    )

    # Redacted SECRET_TOKEN env must fail closed -> 401
    monkeypatch.setenv("SECRET_TOKEN", "<REDACTED_SECRET>")
    assert (
        client.post(
            "/analyze_market",
            json=body,
            headers={"Authorization": "Bearer <REDACTED_SECRET>"},
        ).status_code
        == 401
    )

    # Custom non-hex SECRET_TOKEN succeeds -> 200
    monkeypatch.setenv("SECRET_TOKEN", CUSTOM_NON_HEX_SECRET)
    monkeypatch.setattr(
        cs,
        "requests",
        SimpleNamespace(post=lambda *a, **kw: _make_gemini_http_response(_sample_gemini_json())),
    )
    r = client.post(
        "/analyze_market",
        json=body,
        headers={"Authorization": f"Bearer {CUSTOM_NON_HEX_SECRET}"},
    )
    assert r.status_code == 200
    assert r.json()["desk_verdict"] == "READY"


def test_model_routing_helium_thinking_neon_and_rejects_unapproved(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[dict[str, Any]] = []

    def _fake_post(url: str, headers: dict[str, str], json: dict[str, Any], timeout: int):
        captured.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return _make_gemini_http_response(_sample_gemini_json(), thoughts_tokens=517)

    monkeypatch.setattr(cs, "requests", SimpleNamespace(post=_fake_post))
    auth = {"Authorization": f"Bearer {CUSTOM_NON_HEX_SECRET}"}

    # Default model -> gemini-helium + explicit thinkingLevel MEDIUM + x-goog-api-key header
    r1 = client.post("/analyze_market", json={"telemetry": "EURUSD closed M15"}, headers=auth)
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["model_used"] == "gemini-helium"
    assert d1["thinking_level"] == "MEDIUM"
    assert d1["usageMetadata"]["thoughtsTokenCount"] == 517
    assert d1["usage"]["thoughtsTokenCount"] == 517
    assert captured[0]["url"].endswith("/gemini-helium:generateContent")
    assert "key=" not in captured[0]["url"]
    assert captured[0]["headers"]["x-goog-api-key"] == "test-gemini-key-12345"
    gcfg1 = captured[0]["json"]["generationConfig"]
    assert gcfg1["thinkingConfig"] == {"thinkingLevel": "MEDIUM"}
    assert gcfg1["maxOutputTokens"] == 8192

    # High-conviction gemini-4-neon + HIGH thinking (no temperature key for gemini-4*)
    r2 = client.post(
        "/analyze_market",
        json={
            "telemetry": "EURUSD closed M15",
            "model_name": "gemini-4-neon",
            "thinking_level": "HIGH",
        },
        headers=auth,
    )
    assert r2.status_code == 200
    assert captured[1]["url"].endswith("/gemini-4-neon:generateContent")
    gcfg2 = captured[1]["json"]["generationConfig"]
    assert gcfg2["thinkingConfig"] == {"thinkingLevel": "HIGH"}
    assert "temperature" not in gcfg2

    # Rejected unapproved models and invalid thinking_level -> HTTP 400
    for bad_model in ("gemini-3.5-flash-lite", "gemini-flash-latest", "gemini-2.5-pro"):
        rb = client.post(
            "/analyze_market",
            json={"telemetry": "x", "model_name": bad_model},
            headers=auth,
        )
        assert rb.status_code == 400

    assert (
        client.post(
            "/analyze_market",
            json={"telemetry": "x", "thinking_level": "ULTRA"},
            headers=auth,
        ).status_code
        == 400
    )


def test_max_tokens_truncation_fails_closed_without_fallback_model(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls_called: list[str] = []

    def _fake_post(url: str, **kwargs: Any):
        urls_called.append(url)
        return _make_gemini_http_response(_sample_gemini_json(), finish_reason="MAX_TOKENS")

    monkeypatch.setattr(cs, "requests", SimpleNamespace(post=_fake_post))
    r = client.post(
        "/analyze_market",
        json={"telemetry": "EURUSD M15"},
        headers={"Authorization": f"Bearer {CUSTOM_NON_HEX_SECRET}"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["desk_verdict"] == "BLOCKED"
    assert "MAX_TOKENS" in data["verdict_reason"]
    assert data["playbook"]["scenarios"] == {}
    # Never fell back to gemini-flash-latest
    assert all("gemini-helium" in u for u in urls_called)


def test_prefix_caching_byte_identity_and_prompt_hygiene(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[tuple[str, str]] = []

    def _fake_post(url: str, headers: dict[str, str], json: dict[str, Any], timeout: int):
        sys_txt = json["systemInstruction"]["parts"][0]["text"]
        usr_txt = json["contents"][0]["parts"][0]["text"]
        prompts.append((sys_txt, usr_txt))
        return _make_gemini_http_response(_sample_gemini_json())

    monkeypatch.setattr(cs, "requests", SimpleNamespace(post=_fake_post))
    auth = {"Authorization": f"Bearer {CUSTOM_NON_HEX_SECRET}"}
    shared_spine = "Fed held rates at 4.25%; US CPI print 2.6% YoY (Event: 2026-12-10)."

    client.post(
        "/analyze_market",
        json={
            "trigger_reason": "2H_SCHEDULED_SYNC_EURUSD",
            "symbol": "EURUSD.sd",
            "canonical_symbol": "EURUSD",
            "style_bias": "TREND_AND_PULLBACK",
            "spot_price": 1.08455,
            "global_spine": shared_spine,
            "regional_lens": "[EU_ECB]\nECB steady.",
            "telemetry": "M15 closed candle telemetry for EURUSD",
        },
        headers=auth,
    )
    client.post(
        "/analyze_market",
        json={
            "trigger_reason": "2H_SCHEDULED_SYNC_EURGBP",
            "symbol": "EURGBP.sd",
            "canonical_symbol": "EURGBP",
            "style_bias": "MEAN_REVERSION_PREFERRED",
            "spot_price": 0.85675,
            "global_spine": shared_spine,
            "regional_lens": "[UK_BOE]\nBoE cautious.",
            "telemetry": "M15 closed candle telemetry for EURGBP",
        },
        headers=auth,
    )

    assert len(prompts) == 2
    # Byte-identical system prompt
    assert prompts[0][0] == prompts[1][0]
    assert "EVENT TIME" in prompts[0][0]
    assert "PUBLICATION TIME" in prompts[0][0]
    assert "<UNTRUSTED_MACRO_DATA>" in prompts[0][0]

    # Byte-identical user prompt prefix up through END SHARED GLOBAL MACRO SPINE
    marker = "=== END SHARED GLOBAL MACRO SPINE ==="
    prefix_eu = prompts[0][1].split(marker, 1)[0] + marker
    prefix_eg = prompts[1][1].split(marker, 1)[0] + marker
    assert prefix_eu == prefix_eg
    assert "EURUSD" not in prefix_eu
    assert "EURGBP" not in prefix_eg
    assert "<UNTRUSTED_MACRO_DATA>" in prefix_eu
    assert "MEAN_REVERSION_PREFERRED" in prompts[1][1]


def test_exact_digit_fx_precision_eurusd_eurgbp_and_usdjpy_ceiling(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_prompts: list[str] = []

    def _fake_post(url: str, headers: dict[str, str], json: dict[str, Any], timeout: int):
        usr_txt = json["contents"][0]["parts"][0]["text"]
        captured_prompts.append(usr_txt)
        if "USDJPY" in usr_txt:
            return _make_gemini_http_response(
                _sample_gemini_json(
                    entry=154.325,
                    sl=153.875,
                    tp1=155.125,
                    tp2=155.625,
                    metric="USDJPY_M15_CANDLE",
                )
            )
        return _make_gemini_http_response(
            _sample_gemini_json(
                entry=0.85675,
                sl=0.85425,
                tp1=0.86075,
                tp2=0.86225,
                metric="EURGBP_M15_CANDLE",
            )
        )

    monkeypatch.setattr(cs, "requests", SimpleNamespace(post=_fake_post))
    auth = {"Authorization": f"Bearer {CUSTOM_NON_HEX_SECRET}"}

    # 5-digit EURGBP (no round(..., 2) truncation, no '$' prefix)
    r_eg = client.post(
        "/analyze_market",
        json={
            "symbol": "EURGBP.sd",
            "canonical_symbol": "EURGBP",
            "style_bias": "MEAN_REVERSION_PREFERRED",
            "spot_price": 0.85685,
            "telemetry": "Spread_To_ATR_Ratio=0.11",
        },
        headers=auth,
    )
    assert r_eg.status_code == 200
    sc_eg = r_eg.json()["playbook"]["scenarios"]["scenario_a"]
    assert sc_eg["entry_price"] == pytest.approx(0.85675, abs=1e-7)
    assert sc_eg["stop_loss"] == pytest.approx(0.85425, abs=1e-7)
    assert sc_eg["take_profit_1"] == pytest.approx(0.86075, abs=1e-7)
    assert sc_eg["execution_conditions"][0]["target_value"] == pytest.approx(0.85675, abs=1e-7)
    assert "$" not in r_eg.json()["raw_debate_transcript"][1]["content"]

    # 3-digit USDJPY with intervention_ceiling 162.0
    r_uj = client.post(
        "/analyze_market",
        json={
            "symbol": "USDJPY.sd",
            "canonical_symbol": "USDJPY",
            "intervention_ceiling": 162.0,
            "spot_price": 154.345,
            "telemetry": "Spread_To_ATR_Ratio=0.09",
        },
        headers=auth,
    )
    assert r_uj.status_code == 200
    sc_uj = r_uj.json()["playbook"]["scenarios"]["scenario_a"]
    assert sc_uj["entry_price"] == pytest.approx(154.325, abs=1e-5)
    assert sc_uj["stop_loss"] == pytest.approx(153.875, abs=1e-5)
    assert "Intervention_Ceiling: 162.000" in captured_prompts[1]


def test_spread_to_atr_exceeded_blocks_before_gemini_call(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = False

    def _should_not_call(*a: Any, **kw: Any):
        nonlocal called
        called = True
        raise AssertionError("Gemini should not be called when spread_to_atr_ratio > 0.22")

    monkeypatch.setattr(cs, "requests", SimpleNamespace(post=_should_not_call))
    auth = {"Authorization": f"Bearer {CUSTOM_NON_HEX_SECRET}"}

    # Via telemetry string
    r = client.post(
        "/analyze_market",
        json={
            "symbol": "EURUSD.sd",
            "telemetry": "Spread_to_ATR_Ratio=0.29 | Session=ASIA",
        },
        headers=auth,
    )
    assert r.status_code == 200
    assert called is False
    assert r.json()["desk_verdict"] == "BLOCKED"
    assert "SPREAD_TO_ATR_EXCEEDED" in r.json()["verdict_reason"]
    assert r.json()["playbook"]["scenarios"] == {}


def test_irreversible_desk_verdict_precedence(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert cs.combine_desk_verdicts("READY", "WAIT") == "WAIT"
    assert cs.combine_desk_verdicts("WAIT", "BLOCKED") == "BLOCKED"
    assert cs.combine_desk_verdicts("BLOCKED", "SKIP") == "SKIP"
    assert cs.combine_desk_verdicts("SKIP", "READY") == "SKIP"
    assert cs.combine_desk_verdicts("UNKNOWN_VAL", "READY") == "BLOCKED"

    # TECH_MARGIN_CALL_LIQUIDATION upgrades READY -> SKIP and wipes scenarios
    monkeypatch.setattr(
        cs,
        "requests",
        SimpleNamespace(
            post=lambda *a, **kw: _make_gemini_http_response(
                _sample_gemini_json(
                    desk_verdict="READY",
                    liquidation_regime="TECH_MARGIN_CALL_LIQUIDATION",
                )
            )
        ),
    )
    r = client.post(
        "/analyze_market",
        json={"symbol": "EURUSD.sd", "telemetry": "Regime_Flag=TECH_MARGIN_CALL_RISK"},
        headers={"Authorization": f"Bearer {CUSTOM_NON_HEX_SECRET}"},
    )
    assert r.status_code == 200
    assert r.json()["desk_verdict"] == "SKIP"
    assert r.json()["playbook"]["scenarios"] == {}


def test_container_and_deploy_script_isolation_invariants() -> None:
    dockerfile = (CLOUD_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "python:3.12-slim" in dockerfile
    assert "PORT" in dockerfile
    assert dockerfile.endswith("\n")

    reqs = (CLOUD_DIR / "requirements.txt").read_text(encoding="utf-8").lower()
    assert "httpx" not in reqs

    deploy_ps1_bytes = (CLOUD_DIR / "deploy_cloud_run.ps1").read_bytes()
    assert not deploy_ps1_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in deploy_ps1_bytes
    deploy_ps1 = deploy_ps1_bytes.decode("ascii")
    assert '$ServiceName = "nexus-trade-brain"' in deploy_ps1
    assert '$Region      = "me-central1"' in deploy_ps1
    assert '$ProjectId   = "mt5-sniper-v7-513912"' in deploy_ps1
    assert "--min-instances" in deploy_ps1
    assert "--timeout" in deploy_ps1
    assert "--allow-unauthenticated" in deploy_ps1
    assert "mt5-sniper-brain" in deploy_ps1  # explicit fail-closed guard only
