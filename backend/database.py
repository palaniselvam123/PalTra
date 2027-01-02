"""SQLite session for the SMA terminal. Separate file from the ORB desk DB."""
from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from config import get_settings
from models import Base, BotConfig
import arm_log  # noqa: F401,E402  (registers the Trade list change hook)

_engine = None
_Session: sessionmaker[Session] | None = None


def reset_engine() -> None:
    """Drop the cached engine so tests can point at a fresh database."""
    global _engine, _Session
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _Session = None
    get_settings.cache_clear()


def database_url() -> str:
    """Persist the terminal on the Fly volume when that volume is mounted."""
    configured = os.environ.get("SMA_DATABASE_URL")
    if configured:
        return configured
    if os.path.isfile("/data/trading.db"):
        return "sqlite:////data/sma_terminal.db"
    return get_settings().sma_database_url


def get_engine():
    global _engine, _Session
    if _engine is None:
        url = database_url()
        _engine = create_engine(url, connect_args={"check_same_thread": False})
        _Session = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def session_factory() -> sessionmaker[Session]:
    get_engine()
    assert _Session is not None
    return _Session


def _ensure_bot_config_columns(engine) -> None:
    """create_all does not add a column to a table that already exists."""
    with engine.begin() as conn:
        rows = conn.exec_driver_sql("PRAGMA table_info(bot_config)").fetchall()
        if not rows:
            return
        names = {row[1] for row in rows}
        if "use_stop" not in names:
            conn.exec_driver_sql("ALTER TABLE bot_config ADD COLUMN use_stop BOOLEAN DEFAULT 1")
        if "trade_symbols" not in names:
            conn.exec_driver_sql("ALTER TABLE bot_config ADD COLUMN trade_symbols TEXT DEFAULT ''")
            conn.exec_driver_sql(
                "UPDATE bot_config SET trade_symbols = symbol "
                "WHERE trade_symbols IS NULL OR trade_symbols = ''"
            )
        additions = {
            "use_vwap": "BOOLEAN DEFAULT 0",
            "use_volume": "BOOLEAN DEFAULT 0",
            "volume_min_ratio": "FLOAT DEFAULT 1",
            "use_density": "BOOLEAN DEFAULT 0",
            "density_min_pct": "FLOAT DEFAULT 50",
            "use_rsi": "BOOLEAN DEFAULT 0",
            "rsi_long_min": "FLOAT DEFAULT 40",
            "rsi_long_max": "FLOAT DEFAULT 70",
            "rsi_short_min": "FLOAT DEFAULT 30",
            "rsi_short_max": "FLOAT DEFAULT 60",
            "use_bollinger": "BOOLEAN DEFAULT 0",
            "bb_period": "INTEGER DEFAULT 20",
            "bb_std": "FLOAT DEFAULT 2",
            "bb_min_width_pct": "FLOAT DEFAULT 0.15",
            "bb_exit": "VARCHAR DEFAULT 'OFF'",
            "use_gap_long": "BOOLEAN DEFAULT 0",
            "gap_long_min": "FLOAT DEFAULT 0.02",
            "gap_long_max": "FLOAT DEFAULT 0.5",
            "use_gap_short": "BOOLEAN DEFAULT 0",
            "gap_short_min": "FLOAT DEFAULT -0.5",
            "gap_short_max": "FLOAT DEFAULT -0.02",
            "use_candle_dir": "BOOLEAN DEFAULT 0",
            "trade_count_reset_id": "INTEGER DEFAULT 0",
            "trade_count_reset_date": "VARCHAR",
            "candle_dir_count": "INTEGER DEFAULT 2",
            "candle_dir_rule": "VARCHAR DEFAULT 'CLOSES'",
            "use_gap_mode": "BOOLEAN DEFAULT 0",
            "gap_entry_long": "FLOAT DEFAULT 0.05",
            "gap_exit_long": "FLOAT DEFAULT 0.02",
            "gap_entry_short": "FLOAT DEFAULT -0.05",
            "gap_exit_short": "FLOAT DEFAULT -0.02",
            "gap_giveback_pct": "FLOAT DEFAULT 0",
            "gap_fade_confirm_sma": "BOOLEAN DEFAULT 0",
            "gap_fade_min_candles": "INTEGER DEFAULT 0",
            "gap_fade_intrabar": "BOOLEAN DEFAULT 0",
            "gap_fade_minute": "BOOLEAN DEFAULT 0",
            "second_ticks": "BOOLEAN DEFAULT 1",
            "bot_name": "VARCHAR",
            "entry_mode": "VARCHAR DEFAULT 'SMA'",
            "pattern_tf": "INTEGER DEFAULT 1",
            "candle_minutes": "INTEGER DEFAULT 1",
            "pattern_trend": "BOOLEAN DEFAULT 0",
            "pattern_set": "VARCHAR DEFAULT 'STRONG'",
            "pattern_min_edge": "FLOAT DEFAULT 1.5",
            "colour_count": "INTEGER DEFAULT 1",
            "colour_min_body": "FLOAT DEFAULT 0",
            "colour_body_unit": "VARCHAR DEFAULT 'PCT'",
            "colour_body_by_tf": "VARCHAR DEFAULT ''",
            "colour_body_atr": "FLOAT DEFAULT 0",
            "colour_body_seq": "VARCHAR DEFAULT ''",
            "colour_inside_minutes": "INTEGER DEFAULT 0",
            "colour_inside_body": "FLOAT DEFAULT 0",
            "colour_exit_on": "BOOLEAN DEFAULT 0",
            "colour_exit_count": "INTEGER DEFAULT 2",
            "colour_exit_body": "FLOAT DEFAULT 0.2",
            "colour_exit_inside": "BOOLEAN DEFAULT 0",
            "colour_force": "BOOLEAN DEFAULT 0",
            "colour_pull": "VARCHAR(8) DEFAULT 'OFF'",
            "colour_pull_candles": "INTEGER DEFAULT 1",
            "colour_pull_market": "BOOLEAN DEFAULT 0",
            "nth_candle_no": "INTEGER DEFAULT 2",
            "nth_candle_minutes": "INTEGER DEFAULT 5",
            "nth_min_body_pct": "FLOAT DEFAULT 0",
            "nth_min_rvol": "FLOAT DEFAULT 0",
            "nth_side_rule": "VARCHAR DEFAULT 'NTH'",
            "nth_majority_by": "VARCHAR DEFAULT 'COUNT'",
            "nth_skip_checks": "BOOLEAN DEFAULT 0",
            "nth_dir_rule": "VARCHAR(8) DEFAULT 'COLOUR'",
            "flip_orders": "BOOLEAN DEFAULT 0",
            "cross_exit": "BOOLEAN DEFAULT 1",
            "late_entry_min": "INTEGER DEFAULT 0",
            "exit_candle_minutes": "INTEGER DEFAULT 0",
            "small_exit_minutes": "VARCHAR DEFAULT ''",
            "small_exit_cross": "BOOLEAN DEFAULT 1",
            "small_exit_slope": "BOOLEAN DEFAULT 1",
            "small_exit_counter": "INTEGER DEFAULT 0",
            "small_exit_loss_pct": "FLOAT DEFAULT 0",
            "small_exit_agree": "INTEGER DEFAULT 1",
            "small_exit_when": "VARCHAR(8) DEFAULT 'ALWAYS'",
            "small_exit_giveback": "FLOAT DEFAULT 30",
            "small_exit_upper": "VARCHAR DEFAULT ''",
            "small_exit_upper_must": "BOOLEAN DEFAULT 0",
            "sc_minutes": "VARCHAR DEFAULT ''",
            "sc_count": "INTEGER DEFAULT 2",
            "sc_join": "VARCHAR(8) DEFAULT 'ALL'",
            "sc_need": "INTEGER DEFAULT 1",
            "sc_entry": "BOOLEAN DEFAULT 0",
            "sc_confirm": "BOOLEAN DEFAULT 0",
            "slope_minutes": "INTEGER DEFAULT 0",
            "join_trend": "BOOLEAN DEFAULT 0",
            "always_in": "BOOLEAN DEFAULT 0",
            "always_in_reverse": "BOOLEAN DEFAULT 0",
            "join_after_min": "INTEGER DEFAULT 15",
            "counter_exit_count": "INTEGER DEFAULT 0",
            "counter_entry": "BOOLEAN DEFAULT 0",
            "counter_rule": "VARCHAR DEFAULT 'COLOUR'",
            "counter_need_fast": "BOOLEAN DEFAULT 1",
            "counter_min_body": "FLOAT DEFAULT 0",
            "counter_reenter": "BOOLEAN DEFAULT 0",
            "counter_reenter_max": "INTEGER DEFAULT 3",
            "max_trades_per_stock": "INTEGER DEFAULT 0",
            "reentry_wait_candles": "INTEGER DEFAULT 0",
            "use_ema": "BOOLEAN DEFAULT 0",
            "ema_exit": "BOOLEAN DEFAULT 0",
            "ema_fast": "INTEGER DEFAULT 9",
            "ema_slow": "INTEGER DEFAULT 200",
            "use_macd": "BOOLEAN DEFAULT 0",
            "macd_exit": "BOOLEAN DEFAULT 0",
            "macd_fast": "INTEGER DEFAULT 12",
            "macd_slow": "INTEGER DEFAULT 26",
            "macd_signal": "INTEGER DEFAULT 9",
            "use_macd_grow": "BOOLEAN DEFAULT 0",
            "macd_grow_candles": "INTEGER DEFAULT 2",
            "macd_shrink_exit": "BOOLEAN DEFAULT 0",
            "macd_shrink_candles": "INTEGER DEFAULT 2",
            "use_index": "BOOLEAN DEFAULT 0",
            "index_rule": "VARCHAR DEFAULT 'SMA'",
            "pc_entry": "BOOLEAN DEFAULT 0",
            "ind_entry": "VARCHAR(200) DEFAULT ''",
            "ind_exit": "VARCHAR(200) DEFAULT ''",
            "pc_exit": "BOOLEAN DEFAULT 0",
            "pc_minutes": "INTEGER DEFAULT 0",
            "pc_set": "VARCHAR(8) DEFAULT 'STRONG'",
            "pc_within": "INTEGER DEFAULT 1",
            "triple_exit": "BOOLEAN DEFAULT 0",
            "use_cvd": "BOOLEAN DEFAULT 0",
            "cvd_lookback": "INTEGER DEFAULT 5",
            "cvd_div_exit": "BOOLEAN DEFAULT 0",
            "cvd_div_lookback": "INTEGER DEFAULT 10",
            "reverse_on_exit": "VARCHAR DEFAULT ''",
            "reverse_colour_exit": "BOOLEAN DEFAULT 0",
            "reverse_settings": "VARCHAR DEFAULT ''",
            "exit_join": "VARCHAR DEFAULT 'OR'",
            "exit_group": "VARCHAR DEFAULT ''",
            "exit_need": "INTEGER DEFAULT 0",
            "exit_within": "INTEGER DEFAULT 3",
            "ha_colours": "BOOLEAN DEFAULT 0",
            "ha_scope": "VARCHAR DEFAULT 'BOTH'",
            "use_supertrend": "BOOLEAN DEFAULT 0",
            "use_level": "BOOLEAN DEFAULT 0",
            "use_fresh": "BOOLEAN DEFAULT 0",
            "fresh_rvol": "FLOAT DEFAULT 1.5",
            "use_sideways": "BOOLEAN DEFAULT 0",
            "sideways_candles": "INTEGER DEFAULT 6",
            "sideways_eff": "FLOAT DEFAULT 0.5",
            "sideways_atr": "FLOAT DEFAULT 1.0",
            "use_room": "BOOLEAN DEFAULT 0",
            "room_min_atr": "FLOAT DEFAULT 1.0",
            "room_min_rr": "FLOAT DEFAULT 1.5",
            "room_levels": "VARCHAR DEFAULT 'TODAY,SWING,PREV,PIVOT'",
            "room_swing_candles": "INTEGER DEFAULT 6",
            "room_wait_min": "INTEGER DEFAULT 30",
            "use_fib": "BOOLEAN DEFAULT 0",
            "fib_zone_from": "FLOAT DEFAULT 38.2",
            "fib_zone_to": "FLOAT DEFAULT 61.8",
            "fib_lookback": "INTEGER DEFAULT 20",
            "fib_min_swing_pct": "FLOAT DEFAULT 0.3",
            "fib_pull": "BOOLEAN DEFAULT 0",
            "fib_pull_level": "FLOAT DEFAULT 50.0",
            "fib_pull_candles": "INTEGER DEFAULT 3",
            "fib_target": "BOOLEAN DEFAULT 0",
            "fib_target_ext": "FLOAT DEFAULT 161.8",
            "use_high52": "BOOLEAN DEFAULT 0",
            "high52_side": "VARCHAR DEFAULT 'LONG'",
            "high52_pct": "FLOAT DEFAULT 0",
            "level_line": "VARCHAR DEFAULT 'BB_MIDDLE'",
            "st_exit": "BOOLEAN DEFAULT 0",
            "st_period": "INTEGER DEFAULT 10",
            "st_mult": "FLOAT DEFAULT 3.0",
            "tall_pullback": "BOOLEAN DEFAULT 0",
            "tall_atr_mult": "FLOAT DEFAULT 1.5",
            "tall_expiry_candles": "INTEGER DEFAULT 2",
            "extreme_entry": "BOOLEAN DEFAULT 0",
            "extreme_anchor": "VARCHAR DEFAULT 'CANDLE_EXTREME'",
            "extreme_invalid_pct": "FLOAT DEFAULT 0.05",
            "extreme_expiry_candles": "INTEGER DEFAULT 2",
            "extreme_cancel_on_cross": "BOOLEAN DEFAULT 1",
            "entry_candle_confirm": "BOOLEAN DEFAULT 0",
            "entry_candle_pct": "FLOAT DEFAULT 0.05",
            "entry_candle_max": "INTEGER DEFAULT 2",
            "handoff_candle": "VARCHAR(8) DEFAULT 'OFF'",
            "slope_exit": "BOOLEAN DEFAULT 0",
            "slope_lookback": "INTEGER DEFAULT 2",
            "slope_bend_pct": "FLOAT DEFAULT 60.0",
            "slope_turn": "BOOLEAN DEFAULT 1",
            "slope_turn_pct": "FLOAT DEFAULT 0.02",
            "vturn_exit": "BOOLEAN DEFAULT 0",
            "turn_alert": "BOOLEAN DEFAULT 0",
            "turn_entry": "BOOLEAN DEFAULT 0",
            "uturn_on": "BOOLEAN DEFAULT 0",
            "turn_toward_cross": "BOOLEAN DEFAULT 0",
            "turn_exit_candle": "BOOLEAN DEFAULT 0",
            "turn_colour_exit": "BOOLEAN DEFAULT 0",
            "uturn_run": "INTEGER DEFAULT 5",
            "uturn_min_pct": "FLOAT DEFAULT 0.005",
            "turn_gap_on": "BOOLEAN DEFAULT 0",
            "turn_gap_long_min": "FLOAT DEFAULT -0.2",
            "turn_gap_long_max": "FLOAT DEFAULT 0.2",
            "turn_gap_short_min": "FLOAT DEFAULT -0.2",
            "turn_gap_short_max": "FLOAT DEFAULT 0.2",
            "live_sma_check": "BOOLEAN DEFAULT 0",
            "live_sma_min_gap": "FLOAT DEFAULT 0",
            "day_target": "BOOLEAN DEFAULT 0",
            "day_target_min_pct": "FLOAT DEFAULT 0.2",
            "day_target_early_pct": "FLOAT DEFAULT 0",
            "day_target_skip_min": "INTEGER DEFAULT 0",
            "target_net": "BOOLEAN DEFAULT 0",
            "target_net_keep": "FLOAT DEFAULT 70",
            "target_net_keep2": "FLOAT DEFAULT 75",
            "target_net_at2": "FLOAT DEFAULT 2",
            "target_net_start": "VARCHAR(6) DEFAULT 'PCT'",
            "target_net_start_pct": "FLOAT DEFAULT 0.25",
            "target_net_start_rs": "FLOAT DEFAULT 500",
            "target_net_start_atr": "FLOAT DEFAULT 1",
            "trade_loss_rs": "FLOAT DEFAULT 0",
            "stock_day_net": "BOOLEAN DEFAULT 0",
            "stock_day_net_start": "FLOAT DEFAULT 0",
            "stock_day_net_keep": "FLOAT DEFAULT 70",
            "stock_day_net_start2": "FLOAT DEFAULT 0",
            "stock_day_net_keep2": "FLOAT DEFAULT 75",
            "stock_day_loss": "FLOAT DEFAULT 0",
            "day_extreme_guard": "BOOLEAN DEFAULT 0",
            "day_extreme_pct": "FLOAT DEFAULT 0.15",
            "day_extreme_pull_pct": "FLOAT DEFAULT 0.15",
            "day_extreme_candles": "INTEGER DEFAULT 3",
            "vturn_move_pct": "FLOAT DEFAULT 0.02",
            "vturn_turn_pct": "FLOAT DEFAULT 0.015",
            "vturn_within": "INTEGER DEFAULT 6",
            "vturn_handoff": "BOOLEAN DEFAULT 0",
            "stop_handoff": "VARCHAR(4) DEFAULT 'OFF'",
            "stop_handoff_loss": "BOOLEAN DEFAULT 1",
            "handoff_now": "BOOLEAN DEFAULT 0",
            "auto_start": "BOOLEAN DEFAULT 0",
            "pivot_target": "VARCHAR(3) DEFAULT 'OFF'",
            "pressure_exit": "BOOLEAN DEFAULT 0",
            "pressure_exit_pct": "FLOAT DEFAULT 55",
            "pressure_over_counter": "BOOLEAN DEFAULT 0",
            "pressure_exit_any": "BOOLEAN DEFAULT 0",
            "pressure_exit_all": "BOOLEAN DEFAULT 0",
            "pressure_exit_flow": "FLOAT DEFAULT 0",
            "pressure_exit_flow_window": "INTEGER DEFAULT 3",
            "pressure_entry": "VARCHAR(8) DEFAULT 'OFF'",
            "pressure_entry_pct": "FLOAT DEFAULT 65",
            "pressure_flip": "BOOLEAN DEFAULT 0",
            "pressure_flip_pct": "FLOAT DEFAULT 65",
            "pressure_flip_flow": "FLOAT DEFAULT 0",
            "flow_exit": "BOOLEAN DEFAULT 0",
            "flow_exit_pct": "FLOAT DEFAULT 60",
            "flow_exit_window": "INTEGER DEFAULT 3",
            "flow_exit_loss": "BOOLEAN DEFAULT 0",
            "flow_exit_streak": "INTEGER DEFAULT 1",
            "flow_exit_book": "BOOLEAN DEFAULT 0",
            "flow_exit_mode": "VARCHAR(10) DEFAULT 'EXIT'",
            "og_entry_exec": "BOOLEAN DEFAULT 0",
            "og_entry_exec_pct": "FLOAT DEFAULT 60",
            "og_entry_wait": "BOOLEAN DEFAULT 0",
            "og_entry_wait_pct": "FLOAT DEFAULT 60",
            "og_entry_wait_missing_pass": "BOOLEAN DEFAULT 0",
            "og_exit_exec": "BOOLEAN DEFAULT 0",
            "og_exit_exec_pct": "FLOAT DEFAULT 45",
            "og_exit_wait": "BOOLEAN DEFAULT 0",
            "og_exit_wait_pct": "FLOAT DEFAULT 45",
            "flow_entry": "BOOLEAN DEFAULT 0",
            "flow_entry_pct": "FLOAT DEFAULT 55",
            "flow_entry_window": "INTEGER DEFAULT 3",
            "flow_trigger": "BOOLEAN DEFAULT 0",
            "flow_trigger_pct": "FLOAT DEFAULT 60",
            "flow_trigger_window": "INTEGER DEFAULT 3",
            "flow_trigger_book": "FLOAT DEFAULT 55",
            "stop_plan": "BOOLEAN DEFAULT 0",
            "plan_be_r": "FLOAT DEFAULT 1.5",
            "plan_trail_r": "FLOAT DEFAULT 2.0",
            "decel_exit": "BOOLEAN DEFAULT 0",
            "decel_lookback": "INTEGER DEFAULT 2",
            "decel_arm_atr": "FLOAT DEFAULT 0.1",
            "decel_drop_pct": "FLOAT DEFAULT 50",
            "decel_min_atr": "FLOAT DEFAULT 0.02",
            "decel_candles": "INTEGER DEFAULT 2",
            "decel_confirm": "VARCHAR(5) DEFAULT 'CLOSE'",
            "decel_pierce_atr": "FLOAT DEFAULT 0",
            "decel_peak_from": "VARCHAR(5) DEFAULT 'ENTRY'",
            "slow_sma_exit": "BOOLEAN DEFAULT 0",
            "recovery_hold": "BOOLEAN DEFAULT 0",
            "recovery_tolerance_pct": "FLOAT DEFAULT 0.15",
            "recovery_emergency_mult": "FLOAT DEFAULT 1.5",
            "recovery_atr_mult": "FLOAT DEFAULT 2.5",
            "recovery_max_candles": "INTEGER DEFAULT 6",
            "recovery_handoff": "BOOLEAN DEFAULT 1",
            "recovery_sma_target": "BOOLEAN DEFAULT 1",
            "open_lock": "BOOLEAN DEFAULT 0",
            "open_lock_start": "FLOAT DEFAULT 5000",
            "open_lock_keep": "FLOAT DEFAULT 70",
            "open_lock_start2": "FLOAT DEFAULT 0",
            "open_lock_keep2": "FLOAT DEFAULT 75",
            "group_loss": "BOOLEAN DEFAULT 0",
            "group_loss_symbols": "VARCHAR(1200) DEFAULT ''",
            "group_loss_rs": "FLOAT DEFAULT 0",
            "all_bots_target": "FLOAT DEFAULT 0",
            "all_bots_stop": "FLOAT DEFAULT 0",
            "all_bots_squareoff": "VARCHAR(5) DEFAULT ''",
            "all_bots_trail": "BOOLEAN DEFAULT 0",
            "all_bots_trail_start": "FLOAT DEFAULT 5000",
            "all_bots_trail_keep": "FLOAT DEFAULT 70",
            "all_bots_trail_start2": "FLOAT DEFAULT 10000",
            "all_bots_trail_keep2": "FLOAT DEFAULT 75",
            "all_bots_trail_from": "VARCHAR(5) DEFAULT ''",
            "all_bots_trail_strong_at": "VARCHAR(5) DEFAULT ''",
            "all_bots_trail_strong_rs": "FLOAT DEFAULT 0",
            "all_bots_trail_strong_keep": "FLOAT DEFAULT 50",
            "all_bots_unit": "VARCHAR(3) DEFAULT 'RS'",
            "all_bots_target_pct": "FLOAT DEFAULT 0",
            "all_bots_stop_pct": "FLOAT DEFAULT 0",
            "all_bots_trail_start_pct": "FLOAT DEFAULT 0",
            "all_bots_trail_start2_pct": "FLOAT DEFAULT 0",
            "all_bots_trail_mode": "VARCHAR(5) DEFAULT 'STEPS'",
            "all_bots_auto_loss": "BOOLEAN DEFAULT 1",
            "all_bots_tsl": "BOOLEAN DEFAULT 0",
            "all_bots_tsl_unit": "VARCHAR(3) DEFAULT 'RS'",
            "all_bots_tsl_sl": "FLOAT DEFAULT 5000",
            "all_bots_tsl_step": "FLOAT DEFAULT 1000",
            "all_bots_tsl_move": "FLOAT DEFAULT 1000",
            "pnl_alert_profit": "FLOAT DEFAULT 0",
            "pnl_alert_loss": "FLOAT DEFAULT 0",
            "pnl_alert_telegram": "BOOLEAN DEFAULT 1",
            "pnl_alert_call": "BOOLEAN DEFAULT 1",
            "pnl_alert_basis": "VARCHAR(5) DEFAULT 'GROSS'",
            "news_entry_bot": "INTEGER DEFAULT 0",
            "news_entry_impact": "VARCHAR(6) DEFAULT 'HIGH'",
            "news_entry_scope": "VARCHAR(5) DEFAULT 'FNO'",
            "news_entry_max_age_min": "INTEGER DEFAULT 15",
            "news_entry_max_day": "INTEGER DEFAULT 5",
            "breakout_handoff": "BOOLEAN DEFAULT 0",
            "breakout_atr_mult": "FLOAT DEFAULT 1.8",
            "breakout_gap_pct": "FLOAT DEFAULT 0.2",
            "breakout_volume_mult": "FLOAT DEFAULT 1.5",
            "breakout_rule": "VARCHAR(8) DEFAULT 'CANDLE'",
            "breakout_cut": "BOOLEAN DEFAULT 0",
            "breakout_trend_checks": "VARCHAR(160) DEFAULT ''",
            "breakout_trend_need": "INTEGER DEFAULT 6",
            "breakout_when": "VARCHAR(12) DEFAULT 'ANY'",
            "breakout_min_profit_pct": "FLOAT DEFAULT 0",
            "breakout_min_profit_rs": "FLOAT DEFAULT 0",
            "chop_losses": "INTEGER DEFAULT 0",
            "fade_unarm": "BOOLEAN DEFAULT 0",
            "fade_unarm_rule": "VARCHAR(8) DEFAULT 'PHASE'",
            "fade_unarm_min": "INTEGER DEFAULT 30",
            "tq_entry": "BOOLEAN DEFAULT 0",
            "tq_entry_score": "INTEGER DEFAULT 70",
            "tq_entry_phase": "BOOLEAN DEFAULT 1",
            "tq_only": "BOOLEAN DEFAULT 1",
            "tq_exit": "BOOLEAN DEFAULT 0",
            "tq_exit_score": "INTEGER DEFAULT 40",
            "tq_exit_phase": "BOOLEAN DEFAULT 1",
            "tq_all": "BOOLEAN DEFAULT 0",
            "tq_skip_doji": "BOOLEAN DEFAULT 0",
            "tq_doji_pct": "INTEGER DEFAULT 10",
            "stack_entry": "BOOLEAN DEFAULT 0",
            "stack_widen": "INTEGER DEFAULT 2",
            "stack_third": "INTEGER DEFAULT 50",
            "stack_min_gap": "FLOAT DEFAULT 0.05",
            "stack_only": "BOOLEAN DEFAULT 0",
            "stack_fresh": "BOOLEAN DEFAULT 0",
            "stack_fresh_candles": "INTEGER DEFAULT 6",
            "stack_pairs": "VARCHAR(8) DEFAULT 'BOTH'",
            "arm_entry": "BOOLEAN DEFAULT 0",
            "arm_entry_wait_min": "INTEGER DEFAULT 30",
            "setup_entry": "VARCHAR(80) DEFAULT ''",
            "setup_only": "BOOLEAN DEFAULT 0",
            "setup_side": "VARCHAR(8) DEFAULT 'BOTH'",
            "setup_trend": "BOOLEAN DEFAULT 1",
            "setup_vol_mult": "FLOAT DEFAULT 1.5",
            "setup_orb_minutes": "INTEGER DEFAULT 15",
            "setup_break_candles": "INTEGER DEFAULT 20",
            "setup_squeeze_candles": "INTEGER DEFAULT 30",
            "time_stop_candles": "INTEGER DEFAULT 0",
            "time_stop_atr": "FLOAT DEFAULT 0.5",
            "own_exit": "BOOLEAN DEFAULT 0",
            "own_exit_replace": "BOOLEAN DEFAULT 1",
            "own_exit_profile": "VARCHAR(600) DEFAULT ''",
            "use_stretch": "BOOLEAN DEFAULT 0",
            "stretch_line": "VARCHAR(8) DEFAULT 'FAST'",
            "stretch_max_atr": "FLOAT DEFAULT 1.5",
            "fail_exit": "BOOLEAN DEFAULT 0",
            "fail_level": "VARCHAR(8) DEFAULT 'SIGNAL'",
            "fail_candles": "INTEGER DEFAULT 3",
            "fail_buffer_atr": "FLOAT DEFAULT 0.0",
            "peak_guard": "BOOLEAN DEFAULT 0",
            "peak_min_atr": "FLOAT DEFAULT 1.5",
            "peak_climax_atr": "FLOAT DEFAULT 2.0",
            "peak_stretch_atr": "FLOAT DEFAULT 2.5",
            "peak_keep": "FLOAT DEFAULT 85.0",
            "loss_streak_max": "INTEGER DEFAULT 0",
            "loss_streak_pause_min": "INTEGER DEFAULT 30",
            "split_qty": "VARCHAR(8) DEFAULT 'OFF'",
            "split_qty_own": "INTEGER DEFAULT 0",
            "split_qty_days": "INTEGER DEFAULT 90",
            "qty_list": "TEXT DEFAULT ''",
            "use_or_volume": "BOOLEAN DEFAULT 0",
            "use_or_vwap": "BOOLEAN DEFAULT 0",
            "use_or_spread": "BOOLEAN DEFAULT 0",
            "use_or_break": "BOOLEAN DEFAULT 0",
            "or_volume_ratio": "FLOAT DEFAULT 2.0",
            "or_spread_pct": "FLOAT DEFAULT 0.1",
            "gap_entry_delay_min": "INTEGER DEFAULT 0",
            "gap_entry_window_min": "INTEGER DEFAULT 0",
            "entry_cutoff_time": "TEXT DEFAULT '15:00'",
            "stop_type": "TEXT DEFAULT 'ATR'",
            "gap_sl_mult": "FLOAT DEFAULT 1",
            "gap_tp_mult": "FLOAT DEFAULT 2",
            "gap_min_pct": "FLOAT DEFAULT 0.2",
            "tsl_sl_points": "FLOAT DEFAULT 20",
            "tsl_trail_points": "FLOAT DEFAULT 10",
            "tsl_target_points": "FLOAT DEFAULT 0",
            "tsl_mode": "VARCHAR DEFAULT 'POINTS'",
            "tsl_sl_pct": "FLOAT DEFAULT 1.0",
            "tsl_trail_pct": "FLOAT DEFAULT 0.5",
            "tsl_target_pct": "FLOAT DEFAULT 0.0",
            "tsl_sl_atr": "FLOAT DEFAULT 1.5",
            "tsl_trail_atr": "FLOAT DEFAULT 0.5",
            "tsl_target_atr": "FLOAT DEFAULT 3.0",
            "vwap_stop_atr": "FLOAT DEFAULT 0.5",
            "smart_pct": "FLOAT DEFAULT 85.0",
            "smart_days": "INTEGER DEFAULT 3",
            "smart_min_pct": "FLOAT DEFAULT 0.3",
            "smart_max_pct": "FLOAT DEFAULT 2.0",
            "smart_follow": "BOOLEAN DEFAULT 1",
            "smart_live": "BOOLEAN DEFAULT 1",
            "atr_target_mult": "FLOAT DEFAULT 0.0",
            "stock_settings": "TEXT DEFAULT '{}'",
            "trade_sources": "TEXT DEFAULT '{}'",
            "sma_medium": "INTEGER DEFAULT NULL",
            "review_on": "BOOLEAN DEFAULT 0",
            "review_gap_pct": "FLOAT DEFAULT 0.03",
            "review_cooldown_min": "INTEGER DEFAULT 15",
            "review_check_minutes": "VARCHAR DEFAULT '1'",
            "review_check_mode": "VARCHAR DEFAULT 'ALWAYS'",
            "review_default_answer": "VARCHAR DEFAULT 'PROMPT'",
            "review_conditions": "VARCHAR DEFAULT 'GAP'",
            "review_join": "VARCHAR DEFAULT 'OR'",
            "review_slope_candles": "INTEGER DEFAULT 3",
            "review_slope_flat": "FLOAT DEFAULT 0.01",
            "review_steep_pct": "FLOAT DEFAULT 0.03",
        }
        for column, decl in additions.items():
            if column not in names:
                conn.exec_driver_sql(f"ALTER TABLE bot_config ADD COLUMN {column} {decl}")
        if "max_trades_bumped" not in names:
            conn.exec_driver_sql("ALTER TABLE bot_config ADD COLUMN max_trades_bumped INTEGER DEFAULT 0")
        conn.exec_driver_sql(
            "UPDATE bot_config SET max_trades_per_day = 40, max_trades_bumped = 1 "
            "WHERE (max_trades_bumped IS NULL OR max_trades_bumped = 0) AND max_trades_per_day = 15"
        )
        conn.exec_driver_sql(
            "UPDATE bot_config SET max_trades_bumped = 1 "
            "WHERE max_trades_bumped IS NULL OR max_trades_bumped = 0"
        )


def _ensure_trade_log_columns(engine) -> None:
    with engine.begin() as conn:
        rows = conn.exec_driver_sql("PRAGMA table_info(trade_log)").fetchall()
        if not rows:
            return
        names = {row[1] for row in rows}
        if "stop_active" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN stop_active BOOLEAN DEFAULT 1")
        if "flipped" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN flipped BOOLEAN DEFAULT 0")
        if "entry_reason" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN entry_reason VARCHAR")
        if "stop_log" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN stop_log VARCHAR")
        if "entry_regime" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN entry_regime VARCHAR")
        if "entry_flow" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN entry_flow VARCHAR")
        if "exit_flow" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN exit_flow VARCHAR")
        if "recovery_loss" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN recovery_loss FLOAT")
        if "recovery_bar" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN recovery_bar INTEGER")
        if "bot" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN bot INTEGER DEFAULT 1")
        if "run_id" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN run_id INTEGER")
        if "strategy" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN strategy TEXT")
        if "max_high" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN max_high FLOAT")
        if "max_low" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN max_low FLOAT")
        if "book_seq" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN book_seq INTEGER")
        if "sl_order_id" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN sl_order_id VARCHAR")
        if "exit_part_qty" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN exit_part_qty INTEGER")
        if "exit_part_value" not in names:
            conn.exec_driver_sql("ALTER TABLE trade_log ADD COLUMN exit_part_value FLOAT")
        # Number older trades inside their own book (mode, and run for replays).
        conn.exec_driver_sql(
            "UPDATE trade_log SET book_seq = ("
            " SELECT COUNT(*) FROM trade_log t2"
            " WHERE t2.mode = trade_log.mode AND IFNULL(t2.run_id, -1) = IFNULL(trade_log.run_id, -1)"
            " AND t2.id <= trade_log.id"
            ") WHERE book_seq IS NULL"
        )


def _ensure_wallet_columns(engine) -> None:
    with engine.begin() as conn:
        rows = conn.exec_driver_sql("PRAGMA table_info(paper_wallet)").fetchall()
        if not rows:
            return
        names = {row[1] for row in rows}
        if "locked" not in names:
            conn.exec_driver_sql("ALTER TABLE paper_wallet ADD COLUMN locked BOOLEAN DEFAULT 0")
        if "auto_qty" not in names:
            conn.exec_driver_sql("ALTER TABLE paper_wallet ADD COLUMN auto_qty BOOLEAN DEFAULT 0")
        if "fit_qty" not in names:
            conn.exec_driver_sql("ALTER TABLE paper_wallet ADD COLUMN fit_qty BOOLEAN DEFAULT 1")
        if "auto_qty_pct" not in names:
            conn.exec_driver_sql("ALTER TABLE paper_wallet ADD COLUMN auto_qty_pct FLOAT DEFAULT 10.0")


def init_db() -> BotConfig:
    """Create tables and seed a single BotConfig row from settings."""
    engine = get_engine()
    Base.metadata.create_all(engine)
    _ensure_bot_config_columns(engine)
    _ensure_trade_log_columns(engine)
    _ensure_wallet_columns(engine)
    SessionLocal = session_factory()
    settings = get_settings()
    with SessionLocal() as db:
        row = db.get(BotConfig, 1)
        if row is None:
            mode = (settings.trading_mode or "PAPER").upper()
            if mode not in ("PAPER", "LIVE"):
                mode = "PAPER"
            # Never seed LIVE just because the env var says so — boot PAPER.
            # LIVE is an explicit runtime confirmation.
            row = BotConfig(
                id=1,
                symbol=(settings.default_symbol or "KIRLOSFER").upper(),
                trade_symbols=(settings.default_symbol or "KIRLOSFER").upper(),
                exchange="NSE",
                qty=int(settings.default_qty or 1000),
                sma_fast=9,
                sma_slow=21,
                atr_period=14,
                atr_multiplier=1.5,
                use_adx_filter=False,
                adx_threshold=20.0,
                max_daily_loss=5000.0,
                max_trades_per_day=40,
                max_trades_bumped=1,
                square_off_time="15:15",
                entry_cutoff_time="15:00",
                trading_mode="PAPER",
            )
            db.add(row)
            db.commit()
            db.refresh(row)
        elif (row.trading_mode or "").upper() == "LIVE" and not settings.groww_access_token:
            # A restart must not resume live routing without a token.
            row.trading_mode = "PAPER"
            db.commit()
            db.refresh(row)
        return row
