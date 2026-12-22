"""
Orderbook Liquidity Depth & Imbalance Analyzer for Binance
Calculates Bid/Ask volume ratios across top orderbook depth levels to detect whale walls,
incorporates Anti-Spoofing Concentration analysis, and Live CVD (Cumulative Volume Delta) flow.
"""

import time
import requests

session = requests.Session()
session.headers.update({'User-Agent': 'Mozilla/5.0'})

_FUTURES_1000_ALIASES = {"SHIBUSDT", "PEPEUSDT", "BONKUSDT", "FLOKIUSDT", "BOMEUSDT", "XECUSDT"}


def _resolve_orderbook_symbol(symbol: str, is_futures: bool = False) -> str:
    """Resolve Spot meme tickers to Binance Futures 1000* perpetual contracts when is_futures=True."""
    clean = str(symbol or "").upper().strip()
    if is_futures and clean in _FUTURES_1000_ALIASES:
        return f"1000{clean}"
    return clean


def _public_endpoints(path: str, query: str, is_futures: bool = False):
    """Build mirror URLs placing Futures fapi first when is_futures=True, Spot vision first otherwise."""
    if is_futures:
        return [
            f"https://fapi.binance.com/fapi/v1/{path}?{query}",
            f"https://fapi1.binance.com/fapi/v1/{path}?{query}",
            f"https://fapi2.binance.com/fapi/v1/{path}?{query}",
            f"https://fapi3.binance.com/fapi/v1/{path}?{query}",
        ]
    return [
        f"https://data-api.binance.vision/api/v3/{path}?{query}",
        f"https://api1.binance.com/api/v3/{path}?{query}",
        f"https://api2.binance.com/api/v3/{path}?{query}",
        f"https://api3.binance.com/api/v3/{path}?{query}",
        f"https://api.binance.com/api/v3/{path}?{query}",
    ]


def _fetch_binance_market_json_ex(path: str, symbol: str, query_suffix: str, proxies=None, is_futures: bool = False, validator=None):
    """
    Fetch public Binance Futures/Spot JSON (depth or aggTrades) with resilient geo-block recovery:
    1) Direct mirrors (memoizes HTTP 451 via api_connector._DIRECT_FAPI_BLOCKED_UNTIL)
    2) Cloud Fixie proxy for real Futures fapi endpoint when is_futures=True and proxies is None
    3) Geo-free Spot data-api.binance.vision fallback (stripping 1000* perp prefix) if fapi+Fixie fail
    Returns (parsed_json, working_proxies_used, used_spot_fallback).
    """
    api_sym = _resolve_orderbook_symbol(symbol, is_futures=is_futures)
    spot_sym = _resolve_orderbook_symbol(symbol, is_futures=False)
    mirrors = _public_endpoints(path, f"symbol={api_sym}&{query_suffix}", is_futures=is_futures)

    def _is_ok(parsed):
        return validator(parsed) if callable(validator) else bool(parsed)

    skip_direct_fapi = False
    if is_futures:
        try:
            import api_connector as _ac_451
            if time.time() < float(getattr(_ac_451, "_DIRECT_FAPI_BLOCKED_UNTIL", 0.0) or 0.0):
                skip_direct_fapi = True
        except Exception:
            pass

    if not skip_direct_fapi:
        for url in mirrors:
            try:
                res = session.get(url, proxies=proxies, timeout=3)
                if res.status_code == 200:
                    parsed = res.json()
                    if _is_ok(parsed):
                        return parsed, proxies, False
                elif is_futures and res.status_code == 451:
                    try:
                        import api_connector as _ac_451
                        _ac_451._DIRECT_FAPI_BLOCKED_UNTIL = time.time() + 3600.0
                    except Exception:
                        pass
                    break
            except Exception:
                continue

    # Level 2: In cloud mode, query real Futures fapi endpoint through Fixie proxy (non-US IP)
    if is_futures and proxies is None:
        try:
            import api_connector
            if api_connector.get_execution_mode() != "local":
                fapi_url = f"https://fapi.binance.com/fapi/v1/{path}?symbol={api_sym}&{query_suffix}"
                for _ in range(2):
                    idx, px = api_connector.get_proxy_with_index()
                    try:
                        res = session.get(fapi_url, proxies=px, headers={"Connection": "close"}, timeout=4)
                        if res.status_code in (402, 407):
                            api_connector.mark_fixie_exhausted(idx)
                            continue
                        if res.status_code == 200:
                            parsed = res.json()
                            if _is_ok(parsed):
                                return parsed, px, False
                        if res.status_code == 451:
                            break
                    except Exception:
                        break
        except Exception:
            pass

    # Level 3: Geo-free Spot fallback with clean Spot symbol (resolves 1000PEPEUSDT -> PEPEUSDT)
    if is_futures:
        vision_url = f"https://data-api.binance.vision/api/v3/{path}?symbol={spot_sym}&{query_suffix}"
        try:
            res = session.get(vision_url, proxies=proxies, timeout=3)
            if res.status_code == 200:
                parsed = res.json()
                if _is_ok(parsed):
                    return parsed, proxies, True
        except Exception:
            pass

    return None, proxies, False


def _fetch_binance_market_json(path: str, symbol: str, query_suffix: str, proxies=None, is_futures: bool = False, validator=None):
    """Backwards-compatible wrapper returning (parsed_json, working_proxies_used)."""
    parsed, used_proxies, _ = _fetch_binance_market_json_ex(
        path, symbol, query_suffix, proxies=proxies, is_futures=is_futures, validator=validator
    )
    return parsed, used_proxies


def fetch_live_cvd_flow(symbol, limit=60, proxies=None, is_futures: bool = False):
    """
    Fetches real-time aggressive market trades (Taker Volume) via Binance aggTrades.
    Supports both Futures (fapi, including 1000* aliases + Fixie cloud/vision fallback) when is_futures=True and Spot otherwise.
    """
    trades, _ = _fetch_binance_market_json(
        "aggTrades",
        symbol,
        f"limit={limit}",
        proxies=proxies,
        is_futures=is_futures,
        validator=lambda d: isinstance(d, list) and len(d) > 0,
    )
    if trades:
        buy_vols = [float(t['p']) * float(t['q']) for t in trades if not t.get('m', False)]
        sell_vols = [float(t['p']) * float(t['q']) for t in trades if t.get('m', False)]

        buy_vol_usdt = sum(buy_vols)
        sell_vol_usdt = sum(sell_vols)
        total_vol = buy_vol_usdt + sell_vol_usdt

        buy_ratio = round((buy_vol_usdt / total_vol) * 100.0, 1) if total_vol > 0 else 50.0
        delta_usdt = round(buy_vol_usdt - sell_vol_usdt, 2)
        is_bullish_cvd = buy_ratio >= 55.0

        cvd_status = (
            f"🟢 Inyección Taker Compradora ({buy_ratio:.1f}% Compras | Delta +${delta_usdt:,.0f})"
            if buy_ratio >= 58.0 else (
                f"🔴 Presión Taker Vendedora ({100.0 - buy_ratio:.1f}% Ventas | Delta -${abs(delta_usdt):,.0f})"
                if buy_ratio <= 42.0 else f"⚪ Flujo Taker Equilibrado ({buy_ratio:.1f}%)"
            )
        )

        return {
            "cvd_buy_ratio": buy_ratio,
            "cvd_delta_usdt": delta_usdt,
            "is_bullish_cvd": is_bullish_cvd,
            "cvd_status": cvd_status
        }

    return {
        "cvd_buy_ratio": 50.0,
        "cvd_delta_usdt": 0.0,
        "is_bullish_cvd": False,
        "cvd_status": "⚪ Flujo Taker Neutral (Sin datos)"
    }


def _fail_closed_depth(symbol: str, reason: str, cvd_data=None) -> dict:
    """Return a fail-closed orderbook response so blocked/unhealthy feeds never pass spread checks."""
    cvd = cvd_data or {
        "cvd_buy_ratio": 50.0,
        "cvd_delta_usdt": 0.0,
        "is_bullish_cvd": False,
        "cvd_status": "⚪ Flujo Taker Neutral (Sin datos)",
    }
    return {
        "symbol": symbol,
        "top_bid": 0.0,
        "top_ask": 0.0,
        "spread_pct": 99.0,
        "is_low_spread": False,
        "is_orderbook_ok": False,
        "bid_vol_usdt": 0.0,
        "ask_vol_usdt": 0.0,
        "bid_dominance_pct": 50.0,
        "ask_dominance_pct": 50.0,
        "whale_wall_detected": False,
        "is_spoof_risk": False,
        "top_bid_concentration": 0.0,
        "liquidity_status": f"⛔ Sin datos OrderBook ({reason})",
        "cvd_buy_ratio": cvd["cvd_buy_ratio"],
        "cvd_delta_usdt": cvd["cvd_delta_usdt"],
        "is_bullish_cvd": cvd["is_bullish_cvd"],
        "cvd_status": cvd["cvd_status"],
    }


def fetch_orderbook_depth(symbol, limit=20, proxies=None, is_futures: bool = False):
    """
    Fetches live orderbook depth (Spot or Futures) and fails CLOSED (spread_pct=99.0)
    whenever the depth endpoint cannot return valid bids/asks.
    """
    data, active_proxies, used_spot_fallback = _fetch_binance_market_json_ex(
        "depth",
        symbol,
        f"limit={limit}",
        proxies=proxies,
        is_futures=is_futures,
        validator=lambda d: isinstance(d, dict) and bool(d.get("bids")) and bool(d.get("asks")),
    )

    bids = data.get("bids", []) if isinstance(data, dict) else []
    asks = data.get("asks", []) if isinstance(data, dict) else []
    if not bids or not asks:
        return _fail_closed_depth(symbol, "depth unavailable")

    cvd_data = fetch_live_cvd_flow(symbol, limit=60, proxies=active_proxies, is_futures=is_futures)

    try:
        api_sym = _resolve_orderbook_symbol(symbol, is_futures=is_futures)
        spot_sym = _resolve_orderbook_symbol(symbol, is_futures=False)
        px_scale = 1000.0 if (used_spot_fallback and is_futures and api_sym.startswith("1000") and not spot_sym.startswith("1000")) else 1.0
        qty_scale = (1.0 / px_scale) if px_scale > 1.0 else 1.0
        top_bid = float(bids[0][0]) * px_scale
        top_ask = float(asks[0][0]) * px_scale
        if top_bid <= 0 or top_ask <= 0:
            return _fail_closed_depth(symbol, "invalid top bid/ask", cvd_data)
        spread_pct = round(((top_ask - top_bid) / top_bid) * 100.0, 3)
        is_low_spread = spread_pct <= 0.25

        bid_vols = [(float(p) * px_scale) * (float(q) * qty_scale) for p, q in bids]
        ask_vols = [(float(p) * px_scale) * (float(q) * qty_scale) for p, q in asks]

        bid_vol_usdt = sum(bid_vols)
        ask_vol_usdt = sum(ask_vols)

        total_vol = bid_vol_usdt + ask_vol_usdt
        imbalance_ratio = (bid_vol_usdt / total_vol) if total_vol > 0 else 0.5
        bid_dominance_pct = round(imbalance_ratio * 100.0, 1)

        max_single_bid = max(bid_vols) if bid_vols else 0.0
        top_bid_concentration = (max_single_bid / bid_vol_usdt) if bid_vol_usdt > 0 else 0.0
        is_spoof_risk = top_bid_concentration > 0.70 and len(bids) >= 10

        is_genuine_whale_wall = (bid_dominance_pct >= 62.0) and not is_spoof_risk

        liquidity_status = "🔥 Muro de Ballenas Genuino" if (is_genuine_whale_wall and cvd_data["is_bullish_cvd"]) else (
            "⚠️ Muro Sospechoso (Posible Spoofing)" if (bid_dominance_pct >= 62.0 and is_spoof_risk) else (
                "🔴 Presión Vendedora" if bid_dominance_pct <= 38.0 else "🔵 Liquidez Neutral"
            )
        )

        return {
            "symbol": symbol,
            "top_bid": top_bid,
            "top_ask": top_ask,
            "spread_pct": spread_pct,
            "is_low_spread": is_low_spread,
            "is_orderbook_ok": True,
            "bid_vol_usdt": round(bid_vol_usdt, 2),
            "ask_vol_usdt": round(ask_vol_usdt, 2),
            "bid_dominance_pct": bid_dominance_pct,
            "ask_dominance_pct": round(100.0 - bid_dominance_pct, 1),
            "whale_wall_detected": is_genuine_whale_wall,
            "is_spoof_risk": is_spoof_risk,
            "top_bid_concentration": round(top_bid_concentration * 100.0, 1),
            "liquidity_status": liquidity_status,
            "cvd_buy_ratio": cvd_data["cvd_buy_ratio"],
            "cvd_delta_usdt": cvd_data["cvd_delta_usdt"],
            "is_bullish_cvd": cvd_data["is_bullish_cvd"],
            "cvd_status": cvd_data["cvd_status"]
        }
    except Exception as e:
        return _fail_closed_depth(symbol, str(e), cvd_data)

if __name__ == "__main__":
    print(fetch_orderbook_depth("BTCUSDT"))
