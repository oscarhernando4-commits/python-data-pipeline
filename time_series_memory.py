import os
import json
import time
import tempfile
import threading
from datetime import datetime

MEMORY_FILE = os.path.join(os.path.dirname(__file__), "time_series_history.json")
_MEMORY_LOCK = threading.Lock()
_MEMORY_CACHE = None
_PRUNE_AGE_SEC = 86400.0   # Auto-purge entries older than 24h (eliminates months-stale prices)
_PATTERN_WINDOW_SEC = 21600.0  # Max 6h rolling window for 4H acceleration summary
_LAST_PRUNE_TS = 0.0


def _snapshot_epoch(snap: dict) -> float:
    """Return epoch seconds for a snapshot dict using ts_ms or formatted timestamp."""
    if not isinstance(snap, dict):
        return 0.0
    ts_ms = snap.get("ts_ms")
    if ts_ms is not None:
        try:
            return float(ts_ms) / 1000.0
        except Exception:
            pass
    ts_str = snap.get("timestamp", "")
    if ts_str:
        try:
            return datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").timestamp()
        except Exception:
            pass
    return 0.0


def _prune_stale_entries(history: dict, now_sec: float = None) -> bool:
    """Drop snapshots older than 24h and remove symbols with zero fresh snapshots."""
    if not isinstance(history, dict):
        return False
    now_s = float(now_sec if now_sec is not None else time.time())
    cutoff = now_s - _PRUNE_AGE_SEC
    changed = False
    for sym in list(history.keys()):
        snaps = history.get(sym)
        if not isinstance(snaps, list):
            del history[sym]
            changed = True
            continue
        fresh = [s for s in snaps if _snapshot_epoch(s) >= cutoff][-48:]
        if not fresh:
            del history[sym]
            changed = True
        elif len(fresh) != len(snaps):
            history[sym] = fresh
            changed = True
    return changed


def load_time_series_history():
    global _MEMORY_CACHE, _LAST_PRUNE_TS
    with _MEMORY_LOCK:
        if _MEMORY_CACHE is None:
            if os.path.exists(MEMORY_FILE):
                try:
                    with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                        _MEMORY_CACHE = json.load(f)
                except Exception:
                    _MEMORY_CACHE = {}
            else:
                _MEMORY_CACHE = {}
        now_s = time.time()
        if (now_s - _LAST_PRUNE_TS) >= 300.0:
            _prune_stale_entries(_MEMORY_CACHE, now_s)
            _LAST_PRUNE_TS = now_s
        return _MEMORY_CACHE


def _write_history_atomic(history: dict):
    """Write history JSON atomically so partial writes never corrupt state."""
    try:
        d = os.path.dirname(os.path.abspath(MEMORY_FILE))
        fd, tmp_p = tempfile.mkstemp(dir=d, prefix=".tsmem_", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(history, f, indent=2, ensure_ascii=False)
        os.replace(tmp_p, MEMORY_FILE)
    except Exception as e:
        print(f"Error saving time series memory: {e}")


def save_time_series_history(history):
    global _MEMORY_CACHE
    with _MEMORY_LOCK:
        _prune_stale_entries(history)
        _MEMORY_CACHE = history
        _write_history_atomic(history)


def flush_time_series_history():
    """Flush in-memory time-series snapshots to disk once per pipeline cycle."""
    global _MEMORY_CACHE
    with _MEMORY_LOCK:
        if _MEMORY_CACHE is None:
            return
        _prune_stale_entries(_MEMORY_CACHE)
        _write_history_atomic(_MEMORY_CACHE)


def record_5m_reading(symbol, price, score, rsi, macd, volume_surge, wyckoff, news_headline=None, fear_greed_score=50, defer_save: bool = False):
    """
    Records a 5-minute reading snapshot for a symbol in a thread-safe manner,
    auto-purging stale >24h history and supporting batch defer_save=True + flush_time_series_history().
    """
    global _MEMORY_CACHE
    with _MEMORY_LOCK:
        if _MEMORY_CACHE is None:
            if os.path.exists(MEMORY_FILE):
                try:
                    with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                        _MEMORY_CACHE = json.load(f)
                except Exception:
                    _MEMORY_CACHE = {}
            else:
                _MEMORY_CACHE = {}
        history = _MEMORY_CACHE
        now_s = time.time()
        if symbol not in history or not isinstance(history[symbol], list):
            history[symbol] = []

        snapshot = {
            "ts_ms": int(now_s * 1000),
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "price": price,
            "score": score,
            "rsi": rsi,
            "macd": macd,
            "volume_surge": volume_surge,
            "wyckoff": wyckoff,
            "news_headline": news_headline,
            "fear_greed": fear_greed_score,
        }

        cutoff = now_s - _PRUNE_AGE_SEC
        history[symbol] = [s for s in history[symbol] if _snapshot_epoch(s) >= cutoff][-47:] + [snapshot]
        if not defer_save:
            _prune_stale_entries(history, now_s)
            _write_history_atomic(history)
        return history[symbol]


def get_multi_cycle_pattern_summary(symbol):
    """
    Analyzes the recent (<=6h) rolling time-series history for a symbol to measure
    real short-horizon momentum without stale-timestamp artifacts.
    """
    cutoff = time.time() - _PATTERN_WINDOW_SEC
    raw_hist = load_time_series_history().get(symbol, [])
    history = [s for s in raw_hist if _snapshot_epoch(s) >= cutoff]
    if len(history) < 2:
        return "Historial reciente insuficiente (Primeras lecturas recientes)."

    first = history[0]
    last = history[-1]

    p0 = float(first.get("price") or 0.0)
    p1 = float(last.get("price") or 0.0)
    price_change_pct = ((p1 - p0) / p0) * 100.0 if p0 > 0 else 0.0
    score_trend = int((last.get("score") or 0) - (first.get("score") or 0))
    avg_volume_surge = sum(float(s.get("volume_surge") or 0.0) for s in history) / len(history)

    summary = (
        f"Historial Reciente ({len(history)} ciclos): Cambio Precio: {price_change_pct:+.2f}%, "
        f"Evolución Score: {score_trend:+d} Pts, Promedio Volumen: {avg_volume_surge:.1f}x. "
        f"Diagnóstico: {'Acumulación Intensa de Ballenas' if score_trend > 10 and avg_volume_surge > 1.5 else 'Distribución o Rango Estructural'}"
    )
    return summary

if __name__ == "__main__":
    record_5m_reading("BTCUSDT", 67500.0, 88, 58.5, "Bullish Cross", 2.1, "Wyckoff Spring", "Institutional inflows surge", 65)
    print(get_multi_cycle_pattern_summary("BTCUSDT"))
