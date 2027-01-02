/** Client for the SMA + ATR terminal.

Locally that is `uvicorn main:app --port 8001`. On the deployed site the same
routes are mounted at `/sma` on this host, so the browser must not call
127.0.0.1.
*/

import type { PriceBasis } from "@/lib/priceBasis";
import type { CandleNote } from "@/lib/candleNotes";
import { runOnBasis, tradeBeforeCharges } from "./pnlBasis";
import { onSignedOut } from "./session";
import type { TrendRead } from "./trendReads";
import type { OneWayLive, OneWayPast } from "./api";

function resolveSmaApi(): string {
  const fromEnv = process.env.NEXT_PUBLIC_SMA_API_URL;
  if (fromEnv) return fromEnv.replace(/\/$/, "");
  if (typeof window !== "undefined") {
    const host = window.location.hostname;
    if (host !== "localhost" && host !== "127.0.0.1") {
      return `${window.location.origin}/sma`;
    }
  }
  return "http://127.0.0.1:8001";
}

export const SMA_API = resolveSmaApi();

export type StopType = "ATR" | "SMA_GAP" | "TSL" | "SUPERTREND" | "VWAP" | "SMART";

export type SmaConfig = {
  /** This bot's name, e.g. "Scalper". */
  bot_name?: string | null;
  /** "SMA" (cross, default), "PATTERN" (candle-pattern entries closed at the candle's end),
   * "COLOUR" (ride the candle colour: green buys, red sells, reverse on the other colour) or
   * "NTH_CANDLE" (the day's Nth candle colour, once a day: green buys, red sells, then the stop /
   * target / exits run the trade; backend nth_candle.py). */
  entry_mode?: EntryMode;
  /** Second candle entries: which candle of the day (1-6), its size in minutes (the bot's own candle in
   * that mode), the smallest body in % of the close that orders (0 = any), the least volume vs usual (0 = off). */
  nth_candle_no?: number;
  nth_candle_minutes?: NthCandleMinutes;
  nth_min_body_pct?: number;
  nth_min_rvol?: number;
  /** Second candle entry: which way (that candle / most of candles 1..N / that candle when most agree). */
  nth_side_rule?: "NTH" | "MAJORITY" | "AGREE";
  nth_majority_by?: "COUNT" | "SIZE";
  /** What makes a candle up / down: COLOUR green / red, CLOSES close vs the previous close, BOTH. */
  nth_dir_rule?: CandleDirRule;
  /** Colours on smaller candles (backend small_colour.py). */
  sc_minutes?: string;
  sc_count?: number;
  sc_join?: "ALL" | "ANY" | "AT_LEAST";
  sc_need?: number;
  sc_entry?: boolean;
  sc_confirm?: boolean;
  /** Second candle entry: enter at once without the entry checks. */
  nth_skip_checks?: boolean;
  /** Pattern / colour candle size in minutes. */
  pattern_tf?: 1 | 3 | 5 | 10 | 15 | 30 | 60;
  /** Candle colour: candles of one colour in a row needed to enter or turn (1-5). */
  colour_count?: number;
  /** Candle colour: smallest body in % of the price that counts as a colour (0 = any). */
  colour_min_body?: number;
  /** Smallest body set in % of price (per candle size) or in ATRs of the colour candles. */
  colour_body_unit?: "PCT" | "ATR";
  /** Smallest body % per colour candle size, e.g. "5:0.05,15:0.15"; other sizes use colour_min_body. */
  colour_body_by_tf?: string;
  /** Each candle of the colour run's own smallest body, oldest first, in colour_body_unit ("0.1,0.5"; "" = off). */
  colour_body_seq?: string;
  /** Inside candles agree (candle_patterns.inside_colour): size in minutes, 0 = off. */
  colour_inside_minutes?: 0 | 1 | 2 | 3 | 5 | 10;
  /** Smallest body (% of price) for a colour candle whose inside candles all agree; 0 = any. */
  colour_inside_body?: number;
  /** A separate rule for closing a colour trade (backend colour_exit.py): on, candles in a row, smallest body %, inside candles. */
  colour_exit_on?: boolean;
  colour_exit_count?: number;
  colour_exit_body?: number;
  colour_exit_inside?: boolean;
  /** Force order follows the last closed colour candle instead of the SMAs (backend colour_force.py). */
  colour_force?: boolean;
  /** Colour entries wait for a pullback inside the confirming candle (backend colour_pull.py). */
  colour_pull?: "OFF" | "HALF" | "LOW" | "SMA9";
  /** Colour candles to wait for the pullback (1-3). */
  colour_pull_candles?: number;
  /** No pullback within the wait: buy / sell at the market. */
  colour_pull_market?: boolean;
  /** Smallest body in ATRs of the colour candles (0 = any), with colour_body_unit ATR. */
  colour_body_atr?: number;
  /** Candle interval in minutes the SMA strategy trades on (built from the 1-minute tape). */
  candle_minutes?: CandleMinutes;
  /** Mixed candles: the SMA cross exit read on candles of this size (0 = the entry candle). */
  exit_candle_minutes?: number;
  /** Watch smaller candles while in a trade (small_candles.py): CSV of sizes ("1,3,5"; "" = off) and its rules. */
  small_exit_minutes?: string;
  small_exit_cross?: boolean;
  small_exit_slope?: boolean;
  small_exit_counter?: number;
  small_exit_loss_pct?: number;
  small_exit_agree?: number;
  /** ALWAYS, or TROUBLE = look only while in a loss or giving back profit. */
  small_exit_when?: "ALWAYS" | "TROUBLE";
  small_exit_giveback?: number;
  small_exit_upper?: string;
  small_exit_upper_must?: boolean;
  /** Patterns only with the SMA trend. */
  pattern_trend?: boolean;
  pattern_set?: "STRONG" | "ALL";
  /** Skip candles whose usual range is under this many times the round-trip charges (0 = off). */
  pattern_min_edge?: number;
  symbol: string;
  trade_symbols?: string[];
  /** Where each armed stock came from, keyed by symbol (information only). */
  trade_sources?: Record<string, string>;
  exchange: string;
  qty: number;
  sma_fast: number;
  /** Optional third SMA between fast and slow. null / undefined = standard two-SMA mode. */
  sma_medium?: number | null;
  sma_slow: number;
  atr_period: number;
  atr_multiplier: number;
  use_adx_filter: boolean;
  use_stop?: boolean;
  /**
   * ATR = fixed stop at atr_multiplier × ATR. SMA_GAP = moving stop and target (PAPER only).
   * TSL = trailing stop in ₹ steps, like Groww (PAPER and LIVE).
   */
  stop_type?: StopType;
  /** TSL: stop ₹ from entry, trail step ₹, target ₹ (0 = none). */
  tsl_sl_points?: number;
  tsl_trail_points?: number;
  tsl_target_points?: number;
  /** Units for the TSL settings: POINTS (₹) or PERCENT (of entry price). Defaults to POINTS. */
  tsl_mode?: "POINTS" | "PERCENT" | "ATR";
  tsl_sl_pct?: number;
  tsl_trail_pct?: number;
  tsl_target_pct?: number;
  /** ATR multiples, read when tsl_mode is "ATR": the stop / trail / target sized from the stock's own ATR at entry. */
  tsl_sl_atr?: number;
  tsl_trail_atr?: number;
  tsl_target_atr?: number;
  /** VWAP + ATR buffer stop (stop_type "VWAP"): stop = VWAP ∓ this × ATR, tighter only each candle. */
  vwap_stop_atr?: number;
  /** Smart stop (stop_type "SMART", smart_stop.py): advanced numbers; the defaults are meant to be left alone. */
  smart_pct?: number;
  smart_days?: number;
  smart_min_pct?: number;
  smart_max_pct?: number;
  smart_follow?: boolean;
  /** Smart stop: work each held stock's room out again after every closed candle of the trade. */
  smart_live?: boolean;
  /** ATR target: target = entry ± this × ATR with an ATR / Supertrend / VWAP stop (0 = off). */
  atr_target_mult?: number;
  gap_sl_mult?: number;
  gap_tp_mult?: number;
  gap_min_pct?: number;
  adx_threshold: number;
  use_vwap?: boolean;
  use_volume?: boolean;
  volume_min_ratio?: number;
  use_density?: boolean;
  density_min_pct?: number;
  use_rsi?: boolean;
  rsi_long_min?: number;
  rsi_long_max?: number;
  rsi_short_min?: number;
  rsi_short_max?: number;
  /** Bollinger entry filter: skip a stretched cross or a squeeze. */
  use_bollinger?: boolean;
  bb_period?: number;
  bb_std?: number;
  /** Bands narrower than this % of price count as a squeeze. 0 = check off. */
  bb_min_width_pct?: number;
  /** Bollinger exit: band target, middle-band fade, both, or off. */
  bb_exit?: BbExit;
  /** SMA gap range entry filter, signed % ((SMA9 − SMA21) / SMA21 × 100); each side ticked separately. */
  use_gap_long?: boolean;
  gap_long_min?: number;
  gap_long_max?: number;
  use_gap_short?: boolean;
  gap_short_min?: number;
  gap_short_max?: number;
  /** Candle direction filter: the last N closed candles move the trade's way. */
  use_candle_dir?: boolean;
  candle_dir_count?: number;
  /** CLOSES: each close beyond the last; COLOUR: green for a buy, red for a sell; BOTH. */
  candle_dir_rule?: "CLOSES" | "COLOUR" | "BOTH";
  /** SMA gap mode: enter on a widening gap, exit when it fades (gap_mode.py). */
  use_gap_mode?: boolean;
  gap_entry_long?: number;
  gap_exit_long?: number;
  gap_entry_short?: number;
  gap_exit_short?: number;
  gap_giveback_pct?: number;
  /** Fade exit only on a close beyond the slow SMA (rides out a pullback). */
  gap_fade_confirm_sma?: boolean;
  /** Fade exit only after the gap narrowed this many candles in a row (0 = off). */
  gap_fade_min_candles?: number;
  /** Judge the fade on the live price about once a second, not only on closed candles. */
  gap_fade_intrabar?: boolean;
  /** Judge the fade on each closed 1-minute candle inside a longer bot candle (replays too). */
  gap_fade_minute?: boolean;
  /** SMA cross exit (on unless false): an opposite cross closes the trade. Off: other exits or square-off. */
  cross_exit?: boolean;
  /** Late entry: minutes a filter-refused cross stays armed (0 = off). */
  late_entry_min?: number;
  /** Join the morning trend once a day, join_after_min minutes after 09:15. */
  join_trend?: boolean;
  /** Always in a trade (always_in.py): a flat armed stock is entered at once on the SMAs' side, again after every exit. */
  always_in?: boolean;
  /** With always_in: after a losing trade the next entry goes the opposite way. */
  always_in_reverse?: boolean;
  join_after_min?: number;
  /** Counter candles: close after N closed candles against the trade (0 = off). */
  counter_exit_count?: number;
  /** Enter early when N candles run against the side the SMAs are on (once per SMA run). */
  counter_entry?: boolean;
  counter_rule?: "CLOSES" | "COLOUR" | "BOTH";
  /** The last counter candle must close past the fast SMA (on unless false). */
  counter_need_fast?: boolean;
  /** Exit only: each counter candle's body |close − open| must be at least this × its ATR (0 = any size). */
  counter_min_body?: number;
  /** After a counter-candle exit, re-enter when a later candle breaks the exit candle the trade's way. */
  counter_reenter?: boolean;
  /** Most re-entries per SMA run (1-10, default 3). */
  counter_reenter_max?: number;
  /** EMA cross check: entry only on the fast/slow EMA side; exit on an EMA cross against the trade. */
  use_ema?: boolean;
  ema_exit?: boolean;
  ema_fast?: number;
  ema_slow?: number;
  /** MACD check (macd.py): entry only on the MACD / signal side; exit on a MACD cross against the trade. */
  use_macd?: boolean;
  macd_exit?: boolean;
  macd_fast?: number;
  macd_slow?: number;
  macd_signal?: number;
  /** MACD histogram (macd.py): entry only while it grows the trade's way N candles; exit once it moves against N candles. */
  use_macd_grow?: boolean;
  macd_grow_candles?: number;
  macd_shrink_exit?: boolean;
  macd_shrink_candles?: number;
  /** Candle patterns as an entry check and an exit (pattern_check.py); pc_minutes 0 = the bot's exit candle. */
  pc_entry?: boolean;
  pc_exit?: boolean;
  pc_minutes?: number;
  pc_set?: "STRONG" | "ALL";
  pc_within?: number;
  /** Three-line mode: close on the fast / medium SMA cross against the trade (triple_exit.py). */
  triple_exit?: boolean;
  /** Cumulative delta (cum_delta.py): entry only while it moves the trade's way; exit on a price / delta divergence. */
  use_cvd?: boolean;
  cvd_lookback?: number;
  cvd_div_exit?: boolean;
  cvd_div_lookback?: number;
  /** Groww's chart indicators as entry checks and exits (indicator_lib.py): CSVs of its keys, "" = off. */
  ind_entry?: string;
  ind_exit?: string;
  /** Reverse instead of only closing (reverse_exit.py): CSV of VTURN / TURN / CANDLES / SMALL, "" = off. */
  reverse_on_exit?: string;
  reverse_colour_exit?: boolean;
  /** Reversed trades' own entry checks / exits / stop (backend reverse_exit.FIELDS); {} = the bot's own. */
  reverse_settings?: Record<string, string | number | boolean>;
  /** How exits combine (backend exit_join.py): OR = any one closes; AND = the ticked group must agree. */
  exit_join?: "OR" | "AND";
  exit_group?: string;
  exit_need?: number | string;
  exit_within?: number | string;
  /** Heikin Ashi colours (heikin_ashi.py): the candle-colour rules read Heikin Ashi candles. */
  ha_colours?: boolean;
  /** Which rules read them: entries and exits (BOTH), entries only or exits only. */
  ha_scope?: "BOTH" | "ENTRY" | "EXIT";
  /** Supertrend: entry only on its side; exit when it flips against the trade. */
  use_supertrend?: boolean;
  /** Price level check (level_check.py): enter only beyond a Bollinger band or a pivot level. */
  use_level?: boolean;
  /** Fresh trend entry check (fresh_entry.py): a new cross, beyond VWAP, the gap widening, volume fresh_rvol x usual. */
  use_fresh?: boolean;
  fresh_rvol?: number;
  /** Skip sideways candles (sideways_check.py): no entry while the last N closed candles went nowhere. */
  use_sideways?: boolean;
  sideways_candles?: number;
  sideways_eff?: number;
  sideways_atr?: number;
  /** Room and reward check (room_check.py): room to the nearest level in the trade's way and reward : risk. */
  use_room?: boolean;
  room_min_atr?: number;
  room_min_rr?: number;
  room_levels?: string;
  room_swing_candles?: number;
  room_wait_min?: number;
  /** Fibonacci (fibonacci.py): pullback-zone entry check, wait-for-pullback order and extension target. */
  use_fib?: boolean;
  fib_zone_from?: number;
  fib_zone_to?: number;
  fib_lookback?: number;
  fib_min_swing_pct?: number;
  fib_pull?: boolean;
  fib_pull_level?: number;
  fib_pull_candles?: number;
  fib_target?: boolean;
  fib_target_ext?: number;
  level_line?: "BB_MIDDLE" | "BB_UPPER" | "PIVOT_P" | "PIVOT_R1" | "CPR" | "PREV_DAY";
  /** Nifty direction check (index_check.py): entries only while Nifty goes the trade's way. */
  use_index?: boolean;
  index_rule?: "SMA" | "DAY" | "BOTH";
  /** 52-week high check (high52.py): a buy only on a close at the 52-week high (a sell at the low), from Groww daily candles. */
  use_high52?: boolean;
  high52_side?: "LONG" | "SHORT" | "BOTH";
  /** 0 = the close must reach the level; N = within N % of it counts. */
  high52_pct?: number;
  st_exit?: boolean;
  st_period?: number;
  st_mult?: number;
  /** Tall-candle pullback: after a tall signal candle, wait for the price to come back before entering. */
  tall_pullback?: boolean;
  tall_atr_mult?: number;
  tall_expiry_candles?: number;
  extreme_entry?: boolean;
  extreme_anchor?: "CANDLE_EXTREME" | "SMA_9";
  extreme_invalid_pct?: number;
  extreme_expiry_candles?: number;
  extreme_cancel_on_cross?: boolean;
  /** Entry-candle check: the order waits until its own candle is past its open the trade's way (entry_candle.py). */
  entry_candle_confirm?: boolean;
  /** Live SMA re-check at execution (live_sma.py): SMA 9 vs 21 on the live price when the order goes / while it waits. */
  live_sma_check?: boolean;
  live_sma_min_gap?: number;
  /** Day high / low target (day_target.py): today's (before the entry) or yesterday's high / low, whichever first. */
  day_target?: boolean;
  day_target_min_pct?: number;
  day_target_early_pct?: number;
  day_target_skip_min?: number;
  /** Profit safety net on every trade (target_net.py). */
  target_net?: boolean;
  target_net_keep?: number;
  target_net_keep2?: number;
  target_net_at2?: number;
  /** Where the profit safety net starts on any trade ("TARGET" from older saves reads as PCT). */
  target_net_start?: "TARGET" | "PCT" | "RS" | "ATR";
  target_net_start_pct?: number;
  target_net_start_rs?: number;
  target_net_start_atr?: number;
  /** Loss limit per trade in ₹ before charges (trade_loss.py); 0 = off. */
  trade_loss_rs?: number;
  /** Per-stock day net / day loss (stock_day_net.py): the stock closes and stops for the day. */
  stock_day_net?: boolean;
  stock_day_net_start?: number;
  stock_day_net_keep?: number;
  stock_day_net_start2?: number;
  stock_day_net_keep2?: number;
  stock_day_loss?: number;
  entry_candle_pct?: number;
  entry_candle_max?: number;
  handoff_candle?: "OFF" | "WAIT" | "FOLLOW" | string;
  /** Day high/low guard: a buy near today's high (a sell near its low) waits for a pullback (day_extreme.py). */
  day_extreme_guard?: boolean;
  day_extreme_pct?: number;
  day_extreme_pull_pct?: number;
  day_extreme_candles?: number;
  slope_exit?: boolean;
  slope_lookback?: number;
  /** Slope candle in minutes (slope_exit.py); 0 = the bot's own candle. */
  slope_minutes?: number;
  slope_bend_pct?: number;
  slope_turn?: boolean;
  slope_turn_pct?: number;
  /** SMA 9 V-turn exit: a steep slope with the trade, then a steep one against it within N candles. */
  vturn_exit?: boolean;
  /** SMA 9 turn (turn_entry.py): a Telegram, and / or an order at once, on the candle the fast SMA makes a V. */
  turn_alert?: boolean;
  turn_entry?: boolean;
  /** Also count a rounded U turn: a run of N candles one way, then the slope at least uturn_min_pct the other way. */
  uturn_on?: boolean;
  /** Turn entry: only turns toward the 9/21 cross open trades; a turn closes a trade on a candle of the other colour only. */
  turn_toward_cross?: boolean;
  turn_exit_candle?: boolean;
  /** A trade opened by an SMA 9 turn closes on the first candle of the other colour. */
  turn_colour_exit?: boolean;
  /** Turn entry gap range: a turn opens a trade only while the signed SMA 9/21 gap % is inside its side's range. */
  turn_gap_on?: boolean;
  turn_gap_long_min?: number;
  turn_gap_long_max?: number;
  turn_gap_short_min?: number;
  turn_gap_short_max?: number;
  uturn_run?: number;
  uturn_min_pct?: number;
  vturn_move_pct?: number;
  vturn_turn_pct?: number;
  vturn_within?: number;
  /** After a V-turn exit at a loss, move the stock to Bot 2 (flipped, gap mode). */
  vturn_handoff?: boolean;
  /** After a stop-loss exit, move the stock: back to the bot it came from, Bot 2 or Bot 3 (stop_handoff.py). */
  stop_handoff?: "OFF" | "BACK" | "BOT2" | "BOT3";
  /** ... only when that stop closed at a loss. */
  stop_handoff_loss?: boolean;
  /** After a hand-off to Bot 2, Bot 2 orders at once the opposite way of the closed trade (no filters). */
  handoff_now?: boolean;
  /** Press Start by itself while STOPPED in PAPER and NSE is open (auto_start.py). Bots 1-4 only. */
  auto_start?: boolean;
  /** Book the profit at a daily pivot level: R1 (S1 for a short; R2 / S2 when the entry is already past it) or R2. */
  pivot_target?: "OFF" | "R1" | "R2";
  pressure_exit?: boolean;
  pressure_exit_pct?: number;
  /** The buyers / sellers reading holds the counter-candle exit while the trade's side stays above the %. */
  pressure_over_counter?: boolean;
  pressure_exit_any?: boolean;
  pressure_exit_all?: boolean;
  /** The fade exit also needs the other side's executed volume at least this % (0 = not checked). */
  pressure_exit_flow?: number;
  /** Its window in minutes (1-60), 0 = the exit candle just closed. */
  pressure_exit_flow_window?: number;
  /** Most active stocks: OFF | CHECK (entries need their side still >= pressure_entry_pct) | AT_ARM (also enter at once). */
  pressure_entry?: "OFF" | "CHECK" | "AT_ARM";
  pressure_entry_pct?: number;
  /** Candle-colour mode, Most active stocks: the other side at pressure_flip_pct % or more overrules the colour. */
  pressure_flip?: boolean;
  pressure_flip_pct?: number;
  /** ... and the other side's % of the colour candle's executed volume (estimated); 0 = not checked. */
  pressure_flip_flow?: number;
  /** Executed volume exit (flow_exit.py): the other side's % of the shares traded over the window closes the trade. */
  flow_exit?: boolean;
  flow_exit_pct?: number;
  /** Minutes (1, 2, 3, 5, 10, 15), or 0 = the exit candle just closed. */
  /** 0 = the exit candle; else the last N closed minutes (1-60). */
  flow_exit_window?: number;
  flow_exit_loss?: boolean;
  flow_exit_streak?: number;
  flow_exit_book?: boolean;
  /** EXIT = close the trade itself; CONFIRM = only let the other signal exits close when it agrees. */
  flow_exit_mode?: "EXIT" | "CONFIRM";
  /** Simple order-flow check (order_gate.py): executed / waiting tick boxes for the entry and the exit, typed %. */
  og_entry_exec?: boolean;
  og_entry_exec_pct?: number;
  og_entry_wait?: boolean;
  og_entry_wait_pct?: number;
  og_entry_wait_missing_pass?: boolean;
  og_exit_exec?: boolean;
  og_exit_exec_pct?: number;
  og_exit_wait?: boolean;
  og_exit_wait_pct?: number;
  /** Executed volume entry check (flow_exit.py): the order's own side's % of the shares traded over the window. */
  /** Executed volume starts the trade; the waiting orders are the check (flow_exit.trigger_*). */
  flow_trigger?: boolean;
  flow_trigger_pct?: number;
  flow_trigger_window?: number;
  /** The order's side's % of the waiting orders it needs, 0 = not checked. */
  flow_trigger_book?: number;
  flow_entry?: boolean;
  flow_entry_pct?: number;
  /** Minutes 1-15, or 0 = one exit candle's length. */
  flow_entry_window?: number;
  /** Staged stop plan (stop_plan.py): breakeven at +plan_be_r R, Supertrend trail from +plan_trail_r R. */
  stop_plan?: boolean;
  /** SMA 9 deceleration guard (decel_guard.py): slope in ATR per candle. */
  decel_exit?: boolean;
  decel_lookback?: number;
  decel_arm_atr?: number;
  decel_drop_pct?: number;
  decel_min_atr?: number;
  decel_candles?: number;
  decel_confirm?: "OFF" | "CLOSE";
  decel_pierce_atr?: number;
  /** Where the peak slope is counted from: the entry (default) or the start of the current run. */
  decel_peak_from?: "ENTRY" | "RUN";
  plan_be_r?: number;
  plan_trail_r?: number;
  /** Structural exit, recovery hold and the Bot 2 handoff (recovery.py). */
  slow_sma_exit?: boolean;
  recovery_hold?: boolean;
  recovery_tolerance_pct?: number;
  recovery_emergency_mult?: number;
  recovery_atr_mult?: number;
  recovery_max_candles?: number;
  recovery_handoff?: boolean;
  recovery_sma_target?: boolean;
  open_lock?: boolean;
  open_lock_start?: number;
  open_lock_keep?: number;
  open_lock_start2?: number;
  open_lock_keep2?: number;
  /** Day loss for a group of stocks, the bot's own (group_loss.py). */
  group_loss?: boolean;
  group_loss_symbols?: string;
  group_loss_rs?: number;
  /** Trend breakout: cut the trade and hand the stock back to Bot 3 (breakout.py). */
  breakout_handoff?: boolean;
  breakout_atr_mult?: number;
  breakout_gap_pct?: number;
  breakout_volume_mult?: number;
  /** CANDLE: one tall candle; STRONG: the 7-check strong trend (breakout.py). */
  breakout_rule?: "CANDLE" | "STRONG";
  /** Close an open trade against the breakout at once; off = it runs to its own exits, then the stock moves. */
  breakout_cut?: boolean;
  breakout_when?: "ANY" | "IN_PROFIT" | string;
  breakout_min_profit_pct?: number;
  breakout_min_profit_rs?: number;
  chop_losses?: number;
  /** Un-arm a stock once its trend fades (fade_unarm.py): on/off, PHASE / SCORE / EITHER, minutes in a row. */
  fade_unarm?: boolean;
  fade_unarm_rule?: "PHASE" | "SCORE" | "EITHER" | string;
  fade_unarm_min?: number;
  /** Trade on the trend reading (trend_trade.py): enter on the trend score / phase, close when it fades; which stocks. */
  tq_entry?: boolean;
  tq_entry_score?: number;
  tq_entry_phase?: boolean;
  tq_skip_doji?: boolean;
  tq_doji_pct?: number;
  /** Technical setups as entries (setups.py): a CSV of ORB / VWAP_PULL / SQUEEZE / BREAKOUT / INSIDE, "" = off. */
  setup_entry?: string;
  setup_only?: boolean;
  setup_side?: string;
  setup_trend?: boolean;
  setup_vol_mult?: number;
  setup_orb_minutes?: number;
  setup_break_candles?: number;
  setup_squeeze_candles?: number;
  /** Loss guards (loss_guard.py): the time stop and the pause after losing trades in a row (the bot's own). */
  time_stop_candles?: number;
  /** Each stock's own learned exit (backend own_exit.py): the switch, whether it replaces the counter-candle and SMA 9 turn exits, and the stock's learned levels (a JSON string, "" = none). */
  own_exit?: boolean;
  own_exit_replace?: boolean;
  own_exit_profile?: string;
  time_stop_atr?: number;
  use_stretch?: boolean;
  stretch_line?: "FAST" | "SLOW";
  stretch_max_atr?: number;
  fail_exit?: boolean;
  fail_level?: "SIGNAL" | "MEDIUM";
  fail_candles?: number;
  fail_buffer_atr?: number;
  peak_guard?: boolean;
  peak_min_atr?: number;
  peak_climax_atr?: number;
  peak_stretch_atr?: number;
  peak_keep?: number;
  loss_streak_max?: number;
  loss_streak_pause_min?: number;
  /** Special quantity for stocks that had a split or bonus (split_qty.py); the bot's own. */
  split_qty?: "OFF" | "TIMES" | "OWN";
  split_qty_own?: number;
  split_qty_days?: number;
  /** Three SMAs stacked with widening gaps as an entry (stack_entry.py). */
  stack_entry?: boolean;
  stack_widen?: number;
  stack_third?: number;
  stack_min_gap?: number;
  stack_only?: boolean;
  /** Only a fresh line-up: the lines stacked no more than stack_fresh_candles candles ago. */
  stack_fresh?: boolean;
  stack_fresh_candles?: number;
  /** Which gaps the three-SMA entry reads: BOTH (default) or FAST (fast / middle only). */
  stack_pairs?: "BOTH" | "FAST";
  /** Enter when the Trend quality auto-arm arms a stock (arm_entry.py), asked for arm_entry_wait_min minutes. */
  arm_entry?: boolean;
  arm_entry_wait_min?: number;
  tq_only?: boolean;
  tq_exit?: boolean;
  tq_exit_score?: number;
  tq_exit_phase?: boolean;
  tq_all?: boolean;
  /** The strong-trend rule's checks ("stack:must,vwap:use,run:off,…") and how many must pass (1-7). */
  breakout_trend_checks?: string;
  breakout_trend_need?: number;
  /** Opening range (09:15–09:30), each check its own tick box; all ticked must agree. */
  use_or_volume?: boolean;
  use_or_vwap?: boolean;
  use_or_spread?: boolean;
  use_or_break?: boolean;
  or_volume_ratio?: number;
  or_spread_pct?: number;
  /** 1-minute human review (off by default): ask EXIT or WAIT when an open trade's SMA gap narrows into this band. */
  review_on?: boolean;
  /** One or more check candle sizes (minutes). The smart review reads each in turn. */
  review_check_minutes?: number[] | number;
  review_check_mode?: "ALWAYS" | "ONLY_IF_AGAINST" | "ONLY_IF_NOT_WITH";
  review_default_answer?: "PROMPT" | "EXIT" | "REVERSE" | "CONTINUE";
  /** What counts as uncertain: CSV of GAP (gap narrowing in the band), SLOPE (fast SMA flattened), STEEP (fast SMA running against). */
  review_conditions?: string;
  /** OR: any ticked condition raises the review; AND: all of them. */
  review_join?: "OR" | "AND";
  /** Closed candles the fast SMA's slope is read over. */
  review_slope_candles?: number;
  /** SLOPE fires when the slope with the trade is at or under this (% per candle). */
  review_slope_flat?: number;
  /** STEEP fires when the slope against the trade is at least this (% per candle). */
  review_steep_pct?: number;
  /** The band, in % of the slow SMA, on the bot's own candle. */
  review_gap_pct?: number;
  /** No second review on the same trade within this many minutes. */
  review_cooldown_min?: number;
  /** Flip strategy: a buy signal sells, a sell signal buys. */
  flip_orders?: boolean;
  gap_entry_delay_min?: number;
  gap_entry_window_min?: number;
  max_daily_loss: number;
  max_trades_per_day: number;
  /** Entries one stock may take per day on this bot (0 = no cap); also a per-stock override. */
  max_trades_per_stock?: number;
  /** Candles a stock waits after any exit before its next entry (0 = off; colour / pattern candles in those modes). */
  reentry_wait_candles?: number;
  square_off_time: string;
  /** HH:MM. No new entries from this time. */
  entry_cutoff_time?: string;
  /** RESEARCH on the research desk (paper only, its own book). */
  trading_mode: "PAPER" | "LIVE" | "RESEARCH";
  /** Each stock's own strategy settings over the shared ones: {TCS: {qty: 50}}. */
  stock_settings?: Record<string, Partial<SmaConfig>>;
  /** Stocks whose own quantity was typed in the quantity list (backend stock_qty.py). */
  qty_list?: string[];
  /** The fields a stock may set for itself. */
  stock_fields?: string[];
};

/** One stock's settings as the bot uses them, plus the ones it sets itself. */
export type StockConfig = SmaConfig & { own: Partial<SmaConfig> };

export type ChargeBreakdown = {
  brokerage: number;
  stt: number;
  exchange_charge: number;
  sebi_fee: number;
  stamp_duty: number;
  gst: number;
  total_charges?: number;
};

/** Candle sizes the Scalp scans read: the bots' own plus 30 minutes and 1 hour (cross_scan.SCAN_MINUTES). */
export type CrossScanMinutes = 1 | 2 | 3 | 5 | 10 | 15 | 30 | 60;

/** One stock whose SMA fast / slow are about to cross (or just did) on the scan's candle. */
export type CrossScanRow = {
  symbol: string;
  state: "APPROACHING" | "CROSSED";
  /** BULLISH: the fast SMA is (or will be) above the slow one. */
  side: "BULLISH" | "BEARISH";
  ltp: number | null;
  sma_fast: number;
  sma_slow: number;
  /** (fast − slow) / slow × 100 on the last closed candle. */
  gap_pct: number;
  /** Gap change per candle. */
  slope_pct: number;
  candles_to_cross: number | null;
  minutes_to_cross: number | null;
  /** CROSSED only: 0 = on the last closed candle. */
  crossed_candles_ago: number | null;
  candle_ts: number;
  /** Shares traded today so far (Groww's running total at the last 1-minute candle); null when not reported. */
  volume?: number | null;
  /** Shares traded in the last `window_min` minutes; null when the running total reset. */
  volume_window?: number | null;
  /** Price change over the last `window_min` minutes, signed %. */
  move_pct?: number | null;
  /** `move_pct` per minute, signed. */
  speed_pct_per_min?: number | null;
  window_min?: number;
};

export type CrossScan = {
  running: boolean;
  done: number;
  total: number;
  failed: number;
  error: string | null;
  minutes: CrossScanMinutes;
  sma_fast: number;
  sma_slow: number;
  as_of: string | null;
  /** When the last pass ended (IST); older servers leave it out. */
  finished_at?: string | null;
  market_open: boolean;
  rows: CrossScanRow[];
};

/** The 09:30 morning checklist (morning_scan.py): five opening checks per stock — information only. */
export type MorningCheck = "orb" | "rvol" | "vwap" | "gap" | "candles";
export type MorningScanRow = {
  symbol: string;
  /** The 09:15-09:30 window has closed. */
  ready: boolean;
  side: "LONG" | "SHORT" | null;
  /** Checks passed on `side`, 0-5. */
  score: number;
  runner: boolean;
  checks: Partial<Record<MorningCheck, boolean>>;
  notes: Partial<Record<MorningCheck, string>>;
  long_score: number;
  short_score: number;
  or_high: number | null;
  or_low: number | null;
  price: number | null;
  price_ts: number | null;
  rvol: number | null;
  rvol_sessions: number;
  open_volume: number | null;
  gap_pct: number | null;
  gap_ts: number | null;
  vwap: number | null;
  greens: number;
  reds: number;
  ltp: number | null;
  day_move_pct: number | null;
};
export type MorningScan = {
  running: boolean;
  done: number;
  total: number;
  failed: number;
  error: string | null;
  minutes: number;
  sma_fast: number;
  sma_slow: number;
  as_of: string | null;
  finished_at?: string | null;
  market_open: boolean;
  rules?: { rvol_min: number; gap_min_pct: number; runner_min: number; sessions: number };
  rows: MorningScanRow[];
  paused?: boolean;
};

/** The 52-week high scan (high52.py): each stock's distance from its 52-week high / low — information only. */
export type High52ScanRow = {
  symbol: string;
  ltp: number | null;
  high52: number | null;
  high52_date: string | null;
  low52: number | null;
  low52_date: string | null;
  /** How far under the 52-week high, % (0 = at it, negative = above it today). */
  dist_high_pct: number | null;
  dist_low_pct: number | null;
  broke_high: boolean;
  broke_low: boolean;
  days_since_high: number | null;
  day_move_pct: number | null;
  year_move_pct: number | null;
  sessions: number;
  ts: number | null;
};
export type High52Scan = {
  running: boolean;
  done: number;
  total: number;
  failed: number;
  error: string | null;
  weeks: number;
  as_of: string | null;
  finished_at?: string | null;
  market_open: boolean;
  rows: High52ScanRow[];
  paused?: boolean;
};

/** How choppy or trending a stock has looked today — information only, never traded on. */
export type ChopScore = "TRENDING" | "MIXED" | "CHOPPY";
export type ChopScanRow = {
  symbol: string;
  minutes: CrossScanMinutes;
  crosses_today: number;
  minutes_since_last_cross: number | null;
  avg_minutes_between: number | null;
  avg_move_pct: number | null;
  last_cross_direction: "BULLISH" | "BEARISH" | null;
  score: ChopScore;
  /** Had crosses earlier today and has been quiet for ≥ quiet_min minutes — possible strong trend forming. */
  quiet_runner: boolean;
  /** When a scan first read this stock as quiet today, and when its Telegram went (IST; older servers leave them out). */
  first_quiet_at?: string | null;
  alerted_at?: string | null;
  ltp: number | null;
  candle_ts: number;
  volume?: number | null;
  volume_window?: number | null;
  move_pct?: number | null;
  speed_pct_per_min?: number | null;
  window_min?: number;
  /** Strong one-way trend (stacked SMAs + VWAP, sloping, fanned, holding, no recent cross). */
  trend?: ChopTrend | null;
  trend_side?: "BULLISH" | "BEARISH" | null;
  /** Share of the seven trend checks that passed, 0-100. */
  trend_score?: number;
  trend_checks?: Partial<Record<ChopTrendCheck, boolean>>;
  /** Hold chance (backend trend_life.py): how likely the trend lasts another hour, %; or why there is none. */
  hold_pct?: number | null;
  hold_note?: string | null;
  /** MORNING before 10:00 IST (today's candles), MIDDAY from 10:00. */
  trend_mode?: "MORNING" | "MIDDAY" | "HEIKIN_ASHI" | "COLOUR";
  /** The server's one-line reading of each check (names the morning / midday rule used). */
  trend_notes?: Partial<Record<ChopTrendCheck | "skip", string>>;
  /** Minutes after 09:15 left out of the trend read (0 = none). */
  trend_skip_min?: number;
  /** Three SMAs (only when the scan had a third SMA): the third period, whether fast / slow / third are stacked one
   * way, the two signed gaps in %, candles stacked, and candles in a row both gaps have widened (0 = not now). */
  /** Nifty's move today in % and this stock's day move minus it (positive = stronger than Nifty); null when unread. */
  index_move_pct?: number | null;
  rs_pct?: number | null;
  /** Central Pivot Range from the previous session: width in % of the pivot, where the price sits, the two lines. */
  cpr_width_pct?: number | null;
  cpr_side?: "ABOVE" | "INSIDE" | "BELOW" | null;
  cpr_high?: number | null;
  cpr_low?: number | null;
  /** Yesterday's high / low and whether the price is beyond them. */
  prev_high?: number | null;
  prev_low?: number | null;
  prev_side?: "ABOVE" | "INSIDE" | "BELOW" | null;
  sma_third?: number;
  stack3?: "BULLISH" | "BEARISH" | null;
  gap_fast_slow_pct?: number | null;
  gap_slow_third_pct?: number | null;
  stack3_candles?: number;
  widen_candles?: number;
  /** Morning volume since 09:15 against the usual for the same minutes (x), and the earlier sessions used. */
  rvol?: number | null;
  trend_days?: number;
  /** Fresh trend (trend_strength.fresh): the SMAs crossed in the last 3 candles with price and fast SMA beyond VWAP,
   * the gap widening and volume 1.5x usual. `fresh_checks` says which held (older servers leave them out). */
  fresh?: "BULLISH" | "BEARISH" | null;
  fresh_checks?: Record<string, boolean>;
  fresh_rvol?: number | null;
  sma_gap_pct?: number | null;
  vwap?: number | null;
  /** Last close vs today's first open, %. */
  day_move_pct?: number | null;
  /** Today's closed-candle SMA crosses per candle size in minutes (null = not enough candles yet). */
  crosses_by_minutes?: Record<string, number | null>;
  /** Side of the fast SMA per candle size. */
  side_by_minutes?: Record<string, "BULLISH" | "BEARISH" | null>;
  /** Start of today's last cross candle per size (epoch seconds), and that cross's direction. */
  last_cross_ts_by_minutes?: Record<string, number | null>;
  last_cross_side_by_minutes?: Record<string, "BULLISH" | "BEARISH" | null>;
  /** Strong-trend read on every candle size (6 of 7 checks): STRONG_BULLISH / STRONG_BEARISH, or null. */
  trend_by_minutes?: Record<string, "STRONG_BULLISH" | "STRONG_BEARISH" | null>;
  /** How long the current SMA side has run per size, on today's candles only (older servers leave them out): start
   * of its first candle today (epoch seconds), today's closed candles in the run, the signed SMA gap % now and the
   * widest |gap| % today, and `run_carried` true when the side was already on at the open (the cross was on an
   * earlier day; rows saved before carry the run back across days and no `run_carried`). */
  run_since_ts_by_minutes?: Record<string, number | null>;
  run_candles_by_minutes?: Record<string, number | null>;
  gap_pct_by_minutes?: Record<string, number | null>;
  gap_peak_pct_by_minutes?: Record<string, number | null>;
  run_carried_by_minutes?: Record<string, boolean | null>;
  /** Today's trend phases on the scan's candle (older servers leave them out): the phase now and every phase, oldest first. */
  phase?: ChopPhaseSide | null;
  phase_since_ts?: number | null;
  phase_move_pct?: number | null;
  phase_candles?: number;
  phases?: ChopPhase[];
  strong_phases?: number;
  /** CHOP only because fewer than 5 of today's candles have closed: too early to tell, not sideways. */
  phase_early?: boolean;
};
/** Trend-rank alert (backend trend_rank.py): Telegram / call the top ranks after each Trend quality pass. */
export type TrendAlerts = {
  on: boolean;
  sizes: number[];
  direction: "UP" | "DOWN" | "SAME";
  kind: "SIDE" | "STRONG";
  top_n: number;
  max_age_min: number;
  min_gap_pct: number;
  skip_fading: boolean;
  telegram: boolean;
  call: boolean;
  recent: { at: string; symbol: string; side: "BULLISH" | "BEARISH"; rank: number; age_min: number; gap_pct: number }[];
};
/** A Scan & arm preset (scan_arm.py): a Trend quality scan, then the matches armed on one bot, now or at set IST times. */
export type ScanArmPreset = {
  id: string;
  name: string;
  bot: 1 | 2 | 3 | 4 | 5;
  lists: ("armed" | "fno" | "nifty50" | "nifty100" | "niftybank")[];
  minutes: number;
  sizes: number[];
  direction: "UP" | "DOWN" | "SAME";
  kind: "SIDE" | "STRONG";
  max_age_min: number;
  min_gap_pct: number;
  skip_fading: boolean;
  top_n: number;
  times: string[];
  on: boolean;
  fired?: Record<string, string>;
  last?: ScanArmRun | null;
  rule?: string;
};
export type ScanArmRun = {
  at: string;
  finished_at?: string;
  trigger: "manual" | "schedule" | "mcp";
  time: string | null;
  preset: string;
  name: string;
  bot: number;
  bot_name?: string;
  mode?: "PAPER" | "LIVE";
  rule: string;
  scanned: number;
  matched: { symbol: string; side: "BULLISH" | "BEARISH"; rank: number; age_min: number; gap_pct: number; ltp: number | null }[];
  armed: string[];
  already: string[];
  skipped: { symbol: string; why: string }[];
  error: string | null;
};
export type ScanArmState = {
  presets: ScanArmPreset[];
  running: { name: string | null; stage: string | null } | null;
  recent: ScanArmRun[];
  scans_enabled: boolean;
  paused: boolean;
  /** True on the scanner / backtest server: the bots armed are the main desk's, over the link. */
  arms_desk: boolean;
  grace_min: number;
};
export type ChopPhaseSide = "BULL" | "BEAR" | "CHOP";
export type ChopPhase = { side: ChopPhaseSide; start_ts: number; end_ts: number; candles: number; move_pct: number | null };
export type ChopTrend = "STRONG_BULLISH" | "STRONG_BEARISH";
export type ChopTrendCheck = "stack" | "vwap" | "slope" | "fan" | "hold" | "structure" | "run" | "volume"
  // Heikin Ashi read (backend ha_trend.py): judged on the candles, no SMA.
  | "streak" | "nowick" | "body" | "move" | "clean";

export type ChopScan = {
  running: boolean;
  done: number;
  total: number;
  failed: number;
  error: string | null;
  minutes: CrossScanMinutes;
  sma_fast: number;
  sma_slow: number;
  /** The third, longer SMA the scan read for the three-SMA columns (0 / missing = none). */
  sma_third?: number;
  /** Bot 1's own SMA periods now (what a scan reads when none are picked); only on the status answer. */
  desk_sma?: { fast: number; slow: number };
  quiet_min: number;
  /** The candles the scan read: NORMAL (real, SMA cross), COLOUR (real, by colour) or HA (Heikin Ashi); older servers leave it out. */
  candles?: ChopCandles;
  /** Today's first N candles the scan left out of the trend read (0 = none). */
  skip_candles?: number;
  as_of: string | null;
  /** When the last pass ended (IST); older servers leave it out. */
  finished_at?: string | null;
  market_open: boolean;
  rows: ChopScanRow[];
  /** The server's own re-scan (older servers leave it out). */
  auto?: ChopAuto;
  /** Which market the scan read: NSE (the Scalp page's scan) or US (Alpaca prices, New York session). */
  market?: "NSE" | "US";
};

/** The US Trend quality scan's lists: S&P 100, index funds, the US desk's own stocks. */
export type UsScanList = "sp100" | "funds" | "desk";

/** The US Trend quality scan (read-only; GET /api/chop-scan/us). */
export type UsChopScan = ChopScan & {
  paused?: boolean;
  us_market?: { open: boolean; et: string; ist: string; trading_day: boolean; close_et: string; close_ist: string; next_open_et: string; next_open_ist: string };
  lists?: { sp100: number; funds: number; desk: string[] };
  feed_note?: string;
  /** The feed the saved Alpaca key reads: "sip" = whole-market volume, "iex" = IEX only, null = not asked yet. */
  feed?: "sip" | "iex" | null;
};

/** Where a US "Price moves one way" read stands (one_way_us.Pass.snapshot; GET /api/one-way/us[/past]). */
export type UsOneWayPass = {
  running: boolean;
  done: number;
  total: number;
  error: string | null;
  /** Why the last read was stopped, when it was. */
  stopped: string | null;
  as_of: string | null;
  asked: number;
  failed: number;
  paused: boolean;
  market_open: boolean;
  us_market: NonNullable<UsChopScan["us_market"]>;
  feed_note: string;
};
export type UsOneWayLive = UsOneWayPass & Pick<OneWayLive, "rows" | "stocks" | "from_at" | "to_at" | "note" | "late_start"> & { day: string | null };
export type UsOneWayPast = UsOneWayPass & OneWayPast;

/** One minute of a desk's open P&L (the Stocks bar's "Open" figure), from the open P&L log. */
/** What makes a candle up / down (backend nth_candle.DIR_RULES): its colour, its close vs the previous close, or both. */
export type CandleDirRule = "COLOUR" | "CLOSES" | "BOTH";
/** First candles (backend first_candles.py): the day's first N candles and the Second candle call. */
export type FirstCandleRule = {
  minutes: number;
  candle_no: number;
  side_rule: SecondCandleSideRule;
  majority_by: "COUNT" | "SIZE";
  min_body_pct: number;
  dir_rule: CandleDirRule;
  /** Read Heikin Ashi candles (colour / body); prices stay real. */
  ha: boolean;
  /** Also the last N closed candles before the read time (0 = off). */
  last_n: number;
};
export type FirstCandleRow = {
  symbol: string;
  day: string;
  /** G green / R red / D doji, candle 1 first. */
  colours: ("G" | "R" | "D")[];
  /** Up / down / neither by the rule's dir_rule, candle 1 first. */
  dirs?: ("U" | "D" | "0")[];
  dir_rule?: CandleDirRule;
  ha?: boolean;
  /** Each candle as drawn: [open, high, low, close] (Heikin Ashi when `ha`). */
  ohlc?: [number, number, number, number][];
  /** The last N closed candles before the read time, as drawn, and when the last one closed (HH:MM). */
  last_ohlc?: [number, number, number, number][];
  last_at?: string | null;
  bodies: number[];
  closed: number;
  greens?: number;
  reds?: number;
  net_body?: number;
  call: "LONG" | "SHORT" | null;
  why: string | null;
  matched: number | null;
  entry_at?: string;
  last?: number | null;
};
export type FirstCandleScan = {
  running: boolean;
  done: number;
  total: number;
  failed: number;
  error: string | null;
  as_of: string | null;
  finished_at: string | null;
  rule: Partial<FirstCandleRule>;
  rows: FirstCandleRow[];
  paused?: boolean;
};

export type OpenPnlStock = { symbol: string; side: string; qty: number; entry: number | null; ltp: number | null; gross: number; net: number };
/** One minute of the P&L log: open (gross / net), today's closed P&L, and the day total (closed + open). */
export type OpenPnlPoint = {
  t: string;
  mode: string;
  gross: number;
  net: number;
  closed_gross?: number;
  closed_net?: number;
  total_gross?: number;
  total_net?: number;
  held: number;
  stocks: OpenPnlStock[];
};
export type OpenPnlLog = {
  desk: string;
  day: string | null;
  days: { day: string; points: number; held_points: number }[];
  points: OpenPnlPoint[];
  /** High / low / last of the day's P&L (closed + open, before charges; `basis` "total_gross"; older servers: open only). */
  summary: { high: number; high_at: string; low: number; low_at: string; last: number; last_at: string; basis?: string } | null;
  every_sec: number;
  keep_days: number;
  /** Each stock's day P&L at every logged minute: its closed trades so far plus its open P&L (before charges). */
  by_stock?: Record<string, OpenPnlStockPoint[]>;
};
export type FastMoveSettings = {
  on: boolean;
  pct: number;
  minutes: number;
  scan_on: boolean;
  scan_speed: number;
  cooldown_min: number;
  call: boolean;
  recent?: {
    at: string;
    source: "armed" | "scan";
    symbol: string;
    move_pct?: number | null;
    speed?: number;
    price?: number | null;
    from?: number;
    secs?: number;
    minutes?: number | null;
  }[];
  watches_armed?: boolean;
  scans_enabled?: boolean;
};
/** Fast-mover hand-off to Bot 5 (fast_bot.py). */
export type FastBotRule = "MOVE" | "SPEED" | "EITHER";
export type FastBotSettings = {
  on: boolean;
  rule: FastBotRule;
  pct: number;
  minutes: number;
  speed: number;
  speed_minutes: number;
  sources: number[];
  max_day: number;
  /** Only a trade already this much in profit moves (% of its entry); 0 = any trade. */
  min_profit_pct?: number;
  /** Bot 5 trades on a moved stock before it goes back to its own bot; 0 = it stays on Bot 5 all day. */
  bot5_trades?: number;
  /** Bot 5's own ticked entry checks (VWAP, RSI, ADX, …) are read before the hand-off; a refusal leaves the trade. */
  entry_checks?: boolean;
  /** Keep the trade on its bot; Bot 5 opens its own order next to it and the stock is armed on both. */
  keep_trade?: boolean;
  /** Practice bots watch, LIVE Bot 5 trades: a PAPER source trade may hand off to a LIVE Bot 5 (real order). */
  paper_to_live?: boolean;
  /** Flip: Bot 5 opens the other side of the trade that moved fast (bets the spike fades). */
  flip?: boolean;
  on_bot5?: Record<string, { from_bot: number; trades: number; kept?: boolean }>;
  target_bot?: number;
  target_mode?: "PAPER" | "LIVE";
  target_status?: string | null;
  target_qty?: number;
  day?: string | null;
  moved_today?: string[];
  recent?: { at: string; symbol: string; from_bot: number; why: string; side?: "LONG" | "SHORT"; result: string }[];
};
export type OpenPnlStockPoint = { t: string; closed: number; open: number; total: number; side: "LONG" | "SHORT" | null };

/** Carry-over scan (backend carry_scan.py): yesterday's SMA side and how today went. Read-only. */
export type CarryStatus = "CONTINUED" | "REVERSED" | "BACK";
export type CarryRow = {
  symbol: string;
  prev_day: string;
  prev_side: "LONG" | "SHORT";
  prev_since: string | null;
  prev_close: number;
  prev_sma_fast: number;
  prev_sma_slow: number;
  prev_gap_pct: number;
  day: string;
  open: number | null;
  gap_pct: number | null;
  gap_with: boolean | null;
  status: CarryStatus;
  reversed_at: string | null;
  back_at: string | null;
  side_now: "LONG" | "SHORT" | null;
  last: number;
  last_at: string;
  dev_rs: number;
  dev_pct: number;
  dev_slow_pct: number;
  move_with_pct: number;
  best_pct: number;
  best_at: string | null;
  worst_pct: number;
  worst_at: string | null;
  candles_today: number;
};
export type CarryScan = {
  running: boolean;
  done: number;
  total: number;
  failed: number;
  error: string | null;
  minutes: number;
  minutes_choices: number[];
  sma_fast: number;
  sma_slow: number;
  as_of: string | null;
  finished_at: string | null;
  market_open: boolean;
  rows: CarryRow[];
  paused?: boolean;
};

/** Morning test (backend morning_study.py): a bullish / bearish / sideways morning, then the rest of the day. Read-only. */
export type MorningLabel = "BULLISH" | "BEARISH" | "SIDEWAYS";
export type MorningTimes = { at: string; count: number; pct: number }[];
export type MorningGroup = {
  days: number;
  stocks: number;
  closed_higher_pct: number | null;
  avg_rest_pct: number | null;
  median_rest_pct: number | null;
  avg_low_after_pct: number | null;
  avg_high_after_pct: number | null;
  avg_bounce_pct: number | null;
  bounce_big_pct: number | null;
  avg_giveback_pct: number | null;
  low_times: MorningTimes;
  high_times: MorningTimes;
  avg_next_gap_pct: number | null;
  next_gap_up_pct: number | null;
  avg_next_day_pct: number | null;
  next_day_up_pct: number | null;
  next_days: number;
  avg_deliv_pct: number | null;
  deliv_days: number;
  deliv_split?: {
    at_pct: number;
    high: { days: number; closed_higher_pct: number | null; avg_rest_pct: number | null };
    low: { days: number; closed_higher_pct: number | null; avg_rest_pct: number | null };
  };
};
export type MorningStockPart = { days: number; closed_higher_pct: number | null; avg_rest_pct: number | null };
export type MorningStock = {
  symbol: string;
  days: number;
  bullish: MorningStockPart;
  bearish: MorningStockPart;
  sideways: MorningStockPart;
  avg_deliv_pct: number | null;
};
/** Second candle test (backend second_candle.py). One stock on one day: the Nth candle's call and the path after it. */
/** How the Second candle test picks the side: the Nth candle's colour, most of candles 1..N, or the Nth when most agree. */
export type SecondCandleSideRule = "NTH" | "MAJORITY" | "AGREE";

export type SecondCandleRow = {
  symbol: string;
  day: string;
  /** Which candle of the day this trade read (several can be read in one run). */
  candle_no?: number;
  side: "LONG" | "SHORT" | "DOJI" | "TIE";
  skipped?: string;
  /** Green / red candles among candles 1..N, and their bodies added up in ₹ (the majority side rules). */
  greens?: number;
  reds?: number;
  net_body?: number;
  rank?: number;
  candidates?: number;
  rvol: number | null;
  change_pct: number | null;
  body_pct: number;
  signal_at: string;
  entry_at: string;
  entry: number;
  best_pts: number;
  best_pct: number;
  best_at: string;
  worst_pts: number;
  worst_pct: number;
  worst_at: string;
  hit: boolean;
  target_at: string | null;
  minutes_to_target: number | null;
  against_before_target: number | null;
  close_pts: number;
  close_pct: number;
  close_at: string;
  /** Trailing-stop distance (% of the entry, as a string key) → ₹ per share it made. */
  trail: Record<string, number>;
  /** ₹ level (string key) → minutes after the entry it was first reached with / against the trade (null = never). */
  fav_min: Record<string, number | null>;
  adv_min: Record<string, number | null>;
  /** Stop and reverse, per stop ₹ (string key) the first trade reached: [minute of the reverse entry, best ₹, worst ₹,
   * ₹ at the square-off, then the minutes each LEVELS target was reached with the reverse, then the minute the same stop
   * went against it] (null = never). */
  rev?: Record<string, (number | null)[]>;
};
export type SecondCandleGroup = {
  trades: number;
  hits: number;
  hit_pct: number;
  avg_best: number | null;
  median_best: number | null;
  avg_worst: number | null;
  avg_against_before_target: number | null;
  max_against_before_target: number;
  avg_minutes_to_target: number | null;
  avg_close: number | null;
  close_win_pct: number;
  total_close: number;
  went_against_target_pct: number;
};
export type SecondCandleTrail = { pct: number; total: number; avg: number | null; win_pct: number; worst: number; best: number; trades: number };
export type SecondCandleTargetStop = { target: number; stop: number; trades: number; hit_target: number; hit_stop: number; neither: number; total: number; avg: number | null; win_pct: number };
export type SecondCandleReport = {
  rule: { minutes: number; candle_no: number; top_n: number; target_points: number; square_off: string; trails: number[]; min_body_pct: number };
  trades: number;
  ranked: number;
  skipped: number;
  stocks: number;
  days: number;
  all: SecondCandleGroup;
  by_side: Record<"LONG" | "SHORT", SecondCandleGroup>;
  by_rank: ({ label: string } & SecondCandleGroup)[];
  by_day: ({ day: string } & SecondCandleGroup)[];
  trail: SecondCandleTrail[];
  best_trail: SecondCandleTrail | null;
  target_stop: SecondCandleTargetStop[];
  best_stop: SecondCandleTargetStop | null;
  by_half_hour: { slot: string; target: number; best: number; worst: number }[];
  levels: number[];
  stops: number[];
  answer: string[];
  stopped?: boolean;
};
export type SecondCandleStock = { symbol: string; best_trail_pct: number | null; best_trail_total: number | null } & SecondCandleGroup;
/** One-way entry test (backend one_way_entry.py): which entry time or candle catches a one-way day. */
export type EntryRule = "MOVE" | "WAY" | "MA2" | "MA3" | "HA" | "ALL" | "CROSS" | "FLIP";
export type EntryTestStart = {
  symbols: string[]; date: string; end_date: string; minutes: number; points: string; after: string; fast: number; slow: number;
  third: number; way_move: number; back: number; day_move: number; ha_count: number; stop_pct: number; trail: boolean; square_off: string;
};
export type EntryTestParams = {
  stocks: number; from: string; to: string; minutes: number; points: string[]; after: number[]; fast: number; slow: number; third: number;
  way_move: number; back: number; day_move: number; ha_count: number; stop_pct: number; trail: boolean; square_off: string; stopped?: boolean;
};
export type EntryTestView = {
  status: "IDLE" | "RUNNING" | "DONE" | "FAILED"; note: string | null; done: number; total: number; failed: number;
  errors: { symbol: string; error: string }[]; finished_at: string | null;
  result: { params: EntryTestParams; days: number; stocks: number; first_day: string; last_day: string } | null;
};
export type EntryCell = {
  rule: EntryRule; point: number; label: string; trades: number; days: number; one_way_pct: number; win_pct: number; avg: number; total: number;
  first_avg: number | null; later_avg: number | null; green_pct: number; worst_day: number; best_day: number; best3: number; t: number | null;
};
export type EntryTrade = {
  day: string; symbol: string; side: "BUY" | "SELL"; at: string; out: string; entry: number; exit: number; move: number; stopped: boolean;
  one_way: boolean; qty: number; net: number;
};
export type EntryResult = {
  names: Record<EntryRule, string>; cells: EntryCell[]; best: EntryCell | null; split_day: string | null;
  verdict: "PROMISING" | "WEAK" | "NO" | "FEW" | "NONE"; answer: string[];
  detail: { rule: EntryRule; point: number; trades: EntryTrade[]; days: { day: string; trades: number; one_way: number; net: number; total: number; unseen: boolean }[] } | null;
};

/** Trend hold test (backend trend_hold.py): does a strong trend / phase keep going to the end of the day? */
export type WaitAgreePair = { symbol: string; day: string; at: string; wait: number; exec: number };
export type WaitAgreeVerdict = "strong" | "some" | "weak" | "few";
export type WaitAgreeReport = {
  pairs: number; sided: number; agree: number; agree_pct: number | null; corr: number | null; base_exec_buy_pct: number | null;
  verdict: WaitAgreeVerdict; stopped?: boolean;
  strong: { side: "buyers" | "sellers"; reads: number; agree: number; agree_pct: number | null; also_level: number; also_level_pct: number | null; verdict: WaitAgreeVerdict }[];
  buckets: { range: string; reads: number; avg_exec: number | null; exec_buy_pct: number | null }[];
  by_day: { day: string; reads: number; agree_pct: number | null }[];
  by_stock: { symbol: string; reads: number; agree_pct: number | null }[];
  answer: string[];
};
export type WaitAgreeRule = { days: number; window: number; top: number; every_min: number; level: number };
export type WaitAgreeView = {
  status: "IDLE" | "RUNNING" | "DONE" | "FAILED"; done: number; total: number; errors: { symbol: string; day?: string; error: string }[];
  params: Partial<WaitAgreeRule> & { day_list?: string[] }; started_at: string | null; finished_at: string | null;
  report: WaitAgreeReport | null; rows: WaitAgreePair[];
};
export type TrendHoldKind = "TREND" | "PHASE" | "EITHER" | "BOTH";
export type TrendHoldRow = {
  symbol: string; day: string; at: string; side: "LONG" | "SHORT"; price: number; passed: number; of: number;
  trend: string | null; phase: string | null; phase_candles: number; why: string;
  entry: number; exit: number; exit_at: string; points: number; pct: number; pnl: number; charges: number; net: number;
  best_pts: number; best_pct: number; best_at: string; worst_pts: number; worst_pct: number; worst_at: string;
  best_rs: number; worst_rs: number; lost_at: string | null; held_to_end: boolean; strong_reads: number; after_reads: number;
  lost_pts: number | null; lost_pnl: number | null; minutes: number; curve: number[];
};
export type TrendHoldReport = {
  trades: number; days?: number; stocks?: number; held?: number; held_pct?: number; wins?: number; win_pct?: number;
  pnl?: number; net?: number; lost_pnl?: number; avg_pct?: number | null; avg_best_pct?: number | null; avg_worst_pct?: number | null;
  by_day?: { day: string; trades: number; pnl: number; net: number; held: number; wins: number; running: number }[];
  by_checks?: { passed: number; trades: number; win_pct: number; held_pct: number; avg_pct: number | null; avg_best_pct: number | null; pnl: number }[];
  answer: string[]; stopped?: boolean;
};
/** Tool score (tool_score.py): each picking tool's past stocks against what they really did. */
export type ToolScoreView = {
  status: "IDLE" | "RUNNING" | "DONE" | "STOPPED" | "ERROR"; step: string; done: number; total: number; error: string | null;
  finished_at: string | null; params: { symbols?: number; from?: string; to?: string; minutes?: number; news?: boolean };
  ready: boolean; tools: { id: string; name: string; about: string }[]; stops: number[];
};
export type ToolScoreTool = {
  id: string; name: string; about: string; days_ran: number; days: number; picks: number; per_day: number | null;
  hits: number; hit_pct: number | null; fair_pct: number | null; fair_move: number | null; against_pct: number | null;
  one_way: number; found: number; found_pct: number | null; win_pct: number | null; avg_pct: number | null;
  avg_best: number | null; avg_worst: number | null; avg_at: string | null; left: number | null; to_best: number | null;
  with_pct: number | null; gone: number | null; hit_avg_pct: number | null; miss_avg_pct: number | null; pnl: number; net: number;
  green_days: number; best_day: number | null; worst_day: number | null;
  verdict: "GOOD" | "FINDS" | "LUCK" | "FEW" | "NONE"; verdict_text: string;
};
export type ToolScoreOneWay = {
  day: string; symbol: string; side: "UP" | "DOWN"; move: number; back: number; candles: number; with: number; range: number;
  open: number; close: number; found: { tool: string; at: string }[];
};
export type ToolScorePick = {
  day: string; symbol: string; tool: string; source: string | null; side: "UP" | "DOWN"; at: string; why: string; hit: boolean;
  against: boolean; day_move: number; day_back: number; entry: number; pct: number; stopped: boolean; best: number; best_at: string;
  worst: number; left: number; with: number; to_best: number; gone: number; qty: number; pnl: number; net: number;
};
type ToolScoreGroup = { picks: number; hits: number; hit_pct: number | null; fair_pct: number | null; avg_pct: number | null; net: number };
export type ToolScoreResult = {
  min_move: number; max_back: number; minutes: number; stock_days: number; one_way: number; one_way_pct: number | null;
  candles: number | null; with_pct: number | null; avg_move: number | null; nobody: number; answer: string[]; notes: string[];
  days: { day: string; stocks: number; one_way: number; up: number; down: number; found: number; saved: Record<string, number> }[];
  tools: ToolScoreTool[]; chance: { at: string; hit_pct: number; avg_pct: number; stocks: number }[];
  agree: (ToolScoreGroup & { tools: number; win_pct: number | null })[]; sources: (ToolScoreGroup & { source: string })[];
  one_way_rows: ToolScoreOneWay[]; rows: ToolScorePick[]; row_count: number;
};
export type TrendHoldView = {
  status: "IDLE" | "RUNNING" | "DONE" | "FAILED"; done: number; total: number; errors: { symbol: string; error: string }[];
  params: Record<string, unknown>; started_at: string | null; finished_at: string | null; report: TrendHoldReport | null; rows: TrendHoldRow[];
};
export type TrendHoldStart = {
  symbols: string[]; date: string; end_date?: string; bot: number; kind: TrendHoldKind; min_checks: number; strong_only: boolean;
  phase_min: number; side: "BOTH" | "UP" | "DOWN"; minutes: number; candles: "NORMAL" | "HA"; first: string; last: string;
  every_min: number; square_off: string; qty: number; price_min: number; price_max: number; max_day: number;
};
export type WfValue = boolean | number | string;
export type WfKnob = { field: string; label: string; group: string; values: WfValue[] };
export type WfCandidate = {
  changes: Record<string, WfValue>; label: string; index?: number; total?: number; per_day?: number; sharpe?: number;
  drawdown?: number; green_pct?: number; picked?: number; trades?: number; gross?: number;
  kind?: "base" | "set" | "single" | "climb";
};
export type WfFold = {
  train: [number, number]; test: [number, number]; pick: number; train_per_day: number; test_total: number;
  test_per_day: number; base_total: number; test_rank: number; of: number;
};
export type WfReport = {
  verdict: "LIKELY" | "UNSURE" | "LUCK" | "FEW"; why: string[]; oos_psr: number | null;
  walk: {
    folds: WfFold[]; oos: (number | null)[]; tested_days: number; total: number; per_day: number; sharpe: number;
    drawdown: number; green_pct: number; base_total: number; base_drawdown: number; tuned_per_day: number;
    efficiency: number | null; picks: number[]; next: number; next_from: [number, number] | null;
  };
  pbo: { pbo: number; splits: number; blocks: number; profit_after_pct: number; median_logit: number } | null;
  deflated: { best: number; sharpe: number; luck_sharpe: number; tries: number; days: number; dsr: number | null } | null;
  bootstrap: {
    horizon: number; paths: number; block: number; profit_pct: number; total_p5: number; total_p50: number;
    total_p95: number; drawdown_p50: number; drawdown_p95: number;
  } | null;
};
export type WfStatus = "RUNNING" | "DONE" | "STOPPED" | "INTERRUPTED" | "FAILED";
export type WfBrief = {
  id: number; status: WfStatus; note: string; bot: number; label: string; symbols: string[]; days: string[];
  train: number; test: number; mode: "ROLLING" | "ANCHORED"; judge: "SHARPE" | "NET"; step: "EXACT" | "FAST";
  created: string; finished: string | null; done: number; total: number; workers: number; eta_sec: number | null;
  per_replay_sec: number | null; grid: { grid: number; sampled: boolean; dropped?: number } | null; skipped: string[];
  candidates: number; verdict: WfReport["verdict"] | null; answer: string | null; search?: "GRID" | "CLIMB";
};
export type WfJob = Omit<WfBrief, "candidates" | "verdict" | "answer"> & {
  bot_name?: string; asked_days: string[]; params: { field: string; values: WfValue[] }[]; candidates: WfCandidate[];
  report: WfReport | null; answer: string[] | null; failed: string[]; net?: (number | null)[][]; trades?: (number | null)[][];
  limit?: number; climb?: { path: number[]; stopped: string } | null;
};
export type WfView = {
  running: boolean; jobs: WfBrief[]; knobs: WfKnob[]; bot: number; now: Record<string, WfValue | null>; armed: string[];
  limits: {
    stocks: number; candidates: number; replays: number; range_days: number; min_days: number; params: number; values: number;
    default_candidates: number; climb_params?: number; climb_steps?: number;
  };
  workers: number; cpus: number;
};
export type WfStart = {
  bot: number; symbols: string[]; date: string; end_date: string; params: { field: string; values: WfValue[] }[];
  sets: { label: string; changes: Record<string, WfValue> }[]; train: number; test: number; mode: "ROLLING" | "ANCHORED";
  judge: "SHARPE" | "NET"; step: "EXACT" | "FAST"; max_candidates: number; workers: number; label: string;
  search?: "GRID" | "CLIMB";
};
export type TrendHoldChart = { symbol: string; day: string; minutes: [number, number, number, number, number][]; seconds: [number, number][] };
export type SecondCandleView = {
  status: "IDLE" | "RUNNING" | "DONE" | "FAILED";
  done: number;
  total: number;
  errors: { symbol: string; error: string }[];
  params: { symbols?: number; days?: number; minutes?: number; candle_no?: number; candle_nos?: number[]; top_n?: number; target_points?: number; square_off?: string; trails?: number[]; min_body_pct?: number; side_rule?: SecondCandleSideRule; majority_by?: "COUNT" | "SIZE"; dir_rule?: CandleDirRule; ha?: boolean };
  started_at: string | null;
  finished_at: string | null;
  report: SecondCandleReport | null;
  stocks: SecondCandleStock[];
  rows: SecondCandleRow[];
  sizes: number[];
  default_trails: number[];
};

export type MorningStudy = {
  status: "IDLE" | "RUNNING" | "DONE" | "FAILED";
  done: number;
  total: number;
  errors: { symbol: string; error: string }[];
  params: { symbols?: number; days?: number; at?: string; minutes?: number; min_move?: number; delivery?: boolean };
  started_at: string | null;
  finished_at: string | null;
  cut_times: string[];
  sizes: number[];
  report: null | {
    samples: number;
    stocks: number;
    stopped?: boolean;
    groups: Record<MorningLabel, MorningGroup>;
    answer: string[];
    by_stock: MorningStock[];
  };
};

/** Strong-trend pick backtest and its daily automatic run (backend trend_picks.py). */
/** Stock ranking (backend stock_rank.py): a bot's strategy backtested on many stocks, each stock ranked. */
export type StockRankVerdict = "STRONG" | "GOOD" | "WEAK" | "AVOID" | "FEW";
export type StockRankRow = {
  rank: number;
  symbol: string;
  /** One of the fixed stocks of the run the ranking reproduces. */
  fixed?: boolean;
  trades: number;
  wins: number;
  win_rate: number;
  days: number;
  green_days: number;
  green_pct: number;
  gross: number;
  net: number;
  per_trade: number;
  per_day: number;
  avg_return_pct: number | null;
  profit_factor: number | null;
  best_trade: number;
  worst_trade: number;
  best_day: number;
  worst_day: number;
  verdict: StockRankVerdict;
  /** Each day the stock traded (YYYY-MM-DD): trades, winning trades, ₹ won / lost and P&L before / after charges. */
  by_day?: Record<string, StockRankDay>;
  /** The stock's biggest single trade by % of the money in it: %, points, ₹, day, side, entry time, its run. */
  best_pct?: number | null;
  best_points?: number | null;
  best_rs?: number | null;
  best_date?: string | null;
  best_side?: string | null;
  best_entry?: string | null;
  best_run?: number | null;
  /** Entry price of the stock's latest trade (its price at the end of the tested days). */
  last_price?: number | null;
};
export type StockRankDay = { trades: number; wins: number; won: number; lost: number; gross: number; net: number };
export type StockRankJob = {
  id: number;
  created_at: string;
  status: "RUNNING" | "DONE" | "STOPPED" | "INTERRUPTED" | "ERROR";
  start_date: string;
  end_date: string;
  bot: number;
  batch: number;
  play_handoffs: boolean;
  lists: string[];
  universe: number;
  runs: { time: string; symbols: string[]; run_id: number | null; status: string; note: string; fixed?: boolean }[];
  note: string;
  /** Batch 1 = these stocks of backtest `ref_run`, every batch on that run's saved settings. */
  fixed?: string[];
  ref_run?: number | null;
  /** The LTP range the stocks were picked by at the start, and how many were inside it. */
  price_min?: number;
  price_max?: number;
  price_note?: string | null;
};
export type StockRankMatch = {
  rows: { symbol: string; ref_trades: number; trades: number; ref_net: number; net: number; same: boolean; diff: string | null }[];
  matched: number;
  total: number;
  ref_net: number;
  net: number;
  answer: string;
};
export type StockRankView = StockRankJob & {
  /** Batch 1's trades of the fixed stocks against the reference run, once batch 1 has finished. */
  match?: StockRankMatch;
  earlier_days: number;
  runs_used: number;
  rows: StockRankRow[];
  counts: Record<StockRankVerdict, number>;
  answer: string[];
};
export type TrendPickDirection = "BULLISH" | "BEARISH" | "BOTH";
/** Most active pick backtest (backend active_picks.py): how the day's picks are ranked and filtered. */
export type ActivePickRank = "value" | "rvol" | "change" | "vwap" | "speed" | "range";
export type ActivePickBias = "BOTH" | "LONG" | "SHORT" | "ANY";
export type ActivePickParams = { rank: ActivePickRank; bias: ActivePickBias; min_value_cr: number };
/** A pick-time comparison (backend trend_compare.py): one strong-trend pick backtest per time, side by side. */
export type TrendCompareRun = { time: string; run_id: number | null; status: string; note: string };
export type TrendCompare = {
  id: number;
  created_at: string;
  status: "RUNNING" | "DONE" | "STOPPED" | "INTERRUPTED" | "ERROR";
  start_date: string;
  end_date: string;
  times: string[];
  top_n: number;
  direction: TrendPickDirection;
  minutes: number;
  candles?: "NORMAL" | "HA";
  until?: string | null;
  bot: number;
  universe: number;
  lists: string[];
  play_handoffs?: boolean;
  source?: "TREND" | "ACTIVE";
  active?: ActivePickParams;
  runs: TrendCompareRun[];
  note: string;
};
export type TrendCompareRow = {
  time: string;
  run_id: number | null;
  status: string;
  note: string;
  has_result: boolean;
  rank?: number;
  days_played?: number;
  days_done?: number;
  days_total?: number;
  trades?: number;
  wins?: number;
  win_rate?: number;
  gross?: number;
  net?: number;
  charges?: number;
  per_trade?: number;
  per_day?: number;
  green_days?: number;
  red_days?: number;
  best_day?: number;
  worst_day?: number;
  drawdown?: number;
  stocks_picked?: number;
  best_days?: number;
};
export type TrendCompareResult = {
  rows: TrendCompareRow[];
  days: { date: string; by_time: Record<string, number>; best: string | null }[];
  best: Record<"gross" | "net" | "win_rate" | "green_days" | "drawdown" | "best_days", string | null>;
  settings_differ: boolean;
  answer: string[];
};
export type TrendPicksAuto = {
  on: boolean;
  run_at: string;
  pick_time: string;
  direction: TrendPickDirection;
  top_n: number;
  minutes: number;
  candles?: "NORMAL" | "HA";
  skip_candles?: number;
  until?: string;
  bot: number;
  lists: ("armed" | "fno" | "nifty50" | "nifty100" | "niftybank")[];
  /** Play the bot's hand-offs to Bot 2 / Bot 3 inside the run. */
  /** Also trade the bot's armed stocks, from 09:15. */
  with_armed?: boolean;
  play_handoffs: boolean;
  /** Last price (LTP) range in ₹ at the pick time; 0 = no bound. */
  price_min?: number;
  price_max?: number;
  last_day: string | null;
  last_run_id: number | null;
  last_note: string | null;
};

/** Turning scan (backend turn_scan.py): candles turning against the SMA trend before the cross. Read-only. */
export type TurnRule = "COLOUR" | "CLOSES" | "BOTH";
/** What lists a stock: candles in a row against the trend, a sharp V on the fast average, or both together. */
export type TurnLook = "CANDLES" | "V" | "BOTH";
export type TurnRow = {
  symbol: string;
  trend: "BULLISH" | "BEARISH";
  turn: "LONG" | "SHORT";
  trend_since: string | null;
  trend_candles: number;
  counter_candles: number;
  counter_since: string | null;
  close: number;
  sma_fast: number;
  sma_slow: number;
  gap_pct: number;
  gap_at_turn_pct: number | null;
  gap_closed_pct: number | null;
  candles_to_cross: number | null;
  minutes_to_cross: number | null;
  move_since_turn_pct: number | null;
  day_move_pct: number | null;
  candle_ts: number;
  volume: number | null;
  speed_pct_per_min: number | null;
  /** The fast average's V, in ATRs per candle: the steep leg, the leg back, the smaller of the two; since when. */
  v_run?: number | null;
  v_back?: number | null;
  v_sharp?: number | null;
  v_since?: string | null;
};
/** The server's own Turning re-scan (backend turn_auto.py). */
export type TurnAuto = {
  on: boolean;
  every_min: number;
  minutes: number;
  count: number;
  rule: TurnRule;
  need_fast: boolean;
  look: TurnLook;
  v_min: number;
  sma_fast: number;
  sma_slow: number;
  alert: boolean;
  lists: string[];
  every_choices: number[];
  last_run_at: string | null;
  next_at: string | null;
  error: string | null;
  scans_enabled: boolean;
};
export type TurnAutoUpdate = Partial<Omit<TurnAuto, "every_choices" | "last_run_at" | "next_at" | "error" | "scans_enabled">>;
export type TurnScan = {
  running: boolean;
  done: number;
  total: number;
  failed: number;
  error: string | null;
  minutes: number;
  minutes_choices: number[];
  count: number;
  rule: TurnRule;
  need_fast: boolean;
  look?: TurnLook;
  v_min?: number;
  auto?: TurnAuto;
  /** Bot 1's own SMA periods. */
  desk_sma?: { fast: number; slow: number };
  alert?: boolean;
  sma_fast: number;
  sma_slow: number;
  as_of: string | null;
  finished_at: string | null;
  market_open: boolean;
  rows: TurnRow[];
  paused?: boolean;
};

/** P&L dashboard (backend pnl_dashboard.py): the bots' P&L by time of day, across days or backtest runs. */
export type PnlDashRun = {
  run_id: number;
  bot: number;
  first: string;
  last: string;
  days: number;
  points: number;
  status?: string;
  start?: string;
  end?: string;
  created_at?: string | null;
  /** Starred in the Backtests list (display only). */
  favorite?: boolean;
};
export type RunAnalysisDay = {
  day: string; pnl: number; trades: number; wins: number; high: number | null; high_at: string | null;
  low: number | null; low_at: string | null; close: number; first: "HIGH" | "LOW" | null; logged: boolean;
};
/** How a group of trades ended: counts, what each side added up to, and the prices they were entered at. */
export type TradeTally = {
  trades: number; wins: number; losses: number; flat: number; profit: number; loss: number; pnl: number;
  best: number | null; worst: number | null; price: number | null; price_low: number | null; price_high: number | null;
};
export type RunPriceBand = TradeTally & { from: number; to: number | null; stocks: number; stocks_up: number; stocks_down: number };
export type RunAnalysisStock = TradeTally & {
  symbol: string; days: number; days_up: number; days_down: number;
  always: "PROFIT" | "LOSS" | null; by_day: Record<string, number>;
};
export type RunAnalysis = {
  /** `label` = a bot's real days by name (a negative id). */
  run: { id: number; start_date: string; end_date: string; status: string; symbols: string[]; label?: string };
  basis: "gross" | "net";
  days: RunAnalysisDay[];
  stocks: RunAnalysisStock[];
  price_bands: RunPriceBand[];
  totals: TradeTally;
  summary: {
    days: number; logged_days: number; green: number; red: number; total: number; trades: number;
    best_day: string | null; worst_day: string | null; avg_high: number | null; avg_low: number | null;
    avg_close: number | null; avg_give_back: number | null; high_first: number; highest: number | null; lowest: number | null;
    by_half_hour: { at: string; high: number; low: number }[];
  };
};
export type RunSquareOff = {
  basis: "gross" | "net"; target: number; loss: number; at: string | null;
  total: number; actual: number; change: number; trades: number; actual_trades: number; green: number; red: number;
  net: { start: number; keep: number; start2: number; keep2: number } | null;
  hits: Record<"TARGET" | "LOSS" | "NET" | "TIME" | "END" | "NO_LOG", number>;
  days: { day: string; hit: "TARGET" | "LOSS" | "NET" | "TIME" | "END" | "NO_LOG"; at: string | null; pnl: number; actual: number; best: number | null; trades: number; actual_trades: number }[];
};
export type SquareOffPick = {
  target: number; loss: number; net_start: number; net_keep: number; at: string | null;
  total: number; gain: number; trades: number; green: number; red: number; worst: number;
  first_half: number; second_half: number; rules: number; holds: boolean;
};
export type SquareOffBest = {
  basis: "gross" | "net"; days: number; logged_days: number; tried: number;
  levels: { targets: number[]; losses: number[]; net_starts: number[]; net_keeps: number[]; times: string[] };
  baseline: SquareOffPick | null; best: SquareOffPick[]; safest: SquareOffPick[];
  singles: Record<"target" | "loss" | "net" | "time", SquareOffPick | null>; answer: string[];
};
export type GridCell = {
  target: number; loss: number; total: number; gain: number; trades: number; green: number; red: number; worst: number;
  first_half: number; second_half: number; target_days: number; stop_days: number; holds: boolean;
};
/** One run's best day stop loss + target in the Backtests list (run_analysis.best_pairs: the analysis page's Best pair). */
export type RunBestPair = {
  days: number;
  logged_days: number;
  as_run: number;
  best: Pick<GridCell, "target" | "loss" | "total" | "gain" | "holds" | "target_days" | "stop_days" | "worst" | "green" | "red"> | null;
};
export type RunBestPairs = { basis: "gross" | "net"; pairs: Record<string, RunBestPair>; pending: number[] };
export type SquareOffGrid = {
  basis: "gross" | "net"; days: number; logged_days: number; targets: number[]; losses: number[]; typed: boolean;
  baseline: Omit<GridCell, "gain" | "holds">; cells: GridCell[]; best: GridCell | null; safest: GridCell | null;
  reach: { targets: { level: number; days: number; pct: number }[]; losses: { level: number; days: number; pct: number }[] };
  spread: { pct: number; high: number | null; low: number | null }[]; answer: string[];
};
export type PnlDashOptions = { runs: PnlDashRun[]; market_days: string[]; desks: string[]; steps: number[]; keep_days: number };
export type PnlDashDay = {
  key: string;
  label: string;
  first: string;
  last: string;
  high: number;
  high_at: string;
  low: number;
  low_at: string;
  close: number;
  giveback: number;
  curve: number[];
};
export type PnlDashTime = {
  t: string;
  avg: number;
  median: number;
  min: number;
  max: number;
  sum: number;
  pos_pct: number;
  beat_close_pct: number;
  vs_close: number;
};
export type PnlDashStock = {
  symbol: string;
  days: number;
  sum_close: number;
  avg_close: number;
  avg_high: number;
  avg_low: number;
  win_days: number;
  best_exit: string | null;
  avg_at_best: number | null;
  gain_vs_close: number | null;
};
export type PnlDashboard = {
  source: "replay" | "market";
  runs?: number[];
  desks?: string[];
  basis: "gross" | "net";
  stocks_picked: string[];
  /** Shares every trade was restated as (0 = as traded). */
  qty?: number;
  all_stocks: string[];
  grid: string[];
  step: number;
  days: PnlDashDay[];
  by_time: PnlDashTime[];
  best_exit: {
    by_avg: string;
    avg_at_best: number;
    sum_at_best: number;
    beat_close_pct: number;
    by_median: string;
    median_at_best: number;
    avg_close: number;
    sum_close: number;
    gain_vs_close: number;
  } | null;
  high_when: { bucket: string; days: number }[];
  low_when: { bucket: string; days: number }[];
  totals: {
    days: number;
    sum_close: number;
    avg_close: number;
    win_days: number;
    loss_days: number;
    avg_high: number;
    avg_low: number;
    best_day: string;
    best_close: number;
    worst_day: string;
    worst_close: number;
    avg_giveback: number;
  } | null;
  stocks: PnlDashStock[];
};
export type PnlDashQuery = {
  source: "replay" | "market";
  runs?: number[];
  desks?: string[];
  start?: string;
  end?: string;
  stocks?: string[];
  basis?: "gross" | "net";
  step?: number;
  weekdays?: number[];
  /** Restate every trade as this many shares (0 / unset = as traded), so runs with different sizes compare. */
  qty?: number;
};

export type OpenPnlReplayRun = { run_id: number; first: string; last: string; days: number; points: number; saved_at: string };
export type OpenPnlReplayLog = Omit<OpenPnlLog, "desk" | "every_sec"> & { run_id: number };

/** One saved Cross scan / Trend quality pass (scan history), without its rows. */
export type ScanKind = "cross" | "chop" | "active";
/** GET /api/scan-history/across: the days' Trend quality runs with slim rows (scan_history.chop_rows). */
/** GET /api/scan-history/across-active: the days' Most active runs, rows as lists in `cols` order (scan_history.active_rows). */
export type ActiveAcross = {
  days: string[];
  cols: string[];
  runs: { id: number; day: string; as_of: string; total: number | null; failed: number | null; rows: (string | number | null)[][] }[];
};

export type ScanAcross = {
  days: string[];
  runs: (Omit<ScanRun, "kind"> & { kind: "chop"; candles: "NORMAL" | "COLOUR" | "HA"; rows: ChopScanRow[] })[];
};

export type ScanRun = {
  id: number;
  kind: ScanKind;
  label: string;
  day: string;
  as_of: string;
  finished_at: string | null;
  minutes: CrossScanMinutes | null;
  total: number | null;
  failed: number | null;
  row_count: number;
  error: string | null;
  meta: {
    sma_fast?: number;
    sma_slow?: number;
    quiet_min?: number;
    candles?: "NORMAL" | "COLOUR" | "HA";
    stocks?: number;
    source?: "manual" | "auto";
    alert_on_quiet?: boolean;
    price_min?: number;
    price_max?: number;
  };
  /** When its accuracy check was made (UTC), null when never. */
  checked_at: string | null;
};
export type ScanCheckStatus = {
  running: boolean;
  run_id: number | null;
  done: number;
  total: number;
  failed: number;
  error: string | null;
};
export type ScanHistory = {
  days: { day: string; runs: number }[];
  day: string | null;
  runs: ScanRun[];
  keep_days: number;
  checking: ScanCheckStatus;
};
/** What one stock did after a saved scan, % with the scan's call (a fall is + for a bearish call). */
export type ScanCheckRow = {
  symbol: string;
  side: "BULLISH" | "BEARISH" | null;
  entry: number;
  after_15_pct: number | null;
  after_30_pct: number | null;
  after_60_pct: number | null;
  close_price: number | null;
  close_pct: number | null;
  best_pct: number | null;
  worst_pct: number | null;
  next_cross_after_min: number | null;
  next_cross_side: "BULLISH" | "BEARISH" | null;
  /** Minutes the trend held after the scan (to the next cross, else to the close). */
  held_min: number | null;
  state?: "APPROACHING" | "CROSSED";
  predicted_min?: number | null;
  crossed?: boolean;
  on_time?: boolean;
  quiet_runner?: boolean;
  trend?: ChopTrend | null;
  score?: ChopScore;
};
export type ScanCheckGroup = {
  key: string;
  label: string;
  count: number;
  with_call: number;
  right_after_15_pct: number | null;
  right_after_30_pct: number | null;
  right_after_60_pct: number | null;
  right_close_pct: number | null;
  avg_after_15_pct: number | null;
  avg_after_30_pct: number | null;
  avg_after_60_pct: number | null;
  avg_close_pct: number | null;
  avg_best_pct: number | null;
  avg_worst_pct: number | null;
  avg_held_min: number | null;
  crossed_pct?: number | null;
  on_time_pct?: number | null;
};
export type ScanCheck = {
  run_id: number;
  kind: ScanKind;
  as_of: string;
  minutes: number;
  checked: number;
  failed: number;
  error: string | null;
  summary: ScanCheckGroup[];
  rows: ScanCheckRow[];
};
export type ScanRunDetail = ScanRun & {
  rows: (CrossScanRow | ChopScanRow)[];
  check: ScanCheck | null;
  can_check: boolean;
  checking: ScanCheckStatus;
};

/** Trend quality re-scan run by the server every `every_min` minutes while NSE is open (no browser needed). */
/** Trend quality candle kind: the real candles read by the SMA cross (NORMAL), the real candles read by colour
 * (COLOUR), or Heikin Ashi ones, read by colour (HA). Prices shown stay real. */
export type ChopCandles = "NORMAL" | "COLOUR" | "HA";
export type ChopAuto = {
  candles?: ChopCandles;
  /** Today's first N candles left out of the trend read (0 = none). */
  skip_candles?: number;
  /** The card's SMA periods; 0 / 0 = the main desk's own. */
  sma_fast?: number;
  sma_slow?: number;
  /** A third, longer SMA for the three-SMA read (0 = off). */
  sma_third?: number;
  on: boolean;
  every_min: number;
  minutes: CrossScanMinutes;
  armed_only: boolean;
  /** The card's scan lists (armed, fno, nifty50, nifty100, niftybank); empty = armed_only decides. */
  lists?: string[];
  quiet_min: number;
  alert_on_quiet: boolean;
  price_min: number;
  price_max: number;
  every_choices: number[];
  last_run_at: string | null;
  next_at: string | null;
  error: string | null;
  scans_enabled: boolean;
};

export type ChopAutoUpdate = Partial<
  Pick<ChopAuto, "on" | "every_min" | "minutes" | "armed_only" | "quiet_min" | "alert_on_quiet" | "price_min" | "price_max" | "lists" | "candles" | "skip_candles" | "sma_fast" | "sma_slow" | "sma_third">
>;

/** One 1-minute review of an uncertain SMA position. Only EXIT ever closes the trade. */
export type ReviewStatus =
  | "PENDING"
  | "USER_REVIEW_EXIT"
  | "USER_REVIEW_WAIT"
  | "NO_RESPONSE"
  | "ALREADY_CLOSED"
  | "AUTO_REVIEW_EXIT"
  | "AUTO_REVIEW_REVERSE"
  | "AUTO_REVIEW_CONTINUE";

export type ReviewCandle = { ts: number; open: number; high: number; low: number; close: number; colour: "GREEN" | "RED" | "DOJI" };

export type ReviewItem = {
  id: number;
  created_at: string | null;
  mode: string;
  run_id: number | null;
  trade_id: number;
  symbol: string;
  direction: "LONG" | "SHORT";
  candle_minutes: number;
  entry_price?: number;
  qty?: number;
  five_min: {
    candle_ts?: number;
    sma_fast?: number;
    sma_slow?: number;
    gap_pct?: number;
    prev_gap_pct?: number;
    narrowing?: boolean;
    crossed?: boolean;
    band_pct?: number;
    sma_fast_len?: number;
    sma_slow_len?: number;
    /** Which ticked conditions made it uncertain (gap / slope / steep), in plain words. */
    reasons?: string[];
    slope_pct?: number | null;
    slope_candles?: number | null;
  };
  one_min: {
    candle_ts?: number;
    candles?: ReviewCandle[];
    close?: number | null;
    sma_fast?: number | null;
    sma_slow?: number | null;
    gap_pct?: number | null;
    gap_trend?: string;
    fast_slope?: string;
    slow_slope?: string;
    vs_fast?: string | null;
    vs_slow?: string | null;
    vwap?: number | null;
    vs_vwap?: string | null;
    rsi14?: number | null;
    volume_ratio?: number | null;
    /** How the closed 1-minute candles read for the open trade. Information only; null when too little data. */
    verdict?: {
      label: "WITH" | "AGAINST" | "MIXED";
      score: number;
      of: number;
      with: number;
      against: number;
      flat: number;
      /** One check candle. */
      checks?: Record<string, "with" | "against" | "flat">;
      /** Several check candles (combined verdict): each size's own read. */
      by_candle?: { minutes: number; label: string; checks?: Record<string, "with" | "against" | "flat"> }[];
    } | null;
  };
  message: string;
  status: ReviewStatus;
  action_at: string | null;
  note: string;
};

/** One fast move in a replay (replay.bot5_view): when, which stock and side, why, and what happened. */
export type FastLogRow = {
  at: string;
  symbol: string;
  side: "LONG" | "SHORT";
  why: string;
  result: string;
  moved: boolean;
  from_bot: number;
};

export type SmaState = {
  /** Bot 5's view of a Bot 1-4 replay: the bot it follows and the day's fast moves. */
  follows_bot?: number;
  fast_log?: FastLogRow[];
  /** Recent 1-minute reviews of this desk's open trades (pending first to answer). */
  reviews?: ReviewItem[];
  /** Which SMA bot this is (1 = main desk) and its name. */
  bot?: number;
  bot_name?: string;
  bot_status: string;
  halt_reason: string;
  /** REPLAY while a past day is replaying, RESEARCH on the research desk (both practice only). */
  mode: "PAPER" | "LIVE" | "REPLAY" | "RESEARCH" | "MCX";
  /** "research" on the research desk's state, "mcx" on the MCX commodities desk's. */
  desk?: "research" | "mcx";
  /** MCX desk only: its price feed, MCX's session and the contracts it quotes. */
  mcx?: McxDeskInfo;
  data_source: string;
  /** The per-second Groww price fetch and record is on (one switch for both desks). */
  second_ticks?: boolean;
  /** The chart stock's flip strategy is on (buy signals sell, sell signals buy). */
  flip_orders?: boolean;
  /** Candle interval in minutes the chart stock trades on (1 for candle patterns). */
  candle_minutes?: number;
  /** Present only on /api/replay/state. */
  replay?: ReplayInfo;
  last_error: string;
  last_signal: string;
  symbol: string;
  trade_symbols?: string[];
  books?: {
    symbol: string;
    direction: "LONG" | "SHORT" | "FLAT";
    qty: number;
    entry_price: number | null;
    sl_trigger: number | null;
    stop_active?: boolean | null;
    target?: number | null;
    trailing?: boolean | null;
    tsl_step?: number | null;
    /** Best price since the entry (display only). */
    best?: number | null;
    /** Smart stop: this stock's own room in ₹ a share, and how it was found. */
    smart_room?: number | null;
    smart_note?: string | null;
    /** When the live re-size last worked the room out (HH:MM), and that stock's ATR now in % of the price. */
    smart_resized_at?: string | null;
    smart_atr_pct?: number | null;
    flipped?: boolean | null;
    ltp: number | null;
    note?: string;
    /** Unrealized net at this stock's last price; null when flat. */
    open_net?: number | null;
    /** Today's closed trades of this stock in the current book. */
    closed_net?: number;
    closed_trades?: number;
    /** closed_net + open_net. */
    day_net?: number;
    /** The same three before charges (what the screens show). */
    open_gross?: number | null;
    closed_gross?: number;
    day_gross?: number;
    /** Choppy or trending on the bot's own candle (stock_regime.py); null while the tape is too short. */
    regime?: StockRegime | null;
    /** Groww's last refusal on this stock today (its own words), until an order fills. */
    last_reject?: string | null;
    last_reject_at?: string | null;
  }[];
  /** Unrealized net of every held stock, not only the chart's. */
  open_net_total?: number;
  open_gross_total?: number;
  /** Stocks with their own strategy settings, and the fields each sets. */
  stock_settings?: Record<string, Record<string, unknown>>;
  /** use_stop in the config. False means new entries get no stop order. */
  stop_enabled?: boolean;
  atr_multiplier?: number;
  stop_type?: StopType;
  /** The chart stock's own stop numbers (its overrides over the shared settings). */
  stop_points?: {
    tsl_mode?: "POINTS" | "PERCENT" | "ATR";
    tsl_sl_points: number;
    tsl_trail_points: number;
    tsl_target_points: number;
    tsl_sl_pct?: number;
    tsl_trail_pct?: number;
    tsl_target_pct?: number;
    gap_sl_mult: number;
    gap_tp_mult: number;
    vwap_stop_atr?: number;
    atr_target_mult?: number;
  } | null;
  exchange: string;
  ltp: number;
  day_open?: number | null;
  day_change_pct?: number | null;
  sma9: number | null;
  sma21: number | null;
  sma_gap?: number | null;
  sma_gap_pct?: number | null;
  vwap?: number | null;
  minute_volume?: number | null;
  avg_minute_volume?: number | null;
  volume_ratio?: number | null;
  rsi14?: number | null;
  atr14: number | null;
  adx14: number | null;
  position: null | {
    direction: "LONG" | "SHORT";
    flipped?: boolean;
    qty: number;
    entry_price: number;
    ma_cross_price: number;
    atr_at_entry: number;
    /** null when this position was entered with no stop. */
    sl_trigger: number | null;
    sl_order_id: string;
    entry_time: string;
    mode: string;
    stop_active?: boolean;
    /** True when this practice position uses the SMA-gap moving stop and target. */
    trailing?: boolean;
    target?: number | null;
    /** Set when this position uses the ₹-step trailing stop. */
    tsl_step?: number | null;
    tsl_points?: number | null;
    /** The best price since entry the trail is measured from: the stop moves once the price is a step past it. */
    tsl_best?: number | null;
  };
  active_sl_trigger: number | null;
  unrealized_gross_pnl: number;
  estimated_charges: number;
  unrealized_net_pnl: number;
  sl_room: number | null;
  sl_room_pct: number | null;
  realized_net_pnl: number;
  trades_today: number;
  /** null during a replay: replays have no daily trade cap. */
  max_trades: number | null;
  /** The day limit is reached and the open trades run on to their own exits; the bot halts once flat. */
  cap_wait?: boolean;
  max_daily_loss: number;
  kpis: {
    theoretical_gross: number;
    actual_gross: number;
    total_charges: number;
    charge_breakdown: ChargeBreakdown;
    net: number;
    win_rate: number;
    trades: number;
    wins: number;
    /** Wins counted before charges. */
    gross_wins?: number;
    /** Winning trades added up, before charges. */
    gross_profit?: number;
    /** Losing trades added up, before charges (zero or negative). */
    gross_loss?: number;
  };
};

export type Candle = {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  sma9: number | null;
  sma21: number | null;
  /** The third (medium) SMA in three-line mode (sma_medium set). */
  smaMid?: number | null;
  atr14: number | null;
  /** Session VWAP after this candle (what the VWAP filter reads). */
  vwap?: number | null;
  /** RSI 14 on 1-minute closes (what the RSI filter reads). */
  rsi14?: number | null;
  /** ADX 14 the bot's ADX check reads (indicators.adx_wilder). */
  adx14?: number | null;
  /** EMA cross lines (fast, slow), when the EMA check or exit is on. */
  emaFast?: number | null;
  emaSlow?: number | null;
  /** Supertrend line while it is up (green) / down (red), when its check or exit is on. */
  stUp?: number | null;
  stDown?: number | null;
  /** Shares traded in this candle (null when Groww's running total cannot give it). */
  volume?: number | null;
};

/** An SMA cross the entry filters refused, with the bot's own reason. */
export type BlockedCross = { time: number; direction: "LONG" | "SHORT"; reason: string; label: string };

export const BB_EXITS = ["OFF", "BAND", "MIDDLE", "BOTH"] as const;
export type BbExit = (typeof BB_EXITS)[number];

export type ChartFilters = {
  /** The SMA lengths (the medium one only in three-line mode), so the chart names its lines. */
  sma_medium?: number | null;
  sma_slow?: number;
  /** Breakout hand-off on this bot / stock, and the candle height it needs in ATRs (breakout.py). */
  breakout_handoff?: boolean;
  breakout_atr_mult?: number;
  use_vwap: boolean;
  /** Cumulative delta strip (cum_delta.py): drawn on Auto while its check or divergence exit is on. */
  use_cvd?: boolean;
  cvd_div_exit?: boolean;
  cvd_lookback?: number;
  /** Buyers / sellers fade exit (pressure_exit.py): the strip draws its exit levels while it is on. */
  pressure_exit?: boolean;
  pressure_exit_pct?: number;
  use_rsi: boolean;
  rsi_long_min: number;
  rsi_long_max: number;
  rsi_short_min: number;
  rsi_short_max: number;
  use_bollinger?: boolean;
  bb_period?: number;
  bb_std?: number;
  bb_exit?: BbExit;
  /** The ATR stop is the one in use, so the ATR line matters. */
  atr_stop: boolean;
  /** Draw the EMA cross lines (EMA check or EMA exit on) and their lengths. */
  ema_lines?: boolean;
  ema_fast?: number;
  ema_slow?: number;
  /** ADX strip: the ADX check on and its level. */
  use_adx?: boolean;
  adx_threshold?: number;
  /** MACD strip (macd.py): its check / exit on and the lengths the chart works the lines out with. */
  use_macd?: boolean;
  macd_exit?: boolean;
  macd_fast?: number;
  macd_slow?: number;
  macd_signal?: number;
  /** MACD histogram (macd.py): entry only while it grows the trade's way N candles; exit once it moves against N candles. */
  use_macd_grow?: boolean;
  macd_grow_candles?: number;
  macd_shrink_exit?: boolean;
  macd_shrink_candles?: number;
  /** Candle patterns as an entry check and an exit (pattern_check.py); pc_minutes 0 = the bot's exit candle. */
  pc_entry?: boolean;
  pc_exit?: boolean;
  pc_minutes?: number;
  pc_set?: "STRONG" | "ALL";
  pc_within?: number;
  /** Three-line mode: close on the fast / medium SMA cross against the trade (triple_exit.py). */
  triple_exit?: boolean;
  /** Draw the Supertrend line (its check or exit on) and its settings. */
  st_line?: boolean;
  st_period?: number;
  st_mult?: number;
  /** Opening range (09:15–09:30), each check its own tick box; all ticked must agree. */
  use_or_volume?: boolean;
  use_or_vwap?: boolean;
  use_or_spread?: boolean;
  use_or_break?: boolean;
  or_volume_ratio?: number;
  or_spread_pct?: number;
  /** SMA 9 slope exit (slope_exit.py): the strip is always drawn while it is on. */
  slope_exit?: boolean;
  slope_lookback?: number;
  slope_bend_pct?: number;
  slope_turn_pct?: number;
  /** The V-turn's steep / turn-back levels (%/candle) and window, and the slope candle (0 = the bot's own). */
  vturn_exit?: boolean;
  vturn_move_pct?: number;
  vturn_turn_pct?: number;
  vturn_within?: number;
  slope_minutes?: number;
  /** Which slope rules are on and the fast SMA length, for the chart's exit / entry zones (slopeZone.ts). */
  sma_fast?: number;
  slope_rules?: boolean;
  slope_turn?: boolean;
  decel_exit?: boolean;
  turn_entry?: boolean;
  turn_toward_cross?: boolean;
  /** For the chart's "why no trade here" line. */
  entry_cutoff_time?: string;
  square_off_time?: string;
  entry_mode?: EntryMode;
  /** Candle colour / pattern mode: the candle size the bot reads, candles in a row and the smallest body (%). */
  pattern_tf?: number;
  colour_count?: number;
  colour_min_body?: number;
  /** The colour rules' body floors, for the reading line's "Colour body" (display only, see lib/colourBody.ts). */
  ha_colours?: boolean;
  colour_body_unit?: "PCT" | "ATR";
  /** Entry floor in % for the colour candle size (its own size's value, else colour_min_body). */
  colour_body_pct?: number;
  /** Entry floor in × ATR of the colour candles (unit ATR). */
  colour_body_atr?: number;
  /** Each candle of the run its own floor, oldest first (null = the usual floor); read with 2+ candles in a row. */
  colour_body_seq?: (number | null)[];
  /** The separate rule to close a trade (colour_exit.py): body in % of the price, candles in a row. */
  colour_exit_on?: boolean;
  colour_exit_count?: number;
  colour_exit_body?: number;
  use_gap_mode?: boolean;
  /** Always in a trade (always_in.py) and its reverse-after-a-loss option, for the chart's "why" line. */
  always_in?: boolean;
  always_in_reverse?: boolean;
  /** Executed volume entry (flow_exit.py): the trigger and the entry check's levels and windows (minutes, 0 = the
   * last closed candle of the bot's size), for the "why" line of "Enter on: Executed volume only". */
  flow_trigger?: boolean;
  flow_trigger_pct?: number;
  flow_trigger_window?: number;
  flow_trigger_book?: number;
  flow_entry?: boolean;
  flow_entry_pct?: number;
  flow_entry_window?: number;
  /** Simple order-flow check (order_gate.py), for the chart's why line. */
  og_entry_exec?: boolean;
  og_entry_exec_pct?: number;
  og_entry_wait?: boolean;
  og_entry_wait_pct?: number;
  og_entry_wait_missing_pass?: boolean;
  og_exit_exec?: boolean;
  og_exit_exec_pct?: number;
  og_exit_wait?: boolean;
  og_exit_wait_pct?: number;
  candle_minutes?: number;
  reentry_wait_candles?: number;
  max_trades_per_stock?: number;
};

/** A loan the practice wallet took because the free balance was short of an entry's margin. */
export type WalletLoan = {
  id?: number;
  bot?: number;
  /** True when a replay took it. */
  replay?: boolean;
  symbol: string;
  qty: number;
  price: number;
  need: number;
  available: number;
  borrowed: number;
  /** Total owed after this loan. */
  loan: number;
  at: string;
  text: string;
};

/** Practice wallet of the PAPER bots (like one Groww account); inactive until money is loaded. */
export type Wallet = {
  active: boolean;
  /** Money loaded and borrowed, net of withdrawals. */
  funds: number;
  /** Borrowed to cover margin, still to pay back. */
  loan: number;
  /** P&L before charges of PAPER trades closed since the wallet started. */
  realized: number;
  /** Margin held by open PAPER trades. */
  blocked: number;
  /** Free balance. */
  available: number;
  margin_pct: number;
  since: string | null;
  open: { symbol: string; bot: number; direction: string; qty: number; entry_price: number; margin: number }[];
  last_loan: WalletLoan | null;
  /** Loans not fully repaid. */
  open_loans?: number;
  /** Locked: no more loans; a PAPER entry the free balance cannot cover is refused. */
  locked?: boolean;
  /** While locked: an entry the free balance cannot cover buys as many shares as it covers (off = refused). */
  fit_qty?: boolean;
  /** Auto quantity: arming a stock on a PAPER bot sets its quantity to auto_qty_pct % of the free balance. */
  auto_qty?: boolean;
  auto_qty_pct?: number;
};

/** What auto quantity would set for some stocks now (Arm dialogs' preview). */
export type WalletSize = {
  active: boolean;
  auto_qty: boolean;
  locked: boolean;
  free: number;
  pct: number;
  margin_pct: number;
  rows: { symbol: string; price: number | null; qty: number }[];
};

/** One line of the wallet's statement; a LOAN line is also that loan's record. */
export type WalletEntry = {
  id: number;
  at: string;
  kind: "ADD" | "WITHDRAW" | "LOAN" | "REPAY" | "RESET" | "MARGIN" | "LOCK" | "UNLOCK" | "AUTO_QTY";
  amount: number;
  /** Free balance and total loan owed right after this line. */
  balance_after: number | null;
  loan_after: number | null;
  note: string;
  bot: number | null;
  symbol: string | null;
  qty: number | null;
  price: number | null;
  /** LOAN: margin the entry needed. */
  need: number | null;
  /** LOAN only. */
  repaid?: number;
  due?: number;
  status?: "OPEN" | "REPAID";
};

/** Where a stock can be armed: an SMA bot (1 = main desk, 2-4) or the research desk. */
export type EntryMode = "SMA" | "PATTERN" | "COLOUR" | "NTH_CANDLE" | "FLOW";
export type NthCandleMinutes = 1 | 3 | 5 | 10 | 15;
export const NTH_CANDLE_MINUTES: NthCandleMinutes[] = [1, 3, 5, 10, 15];
export type CandleMinutes = 1 | 2 | 3 | 5 | 10 | 15 | 30 | 60;
export const CANDLE_MINUTES: CandleMinutes[] = [1, 2, 3, 5, 10, 15, 30, 60];
/** Exit candle sizes for mixed candles (exit_candle.py); 0 = the entry candle. */
export const EXIT_CANDLE_MINUTES = [0, 1, 2, 3, 5, 10, 15, 30, 60];
/** Slope candle sizes for the SMA 9 line exits (slope_exit.py); 0 = the bot's own candle. */
export const SLOPE_MINUTES = [0, 1, 2, 3, 5, 10, 15];

export type ArmTarget = 1 | 2 | 3 | 4 | 5 | "research";

/** One armed stock's proposal from the stock-to-strategy router. */
export type RouterProposal = {
  symbol: string;
  kind: "GAP" | "TREND" | "CHOP" | "UNKNOWN";
  on: { bot: number; strategy: string | null; label: string; estimate: number | null; days: number }[];
  pick: string;
  pick_label: string;
  estimate: number;
  days: number;
  targets: number[];
  target_modes: Record<string, string>;
  gain: number | null;
  action: "MOVE" | "UNARM" | "KEEP" | "NO_BOT";
};
export type RouterView = {
  status: "IDLE" | "RUNNING" | "DONE" | "FAILED";
  error: string | null;
  at: number | null;
  result: {
    decide_at: string;
    basis: "gross" | "net";
    runs: number;
    observations: number;
    stocks: number;
    days: number;
    kinds: Record<string, number>;
    check: {
      verdict: "USE" | "NOT_YET";
      why: string;
      scored: number;
      router: number;
      base: number;
      average: number;
      hindsight: number;
      flat_picks: number;
      t: number | null;
      halves: [number, number] | null;
      gain_per_day?: number;
    };
    strategies: { strategy: string; label: string; stock_days: number; per_day: number; total: number; bots: number[] }[];
    bots: { bot: number; strategy: string; label: string; mode: string }[];
    proposals: RouterProposal[];
    can_move: boolean;
  } | null;
};

/** The all-bots day target / stop loss (all_bots_guard.py). */
export interface AllBotsGuard {
  target: number;
  stop: number;
  /** "HH:MM" IST square-off time for every bot, "" = off. */
  squareoff: string;
  /** Profit safety net (all_bots_guard.trail_rule): on, start ₹ / keep %, second step ₹ (0 = none) / keep %. */
  trail: boolean;
  trail_start: number;
  trail_keep: number;
  trail_start2: number;
  trail_keep2: number;
  /** The net's two options: no close before this time, and strong-start days' own keep % ("" / 0 = off). */
  trail_from?: string;
  trail_strong_at?: string;
  trail_strong_rs?: number;
  trail_strong_keep?: number;
  /** Today's best before the strong-start time. */
  strong_start_best?: number;
  /** Today's best combined P&L so far, and the safety net it gives (null until the best reaches the start). */
  /** The practice wallet's money loaded (₹, 0 = none): the capital the % levels are read from. */
  capital: number;
  /** "RS" = the ₹ fields are in force, "PCT" = the *_pct fields as % of capital. */
  unit: "RS" | "PCT";
  target_pct: number;
  stop_pct: number;
  trail_start_pct: number;
  trail_start2_pct: number;
  /** The levels in force now, in ₹ (`auto_loss`: the automatic loss quit, 0 = off). */
  effective: { target: number; stop: number; auto_loss?: number; trail_start: number; trail_start2: number; tsl?: DayTslRule | null };
  /** Trailing stop on the day's P&L (all_bots_guard.tsl_rule), as saved in its own unit; `tsl_stop` = the stop now (₹). */
  tsl?: boolean;
  tsl_unit?: "RS" | "PCT";
  tsl_sl?: number;
  tsl_step?: number;
  tsl_move?: number;
  tsl_stop?: number | null;
  /** "AUTO" = the net's numbers worked out from the bots' own recent days, "STEPS" = the numbers typed. */
  trail_mode?: "STEPS" | "AUTO";
  /** The automatic loss quit (4 × a usual good day) is switched on. */
  auto_loss?: boolean;
  /** The automatic numbers now (all_bots_guard.auto_rule), whichever mode is saved. */
  auto?: SafetyNetAuto;
  peak: number;
  floor: number | null;
  total: number;
  hit: "target" | "stop" | "time" | "trail" | "tsl" | null;
  halted_bots: number[];
  reason: string;
}

/** The automatic profit safety net's numbers: a usual good day (median best P&L of the last days) and its multiples. */
export interface SafetyNetAuto {
  usual: number | null;
  ready: boolean;
  days: { day: string; best: number }[];
  start: number | null;
  start2: number | null;
  keep2: number;
  loss: number | null;
  start_x: number;
  big_x: number;
  loss_x: number;
  window: number;
  need_days: number;
  up_days: number;
}

/** The safety net played on past days (all_bots_guard.try_days). */
/** One set of numbers played on past days ("Find the best numbers"; exact, as "Try it" / "Play it"). */
export interface BestSet<R> {
  rule: R;
  with_net: number;
  diff: number;
  worst: number;
  losing_days: number;
  closed_early: number;
  better: number;
  worse: number;
  /** beat holding in both halves of the days */
  holds: boolean;
}
export type SafetyNetJudge = "MOST" | "SAFEST" | "BALANCED";
export interface BestNumbers<R> {
  source: "market" | "replay";
  run: number | null;
  judge: SafetyNetJudge;
  days: number;
  hold: { total: number; worst: number; losing_days: number };
  tried: number;
  rows: BestSet<R>[];
  picks: Partial<Record<SafetyNetJudge, BestSet<R> | null>>;
  /** some set made more than holding every trade to the close */
  beats_hold: boolean;
  note: string | null;
  /** The safety net only: the best plain set as is, then its option combinations, best first (null = none tried). */
  options?: { base: BestSet<R>; rows: BestSet<R>[]; tried: number } | null;
  /** The safety net only: a wide loss quit beyond the deepest these days went (null = no day went under zero). */
  emergency?: EmergencyQuit | null;
}
export type EmergencyQuit = {
  stop: number;
  /** the lowest P&L of any of the days (negative), and the day */
  deepest: number;
  day: string | null;
  days: number;
  /** the days' usual lows as a loss quit on its own: days closed, and the change against holding */
  tighter: { stop: number; closed: number; diff: number }[];
};
/** The safety net's numbers; `from` / `strong_*` are its two options ("" / 0 = not set). */
export type SafetyNetRule = {
  stop: number;
  start: number;
  keep: number;
  start2: number;
  keep2: number;
  from?: string;
  strong_at?: string;
  strong_rs?: number;
  strong_keep?: number;
};
export type DayTslRuleSet = { sl: number; step: number; move: number };

/** One stock's best safety net from its own past P&L (backend stock_net.py). */
export type StockNetPick = {
  rule: SafetyNetRule;
  total: number;
  worst: number;
  diff: number;
  closed_early: number;
  better: number;
  worse: number;
  losing_days: number;
  holds: boolean;
};
/** One pullback-length row of a stock's "comes back after N candles" table (backend own_exit.py). */
export type OwnExitSurvival = { n: number; reached: number; recovered: number; pct: number | null; shrunk_pct: number | null };
/** A stock's learned levels: n candles, d depth in ATRs, t SMA 9 slope against in ATR per candle, u candles the slope stayed against. */
export type OwnExitLevels = { n: number; d: number; t: number; u: number };
export type OwnExitRow = {
  symbol: string;
  minutes: number;
  verdict: "USE" | "KEEP_COMMON" | "FEW";
  why: string;
  sessions: number;
  test_from: string | null;
  episodes: { recovered: number; reversed: number; open: number };
  survival: OwnExitSurvival[];
  usual: OwnExitLevels | null;
  q: number | null;
  need: number | null;
  weight: number | null;
  common: string;
  test: {
    trades: number; own_avg: number | null; common_avg: number | null; hold_avg: number | null;
    own_false: number; common_false: number; own_fired: number; common_fired: number;
  } | null;
  /** The canonical profile to save as the stock's own_exit_profile, "" when none. */
  profile: string;
  /** The learn date of the profile the bot holds for the stock now, or null. */
  in_use_asof: string | null;
  error?: string;
};
export type OwnExitView = {
  status: "IDLE" | "RUNNING" | "DONE" | "FAILED";
  done: number;
  total: number;
  errors: { symbol: string; error: string }[];
  /** `stopped`: the job was stopped early; only the stocks read by then are listed. */
  params: { bot?: number; bot_name?: string; days?: number; asof?: string; stopped?: boolean };
  mode: "PAPER" | "LIVE";
  started_at: string | null;
  finished_at: string | null;
  answer: string[];
  rows: OwnExitRow[];
};
export type OwnExitStart = { bot: number; symbols: string[]; days: number };

export type StockNetRow = {
  symbol: string;
  days: number;
  armed: boolean;
  hold: { total: number; worst: number; best: number; losing_days: number; day_best_avg: number; day_low_avg: number };
  /** The best single time of day to close it every day, against holding. */
  time: { at: string; total: number; worst: number; diff: number; losing_days: number } | null;
  pick: StockNetPick | null;
  picks: Partial<Record<SafetyNetJudge, StockNetPick | null>>;
  verdict: "NET" | "TIME" | "HOLD" | "AVOID" | "FEW";
  why: string;
  /** Its days, oldest first (stock_net.day_rows). Missing on an older server. */
  day_rows?: StockNetDay[];
};
/** One stock's day: held to the close, the day's best / worst P&L and when, the picked net's result (closed early at
 * `net_at` by the net or the loss quit; null without a pick) and the P&L at the best exit time. Before charges. */
export type StockNetDay = {
  day: string;
  close: number;
  best: number;
  best_at: string;
  low: number;
  low_at: string;
  net: number | null;
  net_at: string | null;
  net_kind: "net" | "loss" | null;
  at_time: number | null;
};
export type StockNetBest = {
  source: "market" | "replay";
  runs: number[];
  bot: number;
  mode: string;
  scope: "ARMED" | "ALL";
  judge: SafetyNetJudge;
  rows: StockNetRow[];
  answer: string[];
  totals: { stocks: number; judged: number; hold: number; best: number; diff: number };
  missing: string[];
  left_out: number;
  min_days: number;
};
export type SafetyNetSet = BestSet<SafetyNetRule>;
export type SafetyNetBest = BestNumbers<SafetyNetRule>;
/** The open-profit lock's numbers (open_lock_best.py): start ₹, keep %, second step ₹ (0 = none), keep %. */
export type OpenLockRule = { start: number; keep: number; start2: number; keep2: number };
export type OpenLockBest = BestNumbers<OpenLockRule> & { desk: string };
export type DayTslBest = BestNumbers<DayTslRuleSet>;

export interface SafetyNetTry {
  source: "market" | "replay";
  run: number | null;
  mode: "AUTO" | "STEPS";
  rows: {
    day: string;
    usual: number | null;
    best: number;
    low: number;
    close: number;
    result: number;
    closed_at: string | null;
    kind: "net" | "loss" | null;
    net: number | null;
    loss: number | null;
  }[];
  totals: { days: number; judged: number; waiting: number; hold: number; with_net: number; diff: number; closed_early: number; better: number; worse: number };
}

/** The day trailing stop in ₹: starts `sl` under ₹0, moves `move` up for each full `step` the day's best gains. */
export interface DayTslRule {
  sl: number;
  step: number;
  move: number;
}

/** The day trailing stop played on past days (all_bots_guard.try_tsl), with one day's lines for the chart. */
export interface DayTslTry {
  source: "market" | "replay";
  run: number | null;
  rule: DayTslRule;
  rows: { day: string; best: number; low: number; close: number; result: number; closed_at: string | null; kind: "tsl" | null; stop: number | null; stop_at_close: number | null }[];
  totals: { days: number; hold: number; with_tsl: number; diff: number; closed_early: number; better: number; worse: number };
  chart: { day: string; times: string[]; pnl: number[]; stop: (number | null)[]; hit: number | null } | null;
}

/** All-bots P&L alert levels (pnl_alerts.py): a message / call only, never a trade. */
export interface PnlAlertSettings {
  profit: number;
  loss: number;
  telegram: boolean;
  call: boolean;
  basis: "GROSS" | "NET";
  /** Today's P&L of bots 1-4 on that basis. */
  total?: number;
  /** Levels already alerted today ("profit" / "loss"), with when and the total then. */
  sent?: Record<string, { at: string; total: number }>;
}

/** News entries (news_entry.py): one bot enters at once on a strong, fresh headline. */
export interface NewsEntrySettings {
  /** 0 = off, else the bot (1-4) that takes news entries. */
  bot: number;
  impact: "LOW" | "MEDIUM" | "HIGH";
  /** FNO: any F&O stock (armed on the bot as "News"); ARMED: only stocks already armed there. */
  scope: "FNO" | "ARMED";
  max_age_min: number;
  max_day: number;
  /** The picked bot's PAPER / LIVE mode. */
  mode?: "PAPER" | "LIVE" | null;
  /** The latest headlines that qualified and what each did. */
  recent?: { at: string; bot: number; symbol: string; side: "BUY" | "SHORT"; impact: string; title: string; url?: string; result: string }[];
}

/** A settings file from Settings → Export (backend main.export_settings). */
export type SettingsFile = {
  kind: "paltra-settings";
  version: number;
  exported_at: string;
  server?: string;
  app_version?: string;
  desks: Record<
    string,
    {
      name: string;
      mode: "PAPER" | "LIVE";
      settings: Record<string, unknown>;
      stock_settings: Record<string, Record<string, unknown>>;
      trade_symbols: string[];
    }
  >;
  fast_bot?: Record<string, unknown>;
};

export type BotSummary = {
  bot: number;
  name: string;
  mode: "PAPER" | "LIVE";
  status: string;
  armed: string[];
  held: string[];
  trades_today: number;
  net_today: number;
  /** Today's P&L before charges (what the screens show). */
  gross_today?: number;
};

export type ChartPayload = {
  /** The stock drawn (the chart focus, or the one asked for). */
  symbol?: string;
  /** Minutes per candle the server sends (the bot's candle interval); 1 when absent. */
  candle_minutes?: number;
  /** Classic daily pivots from the previous session (pivots.py); null until that day is loaded. */
  pivots?: { day: string; p: number; r1: number; r2: number; s1: number; s2: number; cpr_high?: number; cpr_low?: number; cpr_width_pct?: number; pdh?: number; pdl?: number; pdc?: number } | null;
  pivot_target?: "OFF" | "R1" | "R2";
  candles: Candle[];
  markers: {
    time: number;
    direction: "LONG" | "SHORT";
    price: number;
    kind: "ENTRY" | "EXIT" | string;
    /** The trade's net P&L once it has closed, when the API sends it. */
    net_pnl?: number | null;
    /** The same before charges (what the screens show). */
    gross_pnl?: number | null;
    /** The trade's quantity, charges, entry reason and flip (so a past run's card needs no blotter row). */
    qty?: number | null;
    charges?: number | null;
    entry_reason?: string | null;
    flipped?: boolean;
    /** Only on EXIT markers: why the trade closed. */
    reason?: string | null;
    /** The trade's id inside its book: N-12 (NSE live), P-12 (simulation), R7-12 (replay run 7). */
    trade_ref?: string | null;
    /** True while the trade is still open. */
    open?: boolean;
  }[];
  entry_price: number | null;
  sl_trigger: number | null;
  target?: number | null;
  trailing?: boolean;
  tsl_step?: number | null;
  atr_multiplier?: number;
  blocked?: BlockedCross[];
  filters?: ChartFilters;
  /** Buyers' share of the waiting orders from the Most active scans (live and saved), oldest first; display only. */
  /** Saved Most active reads: buyers %, and volume vs usual (×) / money traded (₹ cr) when that read had them. */
  /** buy_qty / sell_qty: total quantity waiting to buy / sell (Groww's bid / ask total) at that read. */
  pressure?: { time: number; buy_pct: number; rvol?: number; value_cr?: number; buy_qty?: number; sell_qty?: number }[];
  /** Executed buy / sell shares per 1-minute candle, estimated (trade_flow.py); display only. */
  flow?: { time: number; buy: number; sell: number; src: "T" | "C" }[];
  /** "Executed volume only": what the bot decided at each window end it judged (entered / not taken and why); display only. */
  flow_decisions?: { end: number; text: string; buy?: number; level?: number; src?: string; side?: string }[];
  /** Simple order-flow check: what it read at each candle (kind "entry" at a signal, "exit" each candle in a trade). */
  gate_notes?: { end: number; kind: "entry" | "exit"; text: string; exec?: number; wait?: number; side?: string; ok?: boolean }[];
  /** The trend reading of a Trend quality stock at each candle close and what the bot did (trend_log.py; display only). */
  trend_reads?: TrendRead[];
  /** The bot's own note on each closed candle: why it did / did not order, or why no exit closed the trade
   * (candle_why.py; display only). */
  candle_notes?: CandleNote[];
};

export type TrendReadsResult = {
  run_id: number;
  /** saved = kept while the backtest played; after = worked out now from the candles; none = nothing saved. */
  source: "saved" | "after" | "none";
  rows: TrendRead[];
  stocks: { day: string; symbol: string; count: number }[];
  days: string[];
};

export type TradeRow = {
  id: number;
  date: string;
  symbol: string;
  /** The SMA bot that placed it (1 = main desk, 2-4 the extra bots). */
  bot?: number;
  direction: "LONG" | "SHORT";
  /** Flip strategy: the order went against the signal. */
  flipped?: boolean;
  qty: number;
  entry_time: string | null;
  entry_price: number;
  ma_cross_price: number;
  /** Entry versus the cross price, in points. Positive means a worse fill. */
  fill_lag_points?: number | null;
  atr_at_entry: number;
  /** null when the trade had no stop. */
  sl_trigger_price: number | null;
  stop_active?: boolean;
  /** Why the trade opened (SMA_CROSS, GAP_MODE, "JOIN_TREND:EXTREME_LIMIT", ...); null on older trades. */
  entry_reason?: string | null;
  /** Choppy or trending when it opened (stock_regime.py at entry); null on older trades. */
  entry_regime?: import("./trendAtEntry").TradeRegime | null;
  /** What the stock showed at the entry: executed buy % over the window before it and the latest waiting-orders read. */
  entry_flow?: { buy?: number; src?: string; from?: number; to?: number; wait_buy?: number; read_at?: number } | null;
  /** The same, read when the trade closed (over the executed volume exit's window, else the last 3 minutes). */
  exit_flow?: { buy?: number; src?: string; from?: number; to?: number; wait_buy?: number; read_at?: number } | null;
  /** Staged stop plan moves, "; " separated (stop_plan.py). */
  stop_log?: string | null;
  exit_time: string | null;
  exit_price: number | null;
  exit_reason: string | null;
  market_price?: number | null;
  mark_pnl?: number | null;
  gross_pnl: number | null;
  brokerage_and_taxes: number | null;
  net_pnl: number | null;
  /** The server's P&L after charges, kept when `net_pnl` is turned to before charges (pnlBasis.tradeBeforeCharges). */
  net_after?: number | null;
  points: number | null;
  mode: string;
  /** The replay run a REPLAY trade belongs to. */
  run_id?: number | null;
  /** Number inside its own book (NSE live, simulation, or one replay run). */
  book_seq?: number | null;
  /** The id people see: N-12 (NSE live), P-12 (simulation), R7-12 (replay run 7). */
  trade_ref?: string | null;
  /** Settings the bot used for this trade, when the API records them. */
  strategy?: Record<string, string | number | boolean | null> | null;
  /** Highest / lowest price while the trade was open (so far, while it is). */
  max_high?: number | null;
  max_low?: number | null;
};

/**
 * Rupee P&L the trade would have shown at `price` (before charges): the
 * points in its favour times its quantity. Used for the max high / max low.
 */
export function pnlAtPrice(trade: Pick<TradeRow, "direction" | "entry_price" | "qty">, price: number | null | undefined): number | null {
  if (price == null || !Number.isFinite(price) || !Number.isFinite(trade.entry_price)) return null;
  const points = trade.direction === "SHORT" ? trade.entry_price - price : price - trade.entry_price;
  return points * (trade.qty || 0);
}

export type TradeBookMode = "PAPER" | "LIVE" | "REPLAY" | "RESEARCH" | "MCX";

/** One commodity the MCX desk can trade, and the contract it quotes for it. */
export type McxContractInfo = {
  symbol: string;
  name: string;
  group: string;
  unit: string;
  lot_text: string;
  multiplier: number;
  tick: number;
  trading_symbol: string | null;
  expiry: string | null;
  days_left: number | null;
  margin_pct: number;
  margin_lot: number | null;
};
export type McxDeskInfo = {
  feed: { kind: string; error: string | null };
  market: { open: boolean; ist: string; open_ist: string; close_ist: string; next_open_ist: string; minutes_to_close: number | null };
  supported: { symbol: string; name: string; group: string; lot_text: string; multiplier: number }[];
  contracts: McxContractInfo[];
};

/** One row of the MCX scanner (backend mcx_scan.py). */
export type McxScanRow = {
  symbol: string;
  name: string;
  group: string;
  unit: string;
  lot_text: string;
  multiplier: number;
  tick: number;
  margin_pct: number;
  trading_symbol: string | null;
  expiry: string | null;
  days_left: number | null;
  ltp: number | null;
  minutes: number;
  ready: boolean;
  lot_value?: number;
  margin_lot?: number;
  day_high: number | null;
  day_low: number | null;
  day_range_pct: number | null;
  day_move_pct?: number | null;
  crosses_today?: number;
  minutes_since_last_cross?: number | null;
  last_cross_direction?: string | null;
  score?: string;
  trend?: string | null;
  trend_score?: number;
  trend_checks?: Record<string, boolean>;
  sma_gap_pct?: number | null;
  vwap?: number | null;
  rvol?: number | null;
  fresh?: string | null;
  phase?: string | null;
  phase_since_ts?: number | null;
  phase_move_pct?: number | null;
  phase_early?: boolean;
  speed_pct_per_min?: number | null;
  side?: string | null;
  cross?: { state: string; side: string; minutes_to_cross: number | null; crossed_candles_ago: number | null; gap_pct: number } | null;
  atr?: number | null;
  atr_pct?: number | null;
  atr_lot?: number | null;
};
export type McxScanView = {
  state: "IDLE" | "RUNNING" | "DONE" | "FAILED";
  error: string | null;
  rows: McxScanRow[];
  minutes: number;
  sma_fast: number;
  sma_slow: number;
  done: number;
  total: number;
  started_at: number | null;
  finished_at: number | null;
  source: string | null;
  feed: { kind: string; error: string | null };
  market: McxDeskInfo["market"];
  symbols: string[];
  sizes: number[];
  armed: string[];
  held: string[];
  started?: boolean;
};

/** Each distinct strategy is sent once; rows point at it by index. */
type TradeBookPayload = {
  mode: TradeBookMode;
  total: number;
  rows: (Omit<TradeRow, "strategy"> & { strategy_ref: number | null })[];
  strategies: NonNullable<TradeRow["strategy"]>[];
};

export type TradeBook = { total: number; rows: TradeRow[] };

export type ReplayStatus = "IDLE" | "LOADING" | "PLAYING" | "PAUSED" | "FINISHED" | "ERROR";

/** One candle size's read from the trailing stop calculator (tsl_calc.py). */
export type TslCalcRow = {
  minutes: number;
  candles: number;
  atr: number | null;
  avg_range: number | null;
  atr_pct?: number;
  stop?: number | null;
  trail?: number | null;
  target?: number | null;
  stop_pct?: number | null;
  trail_pct?: number | null;
  target_pct?: number | null;
};
export type TslCalcResult = {
  symbol: string;
  price: number | null;
  as_of?: string | null;
  atr_period?: number;
  multiples?: { stop: number; trail: number; target: number };
  sizes: TslCalcRow[];
  source?: "bot tape" | "groww";
  error?: string;
};

export type TslBasketRow = {
  symbol: string;
  price: number | null;
  atr: number | null;
  atr_pct?: number;
  candles?: number;
  stop?: number;
  trail?: number;
  target?: number;
  stop_pct?: number;
  trail_pct?: number;
  target_pct?: number;
  /** ₹ the price must go your way before the trailing stop reaches the entry. */
  breakeven_after?: number | null;
  breakeven_after_pct?: number | null;
  /** The smart stop's room for this stock today, for a buy and a sell (its own recovered dips). */
  smart_long?: { pct: number; rs: number; samples: number; source: "dips" | "atr" | "floor" };
  smart_short?: { pct: number; rs: number; samples: number; source: "dips" | "atr" | "floor" };
  note?: string;
};
export type TslBasketResult = {
  desk: string;
  bot_name: string;
  mode: "PAPER" | "LIVE";
  bot_candle: number;
  minutes: number;
  atr_period: number;
  multiples: { stop: number; trail: number; target: number };
  stocks: TslBasketRow[];
  sized: number;
  /** One common % for every stock (the median of their own %), and what it means for each. */
  percent: {
    stop_pct: number;
    trail_pct: number;
    target_pct: number;
    breakeven_after_pct: number | null;
    per_stock: {
      symbol: string;
      price: number;
      stop: number;
      trail: number;
      target: number;
      stop_atr: number | null;
      fit: "tight" | "wide" | "fits" | "unknown";
      breakeven_after: number | null;
    }[];
    tight: string[];
    wide: string[];
  } | null;
  downloaded: string[];
  failed: Record<string, string>;
};

/** Realistic fills for backtests (fill_model.py). Costs are in bps of the price (1 bps = ₹10 on ₹1 lakh). */
export type FillModelStock = {
  spread: number | null;
  ticks: number;
  entry: number | null;
  entry_n: number;
  exit: number | null;
  exit_n: number;
  stop: number | null;
  stop_n: number;
  wait_buy: number | null;
  wait_sell: number | null;
};
export type FillModelView = {
  on: boolean;
  learned_at: string | null;
  defaults: { spread?: number | null; entry?: number | null; exit?: number | null; stop?: number | null };
  stocks: Record<string, FillModelStock>;
  summary: Record<string, number>;
  answer: string[];
  running: boolean;
  error: string;
};

/** Backtests in their own process (replay_worker.py): the switch and how the process is doing. */
export type ReplayWorkerStatus = {
  on: boolean;
  state: "off" | "starting" | "ready" | "down" | "failed";
  saved: boolean;
  forced: "on" | "off" | null;
  pid: number | null;
  restarts: number;
  error: string;
  /** False off the main desk (the scanner and the backtest server have no such switch). */
  available: boolean;
};

export type HandoffReturn = {
  on: boolean;
  at: string;
  /** UNARM = taken off Bot 2 / Bot 3 after the close (default); BACK = sent back to the bot it came from. */
  mode: "UNARM" | "BACK";
  /** Stocks handed off and not yet sent back: where they came from and which bot has them now. */
  moved: Record<string, { origin: number; on: number; at: string }>;
  last: { at: string; lines: string[] } | [];
};

export type ReplayInfo = {
  /** Another market's replay ("MCX": the MCX desk's backtests); where its candles came from; when its day ends (HH:MM IST). */
  market?: string | null;
  feed?: string | null;
  session_end?: string;
  status: ReplayStatus;
  date: string | null;
  start: string;
  /** ISO time on the replayed day. */
  clock: string | null;
  /** Where a seek is heading (ISO), while the replay fast-forwards or replays the day to it; else null. */
  seeking?: string | null;
  speed: number;
  effective_speed: number;
  speeds: number[];
  symbols: string[];
  skipped: string[];
  loaded: number;
  total: number;
  error: string;
  /** Last day of the run (same as `date` for a one-day replay). */
  end_date?: string | null;
  /** Trading days the run plays, in order. */
  days?: string[];
  day_index?: number;
  days_total?: number;
  run_id?: number | null;
  /** The SMA bot whose settings the replay plays (1 = main desk, 2-4). */
  bot?: number;
  bot_name?: string;
  /** Bot 5 only: the Bot 1-4 replay this tab follows (its fast-mover hand-offs to Bot 5). */
  follows?: number | null;
  /** Played hand-offs (handoff_chain.py): which bot each handed-off stock plays as now, and each hand-off. */
  chain?: {
    on_bot: Record<string, number>;
    log: { at: string; day: string; symbol: string; from_bot: number; to_bot: number }[];
    return_eod: boolean;
  } | null;
  /** Scalp-pick runs: the rule and each day's picks (date -> picks, best first). */
  pick_rule?: ScalpPickRule | null;
  picks?: Record<string, ScalpPick[]>;
  /** Auto-arm replay: how far the arm-minute reads have got, e.g. "day 1 of 5 (2026-11-13): reading 10:35". */
  finding?: string | null;
  /** What the backtest waits for before it loads: memory other heavy jobs are using. */
  waiting?: string | null;
};

/** The rule a pick run recorded (`scalp_pick` in the run's settings). `kind` says which backtest picked: absent =
 * the Scalp page's scalp picks (scalp_picks.py), `TREND` = strong-trend picks (trend_picks.py), `ACTIVE` = Most active
 * picks (active_picks.py); each kind keeps its own fields, so read them by kind. */
/** Ranking columns of the saved-scan backtest (backend saved_picks.COLUMNS). */
export type SavedScanColumn =
  | "rvol" | "value" | "buyers" | "sellers" | "imbalance" | "exec_buyers" | "exec_sellers"
  | "move" | "up" | "down" | "speed" | "vwap" | "range";

/** A Cross scan backtest's start (backend cross_picks.py, main.CrossPickStart). */
export type CrossPickBody = {
  date: string;
  end_date: string;
  /** The stocks a day without a saved scan is worked out on. */
  universe: string[];
  source: "BOTH" | "SAVED" | "CANDLES";
  first: string;
  last: string;
  every_min: 5 | 10 | 15 | 30 | 60;
  state: "APPROACHING" | "CROSSED" | "ANY";
  side: "BOTH" | "BULLISH" | "BEARISH";
  within_min: number;
  minutes: 1 | 2 | 3 | 5 | 10 | 15;
  top_n: number;
  qty: number;
  price_min: number;
  price_max: number;
  bot: number;
  play_handoffs: boolean;
  day_cap: boolean;
  /** Also trade the bot's armed stocks, from 09:15 (backend replay.armed_part). */
  with_armed?: boolean;
  price_basis?: PriceBasis;
  speed?: number;
};

/** What the Turning and one-way price backtests, and their past-day lists, share (backend day_picks.py). */
export type DayPickBody = {
  date: string;
  end_date: string;
  /** The stocks a day is worked out on. */
  universe: string[];
  source: "CANDLES" | "SAVED" | "BOTH";
  first: string;
  last: string;
  every_min: 5 | 10 | 15 | 30 | 60;
  price_min: number;
  price_max: number;
  /** The backtest only. */
  enter?: "WAIT" | "WITH" | "AGAINST";
  top_n?: number;
  qty?: number;
  bot?: number;
  play_handoffs?: boolean;
  day_cap?: boolean;
  with_armed?: boolean;
  price_basis?: PriceBasis;
  speed?: number;
};
/** Turning (backend turn_picks.py): the scan's own choices. */
export type TurnPickFields = {
  side: "BOTH" | "LONG" | "SHORT";
  minutes: number;
  count: number;
  rule: TurnRule;
  need_fast: boolean;
  look: TurnLook;
  v_min: number;
  sma_fast: number;
  sma_slow: number;
  min_trend: number;
  within_min: number;
};
/** Price moves one way (backend one_way_picks.py). */
export type OneWayPickFields = { side: "BOTH" | "UP" | "DOWN"; min_move: number; max_back: number; max_turn: number };
export type PickHistoryKind = "turn" | "oneway";
/** One stock on one past day: when the list first showed it and what the price did after, + = the way it was going. */
export type PickHistoryRow = {
  day: string;
  symbol: string;
  at: string;
  way: "LONG" | "SHORT";
  why: string;
  saved: boolean;
  price: number;
  after_30: number | null;
  after_60: number | null;
  close_pct: number;
  best_pct: number;
  best_at: string;
  worst_pct: number;
  /** Turning. */
  trend_candles?: number;
  counter_candles?: number;
  v_sharp?: number | null;
  minutes_to_cross?: number | null;
  crossed_at?: string | null;
  /** One way. */
  move_pct?: number;
  back_share?: number;
  turn_pct?: number | null;
  reversed_at?: string | null;
};
export type PickHistoryView = {
  kind: PickHistoryKind;
  status: "IDLE" | "RUNNING" | "DONE" | "FAILED";
  note: string | null;
  done: number;
  total: number;
  failed: number;
  errors: { symbol: string; error: string }[];
  report: {
    params: Record<string, string | number | boolean | null>;
    days: string[];
    notes: Record<string, string>;
    answer: string[];
    finished_at: string;
    /** Left out while the list is being worked out. */
    rows?: PickHistoryRow[];
  } | null;
};

/** One-sided backtest (backend one_sided_picks.py): each day's stocks that went one-sided in the saved Most active scans. */
export type OneSidedPickBody = {
  date: string;
  end_date: string;
  first: string;
  last: string;
  /** One-sided groups that count; empty = all of them. */
  groups: string[];
  side: "BOTH" | "BUY" | "SELL";
  heavy: number;
  near: number;
  top_n: number;
  qty: number;
  min_value_cr: number;
  price_min: number;
  price_max: number;
  /** WAIT = armed for the bot's own signal; WITH / AGAINST = entered at once the orders' way / the other way. */
  enter: "WAIT" | "WITH" | "AGAINST";
  bot: number;
  play_handoffs: boolean;
  day_cap: boolean;
  /** Also trade the bot's armed stocks, from 09:15 (backend replay.armed_part). */
  with_armed?: boolean;
  price_basis?: PriceBasis;
  speed?: number;
};

/** What a past headline was tagged (backend news_events.TAGS): its impact and whether it is good or bad news. */
export type NewsTagCode = "HIGH_POSITIVE" | "HIGH_NEGATIVE" | "MEDIUM_POSITIVE" | "MEDIUM_NEGATIVE" | "LOW_POSITIVE" | "LOW_NEGATIVE";

export type NewsReadBody = { date: string; end_date: string; universe: string[]; google: boolean };

/** One past headline as the news backtest reads it. */
export type PastNews = {
  symbol: string;
  at: string;
  title: string;
  detail?: string | null;
  url?: string | null;
  source: string;
  tag: NewsTagCode;
  /** The words that gave it its tag. */
  words: string;
};

/** The past news read last, or how far the read has got (backend news_events.NewsReader). */
export type NewsReadView = {
  status: "IDLE" | "READING" | "DONE" | "STOPPED" | "ERROR";
  start?: string;
  end?: string;
  stocks?: number;
  google?: boolean;
  done?: number;
  total?: number;
  step?: string;
  error?: string;
  counts?: Record<NewsTagCode | "NEUTRAL", number>;
  /** Per calendar day: every NSE filing, and the ones about the asked stocks. */
  days?: Record<string, { filings: number; yours: number }>;
  /** Days NSE did not answer for, with why. */
  failed?: Record<string, string>;
  notes?: string[];
  items?: PastNews[];
  /** Older headlines not sent to the page. */
  more?: number;
};

/** News backtest (backend news_picks.py, main.NewsPickStart). */
export type NewsPickBody = NewsReadBody & {
  tags: NewsTagCode[];
  /** WITH = the news' way, AGAINST = the other way, WAIT = armed only, the bot waits for its own signal. */
  enter: "WITH" | "AGAINST" | "WAIT";
  overnight: boolean;
  session: boolean;
  last: string;
  delay: number;
  hold_min: number;
  only: boolean;
  max_move: number;
  /** Skip when the price went this % or more against the order in the 15 minutes before it, 0 = off. */
  max_against: number;
  top_n: number;
  qty: number;
  price_min: number;
  price_max: number;
  until?: string | null;
  bot: number;
  play_handoffs: boolean;
  day_cap: boolean;
  with_armed?: boolean;
  price_basis?: PriceBasis;
  speed?: number;
};

/** What each tag made in a news backtest, and each headline's own trade (news_picks.result), on the run detail only. */
export type NewsRunResult = {
  tags: {
    tag: NewsTagCode;
    label: string;
    headlines: number;
    traded: number;
    wins: number;
    win_pct: number | null;
    gross: number;
    net: number;
    /** Average result per trade in % of its value, before charges. */
    avg_pct: number | null;
    best: number | null;
    worst: number | null;
  }[];
  headlines: {
    day: string;
    symbol: string;
    tag: NewsTagCode;
    side: "LONG" | "SHORT";
    /** The minute it could be traded from. */
    at: string;
    news_at: string;
    title: string;
    url?: string | null;
    source?: string | null;
    trades: number;
    open: number;
    gross: number;
    net: number;
    pct: number | null;
    entry: string | null;
    exit: string | null;
    exit_reason: string | null;
    /** Why it was not traded. */
    note: string | null;
  }[];
  left_out: { day: string; symbol: string; tag: NewsTagCode; at: string; news_at: string; title: string; why: string }[];
  /** Trades the news did not open (the bot's own signals, armed stocks). */
  other: { trades: number; gross: number; net: number } | null;
};

export type ScalpPickRule = {
  kind?: "TREND" | "ACTIVE" | "AUTOARM" | "SAVED" | "CROSS" | "ONESIDED" | "TURN" | "ONEWAY" | "NEWS";
  pick_time: string;
  /** The run saved the stocks it picks from, so a run cut short can be resumed (runs started since this was added). */
  resumable?: boolean;
  top_n: number;
  /** Scalp picks only. */
  min_atr_pct?: number;
  min_value_cr?: number;
  require_bias?: boolean;
  /** Strong-trend picks only. */
  direction?: TrendPickDirection;
  minutes?: number;
  /** Most active picks only. */
  rank?: ActivePickRank;
  bias?: ActivePickBias;
};

/** One day's pick. The fields differ by `ScalpPickRule.kind`, so every number is optional. */
export type ScalpPick = {
  symbol: string;
  /** Scalp picks: the scalp score and the bias. */
  score?: number | null;
  bias?: "LONG" | "SHORT" | "NONE" | null;
  atr_pct?: number | null;
  value_cr?: number | null;
  move_5m_pct?: number | null;
  /** Strong-trend and Most active picks: the side traded. */
  side?: "LONG" | "SHORT" | null;
  /** Strong-trend picks. */
  trend?: string | null;
  trend_score?: number | null;
  day_move_pct?: number | null;
  /** Most active picks. */
  rvol?: number | null;
  change_pct?: number | null;
  speed_pct_min?: number | null;
  ltp?: number | null;
  /** Auto-arm replay: the minute the stock was armed (HH:MM), which scan found it and why. */
  at?: string | null;
  source?: string | null;
  why?: string | null;
};

export type ReplayDayRow = {
  date: string;
  trades: number;
  wins: number;
  losses: number;
  profit: number;
  loss: number;
  gross: number;
  charges: number;
  net: number;
  cumulative: number;
};

export type ReplayRunTotals = {
  trades: number;
  wins: number;
  losses: number;
  profit: number;
  loss: number;
  gross: number;
  charges: number;
  net: number;
  win_rate: number;
  max_drawdown: number;
  green_days: number;
  red_days: number;
  /** The profit days and the loss days each added up on its own (after charges; `_gross` before them). */
  day_profit?: number;
  day_loss?: number;
  day_profit_gross?: number;
  day_loss_gross?: number;
  green_days_gross?: number;
  red_days_gross?: number;
};

/** One stock's share of a run: its totals and its own day-wise P&L. */
export type ReplayStockRow = {
  symbol: string;
  totals: ReplayRunTotals;
  days: ReplayDayRow[];
  /** Settings on the stock's first trade (it may have its own); null if it never traded. */
  strategy: Record<string, string | number | boolean | null> | null;
};

/** The most money a run had in open trades at one moment (entry price × qty, full value). */
export type ReplayCapitalPeak = {
  peak_value: number;
  /** ISO time of the peak (replay clock), null when the run never traded. */
  peak_at: string | null;
  /** Positions open at the peak. */
  peak_positions: number;
};

export type ArmLogRow = {
  id: number;
  at: string;
  symbol: string;
  /** ARM / UNARM, or ARMED (already armed when the app started). */
  action: "ARM" | "UNARM" | "ARMED";
  source: string | null;
  mode: string | null;
};

export type ArmLogDay = {
  desk: string;
  day: string;
  rows: ArmLogRow[];
  /** Each stock's armed stretches that day (HH:MM:SS IST). */
  stocks: { symbol: string; spans: { from: string; to: string }[] }[];
};

/** One saved Most active read of a stock (pressure_exit.series point). */
export interface MarketRead {
  time: number;
  buy_pct: number;
  rvol?: number;
  value_cr?: number;
}

/** Where a backtest was started from (backend run_source.ORIGINS); saved on the run. */
export type ReplayOrigin =
  | "replay" | "scalp_arm" | "strategy_lab" | "scan_trade" | "stock_rank" | "pick_compare" | "daily" | "queue"
  | "queue_schedule" | "live_compare" | "mcp";

/** What a run is and where it came from (run_source.describe): e.g. "Auto-arm · Most active", via "Backtest queue". */
export type ReplayRunSource = { code: string; label: string; via: string | null };

/** One stretch of a carried-on run: the days as first started, then each Carry on (replay.run_parts). */
export type ReplayRunPart = {
  part: number;
  kind: "START" | "CARRIED_ON";
  played_at: string | null;
  first_day: string;
  last_day: string;
  days: number;
  days_done: number;
  trades: number;
  wins: number;
  green_days: number;
  green_days_gross: number;
  gross: number;
  net: number;
  run_gross: number;
  run_net: number;
};

export type ReplayRun = {
  id: number;
  /** A carried-on run's stretches (none for a run never carried on). */
  parts?: ReplayRunPart[];
  /** Where the run came from (Most active auto-arm, Trend quality picks, Strategy lab, ...). Display only. */
  source?: ReplayRunSource;
  /** The completed run this one was started from (Run again / Queue again); display only. */
  from_run?: number | null;
  /** The person's own notes on the run (PUT /api/replay/runs/{id}/note); display only. */
  note?: string;
  /** Starred by the person (PUT /api/replay/runs/{id}/favorite); display only. */
  favorite?: boolean;
  created_at: string | null;
  start_date: string;
  end_date: string;
  start_time: string;
  symbols: string[];
  /** Snapshot of the strategy settings the run used. */
  settings: Record<string, string | number | boolean | null>;
  status: "RUNNING" | "FINISHED" | "STOPPED" | "INTERRUPTED";
  days_total: number;
  days_done: number;
  totals: ReplayRunTotals;
  /** The different quantities its trades were sized at, smallest first, with how many trades used each. */
  quantities?: { qty: number; trades: number }[];
  /** Money in open trades at the run's busiest moment, and each day's own peak. */
  capital?: ReplayCapitalPeak & { days: (ReplayCapitalPeak & { date: string })[] };
  /** Played hand-offs (handoff_chain.py): closed trades per bot they were played as (Bot 2, Bot 3). */
  handoffs?: { bot: number; trades: number; stocks: number; gross: number; net: number; wins: number }[] | null;
  /** The fast-mover hand-off's part (fast_bot.py): trades cut on this bot, and the ones played on with Bot 5's settings. */
  fast_move?: { cut: number; cut_gross: number; trades: number; gross: number; net: number; wins: number } | null;
  /** Splits and bonuses of the run's stocks and the price it played them at (split_adjust.py); null = none. */
  prices?: {
    basis: PriceBasis;
    splits: { symbol: string; ex: string; factor: number; text: string }[];
    note?: string | null;
  } | null;
  /** Stocks the run could never pick or trade because Groww sent no candles for them (replay.not_loaded). */
  not_loaded?: { count: number; of: number | null; stocks: string[]; why: string | null } | null;
  /** Realistic fills (fill_model.py): set when the run paid the learned costs; `cost` = ₹ against the plain fills. */
  fills?: {
    learned_at: string | null;
    stocks: number;
    fills: number;
    cost: number;
    by: Record<string, { fills: number; cost: number }>;
  } | null;
  days?: ReplayDayRow[];
  /** Per-stock split, on the run detail only. */
  stocks?: ReplayStockRow[];
  /** Closed trades by the trend at entry (handoff_log.by_regime), on the run detail only. */
  by_regime?: TrendGroupRow[];
  /** Closed trades by trending / fading at entry (handoff_log.by_gap: the SMA gap rule), on the run detail only. */
  by_gap?: GapGroupRow[];
  /** A news backtest's result per tag and per headline, on the run detail only. */
  news?: NewsRunResult;
  /** Where each stock was handed during the run (handoff_log.rows), on the run detail only. */
  handoff_trail?: HandoffRow[];
  /** Each day's highest / lowest P&L (closed + open) on the run's P&L log, with when and which came first. */
  day_swings?: Record<string, DaySwing>;
};

/** One replayed day's P&L swing (open_pnl_log.replay_swings): before charges, and after (`_net`). */
export type DaySwing = {
  high: number;
  high_at: string;
  low: number;
  low_at: string;
  first: "HIGH" | "LOW" | null;
  high_net: number;
  high_net_at: string;
  low_net: number;
  low_net_at: string;
  first_net: "HIGH" | "LOW" | null;
  last: number;
  last_at: string;
  points: number;
};

/** One trade's P&L through its life (trade_curve.py): ["HH:MM", P&L before charges] points, the entry at 0 and a closed
 * trade's exit at its booked P&L. `src`: the minute P&L log, the 1-minute candles, or only the entry and exit ("ends"). */
export type TradeCurve = { pts: [string, number][]; src: "log" | "candles" | "ends" | "none"; open: boolean };

/** One group of closed trades by trending / fading at entry (the SMA gap rule). */
export type GapGroupRow = Omit<TrendGroupRow, "group"> & { group: import("./trendAtEntry").GapGroup };

/** One group of closed trades by the trend at entry. */
export type TrendGroupRow = {
  group: import("./trendAtEntry").TrendGroup;
  label: string;
  trades: number;
  wins: number;
  win_pct: number | null;
  gross: number;
  net: number;
};

/** One hand-off of a stock between the SMA bots (handoff_log.py). */
export type HandoffRow = {
  id: number;
  at: string | null;
  day: string;
  mode: string;
  run_id: number | null;
  from_bot: number;
  to_bot: number;
  symbol: string;
  kind: "RECOVERY" | "VTURN_LOSS" | "BREAKOUT" | "FAST_MOVE" | "FAST_BACK" | string;
  kind_words: string;
  why: string | null;
  result: string | null;
  moved: boolean;
  trade_id: number | null;
  regime: import("./trendAtEntry").TradeRegime | null;
  /** In a run's detail only (handoff_log.with_pnl): the trade the sending bot closed for it, and the first trade
   * the receiving bot's settings opened on that stock after it. */
  from_trade?: HandoffTrade | null;
  to_trade?: HandoffTrade | null;
};

export type HandoffTrade = {
  trade_id: number;
  side: string;
  entry_time: string | null;
  exit_time: string | null;
  exit_reason: string | null;
  gross: number;
  net: number;
};

/** One run's numbers in a backtest comparison (GET /api/replay/compare), on the basis asked (before / after charges). */
export type CompareMetrics = {
  trades: number;
  wins: number;
  losses: number;
  win_rate: number | null;
  pnl: number;
  profit: number;
  loss: number;
  charges: number;
  /** Profit ÷ loss; null with no losing trade (`no_loss` then says there was profit and no loss). */
  profit_factor: number | null;
  no_loss: boolean;
  avg_trade: number | null;
  days: number;
  avg_day: number | null;
  green_days: number;
  red_days: number;
  green_pct: number | null;
  /** The biggest fall of the day-by-day running total (≤ 0). */
  max_drawdown: number;
  best_day: { date: string; pnl: number } | null;
  worst_day: { date: string; pnl: number } | null;
  stocks: number;
  stocks_profitable: number;
};

export type CompareHeadToHead = { won: number; lost: number; tied: number; days: number };

export type CompareRank = {
  run_id: number;
  /** On the common ground (the days and stocks every run played). */
  metrics: CompareMetrics;
  /** Over everything this run finished. */
  metrics_all: CompareMetrics;
  days_won: number;
  stocks_won: number;
  /** 1 = best on that measure (pnl, green_pct, max_drawdown, profit_factor, avg_trade, days_won). */
  places: Record<string, number>;
  avg_place: number | null;
  rank: number | null;
  vs_base: { pnl_diff: number; trades_diff: number; head_to_head: CompareHeadToHead };
};

export type CompareCell = { pnl: number; trades: number; wins?: number } | null;

export type CompareVerdict = {
  best: number | null;
  runner_up?: number | null;
  lead?: number | null;
  head_to_head?: CompareHeadToHead | null;
  /** How clearly the best beat the runner-up day by day. */
  confidence?: "clear" | "likely" | "close" | "too_few";
  most_pnl?: number | null;
  steadiest?: number | null;
  smallest_drop?: number | null;
  best_per_trade?: number | null;
  most_days_won?: number | null;
  lean?: {
    stock: { symbol: string; pnl: number; share: number } | null;
    day: { date: string; pnl: number; share: number } | null;
  };
  /** all_lost, leans_on_stock, leans_on_day, few_days, few_trades, nothing_to_compare. */
  warnings: string[];
  good_on_all?: string[];
  bad_on_all?: string[];
};

/** One closed trade of a compared run (backend/backtest_detail.py). `pnl` follows the basis asked for. */
/** A trade's saved reading (flow_exit.entry_reads): `buy` executed buy % over `from`..`to` (epoch s), `src` T ticks /
 * C candle shape; `wait_buy` waiting buy % of the Most active read at `read_at`. */
export type CmpFlow = { buy?: number; src?: string; from?: number; to?: number; wait_buy?: number; read_at?: number };
export type CmpTrade = {
  id: number;
  run_id: number;
  date: string;
  symbol: string;
  side: "LONG" | "SHORT";
  qty: number;
  entry_at: string;
  exit_at: string;
  entry_ts: number;
  exit_ts: number;
  entry_price: number | null;
  exit_price: number | null;
  gross: number;
  net: number;
  pnl: number;
  entry_reason: string;
  exit_reason: string;
  hold_min: number;
  best_pts: number | null;
  worst_pts: number | null;
  trend: string | null;
  /** What the bot read at the entry / exit (saved on the trade): executed buy % over a window, latest waiting buy %. */
  entry_flow?: CmpFlow | null;
  exit_flow?: CmpFlow | null;
  /** Buyers' share of the waiting orders in the latest saved Most active read before the entry (0-100). */
  buy_pct: number | null;
  rvol: number | null;
  value_cr: number | null;
  read_at?: string;
};
export type CmpReasonRow = { name: string; trades: number; wins: number; losses: number; pnl: number; avg_hold: number | null };
export type CmpStats = {
  trades: number;
  wins: number;
  losses: number;
  flat: number;
  win_rate: number | null;
  pnl: number;
  avg_win: number | null;
  avg_loss: number | null;
  stocks: number;
  stocks_won: number;
  stocks_lost: number;
  avg_hold: number | null;
  median_hold: number | null;
  avg_hold_win: number | null;
  avg_hold_loss: number | null;
  longs: number;
  long_wins: number;
  long_pnl: number;
  shorts: number;
  short_wins: number;
  short_pnl: number;
  best_trade: { symbol: string; date: string; pnl: number } | null;
  worst_trade: { symbol: string; date: string; pnl: number } | null;
  by_entry: CmpReasonRow[];
  by_exit: CmpReasonRow[];
};
export type CmpBrief = {
  date: string;
  symbol: string;
  side: "LONG" | "SHORT";
  entry_at: string;
  exit_at: string;
  entry_reason: string;
  exit_reason: string;
  hold_min: number;
  pnl: number;
};
export type CmpPair = { a: CmpBrief; b: CmpBrief; diff: number };
/** How far another run took the base run's trades (a = the base, b = the other run). */
export type CmpOverlap = {
  tol_min: number;
  same: number;
  opposite: number;
  only_a: number;
  only_b: number;
  union: number;
  rate: number | null;
  same_exit: number;
  diff_exit_reason: number;
  diff_exit_time: number;
  same_pnl_a: number;
  same_pnl_b: number;
  opposite_pnl_a: number;
  opposite_pnl_b: number;
  only_a_pnl: number;
  only_b_pnl: number;
  /** Run B's entry fill against run A's on the same trades, ₹ a share (+ = worse) and in total; minutes apart. */
  entry_worse_rs?: number | null;
  entry_worse_total?: number | null;
  entry_later_min?: number | null;
  exit_later_min?: number | null;
  stocks_both: number;
  stocks_only_a: string[];
  stocks_only_b: string[];
  apart: CmpPair[];
  apart_total: number;
  opposite_rows: CmpPair[];
  only_a_rows: CmpBrief[];
  only_b_rows: CmpBrief[];
};
export type CompareDetail = {
  runs: number[];
  /** With a live book in the comparison: the real days every run is read on (else empty). */
  days?: string[];
  labels?: Record<string, string>;
  base: number;
  basis: "gross" | "net";
  match_min: number;
  stats: Record<string, CmpStats>;
  overlap: Record<string, CmpOverlap>;
  takeaways: { tone: "good" | "bad" | "info"; title: string; text: string }[];
  trades: CmpTrade[];
  trades_total: number;
  reads: number;
};
export type CompareStockDay = {
  symbol: string;
  day: string;
  runs: { run_id: number; trades: CmpTrade[]; curve: { t: string; pnl: number }[] }[];
  pressure: { t: string; buy_pct: number }[];
};

export type BacktestCompare = {
  basis: "gross" | "net";
  base: number;
  made_at?: string;
  runs: {
    /** Negative = a bot's own book of real days (live_book.py), not a backtest run. */
    id: number;
    kind?: "replay" | "live";
    /** "#12", or the live book's name ("Bot 1 NSE live · 17 Nov"). */
    label?: string;
    /** Live books: how many different strategy snapshots its trades were opened with (settings changed, or per stock). */
    settings_variants?: number | null;
    status: string;
    start_date: string;
    end_date: string;
    created_at: string | null;
    days_total: number;
    days_done: number;
    finished_days: number;
    symbols: string[];
    bot: number;
    bot_name: string;
    /** The settings the run played (without the big lists it keeps for Resume and the hand-offs). */
    settings: Record<string, string | number | boolean | null>;
  }[];
  ground: {
    days: string[];
    stocks: string[];
    days_filtered: boolean;
    stocks_filtered: boolean;
    notes: { code: "no_finished_day" | "no_common_days" | "different_days" | "no_common_stocks" | "different_stocks"; runs?: number[]; days?: number; stocks?: number }[];
  };
  /** Ranked best first. */
  overall: CompareRank[];
  verdict: CompareVerdict;
  curve: { days: string[]; runs: Record<string, (number | null)[]> };
  /** Each run's P&L per day as [before charges, after charges], whatever the basis; null = the run did not play
   * that day. Missing on an older server. */
  day_pnl?: { days: string[]; runs: Record<string, ([number, number] | null)[]> };
  /** Each day's P&L per stock and run: day → symbol → run id → [before charges, after charges]. Missing on an older
   * server. */
  day_stock_pnl?: Record<string, Record<string, Record<string, [number, number]>>>;
  by_stock: {
    rows: {
      symbol: string;
      cells: Record<string, CompareCell>;
      best: number | null;
      worst: number | null;
      spread: number | null;
      verdict: "ALL_WIN" | "ALL_LOSE" | "DEPENDS" | "MIXED" | "NO_TRADES" | "ONLY_ONE";
    }[];
    /** Each stock on whichever run did best on it (hindsight) vs the best run on the same stocks. */
    each_best_total: number | null;
    best_run_total: number | null;
    uplift: number | null;
    suggestions: { symbol: string; run_id: number; pnl: number; best_run_pnl: number; gain: number; trades: number }[];
  };
  by_day: {
    rows: { date: string; cells: Record<string, CompareCell>; best: number | null; worst: number | null; all_red: boolean; all_green: boolean }[];
    all_red: string[];
    all_green: string[];
  };
  differences: {
    /** `unused`: runs in which the setting did nothing (its switch was off, e.g. trailing numbers without the trailing stop). */
    fields: { key: string; values: Record<string, unknown>; unused?: number[] }[];
    stock_fields: { symbol: string; key: string; values: Record<string, unknown> }[];
    vs_base: { run_id: number; changed: string[]; changed_stocks: string[]; pnl_diff: number; head_to_head: CompareHeadToHead }[];
    /** 3+ runs: runs grouped by each differing setting's value, their average P&L (other settings may differ too). */
    effects: { key: string; groups: { value: unknown; runs: number[]; avg_pnl: number }[]; spread: number }[];
  };
  by_reason: { reason: string; cells: Record<string, { count: number; pnl: number } | null>; count: number }[];
};

/** A replay run cut short with days still to play (GET /api/replay/resumable). */
export type ReplayExtendable = {
  ok: boolean;
  why?: string | null;
  id?: number;
  bot?: number;
  last_day?: string;
  next_day?: string | null;
  latest?: string;
  days_to_add?: number;
  kind?: string | null;
};

export type ResumableRun = {
  id: number;
  bot: number;
  /** INTERRUPTED: a deploy or restart cut it; STOPPED: Stop was pressed. */
  status: "INTERRUPTED" | "STOPPED";
  start_date: string;
  end_date: string;
  days_total: number;
  days_done: number;
  next_day: string | null;
  symbols: string[];
  /** Which Scalp-page backtest it is (TREND / ACTIVE / AUTOARM / SCALP); null for a plain replay. */
  kind?: "TREND" | "ACTIVE" | "AUTOARM" | "SAVED" | "CROSS" | "ONESIDED" | "TURN" | "ONEWAY" | "NEWS" | "SCALP" | null;
};

export function replayActive(info: ReplayInfo | null | undefined): boolean {
  return !!info && ["LOADING", "PLAYING", "PAUSED", "FINISHED"].includes(info.status);
}

/** While a replay plays, state, chart and bot buttons talk to the replay engine. */
let replayRouting = false;
/** Settings → the Live / Backtest tab: "backtest" sends the settings routes of a bot desk to that bot's Backtest copy
 * (backend backtest_settings.py), the settings its backtests read. Only the Settings page sets it, and it puts it back
 * to "live" when it closes. */
export type SettingsBook = "live" | "backtest";
let settingsBook: SettingsBook = "live";
export function setSettingsBook(next: SettingsBook): void {
  settingsBook = next;
}
export function currentSettingsBook(): SettingsBook {
  return settingsBook;
}
export function setReplayRouting(on: boolean): void {
  replayRouting = on;
}
/**
 * Which bot this page drives: "live" is the main desk (bot 1), "bot2"…"bot5"
 * the extra bots (each PAPER or LIVE, own settings and book), "research" the
 * paper-only research desk.
 */
export type Desk = "live" | "bot2" | "bot3" | "bot4" | "bot5" | "research" | "mcx";
export type BacktestSettingsView = {
  bot: number;
  exists: boolean;
  fields: { field: string; live: unknown; backtest: unknown }[];
  stocks: { symbol: string; field: string; live: unknown; backtest: unknown }[];
};
export const DESKS: Desk[] = ["live", "bot2", "bot3", "bot4", "bot5", "research", "mcx"];
/** The desks that trade NSE stocks (every desk but the MCX commodities one): copy / export settings between these. */
export const STOCK_DESKS: Desk[] = ["live", "bot2", "bot3", "bot4", "bot5", "research"];
/** Practice-only desks with their own engine: no PAPER/LIVE switch, no replay, no bot number. */
export function isSideDesk(d: Desk = desk): boolean {
  return d === "research" || d === "mcx";
}
const DESK_KEY = "sma.desk";
let desk: Desk = "live";

function asDesk(value: string | null | undefined): Desk | null {
  return value && (DESKS as string[]).includes(value) ? (value as Desk) : null;
}

/** The SMA bot number of a desk: 1 for the main desk, 2-4 for the extra bots, null for research. */
/** The copy-settings route's name for a desk: "1"-"4" or "research". */
function deskKey(d: Desk): string {
  return d === "research" || d === "mcx" ? d : d === "live" ? "1" : d.slice(3);
}

export function deskBot(d: Desk = desk): number | null {
  if (d === "live") return 1;
  if (d === "research" || d === "mcx") return null;
  return Number(d.slice(3));
}

/** The MCX desk's number on the replay routes (backend mcx_replay.BOT): its backtests are "bot 6". */
export const MCX_REPLAY_BOT = 6;
/** Whose replays a desk starts and follows: its bot, 6 for the MCX desk, null for the research desk (none). */
export function replayBotOf(d: Desk = desk): number | null {
  return d === "mcx" ? MCX_REPLAY_BOT : deskBot(d);
}
/** "Bot 2" / "the MCX desk" for a replay's bot number. */
export function replayBotName(bot: number): string {
  return bot === MCX_REPLAY_BOT ? "the MCX desk" : `Bot ${bot}`;
}

/** The desk for this page: `?desk=` in the address wins, then this browser's last choice. */
export function initialDesk(): Desk {
  if (typeof window === "undefined") return "live";
  const asked = asDesk(new URLSearchParams(window.location.search).get("desk"));
  if (asked) return asked;
  try {
    return asDesk(localStorage.getItem(DESK_KEY)) ?? "live";
  } catch {
    return "live";
  }
}

export function setDesk(next: Desk): void {
  desk = next;
  try {
    localStorage.setItem(DESK_KEY, next);
  } catch {
    /* private mode: the address still says which desk */
  }
}

export function currentDesk(): Desk {
  return desk;
}

/** The research desk has its own copy of these routes; the mode switch and replay are live-desk only. */
const RESEARCH_PREFIXES = ["/api/state", "/api/chart", "/api/history", "/api/config", "/api/trade-symbols", "/api/bot/"];
/** Bots 2-4 have the same routes under /api/bots/{n}/, their own PAPER/LIVE switch included. */
const BOT_PREFIXES = [...RESEARCH_PREFIXES, "/api/mode"];

/** Each bot has its own replay (they can play together): this desk's bot, 1 for the research desk. */
function replayPath(path: string): string {
  const bot = replayBotOf() ?? 1;
  return `${path}${path.includes("?") ? "&" : "?"}bot=${bot}`;
}

function route(path: string): string {
  if (settingsBook === "backtest" && path.startsWith("/api/config") && !path.startsWith("/api/config/defaults") && !path.startsWith("/api/config/presets")) {
    const bot = deskBot();
    if (bot != null) return path.replace("/api/config", `/api/backtest-settings/${bot}/config`);
  }
  if (desk === "mcx" && replayRouting) {
    // The MCX desk following its own backtest reads the MCX replay engine ("bot 6", mcx_replay.py).
    if (path.startsWith("/api/state")) return replayPath(path.replace("/api/state", "/api/replay/state"));
    if (path.startsWith("/api/chart")) return replayPath(path.replace("/api/chart", "/api/replay/chart"));
    if (path.startsWith("/api/bot/")) return replayPath(path.replace("/api/bot/", "/api/replay/bot/"));
  }
  if (desk === "research" || desk === "mcx") {
    // The research desk and the MCX commodities desk each have their own copy of these routes.
    const hit = RESEARCH_PREFIXES.find((prefix) => path.startsWith(prefix));
    return hit ? path.replace("/api/", desk === "mcx" ? "/api/commodity/" : "/api/research/") : path;
  }
  // A desk following its own bot's replay reads that bot's replay engine (bots 2-4 too).
  if (replayRouting) {
    if (path.startsWith("/api/state")) return replayPath(path.replace("/api/state", "/api/replay/state"));
    if (path.startsWith("/api/chart")) return replayPath(path.replace("/api/chart", "/api/replay/chart"));
    if (path.startsWith("/api/bot/")) return replayPath(path.replace("/api/bot/", "/api/replay/bot/"));
  }
  const bot = deskBot();
  if (bot != null && bot > 1) {
    const hit = BOT_PREFIXES.find((prefix) => path.startsWith(prefix));
    return hit ? path.replace("/api/", `/api/bots/${bot}/`) : path;
  }
  return path;
}

/** FastAPI validation errors arrive as a list; say which field and why. */
function readableDetail(detail: unknown): string {
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (item && typeof item === "object" && "msg" in item) {
          const loc = Array.isArray((item as { loc?: unknown[] }).loc) ? (item as { loc: unknown[] }).loc : [];
          const field = String(loc[loc.length - 1] ?? "").replace(/_/g, " ");
          return `${field ? `${field}: ` : ""}${String((item as { msg: unknown }).msg)}`;
        }
        return JSON.stringify(item);
      })
      .join("; ");
  }
  return JSON.stringify(detail);
}

/** The terminal answered, but with an error status: it is reachable. */
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "ApiError";
  }
}

/** True when the error means the terminal answered (an HTTP error), not that it is down. */
export function answered(err: unknown): boolean {
  return err instanceof ApiError;
}

/** `routed` false sends `path` as given, not to this page's desk (a call that names its own desk). */
async function request<T>(path: string, init?: RequestInit, timeoutMs = 12000, routed = true): Promise<T> {
  if (routed) path = route(path);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${SMA_API}${path}`, {
      ...init,
      signal: controller.signal,
      headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    });
    if (!res.ok) {
      onSignedOut(res.status);
      let detail = res.statusText;
      try {
        const body = await res.json();
        detail = body.detail || detail;
      } catch {
        /* plain text */
      }
      throw new ApiError(typeof detail === "string" ? detail : readableDetail(detail), res.status);
    }
    // Awaited here so the timeout also covers a body that stalls.
    return (await res.json()) as T;
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new Error("The terminal did not answer. This is not a flat book.");
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

function stockPath(target: ArmTarget, symbol: string): string {
  const name = encodeURIComponent(symbol);
  if (target === "research") return `/api/research/config/stock/${name}`;
  return target === 1 ? `/api/config/stock/${name}` : `/api/bots/${target}/config/stock/${name}`;
}

/** Backtest server (backend/backtest_server.py): replays only, stops itself when idle. */
export type BacktestServerStatus = {
  role: string;
  desk_url: string;
  link: boolean;
  idle_min: number;
  idle_left_sec: number;
  busy: boolean;
  groww: boolean;
  groww_error: string | null;
  synced_at: number | null;
  synced: string[];
  sync_error: string | null;
  /** Stocks the scanner armed here, kept on top of the desk's Trade lists at start-up. */
  scanner_armed?: number;
  /** Market hours only: after `stop_at` (and on weekends) it stops once nothing is running. */
  market_hours_only?: boolean;
  /** Copy the desk's settings at every start (off by default: only Sync from desk copies them). */
  auto_sync?: boolean;
  stop_at?: string;
  after_hours?: boolean;
  up_sec: number;
  /** Why this server last started: its own idle stop, or a restart that cut it off (a deploy or a crash). */
  boot?: { kind?: "idle" | "restart"; note?: string; at?: string };
  /** Backtests a restart cut short are carried on by themselves; what happened to them at this start. */
  auto_resume?: boolean;
  resumed?: string[];
};

/** A named copy of a desk's strategy settings, or one automatic snapshot of a Save (strategy_presets.py). */
export type StrategyPreset = { id: number; name: string; desk: string; saved_at: string; settings: Partial<SmaConfig> };
export type StrategySnapshot = { saved_at: string; settings: Partial<SmaConfig> };
export type StrategyPresets = { desk: string; presets: StrategyPreset[]; history: StrategySnapshot[] };

/** The presets routes live on the main desk only and take the desk as a query, so they are not desk-routed. */
function presetDesk(): string {
  const bot = deskBot();
  if (bot != null && settingsBook === "backtest") return `bt${bot}`;
  return bot == null ? (desk === "mcx" ? "mcx" : "research") : String(bot);
}

/** One auto-arm backtest in the backtest queue (backend backtest_queue.py). */
export type AutoArmBody = {
  date: string;
  end_date: string;
  universe: string[];
  /** READY = the Bot-ready scan's backtest: the bot's own entry and checks arm a stock (no scan rule). */
  source: "TREND" | "ACTIVE" | "BOTH" | "READY";
  first: string;
  last: string;
  every_min: number;
  minutes: number;
  candles?: "NORMAL" | "HA";
  /** Today's first N candles left out of the strong-trend read (0 = none). */
  skip_candles?: number;
  until?: string;
  bot: number;
  speed?: number;
  play_handoffs: boolean;
  /** Stop each day at the bot's max trades / day, as live (default on). */
  day_cap?: boolean;
  /** Also trade the bot's armed stocks, from 09:15 (backend replay.armed_part). */
  with_armed?: boolean;
  price_basis?: PriceBasis;
  max_day?: number;
  /** Who takes the day's places first: the strongest, or A to Z. */
  order?: "STRONG" | "AZ";
  /** The picking rules (backend AutoArmStart): sent with every run so it never falls back to the server's Alerts tab. */
  min_checks?: number;
  side?: "BOTH" | "UP" | "DOWN";
  /** Trend quality picks: three SMAs stacked the trend's way / both gaps widening N candles, with this third SMA. */
  stack?: boolean;
  widen?: number;
  third?: number;
  /** The SMA periods the Trend quality picks are read on (both or neither); left out = Bot 1's own. Picking only. */
  sma_fast?: number;
  sma_slow?: number;
  pct?: number;
  pressure_side?: "BOTH" | "BUY" | "SELL";
  min_value_cr?: number;
  min_rvol?: number;
  basis?: "WAITING" | "EXECUTED" | "BOTH";
  flow_pct?: number;
  price_min?: number;
  price_max?: number;
  /** "Force order when armed" per source: the replayed bot enters at once at each arm minute (entry rule picks the side). */
  force_strong?: boolean;
  force_pressure?: boolean;
  /** Trend quality picks armed only once the replayed bot would trade them at once. */
  ready_strong?: boolean;
  /** Bot-ready backtest (source READY): enter at once when a stock is armed; plain SMA signal needs a cross within N candles (0 = any). */
  ready_enter?: boolean;
  ready_cross?: number;
  /** Where it was started (backend run_source.ORIGINS); display only. */
  origin?: string;
};

export type QueueItem = {
  id: string;
  body: AutoArmBody;
  label: string;
  origin: "manual" | "schedule";
  /** AUTOARM = an auto-arm backtest; REPLAY = an ordinary replay (a run queued again from the Backtests tab). */
  kind?: "AUTOARM" | "REPLAY";
  status: "QUEUED" | "PLAYING" | "DONE" | "FAILED" | "STOPPED" | "INTERRUPTED" | "CANCELLED";
  added_at: number;
  started_at: number | null;
  finished_at: number | null;
  run_id: number | null;
  note: string;
};

export type BacktestQueue = {
  items: QueueItem[];
  paused: boolean;
  waiting: number;
  playing: QueueItem | null;
  schedule: {
    on: boolean;
    at: string;
    bots: number[];
    template: Partial<AutoArmBody>;
    last_day: string | null;
    last_note: string;
    due_at: string | null;
  };
};

/** The body of POST /api/replay/start (`smaApi.replayStart`); also what the backtest queue keeps for a queued replay.
 * `asArmed`: the stocks the bot had armed on those days, each traded only while it was armed live (arm log).
 * `playHandoffs`: a stock handed to Bot 2 / Bot 3 stays in the run on that bot's settings (handoff_chain.py). */
export function replayStartBody(
  date: string,
  start: string,
  speed: number,
  endDate?: string,
  symbols?: string[],
  bot = 1,
  asArmed = false,
  playHandoffs = true,
  /** Where it is started from (backend run_source.ORIGINS), shown as the run's source tag. */
  origin?: ReplayOrigin,
  /** The completed run it is started from (Run again) and the person's notes on the new run. */
  extra?: { from_run?: number; run_note?: string; day_cap?: boolean; price_basis?: PriceBasis }
) {
  return {
    date,
    end_date: endDate || null,
    start,
    speed,
    symbols: symbols?.length ? symbols : null,
    bot,
    ...(asArmed ? { as_armed: true } : {}),
    play_handoffs: playHandoffs,
    // Stop each day at the bot's max trades / day, as live (backend replay.day_cap_part).
    day_cap: extra?.day_cap ?? true,
    price_basis: extra?.price_basis ?? "CURRENT",
    ...(origin ? { origin } : {}),
    ...(extra?.from_run ? { from_run: extra.from_run } : {}),
    ...(extra?.run_note?.trim() ? { run_note: extra.run_note.trim() } : {}),
  };
}

export const DAY_PICK_PATH: Record<PickHistoryKind, string> = { turn: "/api/replay/turn-scans", oneway: "/api/replay/one-way" };

export const smaApi = {
  /** Backtest queue (backend backtest_queue.py): auto-arm backtests played one after another, and a daily schedule.
   * Practice money; nothing is armed or ordered. */
  backtestQueue: () => request<BacktestQueue>("/api/backtest-queue"),
  backtestQueueAdd: (body: AutoArmBody) =>
    request<BacktestQueue & { added: string }>("/api/backtest-queue", { method: "POST", body: JSON.stringify(body) }),
  /** Queue an ordinary replay (a run's stocks and days again on its bot); plays at full speed when no replay plays. */
  backtestQueueAddReplay: (body: {
    date: string;
    end_date?: string | null;
    start?: string;
    symbols?: string[];
    bot: number;
    as_armed?: boolean;
    play_handoffs?: boolean;
    day_cap?: boolean;
    price_basis?: PriceBasis;
    note?: string;
    /** The run it is queued again from, saved on the new run as "from run #N". */
    from_run?: number;
    run_note?: string;
  }) => request<BacktestQueue & { added: string }>("/api/backtest-queue/replay", { method: "POST", body: JSON.stringify(body) }),
  /** Queue any backtest start (the "this bot is busy" prompt, lib/backtestGate.ts): it plays later through `path`
   * with `payload`, every check applying, once no replay is playing. */
  backtestQueueAny: (body: { bot: number; label: string; path: string; payload: Record<string, unknown> }) =>
    request<BacktestQueue & { added: string }>("/api/backtest-queue/any", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  /** Stop one bot's replay, whichever desk the page is on. */
  replayStopBot: (bot: number) =>
    request<ReplayInfo>(`/api/replay/control?bot=${bot}`, { method: "POST", body: JSON.stringify({ action: "stop" }) }, 20000, false),
  backtestQueueRemove: (id: string) => request<BacktestQueue>(`/api/backtest-queue/${encodeURIComponent(id)}`, { method: "DELETE" }),
  backtestQueueClear: () => request<BacktestQueue>("/api/backtest-queue/clear", { method: "POST" }),
  backtestQueuePause: (paused: boolean) =>
    request<BacktestQueue>("/api/backtest-queue/pause", { method: "PUT", body: JSON.stringify({ paused }) }),
  backtestQueueSchedule: (body: { on?: boolean; at?: string; bots?: number[]; template?: Partial<AutoArmBody> }) =>
    request<BacktestQueue>("/api/backtest-queue/schedule", { method: "PUT", body: JSON.stringify(body) }),
  backtestStatus: () => request<BacktestServerStatus>("/api/backtest/status", undefined, 12000, false),
  backtestSync: () => request<BacktestServerStatus>("/api/backtest/sync", { method: "POST" }, 30000, false),
  backtestIdle: (minutes: number) =>
    request<BacktestServerStatus>("/api/backtest/idle", { method: "PUT", body: JSON.stringify({ minutes }) }, 12000, false),
  backtestHours: (on: boolean, stop_at?: string) =>
    request<BacktestServerStatus>("/api/backtest/hours", { method: "PUT", body: JSON.stringify({ on, stop_at }) }, 12000, false),
  backtestAutoSync: (on: boolean) =>
    request<BacktestServerStatus>("/api/backtest/auto-sync", { method: "PUT", body: JSON.stringify({ on }) }, 12000, false),
  backtestStop: (force = false) =>
    request<{ stopping: boolean }>(`/api/backtest/stop${force ? "?force=true" : ""}`, { method: "POST" }, 12000, false),
  state: () => request<SmaState>("/api/state"),
  /** `symbol` draws that watched stock without moving the chart focus (another tab, a held view). */
  chart: (limit = 240, symbol?: string | null, interval?: number | null) => {
    const q = new URLSearchParams();
    if (limit !== 240) q.set("limit", String(limit));
    if (symbol) q.set("symbol", symbol);
    // Candles of this many minutes drawn from the 1-minute tape (finer than the bot's own, or a size it does not divide into).
    if (interval) q.set("interval", String(interval));
    const qs = q.toString();
    return request<ChartPayload>(qs ? `/api/chart?${qs}` : "/api/chart");
  },
  /** Past 1-minute candles from Groww. Times are IST wall clock, YYYY-MM-DDTHH:MM. */
  /** runId marks one replay run's trades; without it, the practice/real book plus the latest run. */
  history: (symbol: string, start: string, end: string, interval = 1, runId?: number | null) =>
    request<ChartPayload & { symbol: string; from: string; to: string; interval?: number }>(
      `/api/history?${new URLSearchParams({
        symbol,
        start,
        end,
        interval: String(interval),
        ...(runId != null ? { run_id: String(runId) } : {}),
      }).toString()}`,
      undefined,
      70000
    ),
  config: () => request<SmaConfig>("/api/config"),
  /** The MCX scanner (backend mcx_scan.py): every commodity read once. Read-only. */
  mcxScan: () => request<McxScanView>("/api/commodity-scan", undefined, 12000, false),
  mcxScanStart: (minutes: number, smaFast?: number, smaSlow?: number, force = false) =>
    request<McxScanView>(
      "/api/commodity-scan/start",
      { method: "POST", body: JSON.stringify({ minutes, sma_fast: smaFast ?? null, sma_slow: smaSlow ?? null, force }) },
      20000,
      false
    ),
  /** The MCX desk's state and arm switch, whatever desk the page is on. */
  mcxDeskState: () => request<SmaState>("/api/commodity/state", undefined, 12000, false),
  mcxArm: (symbol: string, armed: boolean) =>
    request<SmaConfig>("/api/commodity/trade-symbols", { method: "POST", body: JSON.stringify({ symbol, armed, source: "MCX scanner" }) }, 12000, false),
  /** One trailing stop for every stock a desk has armed or holds (tsl_calc.basket). Read-only. */
  tslBasket: (desk: string, minutes = 0, atrPeriod = 14, stopMult = 1.5, trailMult = 0.5, targetMult = 3) =>
    request<TslBasketResult>(
      `/api/tsl-calc/basket?${new URLSearchParams({
        desk,
        minutes: String(minutes),
        atr_period: String(atrPeriod),
        stop_mult: String(stopMult),
        trail_mult: String(trailMult),
        target_mult: String(targetMult),
      }).toString()}`,
      undefined,
      90000
    ),
  /** Trailing stop / trail / target sized from the stock's own candles, per candle size (tsl_calc.py). Read-only. */
  tslCalc: (symbol: string, sizes: number[], atrPeriod = 14, stopMult = 1.5, trailMult = 0.5, targetMult = 3) =>
    request<TslCalcResult>(
      `/api/tsl-calc?${new URLSearchParams({
        symbol,
        sizes: sizes.join(","),
        atr_period: String(atrPeriod),
        stop_mult: String(stopMult),
        trail_mult: String(trailMult),
        target_mult: String(targetMult),
      }).toString()}`,
      undefined,
      60000,
      false
    ),
  strategyPresets: () => request<StrategyPresets>(`/api/config/presets?desk=${presetDesk()}`, undefined, 12000, false),
  saveStrategyPreset: (name: string, settings: Partial<SmaConfig>) =>
    request<StrategyPresets>("/api/config/presets", { method: "POST", body: JSON.stringify({ name, desk: presetDesk(), settings }) }, 12000, false),
  deleteStrategyPreset: (id: number) =>
    request<StrategyPresets>(`/api/config/presets/${id}?desk=${presetDesk()}`, { method: "DELETE" }, 12000, false),
  saveConfig: (body: Partial<SmaConfig>) =>
    request<SmaConfig>("/api/config", { method: "PUT", body: JSON.stringify(body) }),
  /** The default value of every strategy field (what "Reset to defaults" sets). Read-only. */
  configDefaults: () => request<Partial<SmaConfig>>("/api/config/defaults"),
  /** Put this desk's strategy settings back to the defaults (Trade list, mode and name stay). */
  resetConfig: (confirmLive = false, withStocks = false) =>
    request<{ changed: string[]; config: SmaConfig }>("/api/config/reset", {
      method: "POST",
      body: JSON.stringify({ confirm_live: confirmLive, stock_settings: withStocks }),
    }),
  /** Many stocks' own quantity in one save, all or none (backend stock_qty.py); null = the bot's quantity again. */
  saveStockQuantities: (changes: Record<string, number | null>, confirmLive = false) =>
    request<SmaConfig>("/api/config/stock-qty", { method: "PUT", body: JSON.stringify({ changes, confirm_live: confirmLive }) }),
  stockConfig: (symbol: string) => request<StockConfig>(`/api/config/stock/${encodeURIComponent(symbol)}`),
  saveStockConfig: (symbol: string, body: Partial<SmaConfig>) =>
    request<StockConfig>(`/api/config/stock/${encodeURIComponent(symbol)}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  resetStockConfig: (symbol: string) =>
    request<StockConfig>(`/api/config/stock/${encodeURIComponent(symbol)}`, { method: "DELETE" }),
  /** `autoQty` false keeps the stock's quantity (typed in the Arm prompt); unset follows the wallet's auto quantity. */
  setTradeSymbol: (symbol: string, armed: boolean, source?: string | null, autoQty?: boolean) =>
    request<SmaConfig>("/api/trade-symbols", {
      method: "POST",
      body: JSON.stringify({ symbol, armed, source: source ?? undefined, auto_qty: autoQty }),
    }),
  /**
   * Arm or unarm a stock on a chosen desk, whatever desk this page is on:
   * 1 = main desk, 2-4 = bots 2-4, "research" = the practice research desk.
   */
  /** Stock-to-strategy router (strategy_router.py): the last report. Read-only. */
  router: () => request<RouterView>("/api/router"),
  routerRun: (body: { decide_at: string; basis: "gross" | "net"; start?: string; end?: string }) =>
    request<RouterView>("/api/router/run", { method: "POST", body: JSON.stringify(body) }),
  setTradeSymbolOn: (target: ArmTarget, symbol: string, armed: boolean, source?: string | null, autoQty?: boolean) =>
    request<SmaConfig>(
      target === "research" ? "/api/research/trade-symbols" : target === 1 ? "/api/trade-symbols" : `/api/bots/${target}/trade-symbols`,
      { method: "POST", body: JSON.stringify({ symbol, armed, source: source ?? undefined, auto_qty: autoQty }) },
      undefined,
      false
    ),
  /** Replace one desk's strategy settings with another's. Trade list, mode and name stay. */
  /** A bot's Backtest copy of its settings: does it exist, and what differs from the live settings. */
  backtestSettings: (bot: number) => request<BacktestSettingsView>(`/api/backtest-settings/${bot}`, undefined, 12000, false),
  /** Make one tab the same as the other ("backtest" = Live → Backtest, "live" = Backtest → Live). */
  copyBacktestSettings: (bot: number, to: SettingsBook, stockSettings = true, confirmLive = false) =>
    request<{ changed: string[] }>(
      `/api/backtest-settings/${bot}/copy`,
      { method: "POST", body: JSON.stringify({ to, stock_settings: stockSettings, confirm_live: confirmLive }) },
      20000,
      false
    ),
  /** Drop the Backtest copy: backtests of this bot read the live settings again. */
  removeBacktestSettings: (bot: number) =>
    request<{ removed: boolean }>(`/api/backtest-settings/${bot}`, { method: "DELETE" }, 12000, false),
  copySettings: (from: Desk, to: Desk, withStocks: boolean, confirmLive = false) =>
    request<{ changed: string[]; config: SmaConfig }>(
      "/api/bots/copy-settings",
      {
        method: "POST",
        body: JSON.stringify({
          from_desk: deskKey(from),
          to_desk: deskKey(to),
          stock_settings: withStocks,
          confirm_live: confirmLive,
        }),
      },
      undefined,
      false
    ),
  /** Settings file of the chosen desks ("1"-"5", "research") and the fast-mover card. Read-only. */
  exportSettings: (desks: string[], fast = true) =>
    request<SettingsFile>(
      `/api/settings/export?desks=${encodeURIComponent(desks.join(","))}&fast=${fast}`,
      undefined,
      30000,
      false
    ),
  /** Write a settings file onto the chosen desks. Mode and names are never written; a LIVE bot needs confirmLive. */
  importSettings: (body: {
    file: SettingsFile;
    desks: string[];
    stock_settings: boolean;
    trade_lists: boolean;
    fast_bot: boolean;
    confirm_live: boolean;
  }) =>
    request<{ desks: { desk: string; changed: string[]; added: string[]; notes: string[] }[]; fast_bot: boolean | null }>(
      "/api/settings/import",
      { method: "POST", body: JSON.stringify(body) },
      30000,
      false
    ),
  /** Copy stocks onto another bot's Trade list. The source bot keeps them. */
  copyTradeSymbols: (fromBot: 1 | 2 | 3 | 4 | 5, toBot: 1 | 2 | 3 | 4 | 5, symbols: string[], source?: string | null) =>
    request<{ added: string[]; skipped: { symbol: string; why: string }[]; config: SmaConfig }>(
      "/api/trade-symbols/copy",
      {
        method: "POST",
        body: JSON.stringify({ from_bot: fromBot, to_bot: toBot, symbols, source: source ?? undefined }),
      },
      undefined,
      false
    ),
  /** A chosen bot's settings, whatever desk this page is on. */
  configOn: (bot: 1 | 2 | 3 | 4 | 5) =>
    request<SmaConfig>(bot === 1 ? "/api/config" : `/api/bots/${bot}/config`, undefined, undefined, false),
  saveConfigOn: (bot: 1 | 2 | 3 | 4 | 5, body: Partial<SmaConfig>) =>
    request<SmaConfig>(
      bot === 1 ? "/api/config" : `/api/bots/${bot}/config`,
      { method: "PUT", body: JSON.stringify(body) },
      undefined,
      false
    ),
  /** One stock's settings on a chosen desk, whatever desk this page is on. */
  stockConfigOn: (target: ArmTarget, symbol: string) =>
    request<StockConfig>(stockPath(target, symbol), undefined, undefined, false),
  saveStockConfigOn: (target: ArmTarget, symbol: string, body: Partial<SmaConfig>) =>
    request<StockConfig>(stockPath(target, symbol), { method: "PUT", body: JSON.stringify(body) }, undefined, false),
  /** The research desk's settings (its Trade list), whatever desk this page is on. */
  researchConfig: () => request<SmaConfig>("/api/research/config", undefined, undefined, false),
  /** The PAPER bots' practice wallet (shared by bots 1-4, whatever desk this page is on). */
  wallet: () => request<Wallet>("/api/wallet", undefined, undefined, false),
  walletAdd: (amount: number) =>
    request<Wallet>("/api/wallet/add", { method: "POST", body: JSON.stringify({ amount }) }, undefined, false),
  walletWithdraw: (amount: number) =>
    request<Wallet>("/api/wallet/withdraw", { method: "POST", body: JSON.stringify({ amount }) }, undefined, false),
  walletRepay: (amount?: number) =>
    request<Wallet>("/api/wallet/repay", { method: "POST", body: JSON.stringify(amount ? { amount } : {}) }, undefined, false),
  walletStatement: () => request<WalletEntry[]>("/api/wallet/statement", undefined, undefined, false),
  walletLoans: () => request<WalletEntry[]>("/api/wallet/loans", undefined, undefined, false),
  walletReset: () => request<Wallet>("/api/wallet/reset", { method: "POST" }, undefined, false),
  walletLock: (locked: boolean) =>
    request<Wallet>("/api/wallet/lock", { method: "PUT", body: JSON.stringify({ locked }) }, undefined, false),
  walletFitQty: (on: boolean) =>
    request<Wallet>("/api/wallet/fit-qty", { method: "PUT", body: JSON.stringify({ on }) }, undefined, false),
  walletAutoQty: (on: boolean, pct?: number) =>
    request<Wallet>("/api/wallet/auto-qty", { method: "PUT", body: JSON.stringify({ on, pct }) }, undefined, false),
  walletSize: (symbols: string[]) =>
    request<WalletSize>(`/api/wallet/size?symbols=${encodeURIComponent(symbols.join(","))}`, undefined, undefined, false),
  walletMargin: (margin_pct: number) =>
    request<Wallet>("/api/wallet/margin", { method: "PUT", body: JSON.stringify({ margin_pct }) }, undefined, false),
  /** Start a cross scan (read-only; candles only). Returns at once; poll `crossScan`. */
  crossScanStart: (symbols: string[], minutes: CrossScanMinutes = 5, force = false, sma: { fast: number; slow: number } = { fast: 0, slow: 0 }) =>
    request<CrossScan>(
      "/api/cross-scan/start",
      { method: "POST", body: JSON.stringify({ symbols, minutes, force, sma_fast: sma.fast, sma_slow: sma.slow }) },
      20000,
      false
    ),
  crossScan: () => request<CrossScan>("/api/cross-scan", undefined, undefined, false),
  /** Start a chop/trend scan (read-only; today's SMA crosses, TRENDING / MIXED / CHOPPY per stock). */
  chopScanStart: (
    symbols: string[],
    minutes: CrossScanMinutes = 5,
    force = false,
    opts: { quiet_min?: number; alert_on_quiet?: boolean; price_min?: number; price_max?: number; candles?: ChopCandles; skip_candles?: number; sma_fast?: number; sma_slow?: number; sma_third?: number } = {}
  ) =>
    request<ChopScan>(
      "/api/chop-scan/start",
      {
        method: "POST",
        body: JSON.stringify({
          symbols,
          minutes,
          force,
          quiet_min: opts.quiet_min ?? 60,
          alert_on_quiet: opts.alert_on_quiet ?? false,
          price_min: opts.price_min ?? 0,
          price_max: opts.price_max ?? 0,
          candles: opts.candles ?? "NORMAL",
          skip_candles: opts.skip_candles ?? 0,
          // The SMA periods to read; 0 / 0 = the main desk's own.
          sma_fast: opts.sma_fast ?? 0,
          sma_slow: opts.sma_slow ?? 0,
          // A third, longer SMA (0 = none): the rows then carry the three-SMA read.
          sma_third: opts.sma_third ?? 0,
        }),
      },
      20000,
      false
    ),
  chopScan: () => request<ChopScan>("/api/chop-scan", undefined, undefined, false),
  /** Start the US Trend quality scan (read-only; Alpaca's 1-minute bars, New York session; no alert, no arm). */
  chopScanUsStart: (
    lists: UsScanList[],
    symbols: string[],
    minutes: CrossScanMinutes = 5,
    force = false,
    opts: { quiet_min?: number; candles?: ChopCandles; skip_candles?: number; sma_fast?: number; sma_slow?: number; sma_third?: number } = {}
  ) =>
    request<UsChopScan>(
      "/api/chop-scan/us/start",
      {
        method: "POST",
        body: JSON.stringify({
          lists,
          symbols,
          minutes,
          force,
          quiet_min: opts.quiet_min ?? 60,
          candles: opts.candles ?? "NORMAL",
          skip_candles: opts.skip_candles ?? 0,
          sma_fast: opts.sma_fast || 9,
          sma_slow: opts.sma_slow || 21,
          sma_third: opts.sma_third ?? 0,
        }),
      },
      20000,
      false
    ),
  chopScanUs: () => request<UsChopScan>("/api/chop-scan/us", undefined, undefined, false),
  /** "Price moves one way" for US stocks (read-only; Alpaca's 1-minute candles): read the session, or past days. */
  oneWayUsStart: (body: { kind: "live" | "past"; lists: UsScanList[]; symbols: string[]; days: number }) =>
    request<UsOneWayPass>("/api/one-way/us/start", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  oneWayUs: (q: { move: number; back: number }) =>
    request<UsOneWayLive>(`/api/one-way/us?min_move=${q.move}&max_back=${q.back}`, undefined, 20000, false),
  oneWayUsPast: (q: { move: number; back: number; day?: string }) =>
    request<UsOneWayPast>(`/api/one-way/us/past?min_move=${q.move}&max_back=${q.back}${q.day ? `&day=${q.day}` : ""}`, undefined, 20000, false),
  /** Start the 09:30 morning checklist (read-only; candles only). Returns at once; poll `morningScan`. */
  morningScanStart: (symbols: string[], force = false) =>
    request<MorningScan>("/api/morning-scan/start", { method: "POST", body: JSON.stringify({ symbols, force }) }, 20000, false),
  morningScan: () => request<MorningScan>("/api/morning-scan", undefined, undefined, false),
  /** Read the day's first N candles of each stock (Most active "First candles"; read-only). Poll `firstCandles`. */
  firstCandlesStart: (body: FirstCandleRule & { symbols: string[]; at?: string }) =>
    request<FirstCandleScan>("/api/first-candles/start", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  firstCandles: () => request<FirstCandleScan>("/api/first-candles", undefined, undefined, false),
  /** Start the carry-over scan (read-only; candles only). Returns at once; poll `carryScan`. */
  carryScanStart: (symbols: string[], minutes: number, force = false) =>
    request<CarryScan>("/api/carry-scan/start", { method: "POST", body: JSON.stringify({ symbols, minutes, force }) }, 20000, false),
  carryScan: () => request<CarryScan>("/api/carry-scan", undefined, undefined, false),
  /** Start the Turning scan (read-only; candles only). Returns at once; poll `turnScan`. */
  turnScanStart: (body: {
    symbols: string[]; minutes: number; count: number; rule: TurnRule; need_fast: boolean; look: TurnLook; v_min: number; sma_fast: number; sma_slow: number;
    alert: boolean; force?: boolean;
  }) =>
    request<TurnScan>("/api/turn-scan/start", { method: "POST", body: JSON.stringify({ force: true, ...body }) }, 20000, false),
  /** Turn the server's Turning re-scan on/off, how often, and the choices it scans with. */
  turnScanAuto: (body: TurnAutoUpdate) => request<TurnAuto>("/api/turn-scan/auto", { method: "PUT", body: JSON.stringify(body) }, undefined, false),
  turnScan: () => request<TurnScan>("/api/turn-scan", undefined, undefined, false),
  /** The Bot-ready scan (backend bot_scan.py): stocks the picked bot would trade now, by the bot's own settings. */
  botScan: () => request<BotScan>("/api/bot-scan", undefined, undefined, false),
  botScanStart: () => request<BotScan>("/api/bot-scan/start", { method: "POST", body: JSON.stringify({}) }, 30000, false),
  botScanStop: () => request<BotScan>("/api/bot-scan/stop", { method: "POST" }, undefined, false),
  botScanSettings: (patch: Partial<BotScanSettings>) =>
    request<BotScan>("/api/bot-scan/settings", { method: "PUT", body: JSON.stringify(patch) }, undefined, false),
  /** Stop one running Scalp scan; the last finished rows stay (backend main.scan_stop). */
  scanStop: (kind: "cross" | "chop" | "chopus" | "onewayus" | "onewayuspast" | "morning" | "high52" | "carry" | "turn" | "first") =>
    request<{ stopped: boolean; running: boolean }>(`/api/scan-stop/${kind}`, { method: "POST" }, 20000, false),
  /** Start the 52-week high scan (read-only; Groww daily candles). Returns at once; poll `high52Scan`. */
  high52ScanStart: (symbols: string[], force = false) =>
    request<High52Scan>("/api/high52-scan/start", { method: "POST", body: JSON.stringify({ symbols, force }) }, 20000, false),
  high52Scan: () => request<High52Scan>("/api/high52-scan", undefined, undefined, false),
  /** Sideways test (read-only research on past candles; backend regime_study.py). */
  regimeStudy: () => request<RegimeStudy>("/api/regime-study", undefined, undefined, false),
  morningStudy: () => request<MorningStudy>("/api/morning-study", undefined, undefined, false),
  morningStudyStart: (body: { symbols: string[]; days: number; at: string; minutes: number; min_move: number; delivery: boolean }) =>
    request<MorningStudy>("/api/morning-study/start", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  morningStudyStop: () => request<MorningStudy>("/api/morning-study/stop", { method: "POST" }, 20000, false),
  /** Second candle test (backend second_candle.py): the Most active routine measured on every stock and day. */
  secondCandle: (rows = true) => request<SecondCandleView>(`/api/second-candle${rows ? "" : "?rows=false"}`, undefined, 30000, false),
  secondCandleStart: (body: {
    symbols: string[];
    days: number;
    minutes: number;
    candle_no: number;
    candle_nos?: number[];
    top_n: number;
    target_points: number;
    square_off: string;
    trails: number[];
    min_body_pct: number;
    side_rule?: SecondCandleSideRule;
    majority_by?: "COUNT" | "SIZE";
    dir_rule?: CandleDirRule;
    ha?: boolean;
  }) => request<SecondCandleView>("/api/second-candle/start", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  /** Waiting vs executed test (wait_agree.py; saved scans against candles, no order). */
  waitAgree: (rows = true) => request<WaitAgreeView>(`/api/wait-agree${rows ? "" : "?rows=false"}`, undefined, 30000, false),
  waitAgreeStart: (body: WaitAgreeRule) => request<WaitAgreeView>("/api/wait-agree/start", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  waitAgreeStop: () => request<WaitAgreeView>("/api/wait-agree/stop", { method: "POST" }, 20000, false),
  /** One-way entry test (one_way_entry.py; arithmetic on real candles, no order). */
  entryTest: () => request<EntryTestView>("/api/one-way-entry", undefined, 20000, false),
  entryTestStart: (body: EntryTestStart) => request<EntryTestView>("/api/one-way-entry/start", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  entryTestStop: () => request<EntryTestView>("/api/one-way-entry/stop", { method: "POST" }, 20000, false),
  entryResult: (q: { top_n: number; side: string; unit: string; amount: number; slip: number; rule?: EntryRule; point?: number }) =>
    request<EntryResult>(
      `/api/one-way-entry/result?${new URLSearchParams(Object.entries(q).filter(([, v]) => v != null).map(([k, v]) => [k, String(v)]))}`, undefined, 30000, false),
  /** Tool score (tool_score.py; past scans and candles only, no order). */
  toolScore: () => request<ToolScoreView>("/api/tool-score", undefined, 20000, false),
  toolScoreStart: (body: { symbols: string[]; date: string; end_date: string; minutes: number; news: boolean }) =>
    request<ToolScoreView>("/api/tool-score/start", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  toolScoreStop: () => request<ToolScoreView>("/api/tool-score/stop", { method: "POST" }, 20000, false),
  toolScoreResult: (c: { minMove: number; maxBack: number; earliest: string; latest: string; topN: number; side: string; amount: number; stop: number }, show: { tool: string; day: string; result: string; symbol: string }) =>
    request<ToolScoreResult>(
      `/api/tool-score/result?${new URLSearchParams({ min_move: String(c.minMove), max_back: String(c.maxBack), earliest: c.earliest, latest: c.latest, top_n: String(c.topN), side: c.side, amount: String(c.amount), stop: String(c.stop), ...show })}`,
      undefined, 60000, false),
  /** Trend hold test (trend_hold.py; arithmetic on real candles, no order). */
  trendHold: (rows = true) => request<TrendHoldView>(`/api/trend-hold${rows ? "" : "?rows=false"}`, undefined, 30000, false),
  trendHoldStart: (body: TrendHoldStart) => request<TrendHoldView>("/api/trend-hold/start", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  trendHoldStop: () => request<TrendHoldView>("/api/trend-hold/stop", { method: "POST" }, 20000, false),
  ownExit: (rows = true) => request<OwnExitView>(`/api/own-exit${rows ? "" : "?rows=false"}`, undefined, 30000, false),
  ownExitStart: (body: OwnExitStart) => request<OwnExitView>("/api/own-exit/start", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  ownExitStop: () => request<OwnExitView>("/api/own-exit/stop", { method: "POST" }, 20000, false),
  walkForward: (bot = 1) => request<WfView>(`/api/walk-forward?bot=${bot}`, undefined, 30000, false),
  walkForwardJob: (id: number) => request<WfJob>(`/api/walk-forward/${id}`, undefined, 30000, false),
  walkForwardStart: (body: WfStart) => request<WfBrief>("/api/walk-forward/start", { method: "POST", body: JSON.stringify(body) }, 30000, false),
  walkForwardStop: () => request<{ ok: boolean }>("/api/walk-forward/stop", { method: "POST" }, 20000, false),
  walkForwardResume: (id: number) => request<WfBrief>(`/api/walk-forward/${id}/resume`, { method: "POST" }, 30000, false),
  walkForwardDelete: (id: number) => request<{ ok: boolean }>(`/api/walk-forward/${id}`, { method: "DELETE" }, 20000, false),
  trendHoldChart: (symbol: string, day: string, start: string, end: string, seconds: boolean) =>
    request<TrendHoldChart>(
      `/api/trend-hold/chart?symbol=${encodeURIComponent(symbol)}&day=${day}&start=${start}&end=${end}&seconds=${seconds}`,
      undefined, 60000, false
    ),
  secondCandleStop: () => request<SecondCandleView>("/api/second-candle/stop", { method: "POST" }, 20000, false),
  regimeStudyStart: (body: { symbols: string[]; days: number; minutes: number; window: number }) =>
    request<RegimeStudy>("/api/regime-study/start", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  regimeStudyStop: () => request<RegimeStudy>("/api/regime-study/stop", { method: "POST" }, 20000, false),
  /** Strategy lab (backend strategy_lab.py): base trades with every rule's answer, any choice evaluated in seconds. */
  strategyLab: () => request<StrategyLabView>("/api/strategy-lab", undefined, undefined, false),
  strategyLabStart: (body: { symbols: string[]; date: string; end_date?: string; bot: number; label?: string; minutes?: number; auto_arm?: LabAutoArmBody; numbers?: Record<string, StrategyLabNumberValue>; market?: "NSE" | "US"; dollars?: number; us_lists?: UsScanList[] }) =>
    request<StrategyLabView & { job: StrategyLabJob }>("/api/strategy-lab/start", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  strategyLabResume: (id: string, force = false) =>
    request<StrategyLabView & { job: StrategyLabJob }>(`/api/strategy-lab/${encodeURIComponent(id)}/resume`, { method: "POST", body: JSON.stringify({ force }) }, 30000, false),
  strategyLabStop: () => request<StrategyLabView>("/api/strategy-lab/stop", { method: "POST" }, 20000, false),
  strategyLabNotPlayed: (id: string) =>
    request<{ not_played: NonNullable<StrategyLabJob["not_played"]> }>(`/api/strategy-lab/${encodeURIComponent(id)}/not-played`, undefined, 15000, false),
  strategyLabJob: (id: string) =>
    request<{ job: StrategyLabJob; result: StrategyLabResult; rules: StrategyLabRules }>(`/api/strategy-lab/${encodeURIComponent(id)}`, undefined, 30000, false),
  strategyLabEvaluate: (id: string, choice: StrategyLabChoice) =>
    request<StrategyLabResult>(`/api/strategy-lab/${encodeURIComponent(id)}/evaluate`, { method: "POST", body: JSON.stringify(choice) }, 30000, false),
  strategyLabRecommend: (id: string, choice: StrategyLabChoice, judge: StrategyLabJudge = "NET") =>
    request<StrategyLabRecommend>(`/api/strategy-lab/${encodeURIComponent(id)}/recommend`, { method: "POST", body: JSON.stringify({ ...choice, judge }) }, 240000, false),
  /** Put the lab's choice on the run's bot (with `reset`, every other strategy setting back to its default first). */
  strategyLabApply: (id: string, body: StrategyLabChoice & { reset?: boolean; stop_replay?: boolean; confirm_live?: boolean; to_bot?: number }) =>
    request<{ changed?: string[]; bot: number; reset: boolean }>(`/api/strategy-lab/${encodeURIComponent(id)}/apply`, { method: "POST", body: JSON.stringify(body) }, 30000, false),
  /** Groww's chart indicators usable as entry checks and exits (indicator_lib.py). */
  indicators: () => request<{ indicators: ChartIndicator[]; max: number }>("/api/indicators", undefined, 20000, false),
  strategyLabDelete: (id: string) => request<StrategyLabView>(`/api/strategy-lab/${encodeURIComponent(id)}`, { method: "DELETE" }, 20000, false),
  /** Saved scans: the days, and one day's runs (latest day when none is given). */
  /** A desk's open P&L through a day, one point a minute ("1"-"4" or "research"; latest day when none is given). */
  openPnl: (desk: string, day?: string) =>
    request<OpenPnlLog>(`/api/open-pnl?desk=${encodeURIComponent(desk)}${day ? `&day=${day}` : ""}`, undefined, undefined, false),
  /** P&L dashboard: the backtest runs and market days it can read. */
  pnlDashOptions: () => request<PnlDashOptions>("/api/pnl-dashboard/options", undefined, 30000, false),
  /** P&L dashboard: curves, highs / lows / closes and the P&L by time of day for the picked runs or days. */
  pnlDashboard: (q: PnlDashQuery) => {
    const p = new URLSearchParams({ source: q.source });
    if (q.runs?.length) p.set("runs", q.runs.join(","));
    if (q.desks?.length) p.set("desks", q.desks.join(","));
    if (q.start) p.set("start", q.start);
    if (q.end) p.set("end", q.end);
    if (q.stocks?.length) p.set("stocks", q.stocks.join(","));
    if (q.basis) p.set("basis", q.basis);
    if (q.step) p.set("step", String(q.step));
    if (q.weekdays?.length) p.set("weekdays", q.weekdays.join(","));
    if (q.qty && q.qty > 0) p.set("qty", String(Math.round(q.qty)));
    return request<PnlDashboard>(`/api/pnl-dashboard?${p.toString()}`, undefined, 60000, false);
  },
  /** A bot's replay runs that have an open P&L log, newest first. */
  openPnlReplays: (bot: number) => request<{ bot: number; runs: OpenPnlReplayRun[] }>(`/api/open-pnl/replays?bot=${bot}`, undefined, undefined, false),
  /** One replay run's open P&L through one of its days (its last day when none is given). */
  openPnlReplay: (runId: number, day?: string) =>
    request<OpenPnlReplayLog>(`/api/open-pnl/replay/${runId}${day ? `?day=${day}` : ""}`, undefined, undefined, false),
  scanHistory: (day?: string, kind?: ScanKind) => {
    const q = new URLSearchParams();
    if (day) q.set("day", day);
    if (kind) q.set("kind", kind);
    const qs = q.toString();
    return request<ScanHistory>(`/api/scan-history${qs ? `?${qs}` : ""}`, undefined, undefined, false);
  },
  /** Every saved Trend quality scan of one or more days (at most 10), rows cut to what the History filter reads. */
  scanHistoryAcross: (days: string[], minutes?: number | null, candles?: "NORMAL" | "COLOUR" | "HA" | null) => {
    const q = new URLSearchParams({ days: days.join(",") });
    if (minutes) q.set("minutes", String(minutes));
    if (candles) q.set("candles", candles);
    return request<ScanAcross>(`/api/scan-history/across?${q.toString()}`, undefined, 45000, false);
  },
  /** Every saved Most active scan of one or more days (at most 10), each row a list in `cols` order. */
  scanHistoryAcrossActive: (days: string[]) =>
    request<ActiveAcross>(`/api/scan-history/across-active?days=${encodeURIComponent(days.join(","))}`, undefined, 45000, false),
  scanHistoryRun: (id: number) => request<ScanRunDetail>(`/api/scan-history/${id}`, undefined, 20000, false),
  /** Desk only: copy the backtest server's saved scans this desk lacks (scan_sync.py). */
  scanHistoryPull: (days = 14) =>
    request<{ copied: number; checks: number; already: number; errors: string[] }>(`/api/scan-history/pull?days=${days}`, { method: "POST" }, 120000, false),
  /** Check how a saved scan turned out (after its day closed). Returns at once; poll scanHistoryRun. */
  /** Hold and reversal chances of a saved Trend quality scan and what happened after it (read-only). */
  scanScores: (id: number) => request<ScanScores>(`/api/scan-history/${id}/scores`),
  scanScoresStart: (id: number) => request<ScanScores>(`/api/scan-history/${id}/scores`, { method: "POST" }),
  scanHistoryCheck: (id: number) =>
    request<ScanCheckStatus>(`/api/scan-history/${id}/check`, { method: "POST" }, undefined, false),
  /** Turn the server's Trend quality re-scan on/off, how often, and the choices it scans with. */
  chopScanAuto: (body: ChopAutoUpdate) =>
    request<ChopAuto>("/api/chop-scan/auto", { method: "PUT", body: JSON.stringify(body) }, undefined, false),
  /** Trade one saved Most active scan on that day's real candles (scan_trade_test.py; arithmetic only, no order). */
  scanTradeTest: (body: { run_id: number; pick: ScanTradePick; pct: number; top_n: number; minutes: number; square_off: string; qty: number }) =>
    request<ScanTradeResult>("/api/scan-trade-test", { method: "POST", body: JSON.stringify(body) }, 600000, false),
  /** Hold for N days (hold_test.py; arithmetic on real candles, no order): days each stock took to reach the profit %. */
  holdTest: (body: { rows: { symbol: string; day: string; at: string; side: "BUY" | "SELL"; price: number }[]; days: number; target_pct: number }) =>
    request<HoldTestResult>("/api/hold-test", { method: "POST", body: JSON.stringify(body) }, 600000, false),
  /** The Scalp page's two Telegram alerts (scalp_alerts.py): strong trend, buyers / sellers in control. */
  scalpAlerts: () => request<ScalpAlerts>("/api/scalp-alerts", undefined, undefined, false),
  saveScalpAlerts: (body: Partial<Omit<ScalpAlerts, "recent" | "max_names" | "auto_arm">> & { confirm_live?: boolean }) =>
    request<ScalpAlerts>("/api/scalp-alerts", { method: "PUT", body: JSON.stringify(body) }, undefined, false),
  trendAlerts: () => request<TrendAlerts>("/api/chop-scan/trend-alerts", undefined, undefined, false),
  saveTrendAlerts: (body: Partial<Omit<TrendAlerts, "recent">>) =>
    request<TrendAlerts>("/api/chop-scan/trend-alerts", { method: "PUT", body: JSON.stringify(body) }, undefined, false),
  /** Scan & arm: presets, the run in progress, the last runs. */
  scanArm: () => request<ScanArmState>("/api/scan-arm", undefined, undefined, false),
  scanArmSave: (body: Partial<ScanArmPreset>) =>
    request<ScanArmPreset>("/api/scan-arm/presets", { method: "PUT", body: JSON.stringify(body) }, undefined, false),
  scanArmDelete: (id: string) =>
    request<{ deleted: string }>(`/api/scan-arm/presets/${encodeURIComponent(id)}`, { method: "DELETE" }, undefined, false),
  /** Run a preset now (scan, then arm the matches; arming only). A LIVE bot needs confirmLive. */
  scanArmRun: (presetId: string, confirmLive = false) =>
    request<{ started: boolean }>(
      "/api/scan-arm/run",
      { method: "POST", body: JSON.stringify({ preset_id: presetId, confirm_live: confirmLive }) },
      undefined,
      false
    ),
  /** Pause / resume the terminal's Scalp scans (Cross scan, Trend quality). */
  scansPause: (paused: boolean) =>
    request<{ paused: boolean }>("/api/scans/pause", { method: "PUT", body: JSON.stringify({ paused }) }, undefined, false),
  scansPauseStatus: () => request<{ paused: boolean }>("/api/scans/pause", undefined, undefined, false),
  /** Every SMA bot: name, PAPER/LIVE, status, armed and held stocks, today's net. */
  bots: () => request<BotSummary[]>("/api/bots"),
  /** Panic on every SMA bot at once (main desk and bots 2-4). */
  /** All-bots day target / stop loss (₹, 0 = off) and today's combined P&L before charges. */
  allBotsGuard: () => request<AllBotsGuard>("/api/bots/guard"),
  pnlAlerts: () => request<PnlAlertSettings>("/api/bots/pnl-alerts"),
  /** Fast-move alerts (fast_move.py): armed / held stocks moving fast, and fast movers in the Trend quality scans. */
  /** Send handed-off stocks back to the bot they came from at the end of the day (handoff_chain.py). */
  /** Stocks that had a split or bonus lately, and the bots that have them armed (split_qty.py). Read-only. */
  splitQty: () =>
    request<{ asked: string | null; rows: { symbol: string; bots: number[]; splits: { ex: string; factor: number; text: string }[] }[] }>(
      "/api/split-qty"
    ),
  /** Realistic fills for backtests (fill_model.py): the learned costs, learn again, and the on / off switch. */
  fillModel: () => request<FillModelView>("/api/fill-model"),
  fillModelLearn: () => request<FillModelView>("/api/fill-model/learn", { method: "POST" }),
  fillModelSet: (on: boolean) => request<FillModelView>("/api/fill-model", { method: "PUT", body: JSON.stringify({ on }) }),
  replayWorker: () => request<ReplayWorkerStatus>("/api/replay-worker"),
  replayWorkerSave: (on: boolean) =>
    request<ReplayWorkerStatus>("/api/replay-worker", { method: "PUT", body: JSON.stringify({ on }) }, 20000),
  handoffReturn: () => request<HandoffReturn>("/api/bots/handoff-return"),
  handoffReturnSave: (on: boolean, at?: string, mode?: "UNARM" | "BACK") =>
    request<HandoffReturn>("/api/bots/handoff-return", { method: "PUT", body: JSON.stringify({ on, at, mode }) }),
  handoffReturnNow: () =>
    request<HandoffReturn & { lines: string[] }>("/api/bots/handoff-return/now", { method: "POST" }, 20000),
  fastBot: () => request<FastBotSettings>("/api/bots/fast-mover"),
  saveFastBot: (body: Partial<Omit<FastBotSettings, "recent" | "moved_today" | "day">> & { confirm_live?: boolean }) =>
    request<FastBotSettings>("/api/bots/fast-mover", { method: "PUT", body: JSON.stringify(body) }),
  /** Portfolio risk (portfolio_risk.py): limits on what all the bots hold together; entries only. */
  portfolioRisk: () => request<PortfolioRiskView>("/api/portfolio-risk"),
  portfolioRiskSave: (body: PortfolioRiskLimits) =>
    request<PortfolioRiskView>("/api/portfolio-risk", { method: "PUT", body: JSON.stringify(body) }),
  fastMoves: () => request<FastMoveSettings>("/api/fast-moves"),
  saveFastMoves: (body: Omit<FastMoveSettings, "recent" | "watches_armed" | "scans_enabled">) =>
    request<FastMoveSettings>("/api/fast-moves", { method: "PUT", body: JSON.stringify(body) }),
  savePnlAlerts: (body: PnlAlertSettings) =>
    request<PnlAlertSettings>("/api/bots/pnl-alerts", {
      method: "PUT",
      body: JSON.stringify({ profit: body.profit, loss: body.loss, telegram: body.telegram, call: body.call, basis: body.basis }),
    }),
  newsEntry: () => request<NewsEntrySettings>("/api/bots/news-entry"),
  saveNewsEntry: (body: NewsEntrySettings, confirmLive = false) =>
    request<NewsEntrySettings>("/api/bots/news-entry", {
      method: "PUT",
      body: JSON.stringify({
        bot: body.bot,
        impact: body.impact,
        scope: body.scope,
        max_age_min: body.max_age_min,
        max_day: body.max_day,
        confirm_live: confirmLive,
      }),
    }),
  testPnlAlerts: () => request<Record<string, string>>("/api/bots/pnl-alerts/test", { method: "POST" }),
  saveAllBotsGuard: (target: number, stop: number, squareoff: string, pct?: { unit: "RS" | "PCT"; target_pct: number; stop_pct: number }) =>
    request<AllBotsGuard>("/api/bots/guard", { method: "PUT", body: JSON.stringify({ target, stop, squareoff, ...(pct ?? {}) }) }),
  saveProfitNet: (body: {
    stop: number;
    trail: boolean;
    trail_start: number;
    trail_keep: number;
    trail_start2: number;
    trail_keep2: number;
    unit?: "RS" | "PCT";
    stop_pct?: number;
    trail_start_pct?: number;
    trail_start2_pct?: number;
    trail_mode?: "STEPS" | "AUTO";
    auto_loss?: boolean;
    trail_from?: string;
    trail_strong_at?: string;
    trail_strong_rs?: number;
    trail_strong_keep?: number;
  }) =>
    request<AllBotsGuard>("/api/bots/guard", { method: "PUT", body: JSON.stringify({ ...body, target: 0, trail_only: true }) }),
  /** The safety net played on past days: the bots' market days or one backtest run (read-only). */
  tryProfitNet: (q: {
    source: "market" | "replay";
    run?: number;
    mode: "AUTO" | "STEPS";
    start?: number;
    keep?: number;
    start2?: number;
    keep2?: number;
    stop?: number;
    auto_loss?: boolean;
    from?: string;
    strong_at?: string;
    strong_rs?: number;
    strong_keep?: number;
  }) => {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null) params.set(k, String(v));
    return request<SafetyNetTry>(`/api/bots/guard/try?${params}`, undefined, 30000);
  },
  /** Each stock's best safety net / exit time from its own past P&L (read-only; about half a second a stock). */
  stockNetBest: (q: { source: "market" | "replay"; runs?: string; last?: number; days?: number; bot: number; scope: "ARMED" | "ALL"; judge: SafetyNetJudge }) => {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null && v !== "") params.set(k, String(v));
    return request<StockNetBest>(`/api/stock-net/best?${params}`, undefined, 180000, false);
  },
  /** Many sets of the safety net's numbers played on the same past days, best first by `judge` (read-only). */
  findProfitNet: (q: { source: "market" | "replay"; run?: number; judge: SafetyNetJudge }) => {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null) params.set(k, String(v));
    return request<SafetyNetBest>(`/api/bots/guard/try-best?${params}`, undefined, 60000);
  },
  /** Many sets of a bot's open-profit lock numbers played on its past open trades, best first by `judge` (read-only). */
  findOpenLock: (q: { desk: string; source: "market" | "replay"; run?: number; days?: number; judge: SafetyNetJudge }) => {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null) params.set(k, String(v));
    return request<OpenLockBest>(`/api/open-lock/best?${params}`, undefined, 120000, false);
  },
  /** Many sets of the day trailing stop's numbers (₹) played on the same past days, best first by `judge` (read-only). */
  findDayTsl: (q: { source: "market" | "replay"; run?: number; days?: number; judge: SafetyNetJudge }) => {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null) params.set(k, String(v));
    return request<DayTslBest>(`/api/bots/guard/tsl-best?${params}`, undefined, 60000);
  },
  /** Save the trailing stop on the day's P&L (the other all-bots limits stay as they are). */
  saveDayTsl: (body: { on: boolean; unit: "RS" | "PCT"; sl: number; step: number; move: number }) =>
    request<AllBotsGuard>("/api/bots/guard/tsl", { method: "PUT", body: JSON.stringify(body) }),
  /** The day trailing stop played on the bots' market days or one backtest run, with one day's chart (read-only). */
  tryDayTsl: (q: { source: "market" | "replay"; run?: number; days?: number; unit: "RS" | "PCT"; sl: number; step: number; move: number; day?: string }) => {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null) params.set(k, String(v));
    return request<DayTslTry>(`/api/bots/guard/tsl-try?${params}`, undefined, 30000);
  },
  killAllBots: () => request<{ bot: number; bot_status: string }[]>("/api/bots/kill-all", { method: "POST" }),
  setMode: (mode: "PAPER" | "LIVE", confirmLive = false) =>
    request<{ trading_mode: string }>("/api/mode", {
      method: "POST",
      body: JSON.stringify({ mode, confirm_live: confirmLive }),
    }),
  start: () => request<{ bot_status: string }>("/api/bot/start", { method: "POST" }),
  forceOrder: (symbol: string) =>
    request<{ bot_status: string; last_signal: string }>("/api/bot/force", {
      method: "POST",
      body: JSON.stringify({ symbol }),
    }),
  pause: () => request<{ bot_status: string }>("/api/bot/pause", { method: "POST" }),
  kill: () => request<{ bot_status: string; halt_reason: string }>("/api/bot/kill", { method: "POST" }),
  /** Today's trade count back to 0; the daily cap counts again from here. Not during a replay. */
  resetTrades: () =>
    request<{ bot_status: string; trades_today: number; was: number }>("/api/bot/reset-trades", { method: "POST" }),
  /** Answer a 1-minute review. EXIT closes only the reviewed trade; WAIT only records the answer. */
  answerReview: (id: number, action: "exit" | "wait") =>
    request<ReviewItem & { result: string }>(`/api/bot/review/${id}/${action}`, { method: "POST" }),
  closePosition: (symbol: string) =>
    request<{ bot_status: string; last_signal: string }>("/api/bot/close", {
      method: "POST",
      body: JSON.stringify({ symbol }),
    }),
  /** Close the open trade and open the same stock the other way at once (reverse_exit.py). LIVE needs confirmLive. */
  reversePosition: (symbol: string, confirmLive = false) =>
    request<{ bot_status: string; last_signal: string }>("/api/bot/reverse", {
      method: "POST",
      body: JSON.stringify({ symbol, confirm_live: confirmLive }),
    }),
  /** Newest 200 trades across all books; the page polls this. */
  trades: (): Promise<TradeRow[]> => request<TradeRow[]>("/api/trades").then((rows) => rows.map((r) => tradeBeforeCharges(r))),
  /** Recorded second-by-second prices, [[epoch seconds, price], ...]. Live market minutes only. */
  ticks: (symbol: string, start: number, end: number) =>
    request<{ symbol: string; ticks: [number, number][] }>(
      `/api/ticks?${new URLSearchParams({ symbol, start: String(start), end: String(end) })}`
    ),
  /** Turn the per-second Groww price fetch (and its record) on or off, for both desks. */
  setTickFeed: (on: boolean) =>
    request<{ on: boolean }>("/api/ticks/feed", { method: "PUT", body: JSON.stringify({ on }) }),
  /** One whole book, newest first, up to 20,000 trades. */
  /** One book; on a bot's desk only that bot's PAPER / LIVE trades. */
  tradeBook: (mode: TradeBookMode, run?: number | null) =>
    request<TradeBookPayload>(
      `/api/trades/book?mode=${mode}${deskBot() != null && (mode === "PAPER" || mode === "LIVE") ? `&bot=${deskBot()}` : ""}${
        run != null ? `&run=${run}` : ""
      }`,
      undefined,
      30000
    ).then(
      (body): TradeBook => ({
        total: body.total,
        rows: body.rows.map(({ strategy_ref, ...row }) =>
          tradeBeforeCharges({
            ...row,
            strategy: strategy_ref == null ? null : body.strategies[strategy_ref] ?? null,
          })
        ),
      })
    ),
  /** One whole book for the Reports page: every SMA bot's trades (rows carry `bot`), whatever desk is open. */
  reportBook: (mode: TradeBookMode) =>
    request<TradeBookPayload>(`/api/trades/book?mode=${mode}`, undefined, 30000).then(
      (body): TradeBook => ({
        total: body.total,
        rows: body.rows.map(({ strategy_ref, ...row }) =>
          tradeBeforeCharges({
            ...row,
            strategy: strategy_ref == null ? null : body.strategies[strategy_ref] ?? null,
          })
        ),
      })
    ),
  /** Each trade's P&L through its life (backend trade_curve.py), for the blotter's small line graphs. Any book. */
  tradeCurves: (ids: number[]) =>
    request<{ curves: Record<string, TradeCurve> }>(`/api/trades/curves?ids=${ids.join(",")}`, undefined, 20000),
  tradeCounts: () =>
    request<Record<TradeBookMode, number>>(deskBot() != null ? `/api/trades/counts?bot=${deskBot()}` : "/api/trades/counts"),
  /** This desk's bot's replay (each bot has its own; they can play together). */
  replayInfo: () => request<ReplayInfo>(replayPath("/api/replay")),
  /** Every bot's replay, keyed "1"-"4". */
  replayAll: () => request<Record<string, ReplayInfo>>("/api/replay/all"),
  /** Backtest the Scalp page's own picks: each day, the top N at the pick time. */
  replayScalpPicks: (body: {
    date: string;
    end_date: string;
    universe: string[];
    pick_time: string;
    top_n: number;
    min_atr_pct: number;
    min_value_cr: number;
    require_bias: boolean;
    speed?: number;
    /** Last price (LTP) range in ₹ at the pick time; 0 = no bound. */
    /** Also trade Bot 1's armed stocks, from 09:15 (backend replay.armed_part). */
    with_armed?: boolean;
    price_min?: number;
    price_max?: number;
  }) =>
    request<ReplayInfo>("/api/replay/scalp-picks", { method: "POST", body: JSON.stringify({ speed: 300, ...body }) }, 20000),
  /** Backtest the strong-trend picks (backend trend_picks.py): each day, the top N strong trends at the pick time,
   * traded by `bot` from that minute. Practice money; nothing is armed. */
  replayTrendPicks: (body: {
    date: string;
    end_date: string;
    universe: string[];
    pick_time: string;
    top_n: number;
    direction: TrendPickDirection;
    minutes: number;
    /** NORMAL = real candles, HA = the trend read on Heikin Ashi candles. */
    candles?: "NORMAL" | "HA";
    /** Today's first N candles left out of the trend read (0 = none). */
    skip_candles?: number;
    /** Trade until this time each day ("HH:MM", up to 15:30 = the close). */
    until?: string;
    bot: number;
    speed?: number;
    /** Play the bot's hand-offs to Bot 2 / Bot 3 inside the run (on by default, like the replay bar). */
    play_handoffs?: boolean;
    day_cap?: boolean;
    with_armed?: boolean;
    price_basis?: PriceBasis;
    /** Last price (LTP) range in ₹ at the pick time; 0 = no bound. */
    price_min?: number;
    price_max?: number;
  }) => request<ReplayInfo>("/api/replay/trend-picks", { method: "POST", body: JSON.stringify({ speed: 300, ...body }) }, 20000),
  /** Auto-arm replay (backend auto_arm.py): past days played like live ones, each stock armed at the minute the Scalp
   * auto-arm would have armed it, traded by `bot` from then on. Practice money; nothing is armed for real. */
  replayAutoArm: (body: AutoArmBody & { speed: number }) => request<ReplayInfo & { notes?: string[] }>("/api/replay/auto-arm", { method: "POST", body: JSON.stringify(body) }, 60000),
  /** Backtest the Most active picks (backend active_picks.py): each day, the top N by the chosen column at the pick
   * time, traded by `bot` from that minute. Practice money; nothing is armed. */
  replayActivePicks: (body: {
    date: string;
    end_date: string;
    universe: string[];
    pick_time: string;
    top_n: number;
    rank: ActivePickRank;
    bias: ActivePickBias;
    min_value_cr: number;
    until?: string;
    bot: number;
    play_handoffs: boolean;
    /** Stop each day at the bot's max trades / day, as live (default on). */
    day_cap?: boolean;
    with_armed?: boolean;
    price_basis?: PriceBasis;
    speed?: number;
    /** Last price (LTP) range in ₹ at the pick time; 0 = no bound. */
    price_min?: number;
    price_max?: number;
  }) => request<ReplayInfo>("/api/replay/active-picks", { method: "POST", body: JSON.stringify({ speed: 300, ...body }) }, 20000),
  /** Saved-scan backtest (backend saved_picks.py): each day's first saved Most active scan at or after `at`, the top N
   * by one or more columns (average place), traded by `bot` from the minute after the scan read them, at `qty` shares
   * (0 = the bot's own). Practice money; nothing is armed. */
  replaySavedScans: (body: {
    date: string;
    end_date: string;
    at: string;
    rank_by: SavedScanColumn[];
    top_n: number;
    qty: number;
    side: "ANY" | "BUYERS" | "SELLERS";
    min_value_cr: number;
    min_rvol: number;
    price_min?: number;
    price_max?: number;
    until?: string;
    bot: number;
    play_handoffs: boolean;
    /** Stop each day at the bot's max trades / day, as live (default on). */
    day_cap?: boolean;
    with_armed?: boolean;
    price_basis?: PriceBasis;
    speed?: number;
  }) => request<ReplayInfo & { notes?: string[]; days_with_picks?: number }>("/api/replay/saved-scans", { method: "POST", body: JSON.stringify({ speed: 300, ...body }) }, 120000),
  /** Cross scan backtest (backend cross_picks.py): each day's saved Cross scans, else the same scan worked out from that
   * day's candles; `bot` trades each stock from the minute it was listed. Practice money; nothing is armed. */
  replayCrossScans: (body: CrossPickBody) =>
    request<ReplayInfo & { notes?: string[]; saved_days?: number; candle_days?: number }>("/api/replay/cross-scans", { method: "POST", body: JSON.stringify({ speed: 300, ...body }) }, 120000),
  /** Turning / one-way price backtest: `bot` trades each stock from the minute the list first showed it. Practice money. */
  replayDayPicks: (kind: PickHistoryKind, body: DayPickBody & (TurnPickFields | OneWayPickFields)) =>
    request<ReplayInfo & { notes?: string[]; saved_days?: number; candle_days?: number }>(DAY_PICK_PATH[kind], { method: "POST", body: JSON.stringify({ speed: 300, ...body }) }, 120000),
  /** Past days of those lists and what each stock did after (backend pick_history.py). Read-only. */
  pickHistory: (kind: PickHistoryKind, rows = true) => request<PickHistoryView>(`/api/pick-history/${kind}?rows=${rows}`, undefined, 30000, false),
  pickHistoryStart: (kind: PickHistoryKind, body: DayPickBody & (TurnPickFields | OneWayPickFields)) =>
    request<PickHistoryView>(`/api/pick-history/${kind}/start`, { method: "POST", body: JSON.stringify(body) }, 120000, false),
  pickHistoryStop: (kind: PickHistoryKind) => request<PickHistoryView>(`/api/pick-history/${kind}/stop`, { method: "POST" }, undefined, false),
  replayOneSided: (body: OneSidedPickBody) =>
    request<ReplayInfo & { notes?: string[]; days_with_picks?: number }>("/api/replay/one-sided", { method: "POST", body: JSON.stringify({ speed: 300, ...body }) }, 120000),
  /** News backtest: read and tag past news (returns at once; poll `newsBacktest`), then trade it (news_events.py, news_picks.py). */
  newsBacktest: () => request<NewsReadView>("/api/news-backtest", undefined, undefined, false),
  newsBacktestRead: (body: NewsReadBody) => request<NewsReadView>("/api/news-backtest/read", { method: "POST", body: JSON.stringify(body) }, undefined, false),
  newsBacktestStop: () => request<NewsReadView>("/api/news-backtest/stop", { method: "POST" }, undefined, false),
  replayNews: (body: NewsPickBody) =>
    request<ReplayInfo & { notes?: string[]; headlines?: number; stocks_with_news?: number }>("/api/replay/news", { method: "POST", body: JSON.stringify({ speed: 300, ...body }) }, 180000),
  /** Stock ranking: backtest a bot's strategy on many stocks in batches, then rank the stocks (stock_rank.py). */
  stockRankStart: (body: {
    date: string;
    end_date: string;
    universe: string[];
    bot: number;
    batch: number;
    play_handoffs: boolean;
    lists?: string[];
    /** A finished backtest of fixed stocks: batch 1 = its stocks, every batch plays its saved settings and days. */
    fixed_run?: number;
    /** Test only stocks whose last price now is inside this ₹ range (0 = no bound). */
    price_min?: number;
    price_max?: number;
  }) => request<StockRankJob>("/api/stock-rank", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  stockRanks: () => request<{ running: number | null; items: StockRankJob[] }>("/api/stock-rank", undefined, undefined, false),
  stockRank: (id: number, earlierDays = 0) =>
    request<StockRankView>(`/api/stock-rank/${id}?earlier_days=${earlierDays}`, undefined, 30000, false),
  stockRankResume: (id: number) =>
    request<StockRankJob>(`/api/stock-rank/${id}/resume`, { method: "POST" }, 20000, false),
  stockRankStop: () => request<{ stopped: boolean }>("/api/stock-rank/stop", { method: "POST" }, 20000, false),
  stockRankDelete: (id: number) => request<{ deleted: number }>(`/api/stock-rank/${id}`, { method: "DELETE" }, 20000, false),
  trendPicksAuto: () => request<TrendPicksAuto>("/api/trend-picks/auto", undefined, undefined, false),
  /** Compare pick times: the same strong-trend pick backtest once per time, one after another (trend_compare.py). */
  trendCompareStart: (body: {
    date: string;
    end_date: string;
    universe: string[];
    times: string[];
    top_n: number;
    direction: TrendPickDirection;
    minutes: number;
    candles?: "NORMAL" | "HA";
    skip_candles?: number;
    until?: string;
    bot: number;
    lists?: string[];
    play_handoffs?: boolean;
    day_cap?: boolean;
    with_armed?: boolean;
    price_basis?: PriceBasis;
    source?: "TREND" | "ACTIVE";
    rank?: ActivePickRank;
    bias?: ActivePickBias;
    min_value_cr?: number;
    /** Last price (LTP) range in ₹ at the pick time; 0 = no bound. */
    price_min?: number;
    price_max?: number;
  }) => request<TrendCompare>("/api/trend-picks/compare", { method: "POST", body: JSON.stringify(body) }, 20000, false),
  trendCompares: () =>
    request<{ running: number | null; items: TrendCompare[] }>("/api/trend-picks/compare", undefined, undefined, false),
  trendCompare: (id: number) =>
    request<TrendCompare & { result: TrendCompareResult }>(`/api/trend-picks/compare/${id}`, undefined, 30000, false),
  trendCompareStop: () => request<{ stopped: boolean }>("/api/trend-picks/compare/stop", { method: "POST" }, 20000, false),
  trendCompareDelete: (id: number) =>
    request<{ deleted: number }>(`/api/trend-picks/compare/${id}`, { method: "DELETE" }, 20000, false),
  saveTrendPicksAuto: (body: Partial<Omit<TrendPicksAuto, "last_day" | "last_run_id" | "last_note">>) =>
    request<TrendPicksAuto>("/api/trend-picks/auto", { method: "PUT", body: JSON.stringify(body) }, 20000, false),
  /** `symbols` replays those stocks instead of the armed ones (they are not armed); `bot` whose settings (default 1). */
  /** This desk's bot's replay runs cut short (a deploy/restart, or Stop) with days left, newest first. */
  replayResumable: (bot?: number) =>
    request<ResumableRun[]>(bot ? `/api/replay/resumable?bot=${bot}` : replayPath("/api/replay/resumable"), undefined, undefined, false),
  /** Carry on a cut-short run from its first unfinished day, on the bot it belongs to. */
  replayResume: (runId: number, speed: number, bot: number) =>
    request<ReplayInfo>(
      `/api/replay/resume?bot=${bot}`,
      { method: "POST", body: JSON.stringify({ run_id: runId, speed }) },
      20000,
      false
    ),
  /** Can a finished run be carried on past its last day (the next day it would play, the latest finished day)? */
  replayExtendable: (runId: number) =>
    request<ReplayExtendable>(`/api/replay/runs/${runId}/extendable`, undefined, 20000, false),
  /** Carry a finished run on from the day after its last day up to `endDate` (blank = the latest finished day),
   * with the settings it was started with; the same run then covers both stretches. */
  replayExtend: (runId: number, endDate: string | null, speed = 300) =>
    request<ReplayInfo & { notes?: string[]; added_days?: number }>(
      "/api/replay/extend",
      { method: "POST", body: JSON.stringify({ run_id: runId, end_date: endDate || null, speed }) },
      60000,
      false
    ),
  /** `asArmed`: the stocks the bot had armed on those days, each traded only while it was armed live (arm log). */
  /** `playHandoffs`: a stock handed to Bot 2 / Bot 3 stays in the run on that bot's settings (handoff_chain.py). */
  replayStart: (...args: Parameters<typeof replayStartBody>) =>
    request<ReplayInfo>(
      "/api/replay/start",
      {
        method: "POST",
        body: JSON.stringify(replayStartBody(...args)),
      },
      20000
    ),
  /** When each stock was armed on / taken off a desk's Trade list on one IST day (arm_log.py). */
  /** Stocks handed between the bots: a backtest run's (`runId`), else a market day's (handoff_log.py). */
  handoffs: (q: { runId?: number; day?: string; bot?: number } = {}) => {
    const p = new URLSearchParams();
    if (q.runId != null) p.set("run_id", String(q.runId));
    if (q.day) p.set("day", q.day);
    if (q.bot != null) p.set("bot", String(q.bot));
    return request<{ run_id: number | null; day: string | null; rows: HandoffRow[] }>(`/api/handoffs?${p.toString()}`);
  },
  /** A live desk's missed entries on one day: signals the bot did not take, and why (backend skip_log.py; read-only). */
  liveSkips: (desk: string, day?: string, mode?: string) =>
    request<LiveSkips>(`/api/skips?desk=${desk}${day ? `&day=${day}` : ""}${mode ? `&mode=${mode}` : ""}`, undefined, 30000),
  armLog: (desk: string, day?: string) =>
    request<ArmLogDay>(`/api/arm-log?desk=${encodeURIComponent(desk)}${day ? `&day=${day}` : ""}`),
  /** The newest `limit` runs (server default 50, at most 500). */
  replayRuns: (limit?: number): Promise<ReplayRun[]> =>
    request<ReplayRun[]>(limit ? `/api/replay/runs?limit=${limit}` : "/api/replay/runs").then((runs) => runs.map((r) => runOnBasis(r))),
  /** A bot's real days (0 = all bots) per day, week, month or the picked dates, each shaped like a run (live_book.py). */
  liveResults: (q: LiveResultsQuery): Promise<ReplayRun[]> => {
    const p = new URLSearchParams({ bot: String(q.bot), book: q.book, by: q.by, limit: String(q.limit) });
    if (q.start) p.set("start", q.start);
    if (q.end) p.set("end", q.end);
    return request<ReplayRun[]>(`/api/replay/live-results?${p.toString()}`, undefined, 30000, false).then((runs) => runs.map((r) => runOnBasis(r)));
  },
  replayRun: (id: number): Promise<ReplayRun> =>
    request<ReplayRun>(`/api/replay/runs/${id}`).then((r) => runOnBasis(r)),
  /** Each trade's latest saved Most active read before its entry (by trade id); trades without one are left out. */
  replayRunMarketReads: (id: number) => request<Record<string, MarketRead>>(`/api/replay/runs/${id}/market-reads`),
  replayRunTrendReads: (id: number, opts: { symbol?: string; day?: string; workOut?: boolean } = {}) => {
    const q = new URLSearchParams();
    if (opts.symbol) q.set("symbol", opts.symbol);
    if (opts.day) q.set("day", opts.day);
    if (opts.workOut) q.set("work_out", "true");
    return request<TrendReadsResult>(`/api/replay/runs/${id}/trend-reads${q.toString() ? `?${q}` : ""}`);
  },
  /** Put the strategy a backtest run played with onto a bot (Trade list, mode and name stay). No order is placed. */
  /** source "bot5" = the Bot 5 settings the run's fast-mover hand-off played with, not the replayed bot's strategy. */
  applyRunStrategy: (
    id: number,
    toDesk: "1" | "2" | "3" | "4" | "5" | "research",
    reset: boolean,
    withStocks: boolean,
    confirmLive = false,
    source: "run" | "bot5" = "run"
  ) =>
    request<{ desk: string; changed: string[]; notes: string[]; run_id: number }>(
      `/api/replay/runs/${id}/apply`,
      {
        method: "POST",
        body: JSON.stringify({ to_desk: toDesk, reset, stock_settings: withStocks, confirm_live: confirmLive, source }),
      },
      15000,
      false
    ),
  /** Save (blank clears) the person's notes on a backtest run. Display only. */
  replayRunNote: (id: number, note: string) =>
    request<{ id: number; note: string }>(`/api/replay/runs/${id}/note`, { method: "PUT", body: JSON.stringify({ note }) }),
  /** One run looked at closely: day / stock P&L, day high / low, every-day losers and winners (read-only). */
  replayRunAnalysis: (id: number, basis: "gross" | "net") =>
    request<RunAnalysis>(`/api/replay/runs/${id}/analysis?basis=${basis}`, undefined, 30000),
  /** A run's missed entries: signals the bot did not take, with the reasons (backend skip_log.py; read-only). */
  /** Better settings found from the run's missed entries (miss_tune.py; an estimate, nothing saved). */
  replayRunTune: (id: number) => request<RunTune>(`/api/replay/runs/${id}/skips/tune`, undefined, 60000),
  /** Play the run's days again with its settings plus these changes; the bot's own settings are not touched. */
  /** A bot's real days (a negative id): `bot` = whose replay player plays them, with the settings its trades had. */
  replayRunTuneBacktest: (id: number, changes: Record<string, number | boolean | string>, bot?: number) =>
    request<ReplayInfo>(`/api/replay/runs/${id}/tune-backtest`, { method: "POST", body: JSON.stringify({ changes, speed: 300, bot }) }, 30000, false),
  replayRunSkips: (id: number) => request<RunSkips>(`/api/replay/runs/${id}/skips`, undefined, 30000),
  /** The auto square-off calculator on a run's minute P&L log (an estimate; nothing replays). */
  replayRunSquareOff: (
    id: number,
    basis: "gross" | "net",
    target: number,
    loss: number,
    at: string,
    net?: { start: number; keep: number; start2: number; keep2: number }
  ) =>
    request<RunSquareOff>(
      `/api/replay/runs/${id}/square-off?basis=${basis}&target=${target}&loss=${loss}${at ? `&at=${encodeURIComponent(at)}` : ""}` +
        (net && net.start > 0 ? `&net_start=${net.start}&net_keep=${net.keep}&net_start2=${net.start2}&net_keep2=${net.keep2}` : ""),
      undefined,
      30000
    ),
  /** Auto calculate: the best square-off rules for a run, tried on its own minute log (read-only). */
  replayRunSquareOffBest: (id: number, basis: "gross" | "net") =>
    request<SquareOffBest>(`/api/replay/runs/${id}/square-off/best?basis=${basis}`, undefined, 60000),
  /** Every day target × day stop loss pair, levels from the run's day highs / lows (or typed), on its minute log. */
  replayRunSquareOffGrid: (id: number, basis: "gross" | "net", targets = "", losses = "") =>
    request<SquareOffGrid>(
      `/api/replay/runs/${id}/square-off/grid?basis=${basis}` +
        (targets.trim() ? `&targets=${encodeURIComponent(targets)}` : "") +
        (losses.trim() ? `&losses=${encodeURIComponent(losses)}` : ""),
      undefined,
      60000
    ),
  /** Each listed run's best day stop loss + target; `pending` runs are still being worked out (ask again). Read-only. */
  replayBestPairs: (ids: number[], basis: "gross" | "net") =>
    request<RunBestPairs>(`/api/replay/best-pairs?ids=${ids.join(",")}&basis=${basis}`, undefined, 30000, false),
  /** Star or un-star a backtest run (display only). */
  replayRunFavorite: (id: number, favorite: boolean) =>
    request<{ id: number; favorite: boolean }>(`/api/replay/runs/${id}/favorite`, { method: "PUT", body: JSON.stringify({ favorite }) }),
  deleteReplayRun: (id: number) => request<{ deleted: number }>(`/api/replay/runs/${id}`, { method: "DELETE" }),
  /** Compare 2-8 runs on the days and stocks they all played: ranking, verdict, by stock / day / exit reason, settings. */
  /** Best stocks across backtests (backend stock_leaders.py): the filter choices and every run, light. Read-only. */
  /** `book` = the bots' own trades of that book instead of backtests. */
  stockLeadersOptions: (book?: LiveBookName | null) =>
    request<StockLeadersOptions>(`/api/replay/stock-leaders/options${book ? `?book=${book}` : ""}`, undefined, 30000, false),
  /** Best stocks across backtests: one row per stock over the runs the filters keep. Read-only. */
  stockLeaders: (f: StockLeadersFilter) => {
    const q = new URLSearchParams();
    if (f.book) q.set("book", f.book);
    if (f.start) q.set("start", f.start);
    if (f.end) q.set("end", f.end);
    if (f.bots?.length) q.set("bots", f.bots.join(","));
    if (f.strategies?.length) q.set("strategies", f.strategies.join(","));
    if (f.sources?.length) q.set("sources", f.sources.join(","));
    if (f.runs?.length) q.set("runs", f.runs.join(","));
    if (f.starred) q.set("starred", "true");
    if (f.min_days) q.set("min_days", String(f.min_days));
    q.set("basis", f.basis ?? "gross");
    return request<StockLeadersResult>(`/api/replay/stock-leaders?${q.toString()}`, undefined, 60000, false);
  },
  replayCompare: (runIds: number[], base?: number | null, basis: "gross" | "net" = "gross") =>
    request<BacktestCompare>(
      `/api/replay/compare?runs=${runIds.join(",")}${base ? `&base=${base}` : ""}&basis=${basis}`,
      undefined,
      60000,
      false
    ),
  /** The same runs trade by trade: wins / losers, time in trade, overlap with the base, takeaways, every trade. */
  replayCompareTrades: (runIds: number[], base?: number | null, basis: "gross" | "net" = "gross") =>
    request<CompareDetail>(
      `/api/replay/compare/trades?runs=${runIds.join(",")}${base ? `&base=${base}` : ""}&basis=${basis}`,
      undefined,
      60000,
      false
    ),
  /** The recent days a bot's own book (NSE live, practice, research) traded, each with its Compare id (negative). */
  replayCompareLiveDays: (bot: number, book: "LIVE" | "PAPER" | "RESEARCH") =>
    request<{ day: string; id: number; trades: number; gross: number }[]>(
      `/api/replay/compare/live-days?bot=${bot}&book=${book}`,
      undefined,
      20000,
      false
    ),
  /** One bot's replay, whichever desk the page is on (the Compare page's "Backtest this live day"). */
  replayInfoFor: (bot: number) => request<ReplayInfo>(`/api/replay?bot=${bot}`, undefined, 15000, false),
  /** One stock on one replayed day in each run: P&L minute by minute, its trades, the day's buyers % reads. */
  replayCompareStock: (runIds: number[], symbol: string, day: string) =>
    request<CompareStockDay>(
      `/api/replay/compare/stock?runs=${runIds.join(",")}&symbol=${encodeURIComponent(symbol)}&day=${day}`,
      undefined,
      30000,
      false
    ),
  /** `seek` moves the replayed day's clock to `at` (IST HH:MM): forward = fast-forward, back = the day replays to there. */
  replayControl: (action: "play" | "pause" | "stop" | "speed" | "seek", speed?: number, at?: string) =>
    request<ReplayInfo>(replayPath("/api/replay/control"), { method: "POST", body: JSON.stringify({ action, speed, at }) }, 20000),
  csvUrl: (mode?: TradeBookMode) =>
    `${SMA_API}/api/trades.csv${mode ? `?mode=${mode}` : ""}`,
  streamUrl: () => SMA_API.replace(/^http/, "ws") + "/ws/stream",
};

export function inr(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  const sign = value < 0 ? "-" : "";
  return sign + "₹" + Math.abs(value).toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function px(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}


/**
 * The state as seen from one stock: its last price and open position come
 * from its book, so a chart of another watched stock draws its own entry and
 * stop. The chart focus's own state is returned as it is.
 */
export function stateForSymbol(state: SmaState | null, symbol: string | null | undefined): SmaState | null {
  const name = (symbol ?? "").toUpperCase();
  if (!state || !name || (state.symbol ?? "").toUpperCase() === name) return state;
  const book = state.books?.find((b) => b.symbol.toUpperCase() === name);
  const held = book && book.direction !== "FLAT" && book.entry_price != null;
  return {
    ...state,
    symbol: name,
    ltp: book?.ltp ?? 0,
    day_open: null,
    day_change_pct: null,
    position: held
      ? {
          direction: book.direction as "LONG" | "SHORT",
          qty: book.qty,
          entry_price: book.entry_price as number,
          ma_cross_price: book.entry_price as number,
          atr_at_entry: 0,
          sl_trigger: book.stop_active === false ? null : book.sl_trigger,
          sl_order_id: "",
          entry_time: "",
          mode: state.mode,
          stop_active: book.stop_active ?? true,
          trailing: book.trailing ?? false,
          target: book.target ?? null,
        }
      : null,
  };
}


/** Sideways test (backend regime_study.py): how often the next window trended after each signal's reading. */
export type RegimeBucket = {
  bucket: string;
  samples: number;
  trended_pct?: number;
  vs_base?: number;
  next_crosses?: number;
  move_atr?: number;
  cross_pnl_pct?: number;
  win_pct?: number;
};
export type RegimeSignal = { key: string; label: string; buckets: RegimeBucket[]; spread: number; pnl_spread: number; verdict: string };
/** Strategy lab (backend strategy_lab.py). A rule's name and its label on the screen. */
export type StrategyLabRule = { name: string; label: string };
/** One number behind a lab rule (a bot setting); `rule` is "general" or "entry:rsi", "stop:SMART", "target:net"... */
export type StrategyLabNumber = { field: string; label: string; rule: string; kind: "num" | "int" | "bool" | "text" | "choice"; choices?: string[] };
export type StrategyLabNumberValue = number | string | boolean | null;
/** One of Groww's chart indicators (backend indicator_lib.py): what it is and how it is read. In the lab its entry
 * check and its exit are the rules named "i_<key>". */
export type ChartIndicator = { key: string; label: string; group: string; group_label: string; about: string; reads: string; exits: boolean };
/** One indicator set tried as entry checks on top of the lab's choice (strategy_lab.indicator_combos). */
export type LabIndicatorRow = {
  keys: string[];
  labels: string[];
  entries: string[];
  trades: number;
  net: number;
  gross: number;
  win_pct: number;
  profit_factor: number | null;
  green_pct: number;
  per_trade: number;
  drawdown: number;
  peak_margin: number;
  roc: number | null;
  delta_net: number;
  /** Net P&L in the first and the second half of the days. */
  halves: [number, number];
  /** Better than without indicators in both halves of the days. */
  holds: boolean;
  /** Too few trades to judge. */
  few: boolean;
};
export type LabIndicators = {
  judge: StrategyLabJudge;
  base: StrategyLabBrief & { halves: [number, number]; entries: string[] };
  singles: LabIndicatorRow[];
  combos: LabIndicatorRow[];
  best: LabIndicatorRow | null;
  best_holds: boolean;
  split: string | null;
  tried: number;
  catalog: ChartIndicator[];
};
export type StrategyLabRules = {
  indicators?: ChartIndicator[];
  entries: StrategyLabRule[];
  exits: StrategyLabRule[];
  stops: StrategyLabRule[];
  targets: StrategyLabRule[];
  /** Entry waits (fib = wait for a Fibonacci pullback). */
  pulls?: StrategyLabRule[];
  /** Hold choices ("0" = same day, "N" = hold a buy N trading days, delivery). */
  holds?: StrategyLabRule[];
  /** What can open trades (CROSS = SMA cross, STACK = 3 SMAs stacked, gaps widening) and the gap levels read. */
  sources?: StrategyLabRule[];
  stack_gaps?: number[];
  /** "Both gaps have widened for N candles" choices. */
  stack_widens?: number[];
  numbers?: StrategyLabNumber[];
};
export type StrategyLabStop = "NONE" | "ATR" | "TSL" | "SUPERTREND" | "VWAP" | "SMART" | "PLAN";
export type StrategyLabChoice = {
  entries: string[];
  exits: string[];
  stop: StrategyLabStop;
  targets: string[];
  entry_from?: string;
  entry_to?: string;
  qty?: number;
  /** Only these stocks count (the Stocks tab's tick boxes); empty = every stock of the run. */
  symbols?: string[];
  /** Intraday margin % of a trade's value, for the capital it needs (20 = 5x). */
  margin_pct?: number;
  /** What opens trades: the SMA cross, or the three SMAs stacked with both gaps widening (backend stack_entry). */
  source?: "CROSS" | "STACK";
  /** With STACK: each gap at least this % (one of the run's stack_gaps). */
  stack_gap?: number;
  /** With STACK: both gaps widened this many candles in a row (null / unset = the bot's own count when read). */
  stack_widen?: number | null;
  /** With STACK: only lines lined up at most this many candles before the entry (0 = not checked). */
  stack_fresh?: number;
  /** Loss limit per trade in ₹ (backend trade_loss.py); 0 = off. */
  trade_loss_rs?: number;
  /** Wait for a Fibonacci pullback (backend fibonacci.py): the entry waits at the level instead of the next open. */
  fib_pull?: boolean;
  /** Hold a buy for N trading days (delivery) instead of squaring it off the same day; 0 = intraday. Lab only. */
  hold_days?: number;
};
/** The money the kept trades needed (strategy_lab.capital). */
export type StrategyLabCapital = {
  peak_value: number;
  peak_margin: number;
  peak_at: string | null;
  peak_open: number;
  max_trade_value: number;
  avg_trade_value: number;
  margin_pct: number;
  return_pct: number | null;
  return_on_margin_pct: number | null;
  per_day: { day: string; peak_value: number; peak_margin: number }[];
};
export type StrategyLabJob = {
  id: string;
  status: "RUNNING" | "DONE" | "STOPPED" | "FAILED" | "INTERRUPTED";
  label: string;
  /** NSE stocks (default, missing on older runs) or US stocks (New York's clock, dollars; read-only). */
  market?: "NSE" | "US";
  /** A US run's money per trade (whole shares of this many dollars). */
  us_dollars?: number;
  bot: number;
  /** The candle the run read every stock on (null = the bot's own). */
  minutes?: number | null;
  symbols: string[];
  first: string;
  last: string;
  days: string[];
  done: number;
  total: number;
  errors: { symbol: string; error: string }[];
  trades: number;
  started_at: string | null;
  finished_at: string | null;
  settings: Record<string, unknown> | null;
  choice: StrategyLabChoice | null;
  /** The Numbers panel's changes this run was read with (every stock). */
  numbers?: Record<string, StrategyLabNumberValue>;
  /** The bot's numbers as read, with those changes on. */
  fields?: Record<string, StrategyLabNumberValue>;
  /** The auto-arm form the run was started with (the Numbers panel's re-read sends it again). */
  arm_body?: LabAutoArmBody | null;
  /** Auto-arm picks (backend strategy_lab `pick_rule`): the rule as a backtest saves it, null for a plain list run. */
  pick?: Record<string, unknown> | null;
  /** Per day, each stock the auto-arm would have armed and its minute. */
  picks?: Record<string, { symbol: string; at: string; side?: string; why?: string }[]> | null;
  /** load = reading the candles, pick = finding each day's arms, read = reading the picked stocks' trades. */
  phase?: "load" | "pick" | "read";
  /** The bot's settings in use that the lab does not play (backend strategy_lab.not_played_all); `stocks` = only those stocks have it. */
  not_played?: { field: string; value: unknown; stocks: string[] }[];
  /** Why it is not DONE in plain words (a deploy / restart, the Stop button, a failure). */
  why?: string | null;
  /** It can be carried on from where it stopped, and how many stocks it still has to read. */
  resumable?: boolean;
  left?: number;
  /** Stocks read so far (Resume skips them), how many times it was resumed, and when progress was last saved. */
  read?: string[];
  resumed?: number;
  progress_at?: string | null;
};
/** The Trend quality auto-arm rule for the Strategy lab's picks (backend LabAutoArm); unset values = the live auto-arm's. */
export type LabAutoArmBody = {
  first: string;
  last: string;
  every_min: 1 | 2 | 3 | 5 | 10 | 15 | 30;
  minutes: 1 | 3 | 5 | 10 | 15;
  candles: "NORMAL" | "HA";
  skip_candles: number;
  min_checks?: number;
  side?: "BOTH" | "UP" | "DOWN";
  stack?: boolean;
  widen?: number;
  third?: number;
  max_day?: number;
  order?: "STRONG" | "AZ";
  price_min?: number;
  price_max?: number;
};
export type StrategyLabView = { running: boolean; current: StrategyLabJob | null; jobs: StrategyLabJob[]; rules: StrategyLabRules };
export type StrategyLabTotals = {
  trades: number;
  gross: number;
  net: number;
  charges: number;
  wins: number;
  win_pct: number;
  per_trade: number;
  profit_factor: number | null;
  days: number;
  green_days: number;
  green_pct: number;
  per_day: number;
  best_trade: number;
  worst_trade: number;
  best_day: number;
  worst_day: number;
  drawdown: number;
  stocks: number;
};
export type StrategyLabTrade = {
  symbol: string;
  day: string;
  side: "LONG" | "SHORT";
  entry_ts: number;
  entry_price: number;
  exit_ts: number;
  exit_price: number;
  reason: string;
  qty: number;
  gross: number;
  net: number;
  charges: number;
  best: number;
  worst: number;
  /** Held past its entry day ("hold for N days"): sold on this trading day after the entry day. */
  held_days?: number;
};
export type StrategyLabResult = {
  /** Rules ("entry:fresh", "stop:SMART"…) the run was read without (read before the lab knew them). */
  missing?: string[];
  /** A US run: its market, its currency and the rules the lab cannot answer for US stocks (part of `missing`). */
  market?: "US";
  currency?: "USD";
  us_off?: string[];
  /** True when the run was read before the three-SMA source existed (read the days again for it). */
  stack_missing?: boolean;
  /** The three SMA lengths the STACK source read, and the widening candles it needed. */
  stack_lines?: number[] | null;
  stack_widen?: number | null;
  /** The widening choices this run holds (null = read before the choice: only stack_widen). */
  stack_widens?: number[] | null;
  totals: StrategyLabTotals;
  per_day: { day: string; trades: number; gross: number; net: number; cum_gross: number }[];
  per_stock: { symbol: string; trades: number; win_pct: number; gross: number; net: number; days: number; green_days: number; per_trade: number }[];
  /** Each stock on each day (older results have none). */
  per_stock_day?: { symbol: string; day: string; trades: number; wins: number; gross: number; net: number }[];
  by_reason: { reason: string; trades: number; gross: number; wins: number }[];
  skipped: { refused: number; in_position: number; outside_window: number; stock_cap: number; unticked?: number };
  base_trades: number;
  capital?: StrategyLabCapital;
  /** Every stock of the run with its base trades (signals). */
  universe?: { symbol: string; signals: number }[];
  choice: Required<StrategyLabChoice>;
  settings: Record<string, unknown>;
  trades?: StrategyLabTrade[];
  trades_cut?: number;
};
export type StrategyLabRecommendRow = {
  kind: "entry" | "exit" | "stop" | "target";
  name: string;
  label: string;
  on: boolean;
  gross_now: number;
  gross_changed: number;
  net_now: number;
  net_changed: number;
  delta_gross: number;
  delta_net: number;
  trades_now: number;
  trades_changed: number;
  win_pct_now: number;
  win_pct_changed: number;
  profit_factor_changed: number | null;
  green_pct_changed: number;
  /** The most margin in use at one moment, and net ÷ it in % (null without trades). */
  capital_now?: number;
  capital_changed?: number;
  roc_now?: number | null;
  roc_changed?: number | null;
  delta_roc?: number | null;
};
/** How the lab's search judges a set of rules: the most P&L after charges, or the best return on capital. */
export type StrategyLabJudge = "NET" | "ROC";
/** Totals plus the capital they needed (`peak_margin`, `peak_value`) and the return on it (`roc`, %). */
export type StrategyLabBrief = StrategyLabTotals & { peak_margin?: number; peak_value?: number; roc?: number | null };
export type StrategyLabRecommend = {
  judge?: StrategyLabJudge;
  missing?: string[];
  now: StrategyLabBrief;
  rows: StrategyLabRecommendRow[];
  best: {
    choice: Required<StrategyLabChoice>;
    totals: StrategyLabBrief;
    steps: { kind: string; name: string; net_before: number; net_after: number; trades: number; roc_before?: number | null; roc_after?: number | null }[];
    settings: Record<string, unknown>;
    /** Better than the choice now in both halves of the days. */
    holds?: boolean;
    halves?: [[number, number], [number, number]];
    split?: string | null;
  };
  /** Groww's chart indicators tried alone and together as entry checks. */
  indicators?: LabIndicators;
};

export type PortfolioRiskLimits = {
  on: boolean;
  /** 0 = that limit is not checked. */
  max_gross_rs: number;
  max_net_rs: number;
  max_positions: number;
  max_stock_rs: number;
  max_together: number;
  together_corr: number;
  max_sector_rs: number;
  max_sector_positions: number;
  /** ₹ each trade risks to its stop; the quantity follows. 0 = the bots' own quantity. */
  risk_per_trade_rs: number;
  risk_max_x: number;
  /** The whole book's usual day swing in ₹. 0 = not checked. */
  vol_budget_rs: number;
};
export type PortfolioRiskView = PortfolioRiskLimits & {
  books: {
    mode: "PAPER" | "LIVE";
    positions: number;
    long: number;
    short: number;
    gross: number;
    net: number;
    largest: { symbol: string; value: number }[];
    together: { a: string; b: string; corr: number }[];
    positions_list: { bot: number; symbol: string; side: string; qty: number; price: number; value: number }[];
    /** The book's usual day swing in ₹ (null = could not be worked out). */
    swing: number | null;
    sectors: { sector: string; value: number; positions: number; long: number; short: number }[];
  }[];
  recent: { at: number; bot: number; mode: string; symbol: string; side: string; value: number; why: string; kind?: "refused" | "sized" }[];
  refused_today: number;
};

export type RegimeReport = {
  samples: number;
  stocks?: number;
  days?: number;
  base_trended_pct?: number;
  base_next_crosses?: number;
  base_cross_pnl_pct?: number;
  min_bucket?: number;
  signals: RegimeSignal[];
  best: string | null;
  stopped?: boolean;
  /** Each stock's own scores and the bot it suits (older saved reports have none). */
  by_stock?: RegimeStock[];
};
/** One stock in the Sideways test: trend / choppy score and where it belongs (backend regime_study.suggest). */
export type RegimeStock = {
  symbol: string;
  windows: number;
  days: number;
  trend_score: number;
  chop_score: number;
  avg_crosses: number;
  follow_pct: number;
  follow_win_pct: number;
  efficiency: number;
  adx: number | null;
  move_atr: number;
  by_time: { at: string; windows: number; trended_pct: number }[];
  bot: 1 | 2 | 3 | null;
  verdict: "TRENDING" | "CHOPPY" | "MIXED" | "NOT_ENOUGH";
  headline: string;
  why: string[];
};
export type RegimeStudy = {
  status: "IDLE" | "RUNNING" | "DONE" | "FAILED";
  done: number;
  total: number;
  errors: { symbol: string; error: string }[];
  params: { symbols?: number; days?: number; minutes?: number; window?: number; sma_fast?: number; sma_slow?: number };
  started_at: string | null;
  finished_at: string | null;
  report: RegimeReport | null;
};

/** Choppy or trending read of one armed stock (backend stock_regime.py, the Trend quality card's arithmetic). */
export type StockRegime = {
  minutes: number;
  score: "TRENDING" | "MIXED" | "CHOPPY";
  crosses: number;
  phase: "BULL" | "BEAR" | "CHOP" | null;
  phase_since: string | null;
  phase_move_pct: number | null;
  phase_candles: number;
  strong_phases: number;
  /** CHOP only because fewer than 5 of today's candles have closed (too early to tell). */
  phase_early?: boolean;
  phases: { side: "BULL" | "BEAR" | "CHOP"; start: number; end: number }[];
};

/** Settings and last alerts of the Scalp page's Telegram alerts (information only, never trades). */
export type ScalpAlerts = {
  strong_on: boolean;
  /** How many of the seven strong-trend checks must pass (6 or 7). */
  strong_min_checks: number;
  strong_side: "BOTH" | "UP" | "DOWN";
  pressure_on: boolean;
  /** Buyers' (or sellers') share of the waiting orders, in %, at or above which the alert goes. */
  pressure_pct: number;
  pressure_side: "BOTH" | "BUY" | "SELL";
  pressure_min_value_cr: number;
  /** Volume vs usual at least (×, 0 = any). */
  pressure_min_rvol?: number;
  /** What "in control" reads: the waiting orders, the executed volume (the Most active row's executed buy %) or both. */
  pressure_basis?: "WAITING" | "EXECUTED" | "BOTH";
  /** Executed share (%) at or above which buyers / sellers are in control (EXECUTED / BOTH). */
  pressure_flow_pct?: number;
  /** Auto-arm (backend auto_arm.py): arm the stocks these thresholds pick on a PAPER bot. */
  arm_strong_on: boolean;
  arm_strong_bot: number;
  arm_pressure_on: boolean;
  arm_pressure_bot: number;
  /** Force order when armed: the bot enters at once on each auto-armed stock (colour mode reads the last closed colour
   * candle, else the SMA side). With "Also arm a LIVE bot" on, turning it on needs confirm_live. */
  arm_strong_force?: boolean;
  arm_pressure_force?: boolean;
  /** At most this many stocks a day per scan. */
  arm_max_day: number;
  /** Which stocks take the day's places when more pass than fit: the strongest first, or A to Z. */
  arm_order?: "STRONG" | "AZ";
  /** Auto-arm only stocks priced inside this range (₹, 0 = no bound), live and in the auto-arm replay. */
  arm_price_min: number;
  arm_price_max: number;
  /** Trend quality auto-arm: the three SMAs (fast / slow / arm_strong_third) stacked the trend's way, and with
   * arm_strong_widen N > 0 both gaps widening for at least N closed candles. */
  arm_strong_stack?: boolean;
  arm_strong_widen?: number;
  arm_strong_third?: number;
  /** Trend quality auto-arm: arm a strong stock only when the bot would trade it at once (its entry signal and every
   * entry check, backend StrategyEngine.ready_refusal); one that fails is asked again at the next pass. */
  arm_strong_ready?: boolean;
  /** Auto-arm a LIVE bot too (real Groww orders on its next signal); turning it on needs confirm_live. */
  arm_live: boolean;
  /** On a LIVE bot, at most this many stocks a day per scan (1-10). */
  arm_live_max_day: number;
  /** Backtest server: auto-arm this server's own bots ("here") or the main desk's over the link ("desk"). */
  arm_on?: "here" | "desk";
  /** True on a backtest server that can reach the main desk (the "Arm on" choice is shown). */
  desk_link?: boolean;
  auto_arm?: {
    recent: { at: string; source: "strong" | "pressure"; bot: number; bot_name?: string; live?: boolean; armed: string[]; already: string[]; skipped: { symbol: string; why: string }[]; error: string | null; forced?: { symbol: string; placed: boolean; note: string }[] }[];
    today: { strong: string[]; pressure: string[] };
    /** Strong stocks not armed yet because the bot would not trade them at once, with why. */
    waiting?: { symbol: string; at: string; side?: string; why: string }[];
  };
  recent: { at: string; kind: "strong" | "pressure"; symbol: string; side: string; price?: number | null; passed?: number; of?: number; pct?: number; failed?: string }[];
  /** What the last scan in market hours found per alert, and whether Telegram took it (backend scalp_alerts.last). */
  last?: { strong?: ScalpAlertCheck; pressure?: ScalpAlertCheck };
  max_names: number;
};

export type ScalpAlertCheck = { at: string; on: boolean; rows: number; matched: number; new: number; sent: boolean; error: string | null };

export type ScanTradePick = "PRESSURE" | "BIAS" | "MOVE";

/** One way of trading a picked stock: when it got out and what it made (before charges). */
export type ScanTradeLeg = {
  exit: number;
  exit_at: string;
  reason: "candle turned" | "square-off";
  candles: number;
  points: number;
  pct: number;
  rupees: number;
  best_points: number;
  worst_points: number;
  minutes_held: number;
};

export type ScanTradeRow = {
  symbol: string;
  side: "LONG" | "SHORT";
  why: string;
  scan_price: number;
  entry: number;
  entry_at: string;
  normal: ScanTradeLeg;
  ha: ScanTradeLeg;
  hold: ScanTradeLeg;
};

/** Trade a saved Most active scan (backend/scan_trade_test.py). */
/** One stock of the hold test (hold_test.follow). day_no 0 = the same day, 1 = the next trading session, … */
export type HoldTestRow = {
  symbol: string;
  day: string;
  at: string;
  side: string;
  price: number;
  reached: boolean;
  day_no: number | null;
  on: string | null;
  /** The minute the target was touched (HH:MM). */
  hit_at: string | null;
  worst_before_pct: number | null;
  best_pct: number | null;
  end_pct: number | null;
  sessions: number;
  target_price: number | null;
  /** The trade: the first 1-minute candle after the scan (next session for a scan after the close), at its open. */
  entry_on?: string | null;
  entry_at?: string | null;
  entry_price?: number | null;
  error?: string;
};
export type HoldTestResult = {
  days: number;
  target_pct: number;
  rows: HoldTestRow[];
  errors: { symbol: string; error: string }[];
  judged: number;
  reached: number;
  reached_pct: number | null;
  avg_days: number | null;
  median_days: number | null;
  by_day: { day_no: number; count: number; by_then: number; by_then_pct: number | null }[];
  answer: string[];
};

export type ScanTradeResult = {
  scan_id: number;
  day: string;
  time: string;
  pick: ScanTradePick;
  pct: number;
  minutes: number;
  square_off: string;
  qty: number;
  picked: number;
  rows: ScanTradeRow[];
  errors: { symbol: string; error: string }[];
  ways: {
    way: "normal" | "ha" | "hold";
    label: string;
    trades: number;
    winners: number;
    losers: number;
    win_pct: number | null;
    rupees: number;
    avg_pct: number | null;
    best_rupees: number | null;
    worst_rupees: number | null;
    avg_minutes: number | null;
  }[];
  best: "normal" | "ha" | "hold" | null;
  answer: string[];
};

/** Best stocks across backtests (backend stock_leaders.py). */
export type StockLeadersRun = {
  id: number;
  status: string;
  start_date: string;
  end_date: string;
  created_at: string | null;
  days: string[];
  days_done: number;
  bot: number;
  source: { code?: string; label?: string; via?: string } | null;
  favorite: boolean;
  note: string;
  strategy: string;
  strategy_label: string;
};
/** One strategy (runs that played the same settings); `base` is its plain label, `version` its number among the same label. */
export type StockLeadersStrategy = {
  id: string;
  label: string;
  base?: string;
  version?: number;
  runs: number;
  days: number;
  first_day?: string | null;
  last_day?: string | null;
  run_ids?: number[];
  bots?: number[];
  starred?: boolean;
  newest?: string | null;
};
export type StockLeadersOptions = {
  strategies: StockLeadersStrategy[];
  bots: number[];
  sources: { code: string; label: string }[];
  first: string | null;
  last: string | null;
  runs: StockLeadersRun[];
};
export type LiveBookName = "LIVE" | "PAPER" | "RESEARCH";
export type LiveResultsQuery = { bot: number; book: LiveBookName; by: "day" | "week" | "month" | "range"; start?: string; end?: string; limit: number };
export type StockLeadersFilter = {
  book?: LiveBookName | null;
  start?: string;
  end?: string;
  bots?: number[];
  strategies?: string[];
  sources?: string[];
  runs?: number[];
  starred?: boolean;
  min_days?: number;
  basis?: "gross" | "net";
};
export type StockLeaderRow = {
  rank: number;
  symbol: string;
  trades: number;
  wins: number;
  win_rate: number;
  days: number;
  green_days: number;
  green_pct: number;
  pnl: number;
  per_trade: number;
  per_day: number;
  avg_return_pct: number | null;
  profit_factor: number | null;
  best_day: number;
  worst_day: number;
  red_streak: number;
  runs: number;
  runs_green: number;
  strategies: number;
  strategies_green: number;
  by_strategy: Record<string, number>;
  daily: [string, number][];
  verdict: StockRankVerdict;
  steady: boolean;
};
export type StockLeadersResult = {
  rows: StockLeaderRow[];
  summary: { counts: Record<StockRankVerdict, number>; steady: number; answer: string[] };
  basis: "gross" | "net";
  runs: number[];
};

/** One stock of the Bot-ready scan: the side the bot's signal points to, ready or why not. */
export type BotScanRow = {
  symbol: string;
  side: "LONG" | "SHORT" | null;
  ready: boolean;
  why: string | null;
  signal: string | null;
  price: number | null;
  failed?: boolean;
  /** Closed candles since the SMAs crossed to this side (only with "a fresh cross within"). */
  cross_age?: number | null;
};

export type BotScanSettings = {
  bot: number;
  lists: ("armed" | "fno" | "nifty50" | "nifty100" | "niftybank")[];
  side: "BOTH" | "LONG" | "SHORT";
  /** The server runs the scan by itself every `every_min` minutes in market hours. */
  auto: boolean;
  every_min: number;
  /** Ready stocks are put on the bot's Trade list after each pass (PAPER bots only). */
  arm: boolean;
  arm_max_day: number;
  /** Right after this scan arms a stock, the bot reads it again and enters at once when still ready (PAPER bots only). */
  enter: boolean;
  /** Plain SMA signal: the SMAs crossed within this many closed candles (0 = the SMAs' side is enough). */
  cross_within: number;
};

/** What a bot's saved settings ask for, in plain words. */
export type BotScanRules = {
  signal: string;
  checks: string[];
  candle: number;
  /** The bot's entry mode as the scan reads it; `read` false = a mode it cannot read (gap mode, executed volume only). */
  mode?: "SMA" | "STACK" | "COLOUR" | "PATTERN" | "NTH_CANDLE" | "GAP" | "FLOW";
  read?: boolean;
  flip?: boolean;
};

export type BotScan = {
  running: boolean;
  done: number;
  total: number;
  failed: number;
  error: string | null;
  bot: number;
  bot_name: string;
  mode: string;
  rules: Partial<BotScanRules>;
  as_of: string | null;
  finished_at: string | null;
  source: string;
  rows: BotScanRow[];
  ready: number;
  settings: BotScanSettings;
  paused: boolean;
  every_choices: number[];
  recent: { at: string; bot: number; bot_name?: string; ready: number; armed: string[]; already: string[]; skipped: { symbol: string; why: string }[]; entered?: { symbol: string; placed: boolean; note: string }[]; error: string | null }[];
  armed_today: string[];
  bot_rules: BotScanRules | null;
  bot_mode: string | null;
};

/** Counts shared by every missed-entry split (backend skip_log._tally). */
export type SkipTally = {
  missed: number;
  /** Never taken that day / refused at first and entered later the same day. */
  never: number;
  later: number;
  asks: number;
  /** Misses whose later price move is known, and how many went the trade's way to the day's end. */
  measured: number;
  paid: number;
  paid_pct: number | null;
  avg_end_pct: number | null;
  avg_best_pct: number | null;
};
export type SkipReason = SkipTally & {
  code: string;
  label: string;
  group: "check" | "limit" | "other";
  /** Misses where this was the only reason (and of those, the ones never taken). */
  alone: number;
  alone_never: number;
  share_pct: number;
};
export type SkipSplit = SkipTally & { name: string; top_reason: string | null };
/** One number a refused check read (backend skip_log.measures): what it got (null = no reading) and what it needed. */
export type SkipMeasure = { name: string; got: number | null; need: number | null; unit: string; got_text: string; need_text: string };

export type SkipRow = {
  symbol: string;
  day: string;
  side: "LONG" | "SHORT";
  why: string;
  ts: number;
  at: string | null;
  last_at: string | null;
  entered_at: string | null;
  entered_ts: number | null;
  asks: number;
  price: number | null;
  closed: boolean;
  codes: string[];
  reasons: { code: string; label: string; detail: string; measures?: SkipMeasure[] }[];
  after: { end_pct: number; best_pct: number; worst_pct: number } | null;
};
export type TuneResult = {
  trades: number; gross: number; net: number; wins: number; first: number; second: number; symbols: number;
  /** "likely" = each new trade followed with the run's stop / target / square-off, one trade per stock at a time, the
   * run's trades it pushed out taken off; "close" = held to the day's last candle (the candles were not cached). */
  basis?: "likely" | "close";
  displaced?: number; displaced_net?: number; stopped?: number; busy?: number;
  /** Best case: every new trade held to the day's last candle. */
  close_trades?: number; close_wins?: number; close_gross?: number; close_net?: number;
};
export type TunePlan = {
  changes: Record<string, number | boolean | string>; lines: string[]; holds: boolean; added: TuneResult;
  steps: { text: string; gain: number; trades: number }[];
};
export type RunTune = {
  run_id: number; run: { gross: number; net: number; trades: number }; misses: number; measurable: number;
  followed?: number; basis?: "likely" | "close";
  knobs: { key: string; label: string; moves: (number | "off")[] }[];
  best: TunePlan | null; safe: TunePlan | null;
  singles: (TuneResult & { knob: string; label: string; text: string; changes: Record<string, number | boolean | string>; holds: boolean })[];
  answer: string[];
};
export type RunSkips = {
  run_id: number;
  total: SkipTally & { trades: number };
  reasons: SkipReason[];
  groups: SkipSplit[];
  stocks: SkipSplit[];
  days: SkipSplit[];
  hours: SkipSplit[];
  rows: SkipRow[];
  answer: string[];
};
export type LiveSkips = RunSkips & { desk: string; day: string; mode: "LIVE" | "PAPER" | "RESEARCH"; saved_days: string[] };

/** One stock of a saved Trend quality scan (backend past_scores.py): its scores at the scan's time and what happened. */
export type ScanScoreRow = {
  symbol: string;
  trend_side: "BULLISH" | "BEARISH" | null;
  strong: boolean;
  passed: number;
  of: number;
  price: number | null;
  hold_pct: number | null;
  hold_note: string | null;
  /** SMA 9 stayed on its side of SMA 21 for the next hour; crossed_at when it did not. */
  held: boolean | null;
  crossed_at: string | null;
  day_move_pct: number | null;
  turn_pct: number | null;
  turn_note: string | null;
  /** Half of the move since the open was lost before 15:15. */
  reversed: boolean | null;
  reversed_at: string | null;
  /** Move from the scan to 15:15, + = the trend's way. */
  after_pct: number | null;
};
export type ScoreShare = { stocks: number; yes: number };
export type ScanScores = {
  run_id: number;
  status: "IDLE" | "RUNNING" | "DONE";
  busy?: boolean;
  done?: number;
  total?: number;
  rows?: ScanScoreRow[];
  errors?: { symbol: string; error: string }[];
  summary?: { hold: (ScoreShare & { label: string })[]; turn: (ScoreShare & { label: string })[]; full: ScoreShare; turned_already: number } | null;
  /** The scan's day is one the hold chance was learnt from. */
  taught?: boolean;
  taught_to?: string | null;
};
