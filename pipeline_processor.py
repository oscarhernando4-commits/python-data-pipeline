import os
import sys

try:
    sys.stdout.reconfigure(line_buffering=True, encoding='utf-8')
except Exception:
    pass

# Auto-load .env into environment
env_path = os.path.join(os.path.dirname(__file__), ".env")
if os.path.exists(env_path):
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    if k.strip() not in os.environ:
                        os.environ[k.strip()] = v.strip()
    except Exception:
        pass

import json
import time
from datetime import datetime
import quant_edge_engine


# ═══════════════════════════════════════════════════════════════
# 🚫 BLACKLIST ESTÁTICA: Vacía bajo QuantEdge Dual-Regime (los bloqueos
# ahora son dinámicos vía cooldown 18h (símbolo, dirección) y cuarentena SQLite).
# Las 15 exclusiones heredadas (Sep 2 - Nov 12 pre-QuantEdge: AERO, DASH, ICP, APT,
# MORPHO, UNI, AAVE, DOT, SUI, FIL, OP, LINK, NEAR, CAKE, PEPE) reducían el retorno
# 125D de +230.3% a +177.6% y elevaban MaxDD de 12.2% a 14.0%.
# ═══════════════════════════════════════════════════════════════
_BLACKLISTED_TOKENS = set()

# ✅ WHITELIST PREFERENTE: Tokens probados ganadores (WR >= 70% con >= 3 trades)
_WHITELIST_WINNERS = {
    "ZROUSDT",     # 11W/4L, +$0.22
    "ETHFIUSDT",   # 4W/2L, +$0.21
    "IMXUSDT",     # 4W/1L, +$0.20
    "TIAUSDT",     # 4W/0L, +$0.19
    "PENGUUSDT",   # 4W/0L, +$0.18
    "ALGOUSDT",    # 4W/1L, +$0.17
    "INJUSDT",     # 7W/2L, +$0.17
    "XLMUSDT",     # 4W/2L, +$0.14
    "TRUMPUSDT",   # 3W/1L, +$0.14
    "STXUSDT",     # 6W/0L, +$0.14
    "HBARUSDT",    # 5W/0L, +$0.13
    "QNTUSDT",     # 5W/1L, +$0.12
    "AVAXUSDT",    # 4W/1L, +$0.12
    "JUPUSDT",     # 4W/1L, +$0.09
    "FETUSDT",     # 2W/0L, +$0.08
    "POLUSDT",     # 4W/2L, +$0.06 (net positive)
    "XRPUSDT",     # proven winner
    "BNBUSDT",     # low fee asset
    "BTCUSDT",     # core asset
    "ETHUSDT",     # core asset  
    "SOLUSDT",     # core asset
    "LTCUSDT",     # proven stable
    "HYPEUSDT",    # 3W/1L
    "WLFIUSDT",    # recent winner
    "ONDOUSDT",    # recent winner
    "ENAUSDT",     # mixed but recent winner
}

_QE_1H_CACHE = getattr(sys, "_qe_1h_cache", {})
sys._qe_1h_cache = _QE_1H_CACHE


def _aggregate_rolling_1h_from_15m(bars_15m: list, phase: int = 2) -> list:
    """Aggregate contiguous closed 15m klines into rolling 1H bars aligned to phase (:00=0, :30=2)."""
    if not bars_15m or len(bars_15m) < 4:
        return []
    by_ts = {int(b[0]): b for b in bars_15m}
    rolling_1h = []
    for t0 in sorted(by_ts.keys()):
        if ((t0 % 3600000) // 900000) != phase:
            continue
        b0 = by_ts.get(t0)
        b1 = by_ts.get(t0 + 900000)
        b2 = by_ts.get(t0 + 1800000)
        b3 = by_ts.get(t0 + 2700000)
        if not (b0 and b1 and b2 and b3):
            continue
        row = [
            t0,
            b0[1],
            max(b0[2], b1[2], b2[2], b3[2]),
            min(b0[3], b1[3], b2[3], b3[3]),
            b3[4],
        ]
        for idx in range(5, len(b0)):
            row.append(b0[idx] + b1[idx] + b2[idx] + b3[idx])
        rolling_1h.append(row)
    return rolling_1h


def _fetch_closed_rolling_1h_at_30(symbol: str, limit: int = 600, cutoff_now_ms: int = None):
    """Fetch closed 15m klines and aggregate rolling 1H/4H indicators ending at the latest :30 UTC mark."""
    import requests as _req
    global _QE_1H_CACHE
    _QE_1H_CACHE = getattr(sys, "_qe_1h_cache", {})
    sys._qe_1h_cache = _QE_1H_CACHE

    now_ms = int(cutoff_now_ms) if cutoff_now_ms else int(time.time() * 1000)
    last_half_close = (now_ms // 1800000) * 1800000
    if (last_half_close % 3600000) != 1800000:
        last_half_close -= 1800000
    last_closed_open = last_half_close - 3600000

    cached = _QE_1H_CACHE.get(symbol)
    if cached and cached.get("hour_open") == last_closed_open:
        return cached["ind_1h"], cached["ind_4h"]

    raw_chunks = []
    end_ms = now_ms
    for _ in range(2):  # 2x 1000 x 15m = up to 2000 bars (~500 1H = ~125 4H bars)
        chunk = None
        for base_url in (
            "https://data-api.binance.vision/api/v3/klines",
            "https://api.binance.com/api/v3/klines",
        ):
            try:
                r = _req.get(
                    base_url,
                    params={"symbol": symbol, "interval": "15m", "limit": 1000, "endTime": end_ms},
                    timeout=5,
                )
                if r.status_code == 200:
                    data = r.json()
                    if isinstance(data, list) and data:
                        chunk = data
                        break
            except Exception:
                continue
        if not chunk:
            break
        raw_chunks.extend(chunk)
        first_open = int(chunk[0][0])
        if len(chunk) < 1000 or first_open <= 0:
            break
        end_ms = first_open - 1

    if raw_chunks:
        unique_raw = sorted({int(k[0]): k for k in raw_chunks}.values(), key=lambda x: int(x[0]))
        bars_15m = quant_edge_engine.parse_binance_klines(
            unique_raw, only_closed=True, interval_ms=900000, now_ms=now_ms
        )
        bars_1h = _aggregate_rolling_1h_from_15m(bars_15m, phase=2)
        if bars_1h and int(bars_1h[-1][0]) >= last_closed_open and len(bars_1h) >= 220:
            ind_1h = quant_edge_engine.build_indicators(bars_1h)
            bars_4h = quant_edge_engine.resample_1h_to_4h(bars_1h, require_complete_4h=True)
            ind_4h = quant_edge_engine.build_indicators(bars_4h)
            if ind_1h and ind_4h and len(ind_4h.get("c", [])) >= 50:
                _QE_1H_CACHE[symbol] = {"hour_open": last_closed_open, "ind_1h": ind_1h, "ind_4h": ind_4h}
                return ind_1h, ind_4h
    return None, None


def _fetch_closed_signal_klines(symbol: str, limit: int = 600, cutoff_now_ms: int = None):
    """Dispatch closed :00 1H klines (minutes 00-29) or rolling :30 1H/4H klines (minutes 30-59 UTC)."""
    now_ms = int(cutoff_now_ms) if cutoff_now_ms else int(time.time() * 1000)
    if (now_ms % 3600000) >= 1800000:
        return _fetch_closed_rolling_1h_at_30(symbol, limit=limit, cutoff_now_ms=now_ms)
    return _fetch_closed_1h_klines(symbol, limit=limit, cutoff_now_ms=now_ms)


def _fetch_closed_1h_klines(symbol: str, limit: int = 600, cutoff_now_ms: int = None):
    """Fetch closed 1H Binance klines pinned to a uniform cycle cutoff bar across all symbols."""
    import requests as _req
    global _QE_1H_CACHE
    _QE_1H_CACHE = getattr(sys, "_qe_1h_cache", {})
    sys._qe_1h_cache = _QE_1H_CACHE
    now_ms = int(cutoff_now_ms) if cutoff_now_ms else int(time.time() * 1000)
    last_closed_open = ((now_ms // 3600000) - 1) * 3600000
    cached = _QE_1H_CACHE.get(symbol)
    if cached and cached.get("hour_open") == last_closed_open:
        ind_c1h = cached.get("ind_1h")
        if ind_c1h and ind_c1h.get("ts") and int(ind_c1h["ts"][-1]) == last_closed_open:
            return ind_c1h, cached["ind_4h"]

    urls = [
        f"https://data-api.binance.vision/api/v3/klines?symbol={symbol}&interval=1h&limit={limit}",
        f"https://api.binance.com/api/v3/klines?symbol={symbol}&interval=1h&limit={limit}",
    ]
    for url in urls:
        try:
            r = _req.get(url, timeout=8)
            if r.status_code == 200:
                raw = r.json()
                kls_1h = quant_edge_engine.parse_binance_klines(raw, only_closed=True, interval_ms=3600000, now_ms=now_ms)
                kls_4h = quant_edge_engine.resample_1h_to_4h(kls_1h, require_complete_4h=True)
                ind_1h = quant_edge_engine.build_indicators(kls_1h)
                ind_4h = quant_edge_engine.build_indicators(kls_4h)
                if ind_1h and ind_4h:
                    _QE_1H_CACHE[symbol] = {"hour_open": last_closed_open, "ind_1h": ind_1h, "ind_4h": ind_4h}
                    return ind_1h, ind_4h
        except Exception:
            continue
    return None, None


def get_top_pairs():
    try:
        with open("top_100_pairs.json", "r", encoding="utf-8") as f:
            pairs = json.load(f)
            if len(pairs) >= 30:
                return pairs
    except Exception:
        pass
    
    # Fallback to clean 30 active Spot pairs if file is missing or broken
    return [
        "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT",
        "AVAXUSDT", "LINKUSDT", "DOTUSDT", "POLUSDT", "LTCUSDT", "BCHUSDT", "UNIUSDT",
        "ATOMUSDT", "ETCUSDT", "XLMUSDT", "FILUSDT", "NEARUSDT", "APTUSDT", "OPUSDT",
        "ARBUSDT", "LDOUSDT", "INJUSDT", "RENDERUSDT", "TIAUSDT", "SUIUSDT", "SEIUSDT",
        "ORDIUSDT", "TAOUSDT"
    ]

TOP_PAIRS = get_top_pairs()

DATA_MATRIX_FILE = os.path.join(os.path.dirname(__file__), "matrix_100_simulations.json")

def get_obsidian_path():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    obs_path = os.path.join(base_dir, "Obsidian", "01_PROYECTOS", "BINANCE_QUANT_TRADING")
    os.makedirs(obs_path, exist_ok=True)
    return obs_path

def get_obsidian_folder():
    return get_obsidian_path()

OBSIDIAN_FOLDER = get_obsidian_folder()

def get_group_info(index):
    try:
        import simulation_engine as _se
        gid = min(index // 200, 4)
        grp = _se.GENETIC_GROUPS[gid]
        return {
            "group_id": grp["group_id"],
            "group_name": grp["group_name"],
            "threshold_score": grp["min_score"],
            "risk_pct": 1.0,
            "label": grp["description"]
        }
    except Exception:
        return {
            "group_id": 0,
            "group_name": "💎 ÉLITE ESTRICTO (Score≥90, FII≥70)",
            "threshold_score": 90,
            "risk_pct": 1.0,
            "label": "Máxima precisión"
        }


def load_live_matrix():
    now_date = datetime.now().strftime("%y-%m-%d")
    now_time = datetime.now().strftime("%H:%M")
    now_br = f"{now_date}<br>{now_time}"
    
    total_target_accounts = 1000
    
    if not os.path.exists(DATA_MATRIX_FILE):
        accounts = []
        for i in range(0, total_target_accounts):
            assigned_pair = TOP_PAIRS[i % len(TOP_PAIRS)]
            acc_id = "SIM-000 (Réplica Real)" if i == 0 else f"SIM-{i:03d}"
            g_info = get_group_info(i)
            accounts.append({
                "account_id": acc_id,
                "symbol": assigned_pair,
                "group_id": g_info["group_id"],
                "group_name": g_info["group_name"],
                "threshold_score": g_info["threshold_score"],
                "risk_pct": g_info["risk_pct"],
                "permissiveness_label": g_info["label"],
                "initial_capital": 100.0,
                "current_balance": 100.0,
                "pnl_usd": 0.0,
                "current_level": 1,
                "consecutive_losses": 0,
                "last_result": "Esperando",
                "last_trade_time": now_br,
                "position": None,
                "trades_count": 0,
                "wins": 0,
                "losses": 0,
                "status": "BUSCANDO_OPORTUNIDAD"
            })
        data = {
            "total_fund_usd": 100000.0,
            "current_total_usd": 100000.0,
            "net_pnl_usd": 0.0,
            "global_win_rate_pct": 0.0,
            "accounts": accounts
        }
        with open(DATA_MATRIX_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return data
        
    with open(DATA_MATRIX_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
        accounts = data.get("accounts", [])
        
        # Expand seamlessly if fewer than 1000 accounts
        if len(accounts) < total_target_accounts:
            existing_count = len(accounts)
            for i in range(existing_count, total_target_accounts):
                assigned_pair = TOP_PAIRS[i % len(TOP_PAIRS)]
                acc_id = f"SIM-{i:03d}"
                g_info = get_group_info(i)
                accounts.append({
                    "account_id": acc_id,
                    "symbol": assigned_pair,
                    "group_id": g_info["group_id"],
                    "group_name": g_info["group_name"],
                    "threshold_score": g_info["threshold_score"],
                    "risk_pct": g_info["risk_pct"],
                    "permissiveness_label": g_info["label"],
                    "initial_capital": 100.0,
                    "current_balance": 100.0,
                    "pnl_usd": 0.0,
                    "current_level": 1,
                    "consecutive_losses": 0,
                    "last_result": "Esperando",
                    "last_trade_time": now_br,
                    "position": None,
                    "trades_count": 0,
                    "wins": 0,
                    "losses": 0,
                    "status": "BUSCANDO_OPORTUNIDAD"
                })
            data["accounts"] = accounts
            data["total_fund_usd"] = 100000.0
            data["current_total_usd"] = sum(a.get("current_balance", 100.0) for a in accounts)
            
        for i, acc in enumerate(accounts):
            # Enforce strict 67 Top 100 CMC pairs on every single account
            if acc.get("symbol") not in TOP_PAIRS:
                acc["symbol"] = TOP_PAIRS[i % len(TOP_PAIRS)]
            if acc.get("position") and acc["position"].get("symbol") not in TOP_PAIRS:
                acc["position"] = None
                acc["status"] = "BUSCANDO_OPORTUNIDAD"
                
            # Solo asignar group_info si la cuenta no tiene group_id asignado
            if "group_id" not in acc:
                g_info = get_group_info(i)
                acc["group_id"] = g_info["group_id"]
                acc["group_name"] = g_info["group_name"]
                acc["threshold_score"] = g_info["threshold_score"]
                acc["risk_pct"] = g_info["risk_pct"]
                acc["permissiveness_label"] = g_info["label"]
            pnl = acc.get("pnl_usd", 0.0)
            if "last_result" not in acc or acc["last_result"] in ["NINGUNO", "-"]:
                if pnl > 0:
                    acc["last_result"] = f"🟢 Ganó +${pnl:.2f}"
                elif pnl < 0:
                    acc["last_result"] = f"🔴 Perdió -${abs(pnl):.2f}"
                elif acc.get("position") is not None:
                    acc["last_result"] = "🔵 En Curso"
                else:
                    acc["last_result"] = "Esperando"
            acc["last_trade_time"] = now_br
        return data

def save_live_matrix(data):
    with open(DATA_MATRIX_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    sync_live_matrix_obsidian(data)
    try:
        import master_dashboard_generator
        master_dashboard_generator.generate_master_dashboard()
    except Exception as e:
        print(f"Master dashboard sync note: {e}")


def _build_qe_symbol_entry(sym: str, s1h: dict, s4h: dict, qe_sig: dict = None) -> dict:
    """Build lightweight QuantEdge 1H/4H telemetry entry without legacy MTF HTTP calls."""
    px = float(s1h["c"][-1]) if s1h.get("c") else 0.0
    rsi_1h = round(float(s1h["rsi"][-1]), 1) if s1h.get("rsi") else 50.0
    rsi_4h = round(float(s4h["rsi"][-1]), 1) if s4h.get("rsi") else 50.0
    vs_1h = round(float(s1h["vs"][-1]), 2) if s1h.get("vs") else 1.0
    obv_acc = bool(len(s1h.get("obv", [])) >= 7 and s1h["obv"][-1] > s1h["obv"][-7])
    e21_1h = float(s1h["e21"][-1]) if s1h.get("e21") else px
    e21_4h = float(s4h["e21"][-1]) if s4h.get("e21") else px
    e50_4h = float(s4h["e50"][-1]) if s4h.get("e50") else px
    trend_4h = "BULLISH" if e21_4h > e50_4h else ("BEARISH" if e21_4h < e50_4h else "NEUTRAL")

    if isinstance(qe_sig, dict) and qe_sig.get("score"):
        score = int(qe_sig["score"])
    else:
        score = 50
        if px > e21_1h:
            score += 15
        if e21_4h > e50_4h:
            score += 10
        if obv_acc:
            score += 10
        if vs_1h >= 1.35:
            score += 10
        score = max(10, min(95, score))

    return {
        "score": score,
        "price": px,
        "risk": {},
        "tech": {
            "current_price": px,
            "confluence_score": score,
            "macro_trend_1h": "BULLISH" if px > e21_1h else "BEARISH",
            "macro_trend_4h": trend_4h,
            "indicators": {
                "rsi_15m": rsi_1h,
                "volume_surge_ratio": vs_1h,
            },
            "institutional_analysis": {
                "trade_quality": "A_QUANT" if isinstance(qe_sig, dict) else ("B_TREND" if score >= 75 else "C_WAIT"),
            },
            "mtf_analysis": {
                "fii_score": 65 if (obv_acc and vs_1h >= 1.2) else 40,
                "vol_surge_1m": vs_1h,
                "rsi_15m": rsi_1h,
                "is_obv_accumulating": obv_acc,
                "range_position_1m": 0.5,
                "range_position_15m": 0.5,
                "rsi_structure": {
                    "rsi_1m": rsi_1h,
                    "rsi_2m": rsi_1h,
                    "rsi_5m": rsi_1h,
                    "rsi_15m": rsi_1h,
                    "rsi_1h": rsi_1h,
                    "rsi_4h": rsi_4h,
                },
            },
        },
    }


def run_infinite_trading_matrix_cycle():
    sys.stdout.reconfigure(encoding='utf-8')
    global TOP_PAIRS
    TOP_PAIRS = get_top_pairs()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{now_str}] 🚀 Running QuantEdge-First Dual-Regime Cycle ({len(TOP_PAIRS)} pares)...", flush=True)

    import concurrent.futures
    import api_connector
    import learning_engine
    import quant_database

    real_st_pre = api_connector.load_real_account_state()
    active_pos_pre = real_st_pre.get("position")
    if active_pos_pre and active_pos_pre.get("symbol"):
        sym = active_pos_pre.get("symbol")
        print(f"🛡️ [MODO GUARDIÁN] Posición activa en {sym} — delegando gestión al heartbeat.", flush=True)
        api_connector.quick_position_heartbeat()
        return

    symbol_analysis_map = {}
    try:
        _pre_bl = learning_engine.get_dynamic_blacklist()
    except Exception:
        _pre_bl = {}

    gemini_res = {}
    candidates_for_gemini = []
    real_st_check = real_st_pre
    macro_qe = {"regime": "TRANSITION", "btc_price": 0.0, "btc_rsi_4h": 50.0, "btc_1h_ret": 0.0}
    valid_base_candidates = []
    if TOP_PAIRS:
        try:

            # ═══════════════════════════════════════════════════════════════════
            # 📊 MOTOR CUÁNTICO DUAL-REGIME 1H+4H (VALIDADO 125D & 30D 1-MINUTO)
            #   - BULL (BTC 4H E21>E50 & 1H>E50/E21): RS_BREAK (Spot LONG)
            #   - TRANSITION / FLAT: DECOUPLED_LEADER (Spot LONG solo RS24>=+5%)
            #   - BEAR_CRASH (BTC 4H E21<E50 & RSI<=47): BEAR_SHORT (Futures SHORT si habilitado)
            #   Si Futures no está habilitado en el API key -> Preserva 100% USDT seguro en bear!
            # ═══════════════════════════════════════════════════════════════════
            cycle_now_ms = int(time.time() * 1000)
            is_half_hour_close = (cycle_now_ms % 3600000) >= 1800000
            btc_1h_ind, btc_4h_ind = _fetch_closed_signal_klines("BTCUSDT", limit=600, cutoff_now_ms=cycle_now_ms)
            macro_qe = quant_edge_engine.detect_macro_regime(btc_1h_ind, btc_4h_ind)
            allow_short_live = api_connector.is_futures_trading_enabled()
            allow_long_live = bool(quant_edge_engine.SPOT_LONG_ENABLED)
            allow_fut_long_live = bool(getattr(quant_edge_engine, "FUTURES_LONG_ENABLED", False)) and allow_short_live
            cd_map_real = real_st_check.get("_symbol_side_cooldown", {}) if isinstance(real_st_check, dict) else {}
            avail_fut_collat = (
                float((real_st_check.get("_cached_usdt_free", 0.0) or 0.0))
                + float((real_st_check.get("_cached_futures_usdt_free", 0.0) or 0.0))
            ) if isinstance(real_st_check, dict) else 0.0
            now_sec_eval = time.time()

            print(
                f"🌐 [RÉGIMEN QUANT DUAL] BTC=${macro_qe.get('btc_price', 0):,.2f} | "
                f"Régimen={macro_qe['regime']} | 4H_RSI={macro_qe.get('btc_rsi_4h', 50):.1f} | "
                f"1H_Ret={macro_qe.get('btc_1h_ret', 0):+.2f}% | "
                f"Spot_LONG={'ACTIVO (:00)' if allow_long_live else 'OFF (USDT Protegido)'} | "
                f"Futures_LONG={'ACTIVO (2x RS_BREAK :00)' if allow_fut_long_live else 'OFF'} | "
                f"Futures_SHORT={'ACTIVO (3x :00/:30)' if allow_short_live else 'OFF'}",
                flush=True
            )

            qe_eligible_syms = []
            _quar_side_pre = "SHORT" if macro_qe.get("is_bear", False) else ("LONG" if (allow_long_live or allow_fut_long_live) else "SHORT")
            for s_u in TOP_PAIRS:
                if not s_u or s_u == "BTCUSDT" or s_u in _BLACKLISTED_TOKENS:
                    continue
                if _pre_bl.get(s_u, {}).get("tier") == "HARD":
                    continue
                if not allow_long_live and not api_connector.is_futures_symbol_tradable(s_u, leverage=3):
                    continue
                try:
                    if quant_database.is_symbol_in_quarantine(s_u, side=_quar_side_pre)[0]:
                        continue
                except Exception:
                    pass
                qe_eligible_syms.append(s_u)

            _has_open_sim_pre = False
            try:
                import simulation_engine as _sim_pre
                _m_pre = _sim_pre.load_matrix()
                _has_open_sim_pre = any(bool(a.get("position")) for a in _m_pre.get("accounts", []))
            except Exception:
                pass

            qe_ind_map = {}
            _should_fetch_alts = (
                _has_open_sim_pre
                or (macro_qe.get("is_bear", False) and allow_short_live)
                or (macro_qe.get("is_bull", False) and (allow_long_live or (allow_fut_long_live and not is_half_hour_close)))
                or (not macro_qe.get("is_bear", False) and not macro_qe.get("is_bull", False) and allow_long_live)
            )
            _skip_alt_fetch = not _should_fetch_alts
            if _skip_alt_fetch:
                print(
                    f"⚡ [MODO SOLO FUTUROS] Régimen BTC={macro_qe['regime']} (barra {':30' if is_half_hour_close else ':00'}, sin ventana activa ni sims abiertas) — "
                    f"omitiendo descarga 1H/4H de {len(qe_eligible_syms)} alts para proteger cuota/latencia.",
                    flush=True,
                )
            else:
                try:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as qe_ex:
                        fut_map = {qe_ex.submit(_fetch_closed_signal_klines, s, 600, cycle_now_ms): s for s in qe_eligible_syms}
                        for fut in concurrent.futures.as_completed(fut_map):
                            sym_k = fut_map[fut]
                            try:
                                s1h, s4h = fut.result()
                                if s1h and s4h:
                                    qe_ind_map[sym_k] = (s1h, s4h)
                            except Exception:
                                pass
                except Exception as e_qef:
                    print(f"⚠️ Error carga paralela velas 1H/4H: {e_qef}")

            if btc_1h_ind and btc_4h_ind:
                symbol_analysis_map["BTCUSDT"] = _build_qe_symbol_entry("BTCUSDT", btc_1h_ind, btc_4h_ind)

            valid_base_candidates = []
            proximity_candidates = []

            for idx, csym in enumerate(qe_eligible_syms, 1):
                s_pair = qe_ind_map.get(csym)
                diag_reasons = []

                if not s_pair:
                    diag_reasons.append("SIN_VELAS_1H_4H")
                else:
                    symbol_analysis_map[csym] = _build_qe_symbol_entry(csym, s_pair[0], s_pair[1])
                    qe_sig = quant_edge_engine.evaluate_asset_signal(
                        symbol=csym,
                        sym_1h=s_pair[0],
                        sym_4h=s_pair[1],
                        btc_1h=btc_1h_ind,
                        btc_4h=btc_4h_ind,
                        allow_short=allow_short_live,
                        allow_long=allow_long_live,
                        allow_futures_long=(allow_fut_long_live and not is_half_hour_close),
                        cooldown_map=cd_map_real,
                        now_sec=now_sec_eval,
                    )
                    if qe_sig is None:
                        diag_reasons.append(f"SIN_SETUP_{macro_qe['regime']}")
                    elif qe_sig["side"] == "LONG" and (is_half_hour_close or (not allow_long_live and not allow_fut_long_live)):
                        continue
                    elif (qe_sig["side"] == "SHORT" or qe_sig.get("venue") == "FUTURES") and not api_connector.is_futures_symbol_tradable(
                        csym,
                        collateral_usd=(max(0.0, avail_fut_collat - 0.05) if avail_fut_collat >= 5.0 else None),
                        leverage=int(qe_sig.get("leverage", 3 if qe_sig["side"] == "SHORT" else 2)),
                    ):
                        diag_reasons.append(f"SIN_CONTRATO_FUTURES({csym})")
                    else:
                        is_quar_dir = False
                        quar_dir_msg = ""
                        try:
                            is_quar_dir, quar_dir_msg = quant_database.is_symbol_in_quarantine(csym, side=qe_sig["side"])
                        except Exception:
                            pass
                        if is_quar_dir:
                            diag_reasons.append(quar_dir_msg)
                            proximity_candidates.append({
                                "sym": csym,
                                "rank": idx,
                                "score": symbol_analysis_map.get(csym, {}).get("score", 50),
                                "diag": ", ".join(diag_reasons[:2]),
                            })
                            continue

                        news_veto_msg = None
                        try:
                            import macro_mcp_gateway as _mmcp
                            _nv = _mmcp.get_news_and_black_swan_sentinel(csym, side=qe_sig["side"])
                            if _nv.get("symbol_veto", False):
                                news_veto_msg = _nv.get("veto_reason", "VetoNoticiaCisneNegro")
                        except Exception:
                            pass

                        if news_veto_msg:
                            diag_reasons.append(news_veto_msg)
                        else:
                            symbol_analysis_map[csym] = _build_qe_symbol_entry(csym, s_pair[0], s_pair[1], qe_sig=qe_sig)
                            cand_enriched = {
                                "symbol": csym,
                                "score": qe_sig["score"],
                                "price": symbol_analysis_map[csym]["price"],
                                "tech_data": symbol_analysis_map[csym]["tech"],
                                "suggested_action": "SELL_SHORT" if qe_sig["side"] == "SHORT" else "BUY_LONG",
                                "quant_edge": qe_sig,
                            }
                            valid_base_candidates.append(cand_enriched)
                            print(
                                f"  🟢 [QUANT SIGNAL #{idx:02d}] {csym:<10} | {qe_sig['setup']:<16} | {qe_sig['side']:<5} | "
                                f"Score={qe_sig['score']} | RS8={qe_sig['rs_8h_pct']:+.1f}% | Vol={qe_sig['vol_surge']:.2f}x | "
                                f"Taker={qe_sig['taker_buy_pct']:.1f}% | SL={qe_sig['sl_pct']:.2f}% / TP=+{qe_sig['tp_pct']:.2f}%",
                                flush=True,
                            )
                            continue

                proximity_candidates.append({
                    "sym": csym,
                    "rank": idx,
                    "score": symbol_analysis_map.get(csym, {}).get("score", 50),
                    "diag": ", ".join(diag_reasons[:2]),
                })

            valid_base_candidates.sort(key=lambda c: c.get("quant_edge", {}).get("quant_rank", 0.0), reverse=True)
            mins_since_bar_close = (cycle_now_ms % 1800000) / 60000.0

            if not valid_base_candidates:
                top_prox = proximity_candidates[:3]
                prox_str = " | ".join([f"#{p['rank']} {p['sym']} ({p['diag']})" for p in top_prox])
                print(f"🛡️ [RADAR QUANT DUAL] 0 de {len(qe_eligible_syms)} activos cumplen entrada validada en régimen {macro_qe['regime']}. 100% USDT preservado. [{prox_str}]", flush=True)
                gemini_res = {
                    "selected_symbol": "NONE",
                    "action": "HOLD",
                    "approved": False,
                    "confidence": 98,
                    "reasoning": f"0 activos cumplen criterio cuantitativo estricto en régimen {macro_qe['regime']}. Capital 100% protegido."
                }
                winner_sym = "NONE"
                candidates_for_gemini = []
            elif mins_since_bar_close > 10.0:
                rem_to_fresh = max(0.5, 30.0 - mins_since_bar_close)
                print(
                    f"⏳ [VELA FRESCA GATE] Setups detectados ({[c['symbol'] for c in valid_base_candidates[:3]]}), "
                    f"pero pasaron {mins_since_bar_close:.1f}m (>10.0m) desde el último cierre :00/:30. "
                    f"Esperando cierre fresco en ~{rem_to_fresh:.1f}m para evitar entrada tardía.",
                    flush=True,
                )
                gemini_res = {
                    "selected_symbol": "NONE",
                    "action": "HOLD",
                    "approved": False,
                    "confidence": 95,
                    "reasoning": f"Protección Vela Fresca: {mins_since_bar_close:.1f}m desde cierre :00/:30 (>10m). Esperando próxima vela cerrada."
                }
                winner_sym = "NONE"
                candidates_for_gemini = []
            else:
                candidates_for_gemini = valid_base_candidates[:5]
                print(f"🎯 [FINALISTAS QUANT DUAL] {len(valid_base_candidates)} setups validados (Top {len(candidates_for_gemini)}: {[c['symbol'] for c in candidates_for_gemini]}). Consultando Comité Gemini AI...", flush=True)

                import fundamental_sentinel
                import llm_router

                fng = fundamental_sentinel.get_fear_and_greed_index()
                headlines, _ = fundamental_sentinel.fetch_live_crypto_news()
                specific_news_map = {}
                for cand in candidates_for_gemini:
                    c_sym = cand["symbol"]
                    s_news = fundamental_sentinel.fetch_coin_specific_news(c_sym)
                    if s_news:
                        specific_news_map[c_sym] = s_news

                macro_summary = (
                    f"Régimen={macro_qe['regime']} | BTC=${macro_qe.get('btc_price', 0):,.2f} | "
                    f"4H_RSI={macro_qe.get('btc_rsi_4h', 50):.1f} | 1H_Ret={macro_qe.get('btc_1h_ret', 0):+.2f}%"
                )
                gemini_res = llm_router.review_top_candidates(
                    candidates_data_list=candidates_for_gemini,
                    news_data={"headlines": headlines[:3], "specific_news": specific_news_map},
                    fear_greed=fng,
                    macro_context=macro_summary,
                )

                winner_sym = gemini_res.get("selected_symbol") or "NONE"
                delib = gemini_res.get("committee_deliberation", {})
                top_side = gemini_res.get("action", "HOLD")
                hdr = (
                    f"👑 [COMITÉ CUÁNTICO QUANTEDGE - DICTAMEN: {winner_sym}]"
                    if (winner_sym != "NONE" and gemini_res.get("approved"))
                    else "🛡️ [COMITÉ CUÁNTICO QUANTEDGE - PROTECCIÓN: HOLD]"
                )
                print(f"\n🏛️ {hdr}", flush=True)
                for k_d, l_d in (
                    ("agent_1_macro", "Macro"),
                    ("agent_2_tech", "QuantTech"),
                    ("agent_3_orderbook", "Orderbook/CVD"),
                    ("agent_7_ceo_anti_loss", "CEO"),
                ):
                    if isinstance(delib, dict) and delib.get(k_d):
                        print(f"  • {l_d}: {delib.get(k_d)}", flush=True)
                print(f"  🎯 Dictamen: {top_side} | Aprobado={gemini_res.get('approved')} | Conf={gemini_res.get('confidence', 0)}% | {gemini_res.get('reasoning', '')}\n", flush=True)

            sorted_all = sorted(symbol_analysis_map.items(), key=lambda kv: kv[1].get("score", 0), reverse=True)
            top_candidates_rich = []
            for csym, cdata in sorted_all:
                if csym == "BTCUSDT":
                    continue
                ctech = cdata.get("tech", {})
                cinds = ctech.get("indicators", {})
                cmtf = ctech.get("mtf_analysis", {})
                crsi = cmtf.get("rsi_structure", {})
                top_candidates_rich.append({
                    "symbol": csym,
                    "score": cdata.get("score", 50),
                    "price": cdata.get("price", 0.0),
                    "rsi_1m": crsi.get("rsi_1m", 50.0),
                    "rsi_2m": crsi.get("rsi_2m", 50.0),
                    "rsi_5m": crsi.get("rsi_5m", 50.0),
                    "rsi_15m": crsi.get("rsi_15m", 50.0),
                    "rsi_1h": crsi.get("rsi_1h", 50.0),
                    "fii_score": cmtf.get("fii_score", 0),
                    "vol_surge_1m": cmtf.get("vol_surge_1m", 1.0),
                    "vol_surge": cinds.get("volume_surge_ratio", 1.0),
                    "trade_quality": ctech.get("institutional_analysis", {}).get("trade_quality", "C_WAIT"),
                    "macro_trend": ctech.get("macro_trend_4h", "NEUTRAL"),
                })

            try:
                vpath = os.path.join(os.path.dirname(__file__), "latest_ai_verdict.json")
                hour_sig = (int(cycle_now_ms // 1800000), macro_qe["regime"], winner_sym, gemini_res.get("action", "HOLD"), bool(gemini_res.get("approved", False)), len(valid_base_candidates))
                prev_sig = getattr(run_infinite_trading_matrix_cycle, "_last_verdict_sig", None)
                stale_verdict = (not os.path.exists(vpath)) or ((time.time() - os.path.getmtime(vpath)) >= 900.0)
                if bool(gemini_res.get("approved")) or winner_sym != "NONE" or hour_sig != prev_sig or stale_verdict:
                    verdict_data = {
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "selected_symbol": winner_sym,
                        "action": gemini_res.get("action", "HOLD"),
                        "approved": gemini_res.get("approved", False),
                        "confidence": gemini_res.get("confidence", 0),
                        "reasoning": gemini_res.get("reasoning", "Análisis Cuantitativo Institucional"),
                        "top_candidates": top_candidates_rich,
                    }
                    with open(vpath, "w", encoding="utf-8") as vf:
                        json.dump(verdict_data, vf, indent=2, ensure_ascii=False)
                    run_infinite_trading_matrix_cycle._last_verdict_sig = hour_sig
            except Exception as ve:
                print(f"Error saving AI verdict: {ve}")
        except Exception as ge:
            print(f"💡 Gemini Sentinel Note: {ge}")

    total_balance = 10000.0
    matrix = {"current_total_usd": 10000.0}
    try:
        import simulation_engine as _sim_eng
        _q_map = {
            _vc["symbol"]: _vc["quant_edge"]
            for _vc in valid_base_candidates
            if _vc.get("symbol") and _vc.get("quant_edge")
        }
        matrix = _sim_eng.load_matrix()
        has_open_sim = any(bool(a.get("position")) for a in matrix.get("accounts", []))
        if _q_map or has_open_sim:
            _sim_res = _sim_eng.run_simulation_cycle(symbol_analysis_map, macro_regime=macro_qe.get("regime", "TRANSITION"), valid_quant_cands=_q_map)
            matrix = _sim_eng.load_matrix()
            if _sim_res and (_sim_res.get("cycle_wins", 0) + _sim_res.get("cycle_losses", 0)) > 0:
                _sim_eng.print_simulation_report()
                import auto_tune_thresholds
                auto_tune_thresholds.auto_tune()
        total_balance = matrix.get("current_total_usd", 10000.0)
    except Exception as _sim_err:
        print(f"⚠️ Nota ejecución simulación: {_sim_err}")

    try:
        is_ai_approved = bool(gemini_res.get("approved") is True)
        ai_action = gemini_res.get("action", "HOLD")
        ai_symbol = gemini_res.get("selected_symbol", "")
        ai_opp_data = symbol_analysis_map.get(ai_symbol, {}) if ai_symbol and ai_symbol != "NONE" else {}
        ai_price = ai_opp_data.get("price", 0)

        btc_data = symbol_analysis_map.get("BTCUSDT", {})
        btc_rsi = btc_data.get("tech", {}).get("indicators", {}).get("rsi_15m", 50.0)
        btc_trend = btc_data.get("tech", {}).get("macro_trend_4h", "NEUTRAL")
        btc_price = btc_data.get("price", 0.0)
        print(f"🪙 [GUARDIÁN BITCOIN] Estado Macro: BTC @ ${btc_price:,.2f} (RSI1H={btc_rsi:.1f}, Trend4H={btc_trend})")

        if candidates_for_gemini:
            top_qe_cand = candidates_for_gemini[0]
            qe_meta = top_qe_cand.get("quant_edge", {})
            top_rank = float(qe_meta.get("quant_rank", 0.0) or 0.0)
            cand_syms = [c["symbol"] for c in candidates_for_gemini]
            if is_ai_approved and ai_symbol in cand_syms and ai_symbol != top_qe_cand["symbol"]:
                ai_cand_obj = next((c for c in candidates_for_gemini if c["symbol"] == ai_symbol), top_qe_cand)
                ai_rank = float(ai_cand_obj.get("quant_edge", {}).get("quant_rank", 0.0) or 0.0)
                if (top_rank - ai_rank) >= 1.50:
                    print(
                        f"🏆 [PRIORIDAD RANK #1 CUÁNTICO] Manteniendo líder #1 {top_qe_cand['symbol']} "
                        f"(Rank {top_rank:.2f} vs {ai_symbol} {ai_rank:.2f}, Δ=+{top_rank - ai_rank:.2f} >= 1.50); "
                        f"{ai_symbol} queda #2 en cascada.",
                        flush=True,
                    )
                    target_sym = top_qe_cand["symbol"]
                    candidates_for_gemini = [top_qe_cand, ai_cand_obj] + [
                        c for c in candidates_for_gemini if c["symbol"] not in (top_qe_cand["symbol"], ai_symbol)
                    ]
                else:
                    target_sym = ai_symbol
            else:
                target_sym = ai_symbol if (is_ai_approved and ai_symbol in cand_syms) else top_qe_cand["symbol"]
            target_cand = next((c for c in candidates_for_gemini if c["symbol"] == target_sym), top_qe_cand)
            target_qe = target_cand.get("quant_edge", qe_meta)
            target_side = target_qe.get("side", "SHORT" if ai_action == "SELL_SHORT" else "LONG")
            target_px = target_qe.get("price") or ai_price or symbol_analysis_map.get(target_sym, {}).get("price", 0.0)
            target_sc = int(target_qe.get("score", target_cand.get("score", 86)))

            ai_offline = (gemini_res.get("confidence", 0) == 0 or "fuera de línea" in str(gemini_res.get("reasoning", "")).lower())
            explicit_ai_veto = (not is_ai_approved and ai_action == "HOLD" and not ai_offline and gemini_res.get("confidence", 0) >= 80)

            if explicit_ai_veto:
                if ai_symbol in cand_syms and len(candidates_for_gemini) > 1:
                    remaining_cands = [c for c in candidates_for_gemini if c["symbol"] != ai_symbol]
                    next_top = remaining_cands[0]
                    next_qe = next_top.get("quant_edge", qe_meta)
                    next_side = next_qe.get("side", "LONG")
                    next_px = next_qe.get("price") or symbol_analysis_map.get(next_top["symbol"], {}).get("price", 0.0)
                    next_sc = int(next_qe.get("score", next_top.get("score", 86)))
                    print(
                        f"🔒 [VETO ESPECÍFICO GEMINI] Comité vetó {ai_symbol} ({gemini_res.get('confidence')}%). "
                        f"Cascada automática al siguiente finalista validado: {next_top['symbol']} ({next_side} @ ${next_px:.4f}).",
                        flush=True,
                    )
                    api_connector.evaluate_and_trade_real_money(
                        best_symbol=next_top["symbol"],
                        best_score=next_sc,
                        current_price=next_px,
                        is_bearish=(next_side == "SHORT"),
                        is_learned_signal=False,
                        candidates_list=remaining_cands,
                    )
                else:
                    print(f"🔒 [VETO EXPLÍCITO GEMINI] Comité vetó {target_sym} con confianza {gemini_res.get('confidence')}% ({gemini_res.get('reasoning')}). Capital preservado.")
                    api_connector.evaluate_and_trade_real_money(best_symbol=None, best_score=50, current_price=0.0, is_bearish=True, candidates_list=None)
            else:
                print(
                    f"💰 [EJECUCIÓN QUANT DUAL] {target_sym} | {target_qe.get('setup', 'QUANT')} ({target_side}) @ ${target_px:.4f} | "
                    f"Score={target_sc} | IA={'APROBADA' if is_ai_approved else 'FALLBACK_QUANT'}",
                    flush=True,
                )
                api_connector.evaluate_and_trade_real_money(
                    best_symbol=target_sym,
                    best_score=target_sc,
                    current_price=target_px,
                    is_bearish=(target_side == "SHORT"),
                    is_learned_signal=bool(is_ai_approved),
                    candidates_list=candidates_for_gemini,
                )
        else:
            print("🔒 [REAL] Ningún activo cumple señal Dual-Regime validada en este ciclo. Manteniendo 100% liquidez en USDT.")
            api_connector.evaluate_and_trade_real_money(
                best_symbol=None, best_score=50, current_price=0.0, is_bearish=True, candidates_list=None
            )
    except Exception as e_real:
        print(f"Real trader notice: {e_real}")

    try:
        _st_sync = api_connector.load_real_account_state()
        _last_sync = float(_st_sync.get("_last_wallet_sync_ts", 0.0) or 0.0)
        if (time.time() - _last_sync) >= 3600.0 or _st_sync.get("_cached_usdt_free") is None:
            _st_sync = api_connector.diagnose_full_spot_wallet()
            _st_sync["_last_wallet_sync_ts"] = time.time()
            api_connector.save_real_account_state(_st_sync)
    except Exception as _sync_err:
        print(f"⚠️ Wallet periodic sync notice: {_sync_err}")

    print(f"[{now_str}] QuantEdge Cycle Completed! Total Fund: ${total_balance:,.2f} USD")
    return matrix

def sync_live_matrix_obsidian(matrix):
    # ⚡ OPTIMIZACIÓN DE VELOCIDAD: En GitHub Actions / Nube no hay Obsidian instalado.
    # Saltar esta escritura pesada de 1,000 cuentas ahorra tiempo y CPU valiosos.
    if os.getenv("GITHUB_ACTIONS") == "true" or os.getenv("CI") == "true":
        return
    ensure_obsidian_dir()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    now_date = datetime.now().strftime("%y-%m-%d")
    now_time = datetime.now().strftime("%H:%M")
    now_br = f"{now_date}<br>{now_time}"
    accounts = matrix["accounts"]
    
    # Group Accounts by group_id (0 to 4)
    groups_dict = {}
    for acc in accounts:
        g_id = acc.get("group_id", 0)
        if g_id not in groups_dict:
            groups_dict[g_id] = []
        groups_dict[g_id].append(acc)

    grouped_tables_md = ""
    
    group_titles = {
        0: "💎 GRUPO 0: Élite Estricto (Score≥90, FII≥70)",
        1: "🎯 GRUPO 1: Francotirador (Score≥85, FII≥60)",
        2: "⚡ GRUPO 2: Agresivo Rápido (Score≥75, FII≥50)",
        3: "🐢 GRUPO 3: Paciencia Total (Score≥85, FII≥60, Hold Max 720m)",
        4: "🧬 GRUPO 4: Adaptativo Híbrido (Score≥80, FII≥55)"
    }

    for g_id in sorted(groups_dict.keys()):
        acc_list = groups_dict[g_id]
        g_name = group_titles.get(g_id, f"GRUPO {g_id}")
        
        g_bal = sum(a.get("current_balance", 100.0) for a in acc_list)
        g_pnl = sum(a.get("pnl_usd", 0.0) for a in acc_list)
        g_wins = sum(a.get("wins", 0) for a in acc_list)
        g_losses = sum(a.get("losses", 0) for a in acc_list)
        g_trades = sum(a.get("trades_count", 0) for a in acc_list)
        g_wr = round((g_wins / g_trades * 100.0), 1) if g_trades > 0 else 0.0
        g_pnl_str = f"+${g_pnl:.2f}" if g_pnl >= 0 else f"-${abs(g_pnl):.2f}"
        
        # Determine callout type based on performance
        callout_type = "[!NOTE]"
        if g_pnl > 5.0: callout_type = "[!TIP]"
        elif g_pnl < -2.0: callout_type = "[!WARNING]"
        
        grouped_tables_md += f"## {g_name}\n\n"
        grouped_tables_md += f"> {callout_type} 📊 **Resumen del {g_name}:**\n"
        grouped_tables_md += f"> - 💵 **Balance Total del Grupo:** `${g_bal:,.2f} USD` (`{g_pnl_str}`)\n"
        grouped_tables_md += f"> - 🎯 **Operaciones Totales:** `{g_trades}` (`{g_wins} Ganadas / {g_losses} Perdidas`)\n"
        grouped_tables_md += f"> - 📈 **Tasa de Acierto del Grupo:** `{g_wr}% Win Rate`\n\n"
        
        grouped_tables_md += f"| ID | Cripto | Ops | Racha | Última Hora | Último Resultado | Balance (PnL) | Estado |\n"
        grouped_tables_md += f"| :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- |\n"
        
        for acc in acc_list:
            last_res = acc.get("last_result", "Esperando")
            last_time = acc.get("last_trade_time", now_br)
            trades_num = acc.get("trades_count", 0)
            pnl = acc.get("pnl_usd", 0.0)
            bal = acc.get("current_balance", 100.0)
            sym = acc.get("symbol", "USDT")
            status_raw = acc.get("status", "")
            
            if "EN_OPERACION_VIVO" in status_raw or acc.get("position") is not None:
                status_clean = f"🔵 En Vivo"
            elif "Riesgo Noticias" in status_raw or "🛑" in status_raw:
                status_clean = f"🛑 Pausado"
            elif pnl < 0:
                status_clean = f"🔴 Buscando"
            elif pnl > 0:
                status_clean = f"🟢 Buscando"
            else:
                status_clean = f"🟦 Buscando"
                
            pnl_str = f"+${pnl:.2f}" if pnl >= 0 else f"-${abs(pnl):.2f}"
            grouped_tables_md += f"| **{acc['account_id']}** | **{sym}** | `#{trades_num}` | `{acc['wins']}W/{acc['losses']}L` | {last_time} | `{last_res}` | **`${bal:.2f}`** (`{pnl_str}`) | {status_clean} |\n"
            
        grouped_tables_md += "\n---\n\n"

    # Calculate separated account percentages respect to 100 total accounts
    total_acc_count = len(accounts)
    winning_accs = sum(1 for a in accounts if a.get("pnl_usd", 0.0) > 0 and a.get("position") is None)
    losing_accs = sum(1 for a in accounts if a.get("pnl_usd", 0.0) < 0 and a.get("position") is None)
    active_live_accs = sum(1 for a in accounts if a.get("position") is not None or "En Vivo" in a.get("status", ""))
    neutral_accs = total_acc_count - (winning_accs + losing_accs + active_live_accs)
    
    pct_winning = round((winning_accs / total_acc_count) * 100.0, 1) if total_acc_count > 0 else 0
    pct_losing = round((losing_accs / total_acc_count) * 100.0, 1) if total_acc_count > 0 else 0
    pct_active = round((active_live_accs / total_acc_count) * 100.0, 1) if total_acc_count > 0 else 0
    pct_neutral = round((neutral_accs / total_acc_count) * 100.0, 1) if total_acc_count > 0 else 0

    real_st = {"position": None, "trades_count": 0, "net_pnl_usd": 0.0, "wins": 0, "losses": 0, "status": "No configurado", "current_balance_usd": 0.0}
    real_total_val = 0.0
    real_bnb = 0.0
    real_bnb_usd = 0.0
    real_usdt_free = 0.0
    
    try:
        import api_connector
        real_st = api_connector.load_real_account_state()
        
        # 🌐 BILLETERA EN VIVO: Sincroniza en cada ciclo de 2 minutos distribuyendo entre las 100 cuentas Fixie
        # Consumo: 7.2 req/día por cuenta (usamos solo 216 de las 500 mensuales -> 56.8% de margen libre)
        is_local_mode = api_connector.get_execution_mode() == "local"
        mode_label = "LOCAL DIRECTO" if is_local_mode else "NUBE 100-PROXIES"
        print(f"🔄 [SYNC {mode_label}] Sincronizando balance Spot desde Binance API...")
        real_st = api_connector.diagnose_full_spot_wallet()
        real_st["_last_wallet_sync_ts"] = time.time()
        api_connector.save_real_account_state(real_st)
            
        real_total_val = real_st.get("_cached_total_val", real_st.get("current_balance_usd", 0.0))
        real_usdt_free = real_st.get("_cached_usdt_free", 0.0)
        real_bnb = real_st.get("_cached_bnb", 0.0)
        real_bnb_usd = real_st.get("_cached_bnb_usd", 0.0)
    except Exception as e:
        print(f"Error cargando datos reales en matrix sync: {e}")
        # Usamos los datos guardados en state si la API falla
        real_total_val = real_st.get("current_balance_usd", 0.0)

    real_active_crypto = real_st.get("position", {}).get("symbol", "Ninguna (Buscando)") if real_st.get("position") else "Ninguna (Buscando)"
    timestamp = now_str
    
    real_section = (
        f"# 💰 INVERSIÓN REAL EN VIVO (BINANCE SPOT & FUTUROS - ${real_total_val:.2f} USD)\n\n"
        f"> [!TIP] 🏦 **ESTADO DE LA CUENTA REAL**\n"
        f"> ⏱️ **Última Actualización:** `{timestamp}`\n"
        f">\n"
        f"> 🛡️ **Desglose de Fondos en Cuenta Real:**\n"
        f"> - 🟡 **BNB Escudo Comisiones:** `{real_bnb:.8f} BNB` (`~${real_bnb_usd:.2f} USD`)\n"
        f"> - 💵 **USDT Disponible:** `{real_usdt_free:.4f} USDT`\n"
        f"> - 💰 **Saldo Total Acumulado:** `${real_total_val:.2f} USD`\n\n"
        f"| 💵 Capital | 🪙 Cripto Activa | 🔢 Ops | 📈 Balance | 💰 Beneficio (PnL) | 📊 Racha | 🎯 Estado Operativo |\n"
        f"| :---: | :---: | :---: | :---: | :---: | :---: | :---: |\n"
        f"| **`${real_total_val:.2f} USD`** | **`{real_active_crypto}`** | `#{real_st.get('trades_count', 0)}` | **`${real_st.get('current_balance_usd', 0):.2f} USD`** | **`${real_st.get('net_pnl_usd', 0):+.2f} USD`** | `{real_st.get('wins', 0)}W/{real_st.get('losses', 0)}L` | **`{real_st.get('status', 'Buscando')}`** |\n\n"
        f"---\n\n"
    )

    matrix_md = (
        f"---\n"
        f"tags:\n"
        f"  - matrix\n"
        f"  - trading\n"
        f"  - simulacion\n"
        f"aliases:\n"
        f"  - Matriz 1000 Cuentas\n"
        f"cssclasses:\n"
        f"  - matrix-report\n"
        f"date: {now_str}\n"
        f"---\n\n"
        f"{real_section}"
        f"# 🚀 MATRIZ CLASIFICADA EN 6 GRUPOS PROGRESIVOS (1000 CUENTAS TESTNET / $100,000 USD)\n\n"
        f"> [!IMPORTANT] 📊 **RESUMEN GLOBAL DE LA MATRIZ (1000 CUENTAS GENÉTICAS):**  \n"
        f"> - 💵 **Fondo Inicial:** `$100,000.00 USD` (1,000 Cuentas x $100)  \n"
        f"> - 📈 **Capital Total Acumulado:** **`${matrix['current_total_usd']:,.2f} USD`** (`${matrix['net_pnl_usd']:+,.2f} USD`)  \n"
        f"> - 🟢 **Cuentas Ganadoras (+2% Meta Cumplida):** `{winning_accs} Cuentas ({pct_winning}%)`  \n"
        f"> - 🔴 **Cuentas en Pérdida (-1.0% Stop Loss):** `{losing_accs} Cuentas ({pct_losing}%)`  \n"
        f"> - 🔵 **Cuentas Operando en Vivo:** `{active_live_accs} Cuentas ({pct_active}%)`  \n"
        f"> - ⚪ **Cuentas Neutras / En Espera:** `{neutral_accs} Cuentas ({pct_neutral}%)`  \n\n"
        f"{grouped_tables_md}\n"
        f"## 🔗 NAVEGACIÓN RÁPIDA DE OBSIDIAN\n"
        f"- [[📊_MASTER_DASHBOARD_TRADING|Ver Master Dashboard]]\n"
        f"- [[🎯_Seguimiento_De_Metas|Ver Seguimiento de Metas $100 USD]]\n"
        f"- [[📊_Dashboard_Interes_Compuesto|Ver Dashboard de Interés Compuesto]]\n"
        f"- [[🧠_Matriz_De_Aprendizaje|Ver Matriz de IA y Aprendizaje]]\n"
        f"- [[🛡️_Escudo_Anti_Caidas_Y_Riesgo|Ver Escudo Anti-Caídas]]\n"
    )
    
    file_path = os.path.join(OBSIDIAN_FOLDER, "🚀_Matriz_1000_Simulaciones.md")
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(matrix_md)
    return file_path

def ensure_obsidian_dir():
    if not os.path.exists(OBSIDIAN_FOLDER):
        os.makedirs(OBSIDIAN_FOLDER, exist_ok=True)

# Compatibility alias for runners
run_optimized_pipeline = run_infinite_trading_matrix_cycle

if __name__ == '__main__':
    run_infinite_trading_matrix_cycle()

