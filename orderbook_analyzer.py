"""
Orderbook Liquidity Depth & Imbalance Analyzer for Binance
Calculates Bid/Ask volume ratios across top orderbook depth levels to detect whale walls,
incorporates Anti-Spoofing Concentration analysis, and Live CVD (Cumulative Volume Delta) flow.
"""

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


def fetch_live_cvd_flow(symbol, limit=60, proxies=None, is_futures: bool = False):
    """
    Fetches real-time aggressive market trades (Taker Volume) via Binance aggTrades.
    Supports both Futures (fapi, including 1000* aliases) when is_futures=True and Spot otherwise.
    """
    api_sym = _resolve_orderbook_symbol(symbol, is_futures=is_futures)
    mirrors = _public_endpoints("aggTrades", f"symbol={api_sym}&limit={limit}", is_futures=is_futures)

    for url in mirrors:
        try:
            res = session.get(url, proxies=proxies, timeout=3)
            if res.status_code == 200:
                trades = res.json()
                if isinstance(trades, list) and len(trades) > 0:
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
        except Exception:
            continue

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
    api_sym = _resolve_orderbook_symbol(symbol, is_futures=is_futures)
    mirrors = _public_endpoints("depth", f"symbol={api_sym}&limit={limit}", is_futures=is_futures)

    data = {}
    for url in mirrors:
        try:
            response = session.get(url, proxies=proxies, timeout=3)
            if response.status_code == 200:
                parsed = response.json()
                if parsed.get("bids") and parsed.get("asks"):
                    data = parsed
                    break
        except Exception:
            continue

    bids = data.get("bids", []) if isinstance(data, dict) else []
    asks = data.get("asks", []) if isinstance(data, dict) else []
    if not bids or not asks:
        return _fail_closed_depth(symbol, "depth unavailable")

    cvd_data = fetch_live_cvd_flow(symbol, limit=60, proxies=proxies, is_futures=is_futures)

    try:
        top_bid = float(bids[0][0])
        top_ask = float(asks[0][0])
        if top_bid <= 0 or top_ask <= 0:
            return _fail_closed_depth(symbol, "invalid top bid/ask", cvd_data)
        spread_pct = round(((top_ask - top_bid) / top_bid) * 100.0, 3)
        is_low_spread = spread_pct <= 0.25

        bid_vols = [float(p) * float(q) for p, q in bids]
        ask_vols = [float(p) * float(q) for p, q in asks]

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
