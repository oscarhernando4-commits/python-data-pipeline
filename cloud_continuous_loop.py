"""
Continuous 4-Hour Cloud Quant Trading Loop (Live Production Edition)
- Dual-Regime QuantEdge Engine (Spot LONG + Futures 2x SHORT).
- Clean wall-clock deadline (225m cloud budget) for zero-overlap runner handoffs.
- High-frequency 1-second Micro-Heartbeat for real-money positions.
"""

import time
import os

import subprocess
import sys
from datetime import datetime

def get_loop_interval():
    """Returns (interval_seconds, total_cycles) based on local vs cloud execution mode."""
    try:
        import api_connector
        mode = api_connector.get_execution_mode()
        if mode == "local" and os.getenv("GITHUB_ACTIONS") != "true" and os.getenv("CI") != "true":
            return 60, 240  # 1 minute interval, 240 cycles (4 hours)
    except Exception:
        pass
    return 120, 360  # 2 minute interval; 360 cycle cap ensures wall-clock 225m deadline controls exit cleanly

def sleep_until_next_boundary(interval_secs=60):
    """Calculates sleep time so every cycle aligns to clean clock intervals (every 1 min or 2 min)."""
    now = time.time()
    next_boundary = ((int(now) // interval_secs) + 1) * interval_secs
    sleep_secs = max(5, int(next_boundary - now))
    return sleep_secs

# Aliases for backwards compatibility
sleep_until_next_1m_boundary = lambda: sleep_until_next_boundary(60)
sleep_until_next_2m_boundary = lambda: sleep_until_next_boundary(120)
sleep_until_next_5m_boundary = sleep_until_next_1m_boundary

def sleep_with_micro_heartbeat(sleep_secs: int):
    """Sleeps in 1-second intervals while running the ultra-lightweight position heartbeat."""
    import api_connector
    end_time = time.time() + sleep_secs
    tick_count = 0
    while time.time() < end_time:
        remaining = end_time - time.time()
        if remaining <= 0:
            break
        chunk = min(1.0, remaining)
        time.sleep(chunk)
        tick_count += 1
        # Run 1s ultra-fast micro-heartbeat for active position (0.001% CPU)
        try:
            hb = api_connector.quick_position_heartbeat()
            if hb and isinstance(hb, dict):
                # Imprime el pulso en vivo CADA SEGUNDO EXACTO (T+1s, T+2s, T+3s...)
                p_fmt = f"${hb['price']:.5f}" if hb['price'] < 0.05 else f"${hb['price']:.4f}"
                pnl_sign = "+" if hb['pnl_pct'] >= 0 else ""
                print(f"💓 [HEARTBEAT 1s | T+{tick_count}s] {hb['symbol']} @ {p_fmt} | PnL: {pnl_sign}{hb['pnl_pct']:.2f}% (Pico: +{hb.get('highest_pnl', 0):.2f}% | Fase {hb.get('phase', 1)})", flush=True)
            elif tick_count % 15 == 0:
                print(f"📡 [RADAR 1s | T+{tick_count}s/{sleep_secs}s] Monitoreo activo de 67 pares Top 100 CMC en espera de la siguiente señal...", flush=True)
        except Exception:
            pass

        # Detección de cambio de régimen BTC cada 60s cuando NO hay posición activa
        if tick_count % 60 == 0:
            try:
                _btc_kl = api_connector.get_klines("BTCUSDT", "1h", 25)
                if _btc_kl and len(_btc_kl) >= 15:
                    from multi_timeframe_analyzer import calculate_rsi as _crsi
                    _btc_cls = [float(k[4]) for k in _btc_kl]
                    _btc_rsi_now = _crsi(_btc_cls)
                    _btc_px_now = _btc_cls[-1]
                    _prev_btc_rsi = getattr(sleep_with_micro_heartbeat, "_last_btc_rsi", None)
                    sleep_with_micro_heartbeat._last_btc_rsi = _btc_rsi_now
                    if _prev_btc_rsi is not None and _btc_rsi_now >= 45.0 and _prev_btc_rsi < 45.0:
                        import quant_edge_engine as _qee_hb
                        if bool(getattr(_qee_hb, "SPOT_LONG_ENABLED", False)):
                            print(f"\n🟢 [BTC RECOVERY DETECTOR] BTC RSI1H cruzó 45 al alza ({_prev_btc_rsi:.1f} -> {_btc_rsi_now:.1f}) @ ${_btc_px_now:,.0f}", flush=True)
                            break
                    print(f"📊 [BTC MONITOR 60s] RSI1H={_btc_rsi_now:.1f} | ${_btc_px_now:,.0f}", flush=True)
            except Exception:
                pass


def run_focused_position_guardian(max_duration_secs: int = 14400):
    """
    🎯 GUARDIÁN SNIPER DEDICADO AL 100% (Modo Cero Latencia / 1s Heartbeat):
    Cuando hay una posición real abierta en Binance Spot:
    1. Cancela los escaneos del Top 100 y consultas AI a Gemini (ahorra cuota y CPU).
    2. Dedica el 100% de la CPU al Heartbeat de 1 segundo (T+1s, T+2s, T+3s...).
    3. Vigila segundo a segundo el PnL, Trailing Stop y Wick Sniper.
    4. En cuanto la posición se cierra (Take Profit o Stop Loss), sincroniza balance en Binance
       y DEVUELVE el control instantáneamente al radar para el siguiente escaneo.
    """
    import api_connector
    pos_state = api_connector.load_real_account_state().get("position", {}) or {}
    sym_name = pos_state.get("symbol", "ACTIVO")
    entry_px = float(pos_state.get("entry_price", 0.0))
    pos_qty = float(pos_state.get("quantity", 0.0))
    pos_cost = float(pos_state.get("cost_usd", 0.0))

    pos_side = pos_state.get("side", "LONG")
    is_fut_pos = api_connector.is_futures_position(pos_state)
    pos_lev = int(pos_state.get("leverage", 3 if pos_side == "SHORT" else (2 if is_fut_pos else 1)) or 1)
    if pos_side == "SHORT":
        venue_label = f"Binance Futuros {pos_lev}x SHORT"
    elif is_fut_pos:
        venue_label = f"Binance Futuros {pos_lev}x LONG"
    else:
        venue_label = "Binance Spot LONG"

    print("\n" + "=" * 70, flush=True)
    print("🛡️ [MODO GUARDIÁN SNIPER 100% DEDICADO ACTIVADO]", flush=True)
    if sym_name and entry_px > 0:
        print(f"📌 Posición Real Activa ({venue_label}): {sym_name} | {pos_qty:.4f} @ ${entry_px:.4f} (${pos_cost:.2f} USD)", flush=True)
    print(f"⚡ Capital 100% asignado en {venue_label}: Escaneo del radar pausado temporalmente.", flush=True)
    print("💓 Vigilancia activa en vivo SUB-SEGUNDO (1s) para ejecutar Take Profit o Trailing SL.", flush=True)
    print("ℹ️ AVISO: El bot NO está trabado; está operando y custodiando la posición en tiempo real.", flush=True)
    print("=" * 70 + "\n", flush=True)
    
    import threading
    def _async_git_push():
        try:
            run_git_push_sync(1, 1, force=True)
        except Exception:
            pass

    _git_lock = threading.Lock()  # Mutex para operaciones git concurrentes
    _consecutive_no_pos = 0  # Contador de confirmaciones de cierre

    start_t = time.time()
    tick = 0
    last_printed_px = 0.0
    last_printed_phase = 0

    while time.time() - start_t < max_duration_secs:
        tick += 1
        time.sleep(1.0)
        # Never run git pull during an active position (prevents Franken-merge splicing into real_money_account.json)
        
        try:
            hb = api_connector.quick_position_heartbeat()
            if hb == "EXIT":
                print(f"\n🎯 [OPERACIÓN FINALIZADA TRAS {tick}s] Salida confirmada en vivo. Liberando radar inmediatamente...", flush=True)
                break
            if not hb or not isinstance(hb, dict) or not hb.get("symbol"):
                _consecutive_no_pos += 1
                if _consecutive_no_pos >= 3:
                    try:
                        _real_st = api_connector.load_real_account_state()
                        if _real_st.get("position") is not None:
                            print(f"⚠️ [GUARDIAN] Heartbeat vacío pero posición existe en estado. Reintentando...", flush=True)
                            _consecutive_no_pos = 0
                            continue
                    except Exception:
                        pass
                    print(f"\n🎯 [OPERACIÓN FINALIZADA TRAS {tick}s] Salida confirmada (3 checks consecutivos).", flush=True)
                    print("🔄 Sincronizando billetera y reactivando Radar Cuántico de 67 Pares Top 100 CMC...\n", flush=True)
                    try:
                        api_connector.diagnose_full_spot_wallet()
                    except Exception:
                        pass
                    break
                else:
                    print(f"⚠️ [GUARDIAN] Heartbeat vacío ({_consecutive_no_pos}/3). Verificando...", flush=True)
                    continue
            
            _consecutive_no_pos = 0  # Reset en heartbeat exitoso
            curr_px = hb['price']
            p_fmt = f"${curr_px:.5f}" if curr_px < 0.05 else f"${curr_px:.4f}"
            pnl_sign = "+" if hb['pnl_pct'] >= 0 else ""
            curr_phase = hb.get('phase', 1)
            curr_highest = hb.get('highest_pnl', 0.0)
            sl_pct_now = hb.get('sl_pct', -2.00)
            ent_px = hb.get('entry_price', entry_px)

            # Formatear tiempo real transcurrido (minutos y segundos de reloj)
            elapsed_wall = max(0, int(time.time() - start_t))
            mins = elapsed_wall // 60
            secs = elapsed_wall % 60
            time_label = f"{mins}m {secs:02d}s" if mins > 0 else f"{secs}s"
            
            # 💓 Monitoreo en Vivo: Imprimir cada 5 segundos O cuando cambia el precio O sube de fase
            price_changed = abs(curr_px - last_printed_px) > 1e-6
            phase_changed = curr_phase != last_printed_phase
            if tick % 5 == 0 or price_changed or phase_changed:
                print(f"💓 [HEARTBEAT | T+{tick}s ({time_label})] {hb['symbol']} @ {p_fmt} | PnL: {pnl_sign}{hb['pnl_pct']:.2f}% (Pico: +{curr_highest:.2f}% | Fase {curr_phase} | SL: {sl_pct_now:+.2f}%)", flush=True)
                last_printed_px = curr_px
                last_printed_phase = curr_phase

            # 📊 Resumen Ejecutivo cada 30 segundos para máxima tranquilidad y claridad
            if tick % 30 == 0:
                hb_side = hb.get("side", "LONG")
                hb_is_fut = bool(hb.get("is_futures", is_fut_pos or hb_side == "SHORT"))
                hb_lev = int(hb.get("leverage", pos_lev) or pos_lev)
                if hb_side == "SHORT":
                    hb_venue = f"Binance Futuros {hb_lev}x SHORT"
                elif hb_is_fut:
                    hb_venue = f"Binance Futuros {hb_lev}x LONG"
                else:
                    hb_venue = "Binance Spot LONG"
                print(f"   ──────────────────────────────────────────────────────────────────", flush=True)
                print(f"   📊 [ESTADO GUARDIÁN | T+{tick}s ({time_label})] {hb['symbol']} en {hb_venue}:", flush=True)
                print(f"      💵 Precio: {p_fmt} (Entrada: ${ent_px:.4f}) | PnL Flotante: {pnl_sign}{hb['pnl_pct']:.2f}%", flush=True)
                print(f"      🏔️ Pico Máximo: +{curr_highest:.2f}% | Piso SL Protegido: {sl_pct_now:+.2f}%", flush=True)
                print(f"      🎯 Trailing ATR Dinámico Activo | Estado: CUSTODIA ACTIVA (Cero Latencia)", flush=True)
                print(f"   ──────────────────────────────────────────────────────────────────", flush=True)
            
            # Sincronización periódica ligera de estado a git cada ~4 min con mutex (sin saturar GitHub)
            if tick % 240 == 0:
                def _safe_git_push():
                    with _git_lock:
                        _async_git_push()
                threading.Thread(target=_safe_git_push, daemon=True).start()
        except Exception as e:
            print(f"⚠️ Nota en Heartbeat Guardian: {e}", flush=True)
            time.sleep(1.0)

def run_git_push_sync(cycle_num: int, total_cycles: int = 240, force: bool = False):
    # Sincronización inteligente: en reposo solo cuando hay cambios reales (cada 15m/trade) o inicio/cierre de sesión
    if not force and cycle_num % 5 != 0 and cycle_num != total_cycles and cycle_num != 1:
        return

    try:
        now_utc = datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC")
        _env = os.environ.copy()
        _env["GIT_TERMINAL_PROMPT"] = "0"
        
        subprocess.run(["git", "config", "--global", "user.name", "github-actions[bot]"], check=False, timeout=5, env=_env)
        subprocess.run(["git", "config", "--global", "user.email", "github-actions[bot]@users.noreply.github.com"], check=False, timeout=5, env=_env)
        
        gh_token = os.getenv("GITHUB_TOKEN")
        gh_repo = os.getenv("GITHUB_REPOSITORY")
        if gh_token and gh_repo:
            subprocess.run(["git", "remote", "set-url", "origin", f"https://x-access-token:{gh_token}@github.com/{gh_repo}.git"], check=False, timeout=5, env=_env)

        add_files = [
            "real_money_account.json", "top_100_pairs.json", "dynamic_thresholds.json",
            "proxy_state.json", "gemini_key_state.json", "trade_memory.json",
            "matrix_100_simulations.json", "intelligence_matrix.json", "latest_ai_verdict.json",
        ]
        db_changed = False
        try:
            import sqlite3 as _sq
            if os.path.exists("quant_intelligence.db"):
                _conn = _sq.connect("quant_intelligence.db", timeout=5.0)
                _rc = _conn.execute("SELECT COUNT(*) FROM real_trades").fetchone()[0]
                _sc = _conn.execute("SELECT COUNT(*) FROM sim_trades").fetchone()[0]
                _conn.close()
                _db_sz = os.path.getsize("quant_intelligence.db")
                _prev_sig = getattr(run_git_push_sync, "_last_db_sig", None)
                _shrank = bool(_prev_sig and (_prev_sig[2] - _db_sz) > 1048576)
                db_changed = bool(_prev_sig is None or _rc != _prev_sig[0] or _shrank or abs(_sc - _prev_sig[1]) >= 1 or _db_sz > 1048576)
                if db_changed or force or cycle_num == total_cycles:
                    import quant_database
                    quant_database.maintain_and_scale_database()
                    quant_database.export_intelligence_matrix()
                    add_files.append("quant_intelligence.db")
                    run_git_push_sync._last_db_sig = (_rc, _sc, _db_sz)
        except Exception:
            if force or cycle_num == total_cycles:
                add_files.append("quant_intelligence.db")

        local_acc_bytes = None
        if os.path.exists("real_money_account.json"):
            try:
                with open("real_money_account.json", "rb") as _af:
                    local_acc_bytes = _af.read()
            except Exception:
                local_acc_bytes = None

        subprocess.run(["git", "add"] + add_files, check=False, timeout=5, env=_env)
        status = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, timeout=5, env=_env)
        if not status.stdout.strip():
            return
        msg = f"chore: live sync [Cycle {cycle_num}/{total_cycles}] [{now_utc}]"
        subprocess.run(["git", "commit", "-m", msg], check=False, timeout=5, env=_env)

        def _restore_local_account_if_spliced():
            if local_acc_bytes is None:
                return
            try:
                cur_bytes = open("real_money_account.json", "rb").read() if os.path.exists("real_money_account.json") else b""
                if cur_bytes != local_acc_bytes:
                    with open("real_money_account.json", "wb") as _af:
                        _af.write(local_acc_bytes)
                    subprocess.run(["git", "add", "real_money_account.json"], check=False, timeout=5, env=_env)
                    subprocess.run(["git", "commit", "-m", f"chore: preserve exact local real_money_account.json [Cycle {cycle_num}]"], check=False, timeout=5, env=_env)
                    print("🛡️ [GIT SYNC GUARD] Restaurado snapshot exacto de real_money_account.json tras merge.", flush=True)
            except Exception:
                pass

        # Safe merge preferring OUR live runner state (prevents JSON line-splicing)
        subprocess.run(["git", "pull", "--no-rebase", "-X", "ours", "origin", "main"], capture_output=True, text=True, timeout=20, env=_env)
        _restore_local_account_if_spliced()

        for attempt in range(2):
            res = subprocess.run(["git", "push", "origin", "main"], capture_output=True, text=True, timeout=20, env=_env)
            if res.returncode == 0:
                print(f"✅ [Cycle {cycle_num}] Git sync pushed.", flush=True)
                break
            else:
                subprocess.run(["git", "pull", "--no-rebase", "-X", "ours", "origin", "main"], capture_output=True, text=True, timeout=20, env=_env)
                _restore_local_account_if_spliced()
                time.sleep(1)
    except Exception as e:
        print(f"⚠️ [Cycle {cycle_num}] Git sync note: {e}", flush=True)

def main():
    sys.stdout.reconfigure(encoding='utf-8', line_buffering=True)
    
    # AUTO-CLOUD: Only force cloud mode when running inside GitHub Actions environment
    is_cloud_env = os.getenv("GITHUB_ACTIONS") == "true" or os.getenv("CI") == "true"
    try:
        import api_connector
        if is_cloud_env:
            api_connector.set_execution_mode("cloud")
            print("☁️ Modo NUBE activado automáticamente (GitHub Actions)", flush=True)
        else:
            current_mode = api_connector.get_execution_mode()
            print(f"🖥️ Modo actual respetado: {current_mode.upper()} (Ultra-Lightweight)", flush=True)
    except Exception as e:
        print(f"⚠️ Could not evaluate execution mode: {e}", flush=True)
    
    # Windows Process Priority: Set to BELOW_NORMAL to ensure user apps have 100% responsiveness
    if not is_cloud_env:
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetCurrentProcess()
            kernel32.SetPriorityClass(handle, 0x00004000)  # BELOW_NORMAL_PRIORITY_CLASS
            print("⚡ Prioridad Windows configurada en 'BELOW_NORMAL' (PC 100% silencioso y fluido)", flush=True)
        except Exception:
            pass
    
    sleep_interval_secs, total_cycles = get_loop_interval()
    
    infra_label = "☁️ Servidor de Nube de Alta Velocidad (GitHub Actions)" if is_cloud_env else "⚡ Optimización PC Local: Dashboards en Background | 10 Threads"
    print("=" * 70, flush=True)
    print(f"🚀 RUNNER CUÁNTICO ULTRA-LIGERO (4 HORAS / {total_cycles} CICLOS)", flush=True)
    print(f"⏱️ Intervalo Escáner: Cada {sleep_interval_secs}s ({sleep_interval_secs // 60} min)")
    print(f"💓 Micro-Heartbeat de Posición: Activo cada 1.0 segundo (Sub-segundo / Cero Latencia)")
    print(f"{infra_label}")
    print("=" * 70, flush=True)
    
    import importlib
    import data_fetcher
    import pipeline_processor

    job_start_ts = time.time()
    job_deadline_ts = job_start_ts + (14160.0 if is_cloud_env else 86400.0)  # 236 min cloud budget (<240m cron & <270m hard timeout)
    cycle = 0
    while cycle < total_cycles and time.time() < job_deadline_ts:
        # Fast pull from origin main ONLY when no local live position is open (prevents Franken-merge state splice)
        try:
            import api_connector as _ac_pre_pull
            _has_local_open = bool((_ac_pre_pull.load_real_account_state() or {}).get("position"))
            if not _has_local_open:
                subprocess.run(["git", "pull", "--no-rebase", "-X", "theirs", "origin", "main"], capture_output=True, text=True, timeout=8)
        except Exception:
            pass

        # Selective SHA256 hot-reload ONLY when git pull updated .py modules (preserves in-memory caches)
        try:
            import hashlib as _hl
            import api_connector
            if not hasattr(main, "_py_hashes"):
                main._py_hashes = {}
            reload_order = [
                "quant_edge_engine", "quant_database", "time_series_memory",
                "learning_engine", "orderbook_analyzer", "adaptive_asset_dna",
                "asset_dna_predictive_engine", "multi_timeframe_analyzer",
                "api_connector", "data_fetcher", "macro_mcp_gateway",
                "llm_router", "simulation_engine", "auto_tune_thresholds",
                "pipeline_processor",
            ]
            reloaded_names = []
            for mod_name in reload_order:
                mod_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), f"{mod_name}.py")
                if not os.path.exists(mod_path):
                    continue
                with open(mod_path, "rb") as _mf:
                    digest = _hl.sha256(_mf.read()).hexdigest()
                prev_digest = main._py_hashes.get(mod_name)
                if prev_digest is None:
                    main._py_hashes[mod_name] = digest
                elif prev_digest != digest:
                    mod_obj = sys.modules.get(mod_name)
                    if mod_obj is None:
                        mod_obj = importlib.import_module(mod_name)
                    importlib.reload(mod_obj)
                    main._py_hashes[mod_name] = digest
                    reloaded_names.append(mod_name)
            if reloaded_names:
                print(f"♻️ [HOT-RELOAD SELECTIVO] Módulos actualizados: {', '.join(reloaded_names)}", flush=True)
        except Exception as e:
            print(f"⚠️ Reload note: {e}", flush=True)

        # Resetear flag de 1-trade-por-ciclo al inicio de cada nuevo ciclo
        try:
            import api_connector as _ac_reset
            _ac_reset._trade_executed_this_cycle = False
        except Exception:
            pass

        # 🎯 MODO GUARDIÁN 100% EN PRIMER PLANO: Si hay posición real abierta en Binance Spot,
        # SUSPENDER los ciclos de 2 minutos y enfocar el 100% de la consola y CPU en el Heartbeat 1s continuo
        has_active_real_pos = False
        try:
            st_check = api_connector.load_real_account_state()
            if st_check.get("position"):
                api_connector.diagnose_full_spot_wallet()
                st_check = api_connector.load_real_account_state()
                has_active_real_pos = bool(st_check.get("position"))
        except Exception:
            pass

        if has_active_real_pos:
            # Monitoreo exclusivo segundo a segundo sin interrupción hasta salida o relevo limpio 4H
            rem_budget = max(60, int(job_deadline_ts - time.time()))
            run_focused_position_guardian(max_duration_secs=rem_budget)
            run_git_push_sync(cycle, total_cycles, force=True)
            if time.time() >= job_deadline_ts:
                print("\n⏳ [RELEVO LIMPIO 4H] Presupuesto de sesión alcanzado en modo Guardián. Entregando relevo sin perder custodia.", flush=True)
                break
            # Tras la salida y liberación de capital a USDT, continuar de inmediato al radar
            continue

        # 📡 MODO RADAR: Solo cuando NO hay posición activa (Buscando Entrada A+)
        cycle += 1
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"\n[{now_str}] ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━", flush=True)
        print(f"🔄 CICLO [{cycle}/{total_cycles}] - ESCANEO Y OPERACIÓN CUÁNTICA EN VIVO", flush=True)
        print(f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━", flush=True)

        # 🎯 HUD META DIARIA (≥ 1.0% DIARIO SCOREBOARD — CONTINUA OPERANDO SEÑALES A+)
        try:
            from datetime import timezone as _tz_hud
            _utc_now = datetime.now(_tz_hud.utc)
            _utc_date_str = _utc_now.strftime("%Y-%m-%d")
            _st_hud = api_connector.load_real_account_state()
            api_connector.check_and_apply_utc_daily_reset(_st_hud)
            _bal_hud = _st_hud.get("current_balance_usd", 11.42)
            _daily_pnl_hud = _st_hud.get("_daily_pnl_usd", 0.0)
            _target_usd = round(_bal_hud * 0.01, 4)
            _pct_done = (_daily_pnl_hud / _target_usd * 100.0) if _target_usd > 0 else 0.0
            if _daily_pnl_hud >= _target_usd and _daily_pnl_hud > 0.0001:
                _status_str = f"🏆 META ≥1% SUPERADA (+{_daily_pnl_hud:+.4f} USD >= ${_target_usd:.4f} USD) [Continuación A+]"
            else:
                _rem = max(0.0, _target_usd - _daily_pnl_hud)
                _status_str = f"EN CAMINO ({_pct_done:.1f}% | Faltan ${_rem:.4f} USD para el 1.0%) [Modo Francotirador]"
            print(f"🎯 META DIARIA [{_utc_date_str} UTC] (≥1.0% = ${_target_usd:.4f} USD) | PnL Hoy: ${_daily_pnl_hud:+.4f} USD | {_status_str}", flush=True)
        except Exception:
            pass

        # Step 1: Update market universe
        try:
            if hasattr(data_fetcher, 'fetch_top_100_pairs'):
                data_fetcher.fetch_top_100_pairs()
            elif hasattr(data_fetcher, 'update_top_pairs'):
                data_fetcher.update_top_pairs()
        except Exception as e:
            print(f"⚠️ Error actualizando pares (Ciclo {cycle}): {e}", flush=True)
            
        # Step 2: Run institutional trading matrix & AI execution
        try:
            if hasattr(pipeline_processor, 'run_infinite_trading_matrix_cycle'):
                pipeline_processor.run_infinite_trading_matrix_cycle()
            elif hasattr(pipeline_processor, 'run_optimized_pipeline'):
                pipeline_processor.run_optimized_pipeline()
        except Exception as e:
            print(f"⚠️ Error en pipeline_processor (Ciclo {cycle}): {e}", flush=True)

        # Step 3: Force immediate state push when a real trade opened, else periodic lightweight sync
        try:
            import api_connector as _ac_sync
            _opened_now = bool(getattr(_ac_sync, "_trade_executed_this_cycle", False))
        except Exception:
            _opened_now = False
        run_git_push_sync(cycle, total_cycles, force=_opened_now)
        
        # Step 4: Sleep until next clock boundary with 1s radar heartbeat (respect float deadline cleanly)
        rem_deadline = job_deadline_ts - time.time()
        if cycle < total_cycles and rem_deadline > 5.0:
            sleep_secs = min(sleep_until_next_boundary(sleep_interval_secs), max(5, int(rem_deadline)))
            target_time = datetime.fromtimestamp(time.time() + sleep_secs).strftime("%H:%M:%S")
            print(f"⏳ [Ciclo {cycle}] Completado. Esperando {sleep_secs}s hasta la marca en punto ({target_time}) para el Ciclo {cycle+1}...", flush=True)
            sleep_with_micro_heartbeat(sleep_secs)

    run_git_push_sync(cycle, total_cycles, force=True)
    print(f"\n🏁 [RUNNER CONTINUO FINALIZADO] Se completaron {cycle}/{total_cycles} ciclos ({(time.time()-job_start_ts)/60:.1f}m).", flush=True)
    print("El siguiente disparador o cron tomará el relevo automáticamente.", flush=True)

    # 📊 MEJORA 6 — DAILY RECAP: Resumen completo al final de cada run de 4 horas
    try:
        import api_connector as _ac_recap
        from multi_timeframe_analyzer import calculate_rsi as _rsi_recap
        _st = _ac_recap.load_real_account_state()
        _bal = _st.get("current_balance_usd", 0)
        _wins = _st.get("daily_wins", 0)
        _losses = _st.get("daily_losses", 0)
        _total_ops = _wins + _losses
        _wr = (_wins / _total_ops * 100) if _total_ops > 0 else 0
        _daily_pnl = _st.get("_daily_pnl_usd", 0)
        _pos = _st.get("position")
        _btc_kl = _ac_recap.get_klines("BTCUSDT", "1h", 25)
        _btc_rsi = _rsi_recap([float(k[4]) for k in _btc_kl]) if _btc_kl else 50
        _btc_px = float(_btc_kl[-1][4]) if _btc_kl else 0
        _btc_mode = "CRASH" if _btc_rsi < 22 else ("BAJISTA" if _btc_rsi < 42 else ("NORMAL" if _btc_rsi < 55 else "ALCISTA"))
        print("\n" + "=" * 70, flush=True)
        print("📊 RESUMEN DE SESIÓN (4 HORAS)", flush=True)
        print("=" * 70, flush=True)
        print(f"  💰 Balance: ${_bal:.2f} USD", flush=True)
        print(f"  📈 Operaciones hoy: {_total_ops} ({_wins} wins / {_losses} losses) | WR: {_wr:.0f}%", flush=True)
        print(f"  💵 PnL del día: ${_daily_pnl:+.4f} USD", flush=True)
        _meta_1pct = round(_bal * 0.01, 4)
        _meta_status = "🏆 CUMPLIDA (≥1.0%)" if _daily_pnl >= _meta_1pct else f"{(_daily_pnl/_meta_1pct*100):.1f}% alcanzado"
        print(f"  🎯 Meta Diaria Obligatoria (≥1.0% = ${_meta_1pct:.4f} USD): {_meta_status}", flush=True)
        if _pos:
            _entry = _pos.get("entry_price", 0)
            _sym_p = _pos.get("symbol", "?")
            _side_p = _pos.get("side", "LONG")
            _is_short_p = (_side_p == "SHORT")
            _is_fut_p = _ac_recap.is_futures_position(_pos)
            _lev_p = int(_pos.get("leverage", 3 if _is_short_p else (2 if _is_fut_p else 1)) or 1)
            _venue_p = f"Binance Futuros {_lev_p}x {_side_p}" if _is_fut_p else f"Binance Spot {_side_p}"
            _px_p = _ac_recap.get_symbol_price(_sym_p, is_futures=_is_fut_p) or _entry
            _pnl_p = (((_entry - _px_p) / _entry * 100) if _is_short_p else ((_px_p - _entry) / _entry * 100)) if _entry > 0 else 0
            print(f"  📌 Posición activa ({_venue_p}): {_sym_p} {_side_p} | Entrada ${_entry:.4f} | PnL {_pnl_p:+.2f}%", flush=True)
        else:
            print(f"  📌 Sin posición activa — 100% USDT protegido", flush=True)
        print(f"  🔷 BTC: ${_btc_px:,.0f} | RSI1H: {_btc_rsi:.1f} | Modo: {_btc_mode}", flush=True)
        if _btc_rsi < 42:
            print(f"  ⏳ Próxima ventana de alta operatividad: cuando BTC RSI > 42 (~${_btc_px*1.03:,.0f})", flush=True)
        else:
            print(f"  ✅ Mercado en modo normal — Siguiente sesión con máxima operatividad", flush=True)
        print("=" * 70 + "\n", flush=True)
    except Exception as _recap_err:
        print(f"⚠️ Recap error (no-blocking): {_recap_err}", flush=True)

if __name__ == "__main__":
    main()
