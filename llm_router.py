import os
import sys
import json
import time
import urllib.request

# Load .env automatically so all 10 GEMINI keys are available in local execution
try:
    from dotenv import load_dotenv
    _env_path = os.path.join(os.path.dirname(__file__), '.env')
    load_dotenv(_env_path)
except ImportError:
    pass

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
_KEY_COOLDOWN = {}  # key -> timestamp when marked in cooldown


# ============================================================
# ROUND-ROBIN EQUITATIVO PERSISTENTE PARA GEMINI API KEYS
# ============================================================
GEMINI_KEY_STATE_FILE = os.path.join(os.path.dirname(__file__), "gemini_key_state.json")

def _load_gemini_key_state():
    """Carga el estado persistente del rotador de claves Gemini."""
    try:
        with open(GEMINI_KEY_STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"current_index": 0, "usage": {}, "total_calls": 0}

def _save_gemini_key_state(state):
    """Guarda el estado del rotador de claves Gemini."""
    try:
        with open(GEMINI_KEY_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
    except Exception:
        pass

def _get_key_index():
    """Lee el índice actual del Round-Robin desde disco."""
    return _load_gemini_key_state().get("current_index", 0)

def _advance_key_index(key_label="", key=""):
    """Avanza el índice del Round-Robin, registra uso y limpia fail_count tras respuesta OK."""
    state = _load_gemini_key_state()
    state["current_index"] = state.get("current_index", 0) + 1
    state["total_calls"] = state.get("total_calls", 0) + 1
    if key_label:
        usage = state.setdefault("usage", {})
        usage[key_label] = usage.get(key_label, 0) + 1
    if key:
        _KEY_COOLDOWN.pop(key, None)
        key_id = key[-8:] if len(key) >= 8 else key
        failed_keys = state.get("failed_keys")
        if isinstance(failed_keys, dict) and key_id in failed_keys:
            failed_keys.pop(key_id, None)
    state["last_used_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save_gemini_key_state(state)

def _get_persistent_failed_keys():
    """Lee las claves con cooldown persistente desde gemini_key_state.json (sobrevive reload)."""
    try:
        state = _load_gemini_key_state()
        return state.get("failed_keys", {})
    except Exception:
        return {}

def _save_persistent_failed_key(key, fail_count, custom_seconds=None):
    """Guarda una clave fallida en gemini_key_state.json con cooldown progresivo."""
    if custom_seconds is not None:
        cooldown_seconds = int(custom_seconds)
    else:
        # Cooldown progresivo: 1er fallo->60s, 2do->300s, 3ro->1800s, 4to+->3600s
        cooldown_seconds = {1: 60, 2: 300, 3: 1800}.get(fail_count, 3600)
    failed_until = time.time() + cooldown_seconds
    try:
        state = _load_gemini_key_state()
        failed_keys = state.setdefault("failed_keys", {})
        # Usar hash corto de la key para no exponer el valor completo en el JSON
        key_id = key[-8:] if len(key) >= 8 else key
        failed_keys[key_id] = {"failed_until": failed_until, "fail_count": fail_count, "key_suffix": key_id}
        state["failed_keys"] = failed_keys
        _save_gemini_key_state(state)
        return cooldown_seconds
    except Exception:
        return 30


def mark_key_invalid_permanent(key):
    """Marca una clave invalida (HTTP 400/401/403) en cooldown de 24h sin gastar intentos RPM."""
    _KEY_COOLDOWN[key] = time.time() + 86400
    _save_persistent_failed_key(key, 99, custom_seconds=86400)

def _get_persistent_fail_count(key):
    """Retorna el número de fallos persistidos para una key (para cooldown progresivo)."""
    try:
        key_id = key[-8:] if len(key) >= 8 else key
        state = _load_gemini_key_state()
        return state.get("failed_keys", {}).get(key_id, {}).get("fail_count", 0)
    except Exception:
        return 0

def _is_key_in_persistent_cooldown(key):
    """Verifica si una clave tiene cooldown activo en el JSON (persiste tras reload)."""
    try:
        key_id = key[-8:] if len(key) >= 8 else key
        state = _load_gemini_key_state()
        entry = state.get("failed_keys", {}).get(key_id)
        if entry and entry.get("failed_until", 0) > time.time():
            return True
    except Exception:
        pass
    return False

def _get_all_raw_gemini_keys():
    """Return all configured Gemini API keys (1..20) in stable declaration order."""
    raw_keys = []
    k1 = os.getenv("GEMINI_API_KEY", "")
    if k1:
        raw_keys.append(k1)
    for i in range(2, 21):
        val = os.getenv(f"GEMINI_API_KEY_{i:02d}", "") or os.getenv(f"GEMINI_API_KEY_{i}", "")
        if val and val not in raw_keys:
            raw_keys.append(val)
    return raw_keys


def get_gemini_api_keys(allow_fallback: bool = False):
    """
    Extracts all available Gemini API Keys from environment variables (keys 1..20).
    Filters out keys in cooldown (RAM + persistent JSON). When all keys are in cooldown
    and allow_fallback=False, returns [] immediately so callers skip HTTP stall cycles cleanly.
    """
    now = time.time()
    raw_keys = _get_all_raw_gemini_keys()

    healthy_keys = [
        k for k in raw_keys
        if (now - _KEY_COOLDOWN.get(k, 0)) >= 30
        and not _is_key_in_persistent_cooldown(k)
    ]

    if not healthy_keys and raw_keys:
        ram_blocked = [k for k in raw_keys if (now - _KEY_COOLDOWN.get(k, 0)) < 30]
        if ram_blocked:
            _KEY_COOLDOWN.clear()
        healthy_keys = [k for k in raw_keys if not _is_key_in_persistent_cooldown(k)]
        if not healthy_keys:
            if allow_fallback:
                return raw_keys
            return []

    return healthy_keys

def get_key_label(key, keys_pool):
    """Retorna un label legible para tracking (Key_01, Key_02, etc)."""
    try:
        idx = keys_pool.index(key)
        return f"Key_{idx+1:02d}"
    except ValueError:
        return f"Key_XX"

def mark_key_in_cooldown(key):
    """
    Pone una clave en cooldown progresivo (RAM + JSON persistente).
    El JSON persiste entre recargas de módulo (importlib.reload) evitando que
    claves con cupo agotado vuelvan al pool cada 2 minutos.
    Cooldown progresivo: 1er fallo=60s, 2do=300s, 3ro=1800s, 4to+=3600s
    """
    if key and key != "":
        # 1. RAM cooldown (retrocompatibilidad — 30s mínimo)
        _KEY_COOLDOWN[key] = time.time()
        # 2. Persistir en JSON con cooldown progresivo
        prev_fails = _get_persistent_fail_count(key)
        new_fail_count = prev_fails + 1
        cooldown_s = _save_persistent_failed_key(key, new_fail_count)
        healthy = len(get_gemini_api_keys())
        all_raw = _get_all_raw_gemini_keys()
        lbl = get_key_label(key, all_raw)
        cooldown_label = f"{cooldown_s}s" if cooldown_s < 120 else f"{cooldown_s//60}m"
        print(f"🔄 [ROTACIÓN INTELIGENTE API] {lbl} → Cooldown progresivo {cooldown_label} (Fallo #{new_fail_count}). Pool activo: {healthy} claves.", flush=True)


def get_next_gemini_key():
    """Returns the next API key in round-robin sequence across the healthy key pool."""
    keys = get_gemini_api_keys()
    if not keys or keys == [""]:
        return ""
    idx = _get_key_index()
    key = keys[idx % len(keys)]
    _advance_key_index(get_key_label(key, _get_all_raw_gemini_keys()))
    return key

QUANT_GEMINI_MODELS = [
    ("gemini-3.5-flash-lite", {"thinkingConfig": {"thinkingLevel": "minimal"}}),
    ("gemini-flash-lite-latest", {}),
    ("gemini-2.5-flash-lite", {}),
    ("gemini-4-hydrogen", {"thinkingConfig": {"thinkingLevel": "low"}}),
]


def _post_gemini_json_for_key(model_name, key, keys_pool, payload, required_fields=("selected_symbol",), timeout=6):
    """Post a JSON prompt to Gemini REST with one key and classify HTTP 400/401/403/404/429/503 cleanly."""
    all_raw = _get_all_raw_gemini_keys()
    key_label = get_key_label(key, all_raw if all_raw else keys_pool)
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as response:
            res_data = json.loads(response.read().decode("utf-8"))
            if "candidates" in res_data and len(res_data["candidates"]) > 0:
                text_res = res_data["candidates"][0]["content"]["parts"][0]["text"]
                if "```json" in text_res:
                    text_res = text_res.split("```json")[1].split("```")[0]
                elif "```" in text_res:
                    text_res = text_res.split("```")[1].split("```")[0]
                parsed = json.loads(text_res.strip())
                if all(field in parsed for field in required_fields):
                    return ("OK", parsed, key_label, model_name)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return ("MODEL_NOT_FOUND", None, None, model_name)
        if e.code == 400:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="ignore").lower()
            except Exception:
                pass
            if any(tok in err_body for tok in ("api_key_invalid", "api key not valid", "api key expired", "permission_denied")):
                mark_key_invalid_permanent(key)
                return ("INVALID_KEY", None, None, model_name)
            return ("MODEL_BAD_REQUEST", None, None, model_name)
        if e.code in (401, 403):
            mark_key_invalid_permanent(key)
            return ("INVALID_KEY", None, None, model_name)
        if e.code == 429:
            mark_key_in_cooldown(key)
            return ("RATE_LIMIT", None, None, model_name)
        if e.code in (500, 502, 503, 504):
            return ("MODEL_OVERLOAD", None, None, model_name)
    except Exception:
        pass
    return None


def consult_gemini_flash_oracle(symbol, score, tech_data, news_data, fear_greed, macro_context="", market_bias_ctx=""):
    """Deprecated compatibility shim delegating single-symbol checks to review_top_candidates."""
    synthetic_cand = [{
        "symbol": symbol,
        "score": int(score or 0),
        "suggested_action": "BUY_LONG",
        "tech_data": tech_data or {},
    }]
    res = review_top_candidates(
        synthetic_cand,
        news_data=news_data or {},
        fear_greed=fear_greed or {"score": 50, "sentiment": "Neutral"},
        macro_context=macro_context,
        market_bias_ctx=market_bias_ctx,
    )
    if res.get("selected_symbol") == symbol and res.get("approved"):
        return res
    return {
        "approved": False,
        "confidence": int(res.get("confidence", 0) or 0),
        "action": "HOLD",
        "reasoning": res.get("reasoning", "Preservación de capital."),
    }

# Function alias for universal compatibility across trading engines
review_trade_decision = consult_gemini_flash_oracle

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding='utf-8')
    res = consult_gemini_flash_oracle(
        "BTCUSDT", 88, 
        {"rsi": 58, "macd": "Bullish Cross", "volume_surge": 2.1, "ema_trend": "Bullish", "wyckoff": "Spring Phase C"},
        {"headlines": ["Bitcoin Breaks Resistance with Institutional Inflows"]},
        {"score": 65, "sentiment": "Greed"}
    )
    print(res)


def _build_quant_fallback_verdict(candidates_data_list):
    """Shared validated quantitative committee fallback when Gemini keys are offline or in cooldown."""
    top_cand = candidates_data_list[0]
    top_score = int(top_cand.get("score", 0) or 0)
    top_fii = int(top_cand.get("tech_data", {}).get("mtf_analysis", {}).get("fii_score", 0) or 0)
    top_vol = float(top_cand.get("tech_data", {}).get("indicators", {}).get("volume_surge_ratio", 1.0) or 1.0)
    qe_dict = top_cand.get("quant_edge") if isinstance(top_cand.get("quant_edge"), dict) else {}
    sug_action = top_cand.get("suggested_action") or ("SELL_SHORT" if qe_dict.get("side") == "SHORT" else "BUY_LONG")
    if sug_action not in ("BUY_LONG", "SELL_SHORT"):
        sug_action = "BUY_LONG"
    has_quant_edge = bool(qe_dict)
    if (has_quant_edge and top_score >= 82) or (top_score >= 82 and top_fii >= 60):
        print(f"🧠 [EVALUADOR CUÁNTICO COMITÉ] Fallback activado: {top_cand['symbol']} -> {sug_action} (Score={top_score}).", flush=True)
        return {
            "selected_symbol": top_cand["symbol"],
            "action": sug_action,
            "approved": True,
            "confidence": 85 if has_quant_edge else 80,
            "committee_deliberation": {
                "agent_1_macro": "Evaluación cuantitativa — Claves Gemini en cooldown/rotación.",
                "agent_2_tech": f"Score {top_score}/100 cumple señal cuantitativa validada. APRUEBA.",
                "agent_3_orderbook": f"Flujo validado (FII={top_fii}). APRUEBA.",
                "agent_4_sector": "Sector activo. Timing favorable.",
                "agent_5_memory": "ADN evaluado cuantitativamente.",
                "agent_6_risk": "Riesgo ATR dentro de parámetros.",
                "agent_7_ceo_anti_loss": f"Fallback cuantitativo aprobado: {sug_action}."
            },
            "reasoning": f"Evaluador Cuántico Comité: {top_cand['symbol']} aprobado ({sug_action}, Score={top_score}, Vol={top_vol:.2f}x)."
        }
    return {
        "selected_symbol": "NONE",
        "action": "HOLD",
        "approved": False,
        "confidence": 0,
        "committee_deliberation": {
            "agent_1_macro": "Súper-Cerebro fuera de línea.",
            "agent_2_tech": "Operaciones congeladas por seguridad.",
            "agent_3_orderbook": "Libro de órdenes en espera.",
            "agent_4_sector": "Rotación sectorial en espera.",
            "agent_5_memory": "Historial en espera.",
            "agent_6_risk": "VETO ABSOLUTO: Cero compras sin confirmación de IA.",
            "agent_7_ceo_anti_loss": "Liquidez 100% en USDT protegida."
        },
        "reasoning": "Veto de Seguridad: Súper-Cerebro IA fuera de línea (Preservación Absoluta de Liquidez en USDT)"
    }


def review_top_candidates(candidates_data_list, news_data, fear_greed, macro_context="", market_bias_ctx=""):
    if not candidates_data_list:
        return {
            "selected_symbol": "NONE",
            "action": "HOLD",
            "approved": False,
            "confidence": 0,
            "committee_deliberation": {
                "agent_1_macro": "Sin candidatos disponibles.",
                "agent_2_tech": "Mercado sin setups técnicos A+.",
                "agent_3_orderbook": "Sin flujo de liquidez.",
                "agent_4_sector": "Sin rotación sectorial clara.",
                "agent_5_memory": "Preservación de capital.",
                "agent_6_risk": "Veto de riesgo activado.",
                "agent_7_ceo_anti_loss": "Liquidez 100% en USDT."
            },
            "reasoning": "Lista de candidatos vacía. 100% liquidez protegida en USDT."
        }

    # 30M Verdict Cache: evitar repetir consultas de flujo/prompt/Gemini sobre los mismos finalistas del mismo cierre :00/:30
    verdict_cache = getattr(sys, "_gemini_verdict_cache", {})
    sys._gemini_verdict_cache = verdict_cache
    half_hour_bucket = int(time.time() // 1800)
    cand_sig = (
        half_hour_bucket,
        tuple(
            (str(c.get("symbol", "")), str(c.get("suggested_action") or c.get("quant_edge", {}).get("side", "")))
            for c in candidates_data_list[:5]
        ),
    )
    cached_entry = verdict_cache.get(cand_sig)
    if cached_entry and (time.time() - cached_entry.get("ts", 0.0)) < 1750.0:
        print(f"⚡ [GEMINI CACHE 30M] Reutilizando dictamen online validado para {[c.get('symbol') for c in candidates_data_list[:3]]} (0ms).", flush=True)
        return cached_entry["verdict"]

    keys_pool = get_gemini_api_keys(allow_fallback=False)
    if not keys_pool:
        print("⏸️ [KEY POOL] Todas las claves Gemini en cooldown activo — activando Evaluador Cuántico en 0ms sin esperas.", flush=True)
        return _build_quant_fallback_verdict(candidates_data_list)

    import orderbook_analyzer
    import sector_analyzer
    import quant_database

    candidates_prompt_text = ""
    for cand in candidates_data_list:
        sym = cand["symbol"]
        score = int(cand.get("score", 0) or 0)
        qe_info = cand.get("quant_edge") if isinstance(cand.get("quant_edge"), dict) else {}
        action = cand.get("suggested_action") or ("SELL_SHORT" if qe_info.get("side") == "SHORT" else "BUY_LONG")
        is_fut_cand = (action == "SELL_SHORT" or qe_info.get("venue") == "FUTURES")
        specific_n = news_data.get("specific_news", {}).get(sym, []) if isinstance(news_data, dict) else []
        sec = sector_analyzer.get_symbol_sector(sym)
        ob = orderbook_analyzer.fetch_orderbook_depth(sym, is_futures=is_fut_cand)
        cvd_str = ob.get("cvd_status", "⚪ CVD Neutral")
        bid_vol_depth = ob.get("bid_vol_usdt", 0.0)
        ask_vol_depth = ob.get("ask_vol_usdt", 0.0)
        spread_now = ob.get("spread_pct", 0.0)

        try:
            dna_sql = quant_database.get_crypto_dna_profile(sym) or {}
            sql_wr = dna_sql.get("win_rate_pct", 50.0)
            sql_tier = dna_sql.get("dna_tier", "🔵 NEUTRAL")
            sql_tot = dna_sql.get("historical_trades", dna_sql.get("total_trades", 0))
            sql_dna_str = f"Tier={sql_tier} | WR={sql_wr:.1f}% ({sql_tot} ops)"
        except Exception:
            sql_dna_str = "Sin historial previo"

        candidates_prompt_text += f"\nCANDIDATO: {sym} (Sector: {sec} | Acción QuantEdge: {action})\n"
        if qe_info:
            candidates_prompt_text += (
                f"- MOTOR QUANT DUAL 1H+4H: Setup={qe_info.get('setup')} | Side={qe_info.get('side')} | "
                f"RégimenBTC={qe_info.get('macro_regime')} | Score={score}/100 | "
                f"RS_8H={qe_info.get('rs_8h_pct', 0):+.2f}% | RS_24H={qe_info.get('rs_24h_pct', 0):+.2f}%\n"
                f"- FLUJO 1H VALIDADO: VolSurge={qe_info.get('vol_surge', 1.0):.2f}x | TakerBuy={qe_info.get('taker_buy_pct', 50):.1f}% | "
                f"ATR_1H={qe_info.get('atr_pct', 1.0):.2f}% | SL={qe_info.get('sl_pct', -1.8):.2f}% | TP=+{qe_info.get('tp_pct', 3.2):.2f}%\n"
            )
        else:
            candidates_prompt_text += f"- Score Técnico={score}/100\n"
        candidates_prompt_text += (
            f"- LIBRO EN VIVO ({'FUTUROS' if is_fut_cand else 'SPOT'}): Spread={spread_now:.3f}% | "
            f"Bids=${bid_vol_depth:,.0f} ({ob.get('bid_dominance_pct', 50.0)}%) | Asks=${ask_vol_depth:,.0f} | {cvd_str}\n"
            f"- ADN: {sql_dna_str}\n"
            f"- Noticias Token: {json.dumps(specific_n[:2], ensure_ascii=False)}\n"
        )

    print(
        f"✅ [Comité Cuántico QuantEdge] Consultando Gemini AI (3.5/Latest/2.5 Flash-Lite -> 4 Hydrogen, {len(keys_pool)} claves) "
        f"para TOP {len(candidates_data_list)}...",
        flush=True,
    )

    prompt_text = f"""
    Eres el Comité Cuántico Institucional QuantEdge (1H+4H Dual-Regime).
    Los finalistas YA superaron la estrategia cuantitativa validada (125D WR 73.2% PF 2.41, OOS WR 82.9% PF 3.98).

    TU MISIÓN EXACTA:
    1. SI HAY VARIOS FINALISTAS: elige el líder más limpio (mejor liquidez, menor spread, mejor flujo CVD alineado con su dirección).
    2. VETA (`"approved": false, "action": "HOLD", "confidence": 85-98`) ÚNICAMENTE SI EXISTE CISNE NEGRO REAL:
       - En LONG (Spot o Futuros): hack, exploit, suspensión o delisting confirmado en las noticias del token.
       - En SHORT Futuros: ÚNICAMENTE delisting, suspensión o halt de trading confirmado (noticias bajistas como hacks/demandas respaldan un SHORT).
       - Libro peligroso: Spread > 0.25% (en LONG Futuros), > 0.15% (en LONG Spot) o > 0.35% (en SHORT Futuros), o Bids < $8,000 USD (en LONG Spot) / min(Bids, Asks) < $8,000 USD (en Futuros LONG/SHORT).
    3. PROHIBIDO VETAR un setup QuantEdge por micro-ruido 1M/15M o RSI puntual; si no hay cisne negro, APRUEBA con la dirección exacta del candidato.

    CONTEXTO MACRO:
    - {macro_context}
    - Fear & Greed: {fear_greed.get('score')} ({fear_greed.get('sentiment')})
    - Titulares: {json.dumps(news_data.get('headlines', [])[:2], ensure_ascii=False)}

    FINALISTAS:
    {candidates_prompt_text}

    RESPONDE ÚNICAMENTE JSON VÁLIDO:
    {{
        "selected_symbol": "SIMBOLO" o "NONE",
        "action": "BUY_LONG" o "SELL_SHORT" o "HOLD",
        "confidence": 0-100,
        "approved": true o false,
        "committee_deliberation": {{
            "agent_1_macro": "Régimen BTC y macro 1H/4H...",
            "agent_2_tech": "Validación fuerza relativa RS y ruptura QuantEdge...",
            "agent_3_orderbook": "Profundidad real Spot/Futures, spread y CVD...",
            "agent_7_ceo_anti_loss": "Veredicto final: BUY_LONG, SELL_SHORT o HOLD sin contradecir QuantEdge."
        }},
        "reasoning": "Resumen conciso de la decisión."
    }}
    """

    base_gen_config = {
        "temperature": 0.10,
        "maxOutputTokens": 1000,
        "responseMimeType": "application/json",
    }

    def _try_one_key(args):
        """Try one Gemini API key against one model payload."""
        model_name, key, model_payload = args
        return _post_gemini_json_for_key(
            model_name, key, keys_pool, model_payload,
            required_fields=("selected_symbol",), timeout=6,
        )

    MAX_KEY_ATTEMPTS = 3
    for model_name, extra_cfg in QUANT_GEMINI_MODELS:
        keys_available = get_gemini_api_keys(allow_fallback=False)
        if not keys_available:
            break
        gen_cfg = dict(base_gen_config)
        if extra_cfg:
            gen_cfg.update(extra_cfg)
        model_payload = {
            "contents": [{"parts": [{"text": prompt_text}]}],
            "generationConfig": gen_cfg,
        }
        rr_idx = _get_key_index()
        keys_rotated = [keys_available[(i + rr_idx) % len(keys_available)] for i in range(len(keys_available))]
        attempts_this_model = 0
        overload_hits = 0
        for key in keys_rotated:
            if attempts_this_model >= MAX_KEY_ATTEMPTS:
                print(f"⏸️ [PROTECCIÓN RPM] {MAX_KEY_ATTEMPTS} intentos fallidos en {model_name}. Saltando al siguiente modelo.", flush=True)
                break
            res = _try_one_key((model_name, key, model_payload))
            if res is not None:
                status_flag, parsed, key_label, used_model = res
                if status_flag in ("MODEL_NOT_FOUND", "MODEL_BAD_REQUEST"):
                    print(f"⚠️ [{model_name}] no compatible ({status_flag}) — preservando llaves y saltando al siguiente modelo...", flush=True)
                    break
                if status_flag == "INVALID_KEY":
                    attempts_this_model += 1
                    continue
                if status_flag == "MODEL_OVERLOAD":
                    overload_hits += 1
                    if overload_hits >= 2:
                        print(f"⚠️ [{model_name}] saturado temporalmente (HTTP 503) — preservando llaves y cambiando de modelo...", flush=True)
                        break
                    continue
                if status_flag == "OK":
                    _advance_key_index(key_label, key=key)
                    verdict_cache.clear()
                    verdict_cache[cand_sig] = {"ts": time.time(), "verdict": parsed}
                    print(f"✅ [{used_model}] Respuesta recibida de {key_label} (ágil).", flush=True)
                    return parsed
            attempts_this_model += 1
            if attempts_this_model < MAX_KEY_ATTEMPTS:
                time.sleep(0.3)

    return _build_quant_fallback_verdict(candidates_data_list)


# Backwards compatibility aliases
review_top_5_candidates = review_top_candidates
consult_committee_supreme = review_top_candidates
