"""
QUANT INTELLIGENCE DATABASE — SQLite High-Performance Vault
============================================================
Provides persistent relational storage for millions of simulated
and real trades without JSON bloat or git degradation.
Uses Python native sqlite3 engine (zero extra dependencies).
"""

import sqlite3
import os
import json
import time
from datetime import datetime, timezone

DB_PATH = os.path.join(os.path.dirname(__file__), "quant_intelligence.db")
QE_REAL_EPOCH_MS = 1795737600000  # 2026-11-27 00:00:00 UTC (QuantEdge v1.0 deploy)
QE_SIM_EPOCH_MS = 1796216400000   # 2026-12-02 13:00:00 UTC (QE_4.1 clean simulation epoch)
_DB_INIT_DONE = False

def get_db_connection():
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    return conn

def init_db(force: bool = False):
    global _DB_INIT_DONE
    if _DB_INIT_DONE and not force:
        return
    conn = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        # 1. Tabla de Operaciones Reales (R-01)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS real_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp_utc TEXT,
            timestamp_ms INTEGER,
            symbol TEXT,
            side TEXT,
            entry_price REAL,
            exit_price REAL,
            pnl_pct REAL,
            pnl_usd REAL,
            result TEXT,
            exit_reason TEXT,
            score INTEGER,
            fii INTEGER,
            rsi_15m REAL,
            vol_surge REAL,
            obv_trend TEXT,
            btc_regime TEXT,
            notes TEXT
        )
        """)

        # 2. Tabla de Operaciones Simuladas (100 cuentas geneticas QE_4.1)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS sim_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp_ms INTEGER,
            account_id TEXT,
            group_id INTEGER,
            group_name TEXT,
            symbol TEXT,
            entry_price REAL,
            exit_price REAL,
            pnl_pct REAL,
            pnl_usd REAL,
            result TEXT,
            exit_reason TEXT,
            hold_min REAL,
            min_score INTEGER,
            min_fii INTEGER
        )
        """)

        cur.execute("CREATE INDEX IF NOT EXISTS idx_real_symbol ON real_trades(symbol)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_real_result ON real_trades(result)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_real_sym_ts ON real_trades(symbol, timestamp_ms)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_sim_group ON sim_trades(group_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_sim_symbol ON sim_trades(symbol)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_sim_ts ON sim_trades(timestamp_ms)")

        # 3. Tabla de Perfiles de ADN por Criptomoneda
        cur.execute("""
        CREATE TABLE IF NOT EXISTS crypto_dna_profiles (
            symbol TEXT PRIMARY KEY,
            sector TEXT,
            historical_trades INTEGER DEFAULT 0,
            wins INTEGER DEFAULT 0,
            losses INTEGER DEFAULT 0,
            win_rate_pct REAL DEFAULT 50.0,
            net_pnl_usd REAL DEFAULT 0.0,
            avg_peak_gain_pct REAL DEFAULT 1.0,
            recommended_target_pct REAL DEFAULT 0.90,
            recommended_sl_pct REAL DEFAULT -4.0,
            avg_hold_mins REAL DEFAULT 45.0,
            dna_tier TEXT DEFAULT 'BALANCED',
            last_updated_utc TEXT
        )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_dna_tier ON crypto_dna_profiles(dna_tier)")

        conn.commit()
        _DB_INIT_DONE = True
    finally:
        if conn is not None:
            conn.close()

def log_real_trade(symbol, side, entry_price, exit_price, pnl_usd, result, exit_reason="", context=None):
    conn = None
    try:
        init_db()
        side_up = (side or "LONG").upper()
        if entry_price > 0:
            if side_up == "SHORT":
                pnl_pct = (entry_price - exit_price) / entry_price * 100.0
            else:
                pnl_pct = (exit_price - entry_price) / entry_price * 100.0
        else:
            pnl_pct = 0.0
        ctx = context or {}
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        ts_ms = int(time.time() * 1000)

        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
        INSERT INTO real_trades (
            timestamp_utc, timestamp_ms, symbol, side, entry_price, exit_price,
            pnl_pct, pnl_usd, result, exit_reason, score, fii, rsi_15m, vol_surge,
            obv_trend, btc_regime, notes
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            now_utc, ts_ms, symbol.upper(), side.upper(), entry_price, exit_price,
            round(pnl_pct, 4), round(pnl_usd, 4), result.upper(), exit_reason,
            ctx.get("score", 0), ctx.get("fii_score", 0), ctx.get("rsi_15m", 50.0),
            ctx.get("vol_surge", 1.0), ctx.get("obv_trend", "NEUTRAL"),
            ctx.get("btc_regime", "NORMAL"), ctx.get("notes", "")
        ))
        conn.commit()
    except Exception as e:
        print(f"Error logging real trade: {e}")
    finally:
        if conn is not None:
            conn.close()

def log_sim_trades_batch(new_entries):
    if not new_entries:
        return
    conn = None
    try:
        init_db()
        conn = get_db_connection()
        cur = conn.cursor()
        batch = [
            (
                e.get("timestamp_ms", int(time.time() * 1000)),
                f"SIM-G{e.get('group_id', 0)}",
                e.get("group_id", 0),
                e.get("group_name", "?"),
                e.get("symbol", "").upper(),
                e.get("entry_price", 0.0),
                e.get("exit_price", 0.0),
                e.get("pnl_pct", 0.0),
                e.get("pnl_usd", 0.0),
                e.get("result", "LOSS"),
                e.get("exit_reason", ""),
                e.get("hold_min", 0.0),
                e.get("min_score_used", 0),
                e.get("min_fii_used", 0)
            )
            for e in new_entries
        ]
        cur.executemany("""
        INSERT INTO sim_trades (
            timestamp_ms, account_id, group_id, group_name, symbol,
            entry_price, exit_price, pnl_pct, pnl_usd, result, exit_reason,
            hold_min, min_score, min_fii
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, batch)
        conn.commit()
    except Exception as e:
        print(f"Error logging sim batch: {e}")
    finally:
        if conn is not None:
            conn.close()

def get_symbol_win_rate(symbol: str) -> dict:
    conn = None
    try:
        init_db()
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
        SELECT
            COUNT(*) as total,
            SUM(CASE WHEN result = 'WIN' THEN 1 ELSE 0 END) as wins,
            SUM(pnl_usd) as net_pnl
        FROM sim_trades WHERE symbol = ? AND timestamp_ms >= ?
        """, (symbol.upper(), QE_SIM_EPOCH_MS))
        row = cur.fetchone()
        if row and row["total"] > 0:
            total = row["total"]
            wins = row["wins"] or 0
            return {
                "symbol": symbol.upper(),
                "total_trades": total,
                "wins": wins,
                "win_rate_pct": round(wins / total * 100.0, 1),
                "net_pnl": round(row["net_pnl"] or 0.0, 2)
            }
    except Exception:
        pass
    finally:
        if conn is not None:
            conn.close()
    return {"symbol": symbol.upper(), "total_trades": 0, "wins": 0, "win_rate_pct": 50.0, "net_pnl": 0.0}

def export_intelligence_matrix() -> dict:
    """
    Compila un resumen estadístico compacto (< 15 KB) de la base de datos SQLite
    en 'intelligence_matrix.json' para sincronización ultra-ligera en Git y consumo por IA.
    """
    matrix_data = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "elite_tokens": [],
        "blacklisted_tokens": [],
        "global_sim_wr": 0.0,
        "total_sim_trades": 0,
        "total_real_trades": 0
    }
    try:
        init_db()
        conn = get_db_connection()
        cur = conn.cursor()
        
        # Win Rate por símbolo desde perfiles de ADN aprendidos
        cur.execute("""
        SELECT 
            symbol,
            historical_trades as total,
            wins,
            win_rate_pct as win_rate,
            net_pnl_usd as net_pnl,
            dna_tier
        FROM crypto_dna_profiles
        WHERE historical_trades > 0
        ORDER BY win_rate_pct DESC, historical_trades DESC
        """)
        rows = cur.fetchall()
        for r in rows:
            token_info = {
                "symbol": r["symbol"],
                "total": r["total"],
                "wins": r["wins"],
                "win_rate": r["win_rate"],
                "net_pnl": round(r["net_pnl"] or 0.0, 2),
                "tier": r["dna_tier"]
            }
            if r["win_rate"] >= 65.0:
                matrix_data["elite_tokens"].append(token_info)
            elif r["win_rate"] < 40.0 and r["total"] >= 2:
                matrix_data["blacklisted_tokens"].append(token_info)
                
        # Total global simulado (era QE_4.1)
        cur.execute("SELECT COUNT(*), SUM(CASE WHEN result = 'WIN' THEN 1 ELSE 0 END) FROM sim_trades WHERE timestamp_ms >= ?", (QE_SIM_EPOCH_MS,))
        tot_row = cur.fetchone()
        if tot_row and tot_row[0] > 0:
            matrix_data["total_sim_trades"] = tot_row[0]
            matrix_data["global_sim_wr"] = round((tot_row[1] or 0) / tot_row[0] * 100.0, 1)

        # Total global real (era QuantEdge)
        cur.execute("SELECT COUNT(*) FROM real_trades WHERE timestamp_ms >= ?", (QE_REAL_EPOCH_MS,))
        rt_row = cur.fetchone()
        if rt_row:
            matrix_data["total_real_trades"] = rt_row[0]

        conn.close()
        
        out_path = os.path.join(os.path.dirname(__file__), "intelligence_matrix.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(matrix_data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"⚠️ Error exportando intelligence_matrix: {e}")
        
    return matrix_data

def is_symbol_in_quarantine(symbol: str) -> tuple:
    """
    Cuarentena limpia basada únicamente en real_trades de la era QuantEdge (>= Nov 27 UTC):
    - SIN veto post-WIN (los líderes ganadores pueden continuar en siguientes velas).
    - SIN veto cruzado tras 1 sola pérdida (el cooldown direccional de 18h vive en api_connector).
    - Bloquea 48h solo si acumula >= 2 pérdidas reales recientes en las últimas 48h.
    """
    sym = symbol.upper()
    conn = None
    try:
        init_db()
        conn = get_db_connection()
        cur = conn.cursor()
        now = time.time()
        cutoff_48h = max(QE_REAL_EPOCH_MS, int((now - 172800) * 1000))

        cur.execute("""
        SELECT result, timestamp_ms, pnl_pct FROM real_trades
        WHERE symbol = ? AND result = 'LOSS' AND timestamp_ms >= ?
        ORDER BY timestamp_ms DESC
        """, (sym, cutoff_48h))
        losses_48h = cur.fetchall()
        if len(losses_48h) >= 2:
            hours_ago = round((now - (losses_48h[0]["timestamp_ms"] / 1000.0)) / 3600.0, 1)
            return True, f"🚫 CUARENTENA MULTI-LOSS 48H: {sym} acumula {len(losses_48h)} pérdidas reales recientes (última hace {hours_ago}h)."
    except Exception:
        pass
    finally:
        if conn is not None:
            conn.close()

    return False, ""

def get_crypto_dna_profile(symbol: str) -> dict:
    """
    Retorna el perfil fenotípico de ADN aprendido para una criptomoneda específica.
    Si aún no tiene historial suficiente, infiere parámetros inteligentes basados en su sector.
    """
    conn = None
    try:
        init_db()
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT * FROM crypto_dna_profiles WHERE symbol = ?", (symbol.upper(),))
        row = cur.fetchone()
        if row:
            return dict(row)
    except Exception:
        pass
    finally:
        if conn is not None:
            conn.close()
    
    clean_sym = symbol.upper().replace("USDT", "")
    try:
        from asset_dna_predictive_engine import TOKEN_SECTOR_MAP
        sec = TOKEN_SECTOR_MAP.get(clean_sym, "L1")
    except Exception:
        sec = "L1"
        
    return {
        "symbol": symbol.upper(),
        "sector": sec,
        "historical_trades": 0,
        "wins": 0,
        "losses": 0,
        "win_rate_pct": 50.0,
        "net_pnl_usd": 0.0,
        "avg_peak_gain_pct": 1.00,
        "recommended_target_pct": 0.85,
        "recommended_sl_pct": -4.0,
        "avg_hold_mins": 45.0,
        "dna_tier": "BALANCED",
        "last_updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    }

def compile_all_dna_profiles():
    """
    Analiza todos los trades (reales y simulados) en SQLite y actualiza
    los perfiles de ADN de cada criptomoneda con métricas hiper-detalladas.
    """
    try:
        init_db()
        conn = get_db_connection()
        cur = conn.cursor()
        
        try:
            from asset_dna_predictive_engine import TOKEN_SECTOR_MAP
        except Exception:
            TOKEN_SECTOR_MAP = {}
            
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        # 1. Pre-sembrar todos los tokens de la lista oficial CMC con su sector
        for asset, sec in TOKEN_SECTOR_MAP.items():
            sym = f"{asset}USDT"
            cur.execute("""
            INSERT INTO crypto_dna_profiles (
                symbol, sector, historical_trades, wins, losses, win_rate_pct,
                net_pnl_usd, avg_peak_gain_pct, recommended_target_pct,
                recommended_sl_pct, avg_hold_mins, dna_tier, last_updated_utc
            ) VALUES (?, ?, 0, 0, 0, 50.0, 0.0, 1.0, 0.85, -4.0, 45.0, 'BALANCED', ?)
            ON CONFLICT(symbol) DO NOTHING
            """, (sym, sec, now_str))

        # Resetear estadísticas heredadas antes de recalcular sobre la era limpia QuantEdge
        cur.execute("""
        UPDATE crypto_dna_profiles
        SET historical_trades = 0, wins = 0, losses = 0, win_rate_pct = 50.0,
            net_pnl_usd = 0.0, avg_peak_gain_pct = 1.0, recommended_target_pct = 0.85,
            recommended_sl_pct = -4.0, avg_hold_mins = 45.0, dna_tier = 'BALANCED',
            last_updated_utc = ?
        """, (now_str,))

        # 2. Estadísticas PURAS de operaciones reales QuantEdge (>= Nov 27 UTC)
        cur.execute("""
        SELECT
            symbol,
            COUNT(*) as total,
            SUM(CASE WHEN result = 'WIN' THEN 1 ELSE 0 END) as wins,
            SUM(CASE WHEN result = 'LOSS' THEN 1 ELSE 0 END) as losses,
            SUM(pnl_usd) as net_pnl,
            AVG(CASE WHEN pnl_pct > 0 THEN pnl_pct ELSE NULL END) as avg_win
        FROM real_trades
        WHERE timestamp_ms >= ?
        GROUP BY symbol
        """, (QE_REAL_EPOCH_MS,))
        real_stats_map = {r["symbol"].upper(): dict(r) for r in cur.fetchall()}

        # 3. Agrupar estadísticas limpias (real >= Nov 27 + sim QE_4.1 >= Dec 02)
        cur.execute("""
        SELECT
            symbol,
            COUNT(*) as total,
            SUM(CASE WHEN result = 'WIN' THEN 1 ELSE 0 END) as wins,
            SUM(CASE WHEN result = 'LOSS' THEN 1 ELSE 0 END) as losses,
            SUM(pnl_usd) as net_pnl,
            AVG(CASE WHEN pnl_pct > 0 THEN pnl_pct ELSE NULL END) as avg_win,
            AVG(hold_min) as avg_hold
        FROM (
            SELECT symbol, result, pnl_usd, pnl_pct, 45.0 as hold_min FROM real_trades WHERE timestamp_ms >= ?
            UNION ALL
            SELECT symbol, result, pnl_usd, pnl_pct, hold_min FROM sim_trades WHERE timestamp_ms >= ?
        )
        GROUP BY symbol
        """, (QE_REAL_EPOCH_MS, QE_SIM_EPOCH_MS))
        sim_rows = cur.fetchall()
        
        for r in sim_rows:
            sym = r["symbol"].upper()
            clean_sym = sym.replace("USDT", "")
            sec = TOKEN_SECTOR_MAP.get(clean_sym, "L1")
            
            # Si el símbolo tiene historial REAL, el historial real manda sobre cualquier simulación
            r_real = real_stats_map.get(sym)
            if r_real and r_real["total"] >= 2:
                total = r_real["total"]
                wins = r_real["wins"] or 0
                losses = r_real["losses"] or 0
                net_pnl = round(r_real["net_pnl"] or 0.0, 4)
                wr = round(wins / max(total, 1) * 100.0, 1)
                avg_win = round(r_real["avg_win"] or 1.00, 2)
                avg_hold = round(r["avg_hold"] or 45.0, 1)
                
                # Calificación estricta basada 100% en dinero real
                if wr >= 70.0:
                    tier = "💎 A+ ÉLITE"
                elif wr >= 50.0:
                    tier = "🟢 A SÓLIDO"
                elif wr < 40.0 or losses >= 2:
                    tier = "☠️ TÓXICO"
                else:
                    tier = "🔵 B BALANCED"
            else:
                total = r["total"]
                wins = r["wins"] or 0
                losses = r["losses"] or 0
                net_pnl = round(r["net_pnl"] or 0.0, 4)
                wr = round(wins / max(total, 1) * 100.0, 1)
                avg_win = round(r["avg_win"] or 1.00, 2)
                avg_hold = round(r["avg_hold"] or 45.0, 1)
                
                # Calificación simulada (conservadora para nuevos)
                if wr >= 65.0 and total >= 5:
                    tier = "🟢 A SÓLIDO"
                elif wr < 40.0 and total >= 2:
                    tier = "☠️ TÓXICO"
                else:
                    tier = "🔵 B BALANCED"
            
            # Cima típica recomendada: entre 0.75% y 1.25% según su comportamiento histórico
            rec_target = max(0.75, min(1.30, avg_win * 0.90))
                
            cur.execute("""
            INSERT INTO crypto_dna_profiles (
                symbol, sector, historical_trades, wins, losses, win_rate_pct,
                net_pnl_usd, avg_peak_gain_pct, recommended_target_pct,
                recommended_sl_pct, avg_hold_mins, dna_tier, last_updated_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol) DO UPDATE SET
                sector = excluded.sector,
                historical_trades = excluded.historical_trades,
                wins = excluded.wins,
                losses = excluded.losses,
                win_rate_pct = excluded.win_rate_pct,
                net_pnl_usd = excluded.net_pnl_usd,
                avg_peak_gain_pct = excluded.avg_peak_gain_pct,
                recommended_target_pct = excluded.recommended_target_pct,
                recommended_sl_pct = excluded.recommended_sl_pct,
                avg_hold_mins = excluded.avg_hold_mins,
                dna_tier = excluded.dna_tier,
                last_updated_utc = excluded.last_updated_utc
            """, (
                sym, sec, total, wins, losses, wr, net_pnl, avg_win,
                rec_target, -4.0, avg_hold, tier, now_str
            ))
            
        conn.commit()
    except Exception as e:
        print(f"⚠️ Error compiling DNA profiles: {e}")
    finally:
        if conn is not None:
            conn.close()

def maintain_and_scale_database():
    """
    Mantenimiento y Escalabilidad Infinita en la Nube:
    1. Purga simulaciones pre-QE_4.1 heredadas (< Dec 02 UTC) una sola vez para compactar SQLite.
    2. Conserva las operaciones reales (real_trades) 100% intactas (nunca se borran).
    3. Recalcula crypto_dna_profiles limpios y compacta WAL/VACUUM si hubo limpieza.
    """
    conn = None
    try:
        init_db()
        conn = get_db_connection()
        cur = conn.cursor()
        vacuum_needed = False

        cur.execute("DELETE FROM sim_trades WHERE timestamp_ms < ?", (QE_SIM_EPOCH_MS,))
        purged_legacy = cur.rowcount or 0
        if purged_legacy > 0:
            conn.commit()
            vacuum_needed = True
            print(f"🧹 [Auto-Mantenimiento Nube] Purgadas {purged_legacy} sim_trades pre-QE_4.1 (real_trades 100% preservadas).")

        cur.execute("SELECT COUNT(*) FROM sim_trades")
        count = cur.fetchone()[0]

        if count > 100000:
            cur.execute("""
            DELETE FROM sim_trades
            WHERE id NOT IN (
                SELECT id FROM sim_trades ORDER BY id DESC LIMIT 50000
            )
            """)
            conn.commit()
            vacuum_needed = True
            print(f"🧹 [Auto-Mantenimiento Nube] Base de datos optimizada: {count} -> 50,000 sim_trades.")

        cur.execute("PRAGMA optimize")
        cur.close()
        conn.commit()
        conn.close()
        conn = None

        if vacuum_needed:
            v_conn = None
            try:
                v_conn = sqlite3.connect(DB_PATH, timeout=15.0, isolation_level=None)
                v_conn.execute("PRAGMA busy_timeout=10000;")
                v_conn.execute("VACUUM;")
                v_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            finally:
                if v_conn is not None:
                    v_conn.close()

        compile_all_dna_profiles()
    except Exception as e:
        print(f"⚠️ Error en mantenimiento de base de datos: {e}")
    finally:
        if conn is not None:
            conn.close()

if __name__ == "__main__":
    init_db()
    compile_all_dna_profiles()
    mat = export_intelligence_matrix()
    print("quant_intelligence.db initialized successfully. Matrix exported:", mat)
