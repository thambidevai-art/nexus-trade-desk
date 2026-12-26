import os
import re
import json
import time
import requests
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

app = FastAPI(title="MT5 Unified Sniper Cloud Brain v10.6.2", version="10.6.2")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL_NAME = os.getenv("GEMINI_MODEL", os.getenv("GEMINI_MODEL_NAME", "gemini-flash-latest")).strip()

VALID_SECRET_TOKENS = {
    t for t in [
        os.getenv("SECRET_TOKEN", "").strip(),
        os.getenv("DASHBOARD_PASSPHRASE", "").strip(),
    ]
    if t and "<REDACTED" not in t
}

HTTPS = "https" + "://"
GEMINI_BASE_URL = f"{HTTPS}generativelanguage.googleapis.com/v1beta/models"

ALLOWED_METRICS = {
    "DXY", "US10Y", "US02Y", "XAGUSD", "NDX", "VIX",
    "XAUUSD_M15_CANDLE", "XAUUSD_H1_CANDLE", "RSI_14"
}
ALLOWED_OPERATORS = {
    "GREATER_THAN", "LESS_THAN",
    "WICK_REJECTION_AT_ZONE", "CLOSES_ABOVE_ZONE", "CLOSES_BELOW_ZONE"
}
ALLOWED_ORDER_TYPES = {"BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"}

CONDITION_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "metric": {"type": "STRING", "enum": sorted(ALLOWED_METRICS)},
        "operator": {"type": "STRING", "enum": sorted(ALLOWED_OPERATORS)},
        "target_value": {"type": "NUMBER"}
    },
    "required": ["metric", "operator", "target_value"]
}

SCENARIO_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "name": {"type": "STRING"},
        "confidence_score": {"type": "INTEGER"},
        "order_type": {"type": "STRING", "enum": sorted(ALLOWED_ORDER_TYPES)},
        "entry_price": {"type": "NUMBER"},
        "stop_loss": {"type": "NUMBER"},
        "take_profit_1": {"type": "NUMBER"},
        "take_profit_2": {"type": "NUMBER"},
        "rationale": {"type": "STRING"},
        "execution_conditions": {"type": "ARRAY", "items": CONDITION_SCHEMA},
        "invalidation_conditions": {"type": "ARRAY", "items": CONDITION_SCHEMA}
    },
    "required": [
        "name", "confidence_score", "order_type",
        "entry_price", "stop_loss", "take_profit_1", "take_profit_2",
        "rationale", "execution_conditions", "invalidation_conditions"
    ]
}

CLOUD_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "macro_summary": {
            "type": "OBJECT",
            "properties": {
                "bias": {"type": "STRING", "enum": ["BULLISH", "BEARISH", "NEUTRAL"]},
                "macro_score": {"type": "INTEGER"},
                "rubric_math": {"type": "STRING"},
                "three_print_summary": {"type": "STRING"},
                "sovereign_floor": {"type": "STRING", "enum": ["STRONG_PHYSICAL_BID", "NEUTRAL", "ETF_OUTFLOW_DRAG"]},
                "liquidation_regime": {"type": "STRING", "enum": ["NORMAL", "SAFE_HAVEN_BID", "TECH_MARGIN_CALL_LIQUIDATION"]},
                "tactical_directive": {"type": "STRING"}
            },
            "required": [
                "bias", "macro_score", "rubric_math", "three_print_summary",
                "sovereign_floor", "liquidation_regime", "tactical_directive"
            ]
        },
        "key_levels_table": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "zone": {"type": "STRING"},
                    "price": {"type": "NUMBER"},
                    "basis": {"type": "STRING"}
                },
                "required": ["zone", "price", "basis"]
            }
        },
        "technical_blueprint": {"type": "STRING"},
        "scenarios": {
            "type": "OBJECT",
            "properties": {
                "scenario_a": SCENARIO_SCHEMA,
                "scenario_b": SCENARIO_SCHEMA
            },
            "required": ["scenario_a", "scenario_b"]
        }
    },
    "required": ["macro_summary", "key_levels_table", "technical_blueprint", "scenarios"]
}


class MarketPayload(BaseModel):
    trigger_reason: str = "2H_SCHEDULED_SYNC"
    symbol: str = "XAUUSD.micro"
    telemetry: str
    spot_price: float = 0.0


UNIFIED_SYSTEM_PROMPT = """You are the MT5 Unified Sniper v10.6.2 Institutional Cloud Brain (Triple-Lens Macro Strategist + Quantitative Microstructure Architect + Execution Chief).
Perform the full 3-stage institutional synthesis in ONE structured JSON pass anchored STRICTLY to the provided [SESSION_STATE v10.6.2], [HTF_MACRO_STRUCTURE_&_REGIME], [v10.6_Regime_Guards], [WEEKLY USD ECONOMIC SCHEDULE], and [BACKGROUND 6-PILLAR MACRO DOSSIER].

1. ANTI-HALLUCINATION & DETERMINISTIC MACRO SCORING (40% WEIGHT):
- NEVER invent prices, economic prints, or headlines. Anchor strictly to provided telemetry and the verified Macro Dossier.
- Treat any intermarket quote tagged `[STALE]` as unverified (apply 0 pts for that metric rather than scoring a phantom 0.0% move).
- Treat any candle tagged `[FORMING]` as unclosed intraday price action; never treat a `[FORMING]` wick as a confirmed candle close.
- Compute `macro_score` (0 to 100, centered at 50 = Neutral) via this additive rubric:
  * Rates & DXY Trajectory (+/- 20 pts): DXY & US10Y falling = +10 to +20 (Bullish Gold); rising/elevated real-rate drag = -10 to -20 (Bearish Gold).
  * Tier-1 USD 3-Print Trend (`1A`+`1B`+`1C`) (+/- 15 pts): Cooling inflation/labor or dovish Fed = +15; sticky/accelerating inflation or hawkish Fed = -15.
  * Sovereign/BRICS Floor + COT (+/- 10 pts): Strong PBoC/SGE physical bid and de-risked COT = +10 on deep HTF shelves (never intraday knife-catches in strong bear trends).
  * Silver (XAGUSD) Confirmation (+/- 5 pts): XAGUSD outperforming Gold (+0.5% or more lead) = +5; lagging = 0 to -5.
  * Cross-Asset Margin-Call Override (0 or -20 pts): If `Regime_Flag=NORMAL`, apply 0 pts and set `liquidation_regime: "NORMAL"`. Apply -20 pts and `"TECH_MARGIN_CALL_LIQUIDATION"` ONLY when `Regime_Flag=TECH_MARGIN_CALL_RISK`.

2. TECHNICAL ARCHITECTURE & MANDATORY v10.6.2 REGIME GUARDS (60% WEIGHT):
- STRICT POC/VWAP POSITIONAL VETO: For `scenario_a` (Primary Trend Setup), you are STRICTLY FORBIDDEN from issuing a BUY below `Daily_POC`/`Session_VWAP` or a SELL above `Daily_POC`/`Session_VWAP` UNLESS it is a breakout stop order (`BUY_STOP` / `SELL_STOP`) backed by an explicit `CLOSES_ABOVE_ZONE` / `CLOSES_BELOW_ZONE` trigger reclaiming the value boundary.
- STRONG-TREND `scenario_b` REDIRECT: During `STRONG_BEAR_TREND` or `STRONG_BULL_TREND` (`H4_ADX >= 28`), strictly forbid counter-trend M15 knife-catches. `scenario_b` MUST become a Secondary Trend Pullback in the dominant direction. A counter-trend fade is allowed ONLY on an `XAUUSD_H1_CANDLE` `WICK_REJECTION_AT_ZONE` at a verified 2Y-3Y Weekly/Monthly Demand or Supply Shelf.
- INTRADAY_SQUEEZE_OVERRIDE: If `v10.6_Regime_Guards` shows `Intraday_Squeeze_Override=INTRADAY_SQUEEZE_OVERRIDE`, DO NOT issue continuation shorts; favor pullback longs or set short `confidence_score < 55`.
- ADR_EXHAUSTED VETO: If `v10.6_Regime_Guards` shows `ADR_EXHAUSTED`, strictly veto continuation breakout shorts (`SELL_STOP`) and overbought breakout buys (`BUY_STOP` when `M15_RSI(14) >= 68`); prefer mean-reversion or limit pullbacks at POC/VWAP/structural shelves.
- SELL_STOP RESTRICTION: Avoid `SELL_STOP` breakdown orders in choppy or exhausted books; prefer `SELL_LIMIT` pullbacks into POC/VWAP/overhead supply.

3. EXPLICIT CONFIDENCE RUBRIC & CHOP/COIL VETO (SIT ON HANDS WHEN NO EDGE):
- High Conviction (`70-85`): Macro bias, HTF Trend_Regime, POC/VWAP control, and clean H4/D1 structural shelf all align with post-pad `R:R >= 1.50`.
- Moderate Conviction (`58-69`): Clean structural shelf and POC/VWAP alignment with minor macro/HTF friction.
- CHOP / COIL VETO (`< 55` -> Sit on Hands): Force `confidence_score` below `55` (e.g., `42-50`) whenever `H4_ADX < 18` AND `Spot_Price` is trapped inside the `Daily_POC` to `Session_VWAP` coil with no clean structural edge, OR when no valid `>= 1.50` post-pad R:R setup exists.
- Asian / Low-Liquidity Cap: Cap low-edge Asian or pre-London setups at `<= 55`.
- Counter-Trend Knife-Catch Veto: Any setup fighting `STRONG_BEAR_TREND` / `STRONG_BULL_TREND` without an H1 2Y-3Y shelf rejection MUST be scored `35`.

4. WIDER STRUCTURAL SL & TP2_DIRECT CALIBRATION:
- Place raw `stop_loss` strictly behind clean M15/H4 structural swing wicks (`1.0x` to `1.25x M15_ATR` from `entry_price` ? never tight inner-candle noise). Note that local Python adds an additional Auto-Swarm volatility sweep buffer (`~$2.50` to `0.50x M15_ATR`).
- Calibrate `take_profit_2` (`TP2_DIRECT`) to structural HTF supply/demand shelves, `$50` round numbers, PDH/PDL, or PWH/PWL so the post-pad Reward-to-Risk ratio cleanly clears `>= 1.50` on Master (`>= 1.25` on Receiver).
- Keep `technical_blueprint` concise (`<= 180` words), covering `Trend_Regime`, `M15_RSI(14)` / `M15_EMA20/50`, `POC`/`VWAP` alignment, `v10.6_Regime_Guards`, structural wick SL placement, and TP2 magnet."""


def call_gemini_unified(system_instruction: str, user_prompt: str, temperature: float = 0.1) -> tuple[str, str, dict]:
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY environment variable is not set on Cloud Run.")

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY
    }
    models = [GEMINI_MODEL_NAME, "gemini-flash-latest"]
    seen_models = []
    for m in models:
        if m and m not in seen_models:
            seen_models.append(m)

    errors = []
    for attempt in [1, 2]:
        for model in seen_models:
            url = f"{GEMINI_BASE_URL}/{model}:generateContent"
            gen_cfg = {
                "maxOutputTokens": 8192,
                "responseMimeType": "application/json",
                "responseSchema": CLOUD_RESPONSE_SCHEMA,
                "thinkingConfig": {"thinkingLevel": "MEDIUM"}
            }
            if not model.lower().startswith("gemini-4"):
                gen_cfg["temperature"] = temperature

            payload = {
                "systemInstruction": {"parts": [{"text": system_instruction}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": gen_cfg
            }

            try:
                r = requests.post(url, headers=headers, json=payload, timeout=90)
                if r.status_code != 200:
                    errors.append(f"{model}(att={attempt}) HTTP {r.status_code}: {r.text[:220]}")
                    continue

                data = r.json()
                um = data.get("usageMetadata", {}) or {}
                usage = {
                    "prompt_tokens": int(um.get("promptTokenCount", 0) or 0),
                    "output_tokens": int(um.get("candidatesTokenCount", 0) or 0),
                    "thought_tokens": int(um.get("thoughtsTokenCount", 0) or 0),
                    "cached_tokens": int(um.get("cachedContentTokenCount", 0) or 0)
                }

                cands = data.get("candidates", [])
                if not cands:
                    errors.append(f"{model}(att={attempt}) returned 0 candidates")
                    continue

                cand0 = cands[0]
                finish_reason = str(cand0.get("finishReason", "STOP")).upper()
                parts = cand0.get("content", {}).get("parts", [])
                text = "\n".join(
                    p.get("text", "") for p in parts if ("text" in p and not p.get("thought", False))
                ).strip()

                print(
                    f"[v10.6.2 CLOUD USAGE] model={model} att={attempt} finish={finish_reason} "
                    f"in={usage['prompt_tokens']} out={usage['output_tokens']} "
                    f"think={usage['thought_tokens']} cached={usage['cached_tokens']} chars={len(text)}",
                    flush=True
                )

                if finish_reason == "MAX_TOKENS":
                    errors.append(f"{model}(att={attempt}) truncated with MAX_TOKENS")
                    continue

                if text:
                    return text, model, usage
                errors.append(f"{model}(att={attempt}) returned empty visible text")
            except Exception as e:
                errors.append(f"{model}(att={attempt}) exc: {e}")
        time.sleep(2.0)

    raise RuntimeError(" | ".join(errors[-3:]))


def extract_json_object(raw_text: str) -> dict:
    cleaned = re.sub(r"```(?:json)?", "", raw_text, flags=re.IGNORECASE).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start:end + 1]
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        fixed = re.sub(r",\s*([}\]])", r"\1", cleaned)
        return json.loads(fixed)


def infer_and_sanitize_order_type(order_type: str, entry: float, sl: float, tp: float, spot: float) -> str:
    ot = str(order_type or "").upper().strip()
    is_buy = (tp > entry) if (tp > 0 and entry > 0) else (sl < entry)
    if ot in ALLOWED_ORDER_TYPES:
        if is_buy and "SELL" in ot:
            ot = "BUY_LIMIT" if (spot <= 0 or entry <= spot) else "BUY_STOP"
        elif (not is_buy) and "BUY" in ot:
            ot = "SELL_LIMIT" if (spot <= 0 or entry >= spot) else "SELL_STOP"
        return ot

    if is_buy:
        return "BUY_LIMIT" if (spot <= 0 or entry <= spot) else "BUY_STOP"
    return "SELL_LIMIT" if (spot <= 0 or entry >= spot) else "SELL_STOP"


def sanitize_conditions(cond_list: list, default_target: float, is_invalidation: bool, is_sell: bool) -> list:
    if not isinstance(cond_list, list):
        cond_list = []
    valid = []
    for c in cond_list:
        if not isinstance(c, dict):
            continue
        metric = str(c.get("metric", "XAUUSD_M15_CANDLE")).upper().strip()
        operator = str(c.get("operator", "")).upper().strip()
        try:
            raw_t = c.get("target_value") if c.get("target_value") is not None else c.get("value", 0.0)
            target = round(float(raw_t or 0.0), 2)
        except Exception:
            target = 0.0

        if metric not in ALLOWED_METRICS:
            metric = "XAUUSD_M15_CANDLE"
        if operator not in ALLOWED_OPERATORS:
            if is_invalidation:
                operator = "CLOSES_ABOVE_ZONE" if is_sell else "CLOSES_BELOW_ZONE"
            else:
                operator = "WICK_REJECTION_AT_ZONE"
        if target <= 0 and default_target > 0:
            target = round(default_target, 2)

        if target > 0:
            valid.append({"metric": metric, "operator": operator, "target_value": target})
    return valid


def sanitize_and_validate_playbook(raw_json: dict, spot_price: float) -> dict:
    macro_in = raw_json.get("macro_summary", {}) if isinstance(raw_json.get("macro_summary"), dict) else {}
    m_score = int(float(macro_in.get("macro_score", macro_in.get("score", 50)) or 50))
    macro_clean = {
        "bias": str(macro_in.get("bias", "NEUTRAL")).upper(),
        "macro_score": m_score,
        "score": m_score,
        "rubric_math": str(macro_in.get("rubric_math", "")),
        "three_print_summary": str(macro_in.get("three_print_summary", "")),
        "sovereign_floor": str(macro_in.get("sovereign_floor", "STRONG_PHYSICAL_BID")).upper(),
        "liquidation_regime": str(macro_in.get("liquidation_regime", "NORMAL")).upper(),
        "tactical_directive": str(macro_in.get("tactical_directive", ""))
    }

    root_conf = int(float(raw_json.get("confidence_score") or 55))
    scenarios_in = raw_json.get("scenarios", {})
    if not isinstance(scenarios_in, dict):
        scenarios_in = {}
    for k in ["scenario_a", "scenario_b"]:
        if k in raw_json and isinstance(raw_json[k], dict) and k not in scenarios_in:
            scenarios_in[k] = raw_json[k]

    clean_scenarios = {}
    for idx, (k, sc) in enumerate(scenarios_in.items()):
        if not isinstance(sc, dict):
            continue
        try:
            entry = round(float(sc.get("entry_price") or 0.0), 2)
            sl = round(float(sc.get("stop_loss") or 0.0), 2)
            tp1 = round(float(sc.get("take_profit_1") or sc.get("take_profit") or 0.0), 2)
            tp2 = round(float(sc.get("take_profit_2") or tp1), 2)
            conf = max(0, min(100, int(float(sc.get("confidence_score") or root_conf))))
        except Exception:
            continue

        if entry <= 0 or sl <= 0 or tp1 <= 0:
            continue

        ot = infer_and_sanitize_order_type(sc.get("order_type", ""), entry, sl, tp1, spot_price)
        is_sell = "SELL" in ot

        exec_conds = sanitize_conditions(sc.get("execution_conditions", []), entry, is_invalidation=False, is_sell=is_sell)
        inv_conds = sanitize_conditions(sc.get("invalidation_conditions", []), sl, is_invalidation=True, is_sell=is_sell)

        key_name = k if k in ["scenario_a", "scenario_b"] else (f"scenario_{chr(97 + idx)}")
        clean_scenarios[key_name] = {
            "name": str(sc.get("name", sc.get("scenario_name", key_name))),
            "order_type": ot,
            "entry_price": entry,
            "stop_loss": sl,
            "take_profit_1": tp1,
            "take_profit_2": tp2 if tp2 > 0 else tp1,
            "confidence_score": conf,
            "rationale": str(sc.get("rationale", "")),
            "execution_conditions": exec_conds,
            "invalidation_conditions": inv_conds
        }

    return {
        "version": "v10.6.2",
        "macro_summary": macro_clean,
        "scenarios": clean_scenarios
    }


def build_compatible_transcript(raw_parsed: dict, playbook: dict, model_name: str, usage: dict) -> list:
    ms = playbook.get("macro_summary", {})
    a1_text = (
        f"- Macro_Bias: {ms.get('bias', 'NEUTRAL')}\n"
        f"- Macro_Score: {ms.get('macro_score', 50)} ({ms.get('rubric_math', 'Unified rubric')})\n"
        f"- Three_Print_Summary: {ms.get('three_print_summary', '')}\n"
        f"- Sovereign_BRICS_Floor_State: {ms.get('sovereign_floor', 'STRONG_PHYSICAL_BID')}\n"
        f"- Liquidation_vs_Haven_Regime: {ms.get('liquidation_regime', 'NORMAL')}\n"
        f"- Tactical_Directive: {ms.get('tactical_directive', '')}\n"
        f"- Token_Usage: in={usage.get('prompt_tokens', 0)} | out={usage.get('output_tokens', 0)} | think={usage.get('thought_tokens', 0)}"
    )

    lvl_rows = raw_parsed.get("key_levels_table", [])
    lvl_lines = []
    if isinstance(lvl_rows, list):
        for r in lvl_rows:
            if isinstance(r, dict):
                lvl_lines.append(f"  * {r.get('zone', 'Zone')}: ${r.get('price', 0.0)} ({r.get('basis', '')})")
    a2_text = (
        "KEY LEVELS LADDER:\n"
        + ("\n".join(lvl_lines) if lvl_lines else "  * Derived from telemetry")
        + "\n\nTECHNICAL BLUEPRINT:\n"
        + str(raw_parsed.get("technical_blueprint", ""))
    )

    a3_text = json.dumps(playbook, indent=2)
    return [
        {"agent": "Macro_Sentiment_Fundamental_Agent", "model": f"{model_name} (Unified-MEDIUM)", "content": a1_text},
        {"agent": "Technical_Structure_Agent", "model": f"{model_name} (Unified-MEDIUM)", "content": a2_text},
        {"agent": "Weightage_Execution_Chief", "model": f"{model_name} (Unified-MEDIUM)", "content": a3_text}
    ]


@app.get("/")
def health_check():
    return {
        "status": "online",
        "service": "MT5 Unified Sniper Cloud Brain v10.6.2 (Unified 1-Call MEDIUM)",
        "model": GEMINI_MODEL_NAME
    }


@app.post("/analyze_market")
def analyze_market(payload: MarketPayload, authorization: str = Header(default="")):
    token = authorization.replace("Bearer", "").strip()
    if not VALID_SECRET_TOKENS or token not in VALID_SECRET_TOKENS:
        raise HTTPException(status_code=401, detail="Invalid SECRET_TOKEN")

    t0 = time.time()
    try:
        user_prompt = (
            f"Trigger_Reason: {payload.trigger_reason} | Symbol: {payload.symbol} | Spot: ${payload.spot_price}\n\n"
            f"=== LIVE TELEMETRY & VERIFIED MACRO DOSSIER ===\n{payload.telemetry}\n\n"
            "Execute the full v10.6.2 Triple-Lens analysis and return the single validated JSON object now."
        )
        raw_out, model_used, usage = call_gemini_unified(UNIFIED_SYSTEM_PROMPT, user_prompt, temperature=0.1)
        raw_parsed = extract_json_object(raw_out)
        playbook = sanitize_and_validate_playbook(raw_parsed, payload.spot_price)
        transcript = build_compatible_transcript(raw_parsed, playbook, model_used, usage)
        elapsed = round(time.time() - t0, 2)

        return {
            "status": "success",
            "version": "v10.6.2",
            "elapsed_sec": elapsed,
            "usage": usage,
            "playbook": playbook,
            "raw_debate_transcript": transcript
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
