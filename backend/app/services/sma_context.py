"""SMA terminal facts for the chat assistant.

The chat was grounded on the ORB desk only, so it could not answer about the
SMA bot the user actually trades with. This builds the same kind of factual
snapshot for the SMA terminal: its settings (shared and per stock), open
books, today's trades with their exit reasons, recent day totals, the latest
backtest runs, and a plain guide to how the strategy and each option work.

In production the terminal runs in this process (`sma_host`), so its live
engine is read directly. Locally it is a separate process on :8001; then only
the strategy guide is returned and the assistant leans on the screen data the
page sends with the question.

Read-only: nothing here changes the engine or places an order.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from collections import defaultdict

from app.core.market_clock import IST
from app.services.chat_scope import Scope

logger = logging.getLogger(__name__)

MAX_TRADES_TODAY = 60
RECENT_DAYS = 7
RECENT_RUNS = 5
# Past trades (every bot, PAPER / LIVE / RESEARCH) the assistant can read back, and how many days.
MAX_RECENT_TRADES = 120
RECENT_TRADE_DAYS = 7
# Today's SMA crosses per armed stock in the timeline, newest kept.
MAX_CROSSES_PER_STOCK = 40
# ... and when the question names no stock, so every armed stock's timeline goes in.
MAX_CROSSES_BROAD = 12
# Past trades when the question names a stock: that stock's only, but reach further back.
MAX_RECENT_TRADES_STOCK = 60
# The screen snapshot when the facts are trimmed to the question.
MAX_SCREEN_CHARS_TRIMMED = 8_000
MAX_SETTINGS_HISTORY = 10
# The screen snapshot comes from the browser. Cap it so a large page cannot
# blow up the prompt.
MAX_SCREEN_CHARS = 20_000

STRATEGY_GUIDE = {
    "entry": (
        "SMA crossover on 1-minute candles. When the fast SMA (default 9) closes above the slow SMA (default 21) "
        "the bot buys; when it closes below, it sells short. Only CLOSED candles count; the forming candle is "
        "never a signal. A cross that had already printed when the bot started or the stock was armed is "
        "skipped; it waits for a fresh cross. Stop-and-reverse: an opposite cross closes the open trade and "
        "opens the other side (after the entry cut-off it only closes)."
    ),
    "trade_list": (
        "Only stocks on the Trade list (armed) are ordered. Each stock can have its own settings (per-stock "
        "overrides); the rest come from the shared settings."
    ),
    "market_hours": (
        "No new entry outside the NSE cash session, before 09:20 IST, or after the entry cut-off (default "
        "15:00). Everything is squared off at the square-off time (default 15:15)."
    ),
    "stops": {
        "ATR": "Fixed stop at atr_multiplier x ATR(14) from the entry (exchange SL order in LIVE).",
        "SMA_GAP": (
            "PAPER only. Moving stop and target from the SMA 9/21 gap % x gap_sl_mult / gap_tp_mult "
            "(at least gap_min_pct), recalculated every closed candle; the stop only tightens."
        ),
        "TSL": (
            "Groww-style trailing stop: tsl_sl_points rupees from the entry, moved tsl_trail_points rupees for "
            "every full step the price gains; optional tsl_target_points rupee target."
        ),
        "VWAP": (
            "Stop at the session VWAP minus vwap_stop_atr x ATR for a buy (plus for a sell), read on each closed "
            "candle and only ever tightened; the ATR stop guards the trade until the level is on the safe side."
        ),
        "SMART": (
            "Smart stop: each stock gets its own room, the 85th percentile of the dips (from a new high for a buy) "
            "that it came back from over its last 3 sessions of 1-minute candles, kept between 0.3% and 2% of the "
            "price. The stop starts that room from the entry, trails the best price by it (tighter only), sits at "
            "breakeven plus charges once the trade has run one room, and follows closer (down to half the room) as "
            "the profit grows."
        ),
        "use_stop_off": "No stop order; the opposite cross, square-off or Bollinger exit close the trade.",
    },
    "entry_filters": {
        "use_vwap": "A buy must be above VWAP, a sell below it.",
        "use_volume": "The cross candle's volume must be at least volume_min_ratio x the average of the last 20.",
        "use_density": "Candle body must be at least density_min_pct of its range (no long-wick indecision).",
        "use_rsi": "RSI(14) must sit inside the buy range (rsi_long_min..max) or sell range (rsi_short_min..max).",
        "use_bollinger": (
            "Skip a buy that closed above the upper band (or a sell below the lower): chasing a spike. Skip any "
            "cross while the bands are narrower than bb_min_width_pct % (squeeze; 0 = check off)."
        ),
        "use_adx_filter": "ADX(14) must be at least adx_threshold (trend strength).",
        "use_gap_long / use_gap_short": (
            "SMA gap range, ticked per side: the signed gap % = (SMA9 - SMA21) / SMA21 x 100 on the cross candle "
            "must be within gap_long_min..gap_long_max for a buy, gap_short_min..gap_short_max for a sell "
            "(sell ranges are usually negative). An unticked side is not checked."
        ),
        "use_candle_dir": (
            "Candle direction: the last candle_dir_count closed candles must move the trade's way before an "
            "entry. candle_dir_rule CLOSES = each close above the one before for a buy (below for a sell); "
            "COLOUR = each candle green for a buy, red for a sell; BOTH = both. Read on the cross candle, or, "
            "in gap mode, on the candle where the order would go."
        ),
        "note": "A refused cross is shown on the chart with an x marker and the reason.",
    },
    "bollinger_exit": {
        "OFF": "No Bollinger exit.",
        "BAND": "Book the profit when a candle closes at the far band (upper for a buy, lower for a sell): BB_TARGET.",
        "MIDDLE": (
            "Exit when a candle closes back across the middle band, after a close on the trade's side of it: "
            "BB_MIDDLE."
        ),
        "BOTH": "Whichever of the two comes first.",
    },
    "gap_mode": (
        "use_gap_mode: a cross only arms the trade. A BUY is placed on the first closed candle whose signed SMA "
        "gap % is >= gap_entry_long (a SELL when <= gap_entry_short), after gap_entry_delay_min more minutes if "
        "set, and given up gap_entry_window_min minutes after the cross if set (0 = wait for the next cross). The "
        "trade closes with exit reason GAP_FADE when the gap, after clearing the exit level, fades back to "
        "gap_exit_long / gap_exit_short, or gives back gap_giveback_pct of its widest (0 = off). To ride out a pullback, gap_fade_confirm_sma makes a fade exit "
        "wait for a candle that closes on the wrong side of the slow SMA (below it for a buy, above it for a sell), and "
        "gap_fade_min_candles needs the gap to narrow that many candles in a row (0 = off). gap_fade_intrabar checks "
        "the fade about once a second on the live price, as if that second closed the candle. An opposite cross "
        "closes at once and the reverse waits for its own gap."
    ),
    "force_order": "Enters now in the cross direction, skipping the entry filters; still refused out of hours or on an unarmed stock.",
    "risk": "max_daily_loss stops the bot for the day when realised loss reaches it; max_trades_per_day caps entries.",
    "modes": (
        "PAPER fills locally at the price (virtual money). LIVE sends real Groww MIS orders with an exchange "
        "stop. REPLAY trades are backtests on past candles and have their own book. RESEARCH trades (ids Q-n) "
        "come from the research desk: a second, paper-only bot on today's live prices with its own settings, "
        "Trade list and book, which never touches the live bot."
    ),
    "exit_reasons": {
        "MA_CROSS": "opposite SMA cross",
        "ATR_SL_HIT": "ATR stop",
        "GAP_SL_HIT": "SMA-gap moving stop",
        "TSL_HIT": "trailing stop",
        "ST_SL_HIT": "Supertrend stop",
        "NET_SL_HIT": "profit safety net (its stop)",
        "TARGET_HIT": "target",
        "BB_TARGET": "Bollinger band target",
        "BB_MIDDLE": "Bollinger middle band exit",
        "GAP_FADE": "SMA gap faded (gap mode)",
        "EOD_SQUARE_OFF": "square-off time",
        "KILL_SWITCH": "panic / daily loss stop",
        "MANUAL_CLOSE": "closed from the screen",
        "REPLAY_STOPPED": "backtest stopped",
    },
    "how_to_use": [
        "Pick liquid stocks (the Scalp page's Most active list helps) and arm them on the Trade list.",
        "Start in PAPER. Back-test the settings with Replay over 2-4 weeks and compare runs in the Backtests tab.",
        "Turn on one filter at a time and keep it only where it improves net P&L or drawdown.",
        "Pick a stop that fits the stock: ATR for most, TSL to lock profits in rupee steps.",
        "Watch the decision messages and chart markers to see why a cross was taken or skipped.",
        "Only switch to LIVE after the same settings were profitable in PAPER and Replay.",
    ],
}



# Plain words for the settings the user asks about most. Field names are the keys the terminal saves
# (`ConfigUpdate`); the assistant uses them in `propose_settings_change`.
FIELD_HELP = {
    "qty": "shares per order",
    "sma_fast": "fast SMA period (default 9)",
    "sma_slow": "slow SMA period (default 21)",
    "candle_minutes": "the bot's candle in minutes: 1, 2, 3, 5, 10 or 15",
    "exit_candle_minutes": "read the SMA cross exit on this candle size instead (0 = the bot's own)",
    "small_exit_minutes": "watch smaller candles while in a trade, CSV of 1,2,3,5,10 ('' = off)",
    "small_exit_cross": "small candles: exit on an SMA cross against the trade",
    "small_exit_slope": "small candles: exit on the SMA 9 slope turning against",
    "small_exit_counter": "small candles: N candles against (0 = off)",
    "small_exit_loss_pct": "small candles: only while the trade is this % under water (0 = always)",
    "small_exit_agree": "small candles: how many sizes must agree",
    "small_exit_when": "small candles: ALWAYS, or TROUBLE = only while in a loss or giving back profit",
    "small_exit_giveback": "small candles (TROUBLE): % of the best profit given back that counts as trouble",
    "small_exit_upper": "small candles: also read these bigger candle sizes, CSV of 5,10,15,30,60",
    "small_exit_upper_must": "small candles: a bigger size must also say exit",
    "sc_minutes": "smaller-candle colours: CSV of sizes 1,2,3,5,10 read for the entry check / colour-turn confirm ('' = off)",
    "sc_count": "smaller-candle colours: how many candles in a row must be the colour (1-5)",
    "sc_join": "smaller-candle colours: ALL sizes agree, ANY one size, or AT_LEAST sc_need sizes",
    "sc_need": "smaller-candle colours: sizes needed with AT_LEAST",
    "sc_entry": "entry check: the last N smaller candles must be green to buy / red to sell",
    "sc_confirm": "a colour-turn exit waits until the smaller candles agree with the turn",
    "entry_mode": "SMA (cross) | PATTERN (candle patterns) | COLOUR (candle colour) | NTH_CANDLE (the day's Nth candle colour, once a day) | FLOW (executed volume only: enters when one side did flow_trigger_pct % of the shares traded over flow_trigger_window; no cross, colour, pattern or waiting-orders entry, no waiting-orders check)",
    "nth_candle_no": "second candle entry: which candle of the day is read (1-6, default 2)",
    "nth_candle_minutes": "second candle entry: that candle's size in minutes (1, 3, 5, 10, 15; the bot's own candle in this mode)",
    "nth_min_body_pct": "second candle entry: smallest body in % of the close that orders (0 = any)",
    "nth_side_rule": "second candle entry: which way: NTH that candle's colour, MAJORITY the way most of candles 1..N went (tie = no order), AGREE that candle only when most agree",
    "nth_majority_by": "second candle entry: how 'most' is counted: COUNT green vs red candles, SIZE candle bodies added up",
    "nth_dir_rule": "second candle entry: what makes a candle up / down: COLOUR green / red, CLOSES its close vs the previous candle's close, BOTH green and a higher close (red and a lower one)",
    "nth_skip_checks": "second candle entry: enter at once, no entry check / ADX / flip read (market hours, cut-off, caps, loss lock, one LIVE bot per stock still apply)",
    "nth_min_rvol": "second candle entry: least volume vs usual at that candle's close (0 = off)",
    "pattern_tf": "candle size in minutes for candle patterns / candle colour (1, 3, 5, 10, 15, 30, 60)",
    "colour_count": "candle colour: candles of one colour in a row needed to enter or turn (1-5)",
    "colour_min_body": "candle colour: smallest body in % of the price that counts as a colour (0 = any)",
    "colour_body_unit": "candle colour: smallest body set in PCT (per candle size) or ATR (x the colour candles' ATR)",
    "colour_inside_minutes": "candle colour: inside candles size (1/2/3/5/10, 0 = off); when every candle of that size inside the newest colour candle is its colour, that one candle is enough (no run of colour_count) with colour_inside_body as its smallest body",
    "colour_inside_body": "candle colour: smallest body in % of the close for a colour candle whose inside candles all agree (0 = any body)",
    "colour_exit_on": "candle colour: close an open trade by its own rule (colour_exit_count / colour_exit_body / colour_exit_inside) instead of the entry rule; the other side then opens only if the entry rule agrees",
    "colour_exit_count": "candle colour exit rule: candles of the other colour in a row to close a trade (1-5, default 2)",
    "colour_exit_body": "candle colour exit rule: smallest body of each, % of the close (0 = any)",
    "colour_force": "candle colour: Force order buys on the last closed green colour candle and sells on a red one (the colour rule: count, body, Heikin Ashi, inside candles) instead of reading SMA fast vs slow; no colour = no order",
    "colour_exit_inside": "candle colour exit rule: let 'when the smaller candles inside agree' close a trade too (off by default)",
    "colour_pull": "candle colour: entries wait for a pullback inside the colour candle that confirmed them instead of buying at the market: OFF, HALF (middle of the candle), LOW (its low for a buy / high for a sell), SMA9 (fast SMA inside the candle, else the low / high)",
    "colour_pull_candles": "candle colour: colour candles to wait for that pullback (1-3)",
    "colour_pull_market": "candle colour: when the price never comes back within the wait, buy / sell at the market instead of no trade",
    "colour_body_seq": "candle colour: each candle of the run's own smallest body, oldest first, in colour_body_unit (% or × ATR), e.g. '0.1,0.5' = 1st ≥ 0.1, 2nd ≥ 0.5; blank place = the usual",
    "colour_body_by_tf": "candle colour: smallest body % per colour candle size, e.g. '5:0.05,15:0.15' (others use colour_min_body)",
    "colour_body_atr": "candle colour: smallest body in ATRs of the colour candles (0 = any), with colour_body_unit ATR",
    "use_stop": "stop-loss on / off",
    "stop_type": "ATR | TSL (trailing) | SMA_GAP (paper only) | SUPERTREND | VWAP (VWAP ∓ vwap_stop_atr × ATR, tighter each candle) | SMART (each stock's own room from the dips it recovered from, trails the best price, breakeven after one room)",
    "smart_pct": "Smart stop: percentile of the stock's recovered dips used as its room (85)",
    "smart_days": "Smart stop: sessions of 1-minute candles read (3)",
    "smart_min_pct": "Smart stop: smallest room, % of price (0.3)",
    "smart_max_pct": "Smart stop: largest room, % of price (2.0)",
    "smart_follow": "Smart stop: follow closer as the profit grows, down to half the room (on)",
    "vwap_stop_atr": "VWAP stop: buffer below / above VWAP in ATRs (0.5)",
    "atr_period": "ATR period", "atr_multiplier": "stop at this x ATR",
    "atr_target_mult": "ATR target: profit target at this x ATR from the entry (0 = off); with stop type ATR, SUPERTREND or VWAP",
    "tsl_mode": "POINTS (rupees) | PERCENT (% of entry) for the trailing stop",
    "tsl_sl_points": "trailing stop distance in rupees", "tsl_trail_points": "trail step in rupees",
    "tsl_target_points": "target in rupees (0 = none)", "tsl_sl_pct": "trailing stop distance in %",
    "tsl_trail_pct": "trail step in %", "tsl_target_pct": "target in % (0 = none)",
    "gap_sl_mult": "SMA-gap stop multiple", "gap_tp_mult": "SMA-gap target multiple", "gap_min_pct": "SMA-gap floor %",
    "stop_plan": "staged stop plan: breakeven at +plan_be_r R, Supertrend trail from +plan_trail_r R",
    "plan_be_r": "R multiple for breakeven", "plan_trail_r": "R multiple to start the Supertrend trail",
    "pivot_target": "OFF | R1 | R2: close at the pivot level",
    "pressure_exit": "Most active stocks only: close a buy when the buyers' share of waiting orders fades to pressure_exit_pct % (a sell: the sellers')",
    "pressure_exit_pct": "buyers / sellers % at or below which a Most active trade is closed (30-95)",
    "pressure_entry": "Most active stocks: OFF; CHECK = every entry needs the order's side (buyers for a buy, sellers for a sell) still at least pressure_entry_pct % in a fresh Most active read; AT_ARM = the same check, and the stock is also entered at once on the side that holds it, once a day",
    "pressure_entry_pct": "buyers / sellers % a Most active stock's entry needs (30-95)",
    "pressure_flip": "candle-colour mode, Most active stocks: when the colour points one way but the other side (sellers against a buy, buyers against a sell) holds at least pressure_flip_pct % in a fresh Most active read and the last close is on their side of today's VWAP, the trade goes their way instead (entry reason PRESSURE_FLIP)",
    "pressure_flip_pct": "buyers / sellers % that overrules the candle colour (55-95)",
    "pressure_exit_flow": "with pressure_exit, the fade exit also needs the other side to have done this % of the shares traded over pressure_exit_flow_window minutes (executed volume, estimated); held otherwise, too little volume lets it close; 0 = not checked",
    "pressure_exit_flow_window": "the executed volume window of pressure_exit_flow in minutes (1-60), 0 = the exit candle just closed",
    "pressure_flip_flow": "with pressure_flip, the other side must also hold this % of the colour candle's executed volume (estimated from the per-second prices, else the candle's shape); 0 = not checked",
    "flow_exit": "close a trade once the other side did flow_exit_pct % of the shares traded at market (estimated, trade_flow.py) over the window: a buy when sellers did, a sell when buyers did",
    "flow_exit_pct": "the other side's % of the executed volume that closes the trade (50-95, default 60)",
    "flow_exit_window": "the window in minutes: 1, 2, 3, 5, 10 or 15 closed 1-minute candles, or 0 = the candle the bot exits on",
    "flow_exit_streak": "with flow_exit (close by itself), how many readings in a row (each closed exit candle with window 0) must show the other side at flow_exit_pct before it closes; 1 = one reading, max 5",
    "og_entry_exec": "simple order-flow check: enter only when the order's own side did og_entry_exec_pct % of the shares traded in the last closed candle the bot exits on (estimated)",
    "og_entry_exec_pct": "executed % the entry needs (1-99, default 60)",
    "og_entry_wait": "simple order-flow check: enter only when the order's own side holds og_entry_wait_pct % of the waiting orders in a Most active read at most 20 min old (no read = no entry)",
    "og_entry_wait_pct": "waiting % the entry needs (1-99, default 60)",
    "og_entry_wait_missing_pass": "backtests only: when no Most active scan was saved near the signal (e.g. days before 2 Nov), let the entry through instead of refusing it; live bots always refuse without a read",
    "og_exit_exec": "simple order-flow check: close a trade once its own side's executed % in a closed candle is at or under og_exit_exec_pct (with og_exit_wait both must be)",
    "og_exit_exec_pct": "executed % at or under which the trade closes (1-99, default 45)",
    "og_exit_wait": "simple order-flow check: close a trade once its own side's waiting % is at or under og_exit_wait_pct (with og_exit_exec both must be)",
    "og_exit_wait_pct": "waiting % at or under which the trade closes (1-99, default 45)",
    "flow_exit_loss": "with flow_exit, close only while the trade is losing",
    "flow_exit_mode": "EXIT = the executed volume closes the trade itself; CONFIRM = it never closes on its own, but the signal exits (colour turn, counter candles, SMA cross, SMA 9 exits, Supertrend, Bollinger, EMA, MACD…) close only when the other side did flow_exit_pct % of the shares traded over the window; stops, targets and the square-off are never held",
    "flow_exit_book": "with flow_exit, also need the waiting orders (latest Most active read) to show the other side above half",
    "flow_entry": "entry check: enter only when the order's own side (buyers for a buy, sellers for a sell) did flow_entry_pct % of the shares traded at market over the window (estimated, trade_flow.py); too little volume refuses",
    "flow_entry_pct": "the order's own side's % of the executed volume an entry needs (50-95, default 55)",
    "flow_entry_window": "the entry check's window in minutes: 1, 2, 3, 5, 10 or 15, or 0 = one exit candle's length",
    "flow_trigger": "entry: a flat stock is bought once buyers did flow_trigger_pct % of the shares traded over the window (sold once sellers did), checked against the waiting orders",
    "flow_trigger_pct": "the executed buyers' / sellers' % that starts a trade (50-95, default 60)",
    "flow_trigger_window": "the executed volume entry's window in minutes, 0 = one exit candle's length",
    "flow_trigger_book": "the order's side's % of the waiting orders (fresh Most active read) the executed volume entry needs, 0 = not checked",
    "pressure_exit_all": "with pressure_exit, use the fade exit on every armed stock (manual, Trend quality, Scan & arm…), not only stocks armed from Most active; it still needs that stock's Most active reads of the day",
    "pressure_exit_any": "with pressure_exit, watch from the entry: close once the trade's side is at or below pressure_exit_pct even if it was never above it (off = only after that side was above the level)",
    "pressure_over_counter": "Most active stocks with the fade exit on: hold the counter-candle exit while a fresh Most active read still shows the trade's side above pressure_exit_pct (no fresh read = the counter-candle exit works as usual)",
    "cross_exit": "an opposite SMA cross closes the trade and reverses (off = held through a cross)",
    "bb_exit": "Bollinger exit: OFF | BAND | MIDDLE | BOTH", "bb_period": "Bollinger period", "bb_std": "Bollinger std dev",
    "use_vwap": "entry check: buy above VWAP, sell below",
    "use_volume": "entry check: cross candle volume >= volume_min_ratio x average", "volume_min_ratio": "volume multiple",
    "use_density": "entry check: candle body >= density_min_pct of its range", "density_min_pct": "body % of range",
    "use_rsi": "entry check: RSI inside the buy / sell ranges", "rsi_long_min": "buy RSI low", "rsi_long_max": "buy RSI high",
    "rsi_short_min": "sell RSI low", "rsi_short_max": "sell RSI high",
    "use_bollinger": "entry check: no chasing beyond the band / no squeeze", "bb_min_width_pct": "squeeze width %",
    "use_adx_filter": "entry check: ADX >= adx_threshold", "adx_threshold": "ADX threshold",
    "use_gap_long": "entry check: SMA gap % inside gap_long_min..max for a buy",
    "use_gap_short": "entry check: SMA gap % inside gap_short_min..max for a sell",
    "use_candle_dir": "entry check: last candle_dir_count candles went the trade's way (candle_dir_rule CLOSES|COLOUR|BOTH)",
    "use_ema": "entry check: EMA fast above / below EMA slow", "ema_fast": "EMA fast period", "ema_slow": "EMA slow period",
    "ema_exit": "exit on an EMA cross against the trade",
    "use_cvd": "entry check: cumulative delta (volume × body ÷ range, summed from 09:15) rose over cvd_lookback candles for a buy / fell for a sell",
    "cvd_lookback": "cumulative delta check: candles compared", "cvd_div_exit": "exit when price makes a new high (long) / low (short) over cvd_div_lookback candles but cumulative delta does not",
    "cvd_div_lookback": "cumulative delta divergence: candles before the new high / low",
    "reverse_on_exit": "reverse instead of only closing: CSV of VTURN (SMA 9 V-turn exit), TURN (SMA 9 turn exit), CANDLES (counter-candle exit), SMALL (smaller-candle exit, small_exit_minutes); after that exit the bot opens the other side at once if every check agrees",
    "reverse_settings": "JSON of the reversed trades' own settings (entry checks use_vwap/use_rsi/rsi_*/use_adx_filter/adx_threshold/use_cvd/cvd_lookback, counter-candle exit counter_*, exits bb_exit/st_exit/vturn_exit/cross_exit, trailing stop tsl_*), used only for the reverse order and while that reversed trade is open; a field left out keeps the bot's value",
    "exit_join": "how exits combine: OR = any one exit closes the trade (default); AND = the exits ticked in exit_group must agree",
    "exit_group": "CSV of exits that must agree when exit_join is AND: CROSS, COLOUR, VTURN, TURN, BEND, DECEL, COUNTER, SMALL, XCANDLE, ST, BB, EMA, MACD, CVD, SLOW; stops, targets and the square-off always close on their own",
    "exit_need": "with exits set to AND: how many of the grouped exits must fire (0 = all of them)",
    "exit_within": "with exits set to AND: the grouped exits must fire within this many candles of each other",
    "reverse_colour_exit": "a trade opened by reverse on exit (EXIT_REVERSE) closes on the first candle of the other colour after its entry (red for a long, green for a short); no reverse",
    "use_supertrend": "entry check: Supertrend on the trade's side", "st_exit": "exit when Supertrend flips against",
    "st_period": "Supertrend ATR length", "st_mult": "Supertrend factor",
    "use_fresh": "entry check: fresh trend = an SMA cross within the last 3 candles, price and fast SMA beyond VWAP, the gap widening, volume at least fresh_rvol x usual",
    "fresh_rvol": "fresh trend check: smallest volume vs usual (0 = not checked)",
    "use_sideways": "entry check: skip sideways candles = refuse an entry while the last sideways_candles closed candles went nowhere (efficiency under sideways_eff or a net move under sideways_atr ATRs)",
    "sideways_candles": "sideways check: how many closed candles to read (3-30)",
    "sideways_eff": "sideways check: smallest efficiency |net move| / path (0.1-1; 0.5 = the Trend quality card's phase rule)",
    "sideways_atr": "sideways check: smallest net move in ATRs (0 = not checked)",
    "use_stretch": "entry check: don't chase = refuse an entry while the signal candle's close is more than stretch_max_atr ATR beyond the line (stretch_line FAST = SMA fast, SLOW = SMA slow) on the trade's side",
    "stretch_max_atr": "don't chase: most ATRs the close may be beyond the line (0.2-10, default 1.5)",
    "fail_exit": "exit: setup failed = in the first fail_candles candles after the entry (0 = any time), close when a candle closes back beyond fail_level (SIGNAL = the signal candle's low / high, MEDIUM = the middle SMA) by fail_buffer_atr ATR",
    "own_exit": "exit: each stock's own exit = for a stock with a learned profile (Settings -> Bots -> Each stock's own exit), close the trade only when its pullback is longer, deeper or turns the fast SMA more sharply / for longer than that stock usually recovers from (OWN_EXIT); idle for a stock without a profile",
    "own_exit_replace": "while a stock's learned exit is usable, skip its fixed counter-candle exit and SMA 9 turn / bend / V-turn / deceleration exits",
    "own_exit_profile": "the stock's learned exit levels (JSON written by the learning job; never typed by hand)",
    "peak_guard": "exit: peak guard = once the best profit is peak_min_atr x ATR, a climax candle (peak_climax_atr x ATR tall) or a close peak_stretch_atr ATR beyond SMA fast arms it; then keep peak_keep % of the best profit (close at that floor, stop moved up)",
    "use_room": "entry check: room and reward = refuse an entry whose nearest floor (sell) / ceiling (buy) among room_levels is closer than room_min_atr ATRs or gives under room_min_rr x the stop distance; a refused cross waits room_wait_min minutes for a break of the level or a retest from further away",
    "room_min_atr": "room check: smallest room to the nearest level, in ATRs (0-10)",
    "room_min_rr": "room check: smallest reward (room) to risk (stop distance), 0 = not checked",
    "room_levels": "room check: levels read, CSV of TODAY (today's low/high), SWING (last N candles), PREV (yesterday's low/high/close), PIVOT (P, S/R, CPR)",
    "room_swing_candles": "room check: candles for the SWING level (2-30)",
    "room_wait_min": "room check: minutes a refused cross waits for a break / retest (0 = no wait)",
    "use_fib": "entry check: Fibonacci zone = the signal candle's close must be a fib_zone_from..fib_zone_to % pullback of the last swing (lowest low / highest high of fib_lookback closed candles; an up leg for a buy, a down leg for a sell, at least fib_min_swing_pct %)",
    "fib_zone_from": "Fibonacci check: lower edge of the pullback zone in % (38.2 default)",
    "fib_zone_to": "Fibonacci check: upper edge of the pullback zone in % (61.8 default)",
    "fib_lookback": "Fibonacci: closed candles the swing is read on (5-200, default 20)",
    "fib_min_swing_pct": "Fibonacci: smallest swing in % of the price (0-10, default 0.3)",
    "fib_pull": "entry order: wait for a Fibonacci pullback = on a signal, wait for the price to come back to the fib_pull_level % retracement of the last swing, give up after fib_pull_candles candles or when the swing's start breaks",
    "fib_pull_level": "Fibonacci pullback: retracement level the entry waits for, % (50 default; 38.2 / 61.8 usual)",
    "fib_pull_candles": "Fibonacci pullback: candles to wait (1-10)",
    "fib_target": "target: close in profit at the fib_target_ext % extension of the swing before the entry (FIB_TARGET)",
    "fib_target_ext": "Fibonacci target: extension in % (127.2 / 161.8 / 200 / 261.8; 100-500)",
    "use_level": "entry check: close beyond level_line (BB_MIDDLE | BB_UPPER | PIVOT_P | PIVOT_R1)",
    "use_high52": "entry check: a buy only on a close at the 52-week high (a sell at the 52-week low), from Groww daily candles",
    "high52_side": "52-week check side: LONG (buys only, sells refused) | SHORT | BOTH",
    "high52_pct": "52-week check: 0 = the close must reach the level; N = within N % of it counts",
    "or_volume": "opening-range check: volume", "or_vwap": "opening-range check: VWAP side",
    "or_spread": "opening-range check: SMA spread", "or_break": "opening-range check: range break",
    "use_gap_mode": "SMA gap mode: a cross only arms; the order waits for the gap level",
    "gap_entry_long": "gap mode buy level %", "gap_entry_short": "gap mode sell level %",
    "gap_exit_long": "gap mode buy fade level %", "gap_exit_short": "gap mode sell fade level %",
    "gap_giveback_pct": "gap mode: give back this % of the widest gap", "gap_entry_window_min": "gap mode: give up after N minutes (0 = next cross)",
    "join_trend": "join the morning trend after join_after_min minutes without a fresh cross", "join_after_min": "minutes after 09:15",
    "late_entry_min": "late entry: a filter-refused cross stays armed this many minutes (0 = off)",
    "counter_exit_count": "exit after N closed candles against the trade (0 = off)", "counter_rule": "COLOUR | CLOSES | BOTH",
    "counter_need_fast": "counter candles: the last close must be past the fast SMA", "counter_min_body": "counter candles: min body x ATR",
    "counter_entry": "early reversal entry on N candles against the SMA side",
    "counter_reenter": "re-enter after a counter-candle exit", "counter_reenter_max": "re-entries per SMA run",
    "slope_exit": "SMA 9 slope exit (bend / turn)", "slope_lookback": "candles the slope is read over",
    "slope_bend_pct": "bend: % off the steepest slope (0 = off)", "slope_turn": "turn exit on", "slope_turn_pct": "turn: %/candle against",
    "vturn_exit": "SMA 9 V-turn exit", "vturn_move_pct": "V: steep run %/candle", "vturn_turn_pct": "V: turn back %/candle",
    "vturn_within": "V: within N candles", "vturn_handoff": "a losing V-turn exit hands the stock to Bot 2",
    "stop_handoff": "after a stop-loss exit move the stock: OFF, BACK (to the bot it came from), BOT2 (choppy), BOT3 (trend)",
    "stop_handoff_loss": "stop hand-off only when the stop closed at a loss",
    "decel_exit": "SMA 9 deceleration guard", "slope_minutes": "candle size the slope exits read (0 = the bot's own)",
    "turn_alert": "Telegram on an SMA 9 turn", "turn_entry": "enter on an SMA 9 turn before the cross",
    "turn_toward_cross": "turn entry only toward the 9/21 cross", "turn_exit_candle": "close a turn on a candle of the other colour",
    "turn_colour_exit": "a turn trade exits on the first candle of the other colour", "uturn_on": "rounded U turn too",
    "turn_gap_on": "turn entry only while the signed SMA 9/21 gap % is inside the side's range",
    "turn_gap_long_min": "turn buy: lowest SMA 9/21 gap %", "turn_gap_long_max": "turn buy: highest SMA 9/21 gap %",
    "turn_gap_short_min": "turn sell: lowest SMA 9/21 gap %", "turn_gap_short_max": "turn sell: highest SMA 9/21 gap %",
    "live_sma_check": "re-check SMA 9 vs SMA 21 on the live price when the order goes and while it waits",
    "live_sma_min_gap": "live re-check: SMA 9 must be at least this % beyond SMA 21 on the trade's side",
    "day_target": "close a profit at today's high / low made before the entry or yesterday's, whichever comes first",
    "day_target_min_pct": "day target: the level must be at least this % beyond the entry",
    "day_target_early_pct": "day target: close this % before the level",
    "day_target_skip_min": "day target: ignore today's high / low from the first N minutes after 09:15 (0 = off)",
    "target_net": "profit safety net on every trade: once in profit by the start distance, keep a % of the best profit",
    "target_net_keep": "safety net: keep this % of the best profit after the target", "target_net_keep2": "safety net: keep this % after the second step",
    "target_net_at2": "safety net second step: best profit at least this many times the start distance (0 = none)",
    "target_net_start": "where the profit safety net starts on any trade: PCT | RS | ATR profit",
    "target_net_start_pct": "safety net starts at this % profit of the entry", "target_net_start_rs": "safety net starts at this ₹ profit for the trade",
    "target_net_start_atr": "safety net starts at this many ATRs of profit",
    "trade_loss_rs": "loss limit per trade in ₹ before charges: that one trade closes once its open loss reaches it (0 = off)",
    "stock_day_net": "per-stock day net: once the stock's day P&L (closed today + open, before charges) reaches stock_day_net_start ₹, keep stock_day_net_keep % of its best day; falling to it closes the stock and stops it for the day",
    "stock_day_loss": "per-stock day loss in ₹: the stock's day P&L down this much closes it and stops it for the day (0 = off)",
    "tall_pullback": "tall signal candle: wait for a pullback", "tall_atr_mult": "tall = height >= this x ATR",
    "extreme_entry": "wait at the signal candle's extreme (limit entry)", "entry_candle_confirm": "wait for the entry candle to go the trade's way",
    "day_extreme_guard": "no buy at the day's high / sell at the day's low without a pullback",
    "slow_sma_exit": "exit on a close beyond the slow SMA against the trade", "recovery_hold": "hold a losing trade through a cross (recovery)",
    "recovery_handoff": "after a recovery, hand the stock to Bot 2", "handoff_now": "Bot 2 orders at once on a hand-off",
    "breakout_handoff": "a breakout candle hands the stock to Bot 3 (a trade against it is cut; one on its side is kept)",
    "flip_orders": "flip: every order goes the other way of the signal",
    "max_daily_loss": "daily loss limit in rupees (the bot halts)", "max_trades_per_day": "entries per day for the bot",
    "max_trades_per_stock": "entries per day per stock (0 = off)",
    "reentry_wait_candles": "candles a stock waits after any exit before its next entry (0 = off; colour / pattern candles in those modes)",
    "entry_cutoff_time": "no new entries after HH:MM IST", "square_off_time": "everything closed at HH:MM IST",
    "review_on": "1-minute human review", "review_gap_pct": "review band %", "review_default_answer": "PROMPT | EXIT | REVERSE (exit and open the other side) | CONTINUE", "review_conditions": "what counts as uncertain: GAP,SLOPE,STEEP (review_join OR | AND)",
    "max_concurrent": "stocks held at once",
}


def settings_catalog(mod) -> dict:
    """Every strategy field the chat may change: kind, bounds / choices and plain words, from the terminal's
    own ConfigUpdate. Empty when the terminal is not in this process."""
    model = getattr(mod, "ConfigUpdate", None)
    if model is None:
        return {}
    from app.services.chat_actions import settings_allowed

    import typing

    out: dict = {}
    for name, field in model.model_fields.items():
        if not settings_allowed(name):
            continue
        entry: dict = {}
        ann = field.annotation
        args = [a for a in typing.get_args(ann) if a is not type(None)] or [ann]
        kind = args[0]
        if typing.get_origin(kind) is typing.Literal:
            entry["choices"] = list(typing.get_args(kind))
        elif kind is bool:
            entry["kind"] = "true/false"
        elif kind is int:
            entry["kind"] = "whole number"
        elif kind is float:
            entry["kind"] = "number"
        elif kind is str:
            entry["kind"] = "text"
        else:
            entry["kind"] = "list or number"
        for meta in field.metadata:
            for attr in ("ge", "gt", "le", "lt"):
                value = getattr(meta, attr, None)
                if value is not None:
                    entry[attr] = value
        if name in FIELD_HELP:
            entry["help"] = FIELD_HELP[name]
        out[name] = entry
    return out


def _ist(ts: float | int) -> str:
    return dt.datetime.fromtimestamp(int(ts), IST).strftime("%H:%M")


def _epoch(value) -> float | None:
    """A trade row's time (isoformat, naive = IST) as epoch seconds."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = dt.datetime.fromisoformat(value)
        except ValueError:
            return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=IST)
    return value.timestamp()


def _hhmm_epoch(day: dt.date, hhmm: str | None, default: str) -> float:
    try:
        h, m = (hhmm or default).split(":")
        return dt.datetime(day.year, day.month, day.day, int(h), int(m), tzinfo=IST).timestamp()
    except (ValueError, AttributeError):
        h, m = default.split(":")
        return dt.datetime(day.year, day.month, day.day, int(h), int(m), tzinfo=IST).timestamp()


def cross_timeline(engine, cfg, symbol: str, trades: list[dict], today: dt.date, armed_windows=None, max_crosses: int = MAX_CROSSES_PER_STOCK) -> dict:
    """Today's closed-candle SMA crosses of one armed stock and what the bot did with each.

    Read from the bot's own candles (`engine._frames`), judged the way the bot judges a cross (`filter_blocks`
    for the entry checks), matched against the trade book, the cut-off, the Trade list windows and the
    settings in force, so "why did it not trade / reverse at 13:00" has a recorded answer. A cross that none
    of the recorded rules explains says so; nothing is guessed.
    """
    from strategy_engine import _cfg_for, cross_exits, filter_blocks, flips_orders
    from candles import candle_minutes

    frame = (getattr(engine, "_frames", {}) or {}).get(symbol)
    stock_cfg = _cfg_for(cfg, symbol)
    rules = {
        "entry_mode": getattr(stock_cfg, "entry_mode", None) or "SMA",
        "candle_minutes": candle_minutes(stock_cfg),
        "cross_exit": cross_exits(stock_cfg),
        "use_gap_mode": bool(getattr(stock_cfg, "use_gap_mode", False)),
        "flip_orders": flips_orders(stock_cfg),
        "entry_cutoff_time": getattr(stock_cfg, "entry_cutoff_time", None) or "15:00",
        "max_trades_per_stock": int(getattr(stock_cfg, "max_trades_per_stock", 0) or 0),
        "late_entry_min": int(getattr(stock_cfg, "late_entry_min", 0) or 0),
        "join_trend": bool(getattr(stock_cfg, "join_trend", False)),
        "turn_entry": bool(getattr(stock_cfg, "turn_entry", False)),
    }
    out: dict = {"symbol": symbol, "rules_in_force": rules, "crosses_today": [], "signal_line": (getattr(engine, "_signals", {}) or {}).get(symbol)}
    if frame is None or len(frame) < 3 or not {"sma_9", "sma_21", "ts"}.issubset(frame.columns):
        out["note"] = "no candles loaded for this stock on this bot (not armed, or the bot has not run today)"
        return out
    import pandas as pd

    day_start = dt.datetime(today.year, today.month, today.day, tzinfo=IST).timestamp()
    cutoff = _hhmm_epoch(today, rules["entry_cutoff_time"], "15:00")
    first_entry = _hhmm_epoch(today, "09:20", "09:20")
    refused = {b["time"]: b["reason"] for b in filter_blocks(frame, stock_cfg)}
    skip_until = (getattr(engine, "_skip_cross_until", {}) or {}).get(symbol)
    stock_trades = [t for t in trades if t.get("symbol") == symbol]
    minutes = int(rules["candle_minutes"] or 1)
    fast = frame["sma_9"].to_numpy(dtype=float)
    slow = frame["sma_21"].to_numpy(dtype=float)
    ts_col = frame["ts"].to_numpy()
    closes = frame["close"].to_numpy(dtype=float) if "close" in frame.columns else None
    crosses: list[dict] = []
    for i in range(1, len(frame) - 1):  # the last row is the forming candle: never a signal
        a0, b0, a1, b1 = fast[i - 1], slow[i - 1], fast[i], slow[i]
        if any(pd.isna(v) for v in (a0, b0, a1, b1)):
            continue
        if a0 <= b0 and a1 > b1:
            direction = "LONG"
        elif a0 >= b0 and a1 < b1:
            direction = "SHORT"
        else:
            continue
        ts = int(ts_col[i])
        if ts < day_start:
            continue
        closed_at = ts + minutes * 60
        row: dict = {"candle": _ist(ts), "closed_at": _ist(closed_at), "signal": "BUY" if direction == "LONG" else "SELL"}
        if closes is not None:
            row["close"] = round(float(closes[i]), 2)
        real_side = ("SHORT" if direction == "LONG" else "LONG") if rules["flip_orders"] else direction
        # What the book shows at that candle: an entry on it, or a close on it.
        entered = next(
            (t for t in stock_trades if (e := _epoch(t.get("entry_time"))) is not None and closed_at - 30 <= e <= closed_at + 150 and t.get("direction") == real_side),
            None,
        )
        closed = next(
            (t for t in stock_trades if (x := _epoch(t.get("exit_time"))) is not None and closed_at - 30 <= x <= closed_at + 150),
            None,
        )
        held_then = next(
            (t for t in stock_trades if (e := _epoch(t.get("entry_time"))) is not None and e < closed_at - 30 and ((x := _epoch(t.get("exit_time"))) is None or x > closed_at + 150)),
            None,
        )
        what: list[str] = []
        if closed is not None:
            what.append(f"closed trade {closed.get('id')} ({closed.get('direction')}) as {closed.get('exit_reason')}")
        if entered is not None:
            what.append(f"entered trade {entered.get('id')} {entered.get('direction')} at {entered.get('entry_price')} ({entered.get('entry_reason') or 'SMA_CROSS'})")
        elif skip_until is not None and ts <= int(skip_until):
            what.append("this cross was already on the tape when the stock was armed / the bot started, so it was not traded (the bot waits for a fresh cross)")
        elif rules["entry_mode"] != "SMA":
            what.append(f"entry mode is {rules['entry_mode']}: SMA crosses are not entries in that mode")
        elif ts in refused:
            what.append(f"refused by an entry check: {refused[ts]}" + (f"; late entry kept it armed for {rules['late_entry_min']} min" if rules["late_entry_min"] else ""))
        elif closed_at < first_entry:
            what.append("before 09:20: no entries that early")
        elif closed_at >= cutoff:
            what.append(f"after the entry cut-off {rules['entry_cutoff_time']}: a cross only closes, never opens (no reverse)")
        elif armed_windows is not None and not any(a <= closed_at <= b for a, b in armed_windows):
            what.append("the stock was not on the Trade list at that time (arm log)")
        elif held_then is not None and held_then.get("direction") == real_side:
            what.append(f"already holding {real_side} (trade {held_then.get('id')}), so nothing to do")
        elif held_then is not None and not rules["cross_exit"]:
            what.append(f"SMA cross exit is off: trade {held_then.get('id')} was held through the cross (no reverse)")
        elif rules["use_gap_mode"]:
            what.append("gap mode: the cross only armed the trade; the order waits for the SMA gap level")
        elif rules["max_trades_per_stock"] and sum(1 for t in stock_trades if (e := _epoch(t.get("entry_time"))) is not None and e < closed_at) >= rules["max_trades_per_stock"]:
            what.append(f"per-stock cap: {symbol} already had its {rules['max_trades_per_stock']} trade(s) for the day")
        else:
            what.append("no trade on this cross and no recorded refusal for it: the bot may have been STOPPED / PAUSED / HALTED or at its day cap then (status changes are not recorded by time)")
        row["what_happened"] = "; ".join(what)
        crosses.append(row)
    out["crosses_today"] = crosses[-max_crosses:]
    out["crosses_today_count"] = len(crosses)
    if not crosses:
        out["note"] = "no closed-candle SMA cross on this stock today on this bot's candle size"
    return out


def settings_history(presets) -> list[dict]:
    """Bot 1's saves, newest first, each with only the fields that changed from the save before it."""
    rows = list(reversed(presets.listing("1").get("history") or []))  # oldest first
    out: list[dict] = []
    prev: dict = {}
    for row in rows:
        settings = row.get("settings") or {}
        changed = {k: v for k, v in settings.items() if prev.get(k) != v} if prev else settings
        out.append({"saved_at": row.get("saved_at"), "changed": changed if prev else {"first_recorded_save": True, **settings}})
        prev = settings
    return list(reversed(out))[:MAX_SETTINGS_HISTORY]


def _bot_facts(
    mod, eng, label: str, today: dt.date, trades_today: list[dict], defaults: dict | None, full_settings: bool,
    timelines: bool = True, only_symbols: set[str] | None = None, max_crosses: int = MAX_CROSSES_PER_STOCK,
) -> dict:
    """One bot (or the research desk) as the assistant sees it. `timelines` adds today's cross timeline per stock
    (the costly part), for `only_symbols` when given."""
    from strategy_engine import trade_names

    cfg = eng.load_config()
    config_dict = getattr(mod, "_config_dict", None)
    settings = config_dict(cfg) if config_dict else {}
    bot_id = int(getattr(eng, "bot_id", 1) or 1)
    facts: dict = {
        "bot": label,
        "name": getattr(cfg, "bot_name", None) or (f"Bot {bot_id}" if label != "research" else "Research desk"),
        "mode": "RESEARCH" if label == "research" else (cfg.trading_mode or "PAPER").upper(),
        "status": getattr(eng, "status", None),
        "halt_reason": getattr(eng, "halt_reason", "") or None,
        "last_error": getattr(eng, "last_error", None) or None,
        "armed_stocks": trade_names(cfg),
        "trades_today_count": getattr(eng, "trades_today", 0),
        "max_trades_per_day": settings.get("max_trades_per_day"),
    }
    positions = getattr(eng, "positions", {}) or {}
    facts["open_positions"] = [
        {
            "symbol": symbol, "direction": pos.direction, "qty": pos.qty, "entry_price": pos.entry_price,
            "entry_time": pos.entry_time.isoformat() if getattr(pos, "entry_time", None) else None,
            "stop": getattr(pos, "sl_trigger", None), "trade_id": getattr(pos, "trade_id", None),
            "last_price": (getattr(eng, "_ltps", {}) or {}).get(symbol),
        }
        for symbol, pos in positions.items()
        if pos is not None
    ]
    facts["signal_lines"] = dict(getattr(eng, "_signals", {}) or {})
    if full_settings or not defaults:
        facts["settings"] = settings
    else:
        facts["settings_differing_from_defaults"] = {k: v for k, v in settings.items() if k in defaults and defaults[k] != v}
        facts["stock_settings"] = settings.get("stock_settings") or {}
    bot_trades = [t for t in trades_today if (t.get("bot") or 1) == bot_id and (t.get("mode") or "").upper() == facts["mode"]]
    facts["stocks_traded_today"] = sorted({t.get("symbol") for t in bot_trades if t.get("symbol")})
    if not timelines:
        return facts
    windows = None
    try:
        import arm_log

        windows = arm_log.windows(int(eng.config_id), today)
    except Exception:  # noqa: BLE001
        windows = None
    stocks = list(dict.fromkeys([*facts["armed_stocks"], *positions.keys(), *(t.get("symbol") for t in bot_trades if t.get("symbol"))]))
    if only_symbols:
        stocks = [s for s in stocks if s in only_symbols]
    facts["stocks_today"] = [
        cross_timeline(eng, cfg, symbol, bot_trades, today, (windows or {}).get(symbol) if windows else None, max_crosses)
        for symbol in stocks[:30]
    ]
    return facts


def _recent_trades(
    session_factory, TradeLog, _trade_dict, today: dt.date, symbols: set[str] | None = None, bots: set[int] | None = None
) -> tuple[list[dict], dict]:
    """Past days' trades of every bot with the strategy each one used (deduped into `strategies_used`).
    With `symbols` only those stocks' trades (more of them, since they are what was asked)."""
    since = (today - dt.timedelta(days=RECENT_TRADE_DAYS)).isoformat()
    with session_factory()() as db:
        query = db.query(TradeLog).filter(
            TradeLog.date >= since, TradeLog.date < today.isoformat(), TradeLog.mode.in_(("PAPER", "LIVE", "RESEARCH"))
        )
        if symbols:
            query = query.filter(TradeLog.symbol.in_(sorted(symbols)))
        if bots:
            query = query.filter(TradeLog.bot.in_(sorted(bots)))
        rows = query.order_by(TradeLog.id.desc()).limit(MAX_RECENT_TRADES_STOCK if symbols else MAX_RECENT_TRADES).all()
        dicts = [_trade_dict(r) for r in rows]
    strategies: dict[str, dict] = {}
    keys: dict[str, str] = {}
    trades: list[dict] = []
    for row in dicts:
        t = _trade(row)
        t["date"] = row.get("date")
        t["bot"] = row.get("bot")
        t["entry_reason"] = row.get("entry_reason")
        used = t.pop("settings_used", None)
        if isinstance(used, dict) and used:
            blob = json.dumps(used, sort_keys=True, default=str)
            sid = keys.get(blob)
            if sid is None:
                sid = f"S{len(strategies) + 1}"
                keys[blob] = sid
                strategies[sid] = used
            t["strategy_id"] = sid
        else:
            t["strategy_id"] = None
        trades.append(t)
    return trades, strategies


def _terminal():
    """The SMA terminal module running in this process, or None."""
    try:
        from app.sma_host import load_terminal

        return load_terminal()
    except Exception:  # noqa: BLE001
        return None


def _trade(row: dict) -> dict:
    keys = (
        "id", "symbol", "direction", "qty", "entry_time", "entry_price", "exit_time", "exit_price",
        "exit_reason", "gross_pnl", "brokerage_and_taxes", "net_pnl", "points", "mode", "sl_trigger_price",
        "max_high", "max_low",
    )
    out = {k: row.get(k) for k in keys}
    strategy = row.get("strategy")
    if isinstance(strategy, dict):
        out["settings_used"] = strategy
    return out


def _day_totals(rows) -> list[dict]:
    days: dict[tuple[str, str], dict] = defaultdict(lambda: {"trades": 0, "wins": 0, "net": 0.0, "charges": 0.0})
    for row in rows:
        if row.exit_time is None:
            continue
        d = days[(row.date, (row.mode or "PAPER").upper())]
        d["trades"] += 1
        d["wins"] += 1 if (row.net_pnl or 0) > 0 else 0
        d["net"] += float(row.net_pnl or 0)
        d["charges"] += float(row.brokerage_and_taxes or 0)
    return [
        {"date": day, "mode": mode, **{k: round(v, 2) if isinstance(v, float) else v for k, v in vals.items()}}
        for (day, mode), vals in sorted(days.items(), reverse=True)
    ]


def _resolve_bots(scope: Scope, bots: list[tuple[str, object]], symbols: set[str], by_symbol: dict[str, set[str]]) -> set[str]:
    """Which bots' cross timelines a question needs: the bots it names, else every bot that has the stocks it
    names (armed, held or traded today), else the page's bot, else bot 1."""
    labels = [label for label, _ in bots]
    if scope.full or scope.all_bots:
        return set(labels)
    if scope.bots:
        return {b for b in scope.bots if b in labels} or {labels[0]}
    if symbols:
        found = {b for sym in symbols for b in by_symbol.get(sym, set())}
        if found:
            return found
    if scope.page_bot in labels:
        return {scope.page_bot}
    return {labels[0]}


def sma_facts(scope: Scope | None = None) -> dict:
    """The SMA terminal's state as plain JSON for the assistant.

    `scope` (from `chat_scope.classify`) keeps only the sections the question needs; None = everything."""
    scope = scope or Scope(full=True)
    facts: dict = {}
    sections: list[str] = []
    if scope.wants("howto", "settings", "change"):
        facts["strategy_guide"] = STRATEGY_GUIDE
        sections.append("guide")
    mod = _terminal()
    engine = getattr(mod, "engine", None) if mod is not None else None
    if engine is None:
        facts["strategy_guide"] = STRATEGY_GUIDE
        facts["available"] = False
        facts["note"] = (
            "The SMA terminal is not running inside this server (local development runs it separately), so "
            "its live numbers are not here. Use the `screen` data the page sent, if any."
        )
        return facts
    facts["available"] = True
    try:
        mode = (engine.load_config().trading_mode or "PAPER").upper()
    except Exception:  # noqa: BLE001
        mode = "UNKNOWN"
    facts["execution_mode"] = mode
    facts["real_money"] = mode == "LIVE"
    facts["execution_note"] = (
        "LIVE: the SMA bot sends REAL Groww orders with REAL money."
        if mode == "LIVE"
        else "PAPER: practice fills only; no order reaches Groww."
        if mode == "PAPER"
        else "Could not read the mode; check the terminal's mode button."
    )
    if not scope.full:
        facts["facts_note"] = (
            "Only the sections this question needs are here. If the answer needs trades, crosses or settings that are "
            "not in these facts, say which and that asking with 'Read everything' on, or a more specific question "
            "(the bot, stock, day or setting), will bring them."
        )
    try:
        from database import session_factory
        from models import TradeLog
        from strategy_engine import trade_names

        cfg = engine.load_config()
        config_dict = getattr(mod, "_config_dict", None)
        want_settings = scope.wants("settings", "howto", "change")
        if want_settings:
            facts["settings"] = config_dict(cfg) if config_dict else {}
            sections.append("settings")
        facts["armed_stocks"] = trade_names(cfg)
        snap = engine.snapshot()
        facts["state"] = {
            k: snap.get(k)
            for k in (
                "bot_status", "halt_reason", "mode", "data_source", "last_error", "last_signal", "symbol",
                "books", "ltp", "sma9", "sma21", "atr14", "adx14", "rsi14", "vwap", "volume_ratio",
                "realized_net_pnl", "open_net_total", "trades_today", "max_trades", "max_daily_loss",
            )
        }
        today = dt.datetime.now(IST).date()
        want_today = scope.wants("today", "crosses")
        if want_today:
            facts["today_kpis"] = {mode: engine._kpis(mode) for mode in ("PAPER", "LIVE")}
            sections.append("today")
        since = (today - dt.timedelta(days=RECENT_DAYS * 2)).isoformat()
        with session_factory()() as db:
            if want_today:
                todays = (
                    db.query(TradeLog)
                    .filter(TradeLog.date == today.isoformat(), TradeLog.mode.in_(("PAPER", "LIVE")))
                    .order_by(TradeLog.id.desc())
                    .limit(MAX_TRADES_TODAY)
                    .all()
                )
            else:
                todays = []
            recent = (
                db.query(TradeLog)
                .filter(TradeLog.date >= since, TradeLog.mode.in_(("PAPER", "LIVE")))
                .all()
                if scope.wants("today", "past")
                else []
            )
            from strategy_engine import _trade_dict

            facts["trades_today"] = [_trade(_trade_dict(r)) for r in todays]
        facts["trades_today_count"] = len(facts["trades_today"]) if want_today else int(getattr(engine, "trades_today", 0) or 0)
        if not want_today:
            facts.pop("trades_today")
        if scope.wants("today", "past"):
            facts["recent_days"] = _day_totals(recent)[: RECENT_DAYS * 2]
        if scope.wants("backtests"):
            try:
                from replay import list_runs

                facts["recent_backtests"] = [
                    {k: run.get(k) for k in ("id", "start_date", "end_date", "symbols", "status", "totals", "settings")}
                    for run in list_runs(RECENT_RUNS)
                ]
                sections.append("backtests")
            except Exception:  # noqa: BLE001
                logger.exception("replay runs for chat failed")
        # Every bot: its own status, book and signal lines; today's cross timeline per stock for the bots asked about.
        try:
            with session_factory()() as db:
                all_today = (
                    db.query(TradeLog)
                    .filter(TradeLog.date == today.isoformat(), TradeLog.mode.in_(("PAPER", "LIVE", "RESEARCH")))
                    .order_by(TradeLog.id.desc())
                    .limit(MAX_TRADES_TODAY * 3)
                    .all()
                )
                today_dicts = [_trade_dict(r) for r in all_today]
            defaults_fn = getattr(mod, "strategy_defaults", None)
            defaults = defaults_fn() if callable(defaults_fn) else None
            engines: list[tuple[str, object]] = [("1", engine)]
            for n, eng in sorted((getattr(mod, "bot_engines", None) or {}).items()):
                engines.append((str(n), eng))
            research = getattr(mod, "research_engine", None)
            if research is not None:
                engines.append(("research", research))
            # The stocks the question names, among the ones any bot knows today.
            by_symbol: dict[str, set[str]] = defaultdict(set)
            for label, eng in engines:
                try:
                    names = set(trade_names(eng.load_config())) | set((getattr(eng, "positions", {}) or {}).keys())
                except Exception:  # noqa: BLE001
                    names = set()
                bot_no = int(getattr(eng, "bot_id", 1) or 1)
                names |= {t.get("symbol") for t in today_dicts if (t.get("bot") or 1) == bot_no and t.get("symbol")}
                for sym in names:
                    by_symbol[sym].add(label)
            known = set(by_symbol) | set(facts["armed_stocks"])
            symbols = {w for w in scope.words if w in known} if not scope.full else set()
            facts["stocks_asked_about"] = sorted(symbols)
            want_timelines = scope.wants("crosses")
            timeline_bots = _resolve_bots(scope, engines, symbols, by_symbol) if want_timelines else set()
            max_crosses = MAX_CROSSES_PER_STOCK if (scope.full or symbols) else MAX_CROSSES_BROAD
            facts["bots"] = []
            for label, eng in engines:
                try:
                    facts["bots"].append(
                        _bot_facts(
                            mod, eng, label, today, today_dicts, defaults, full_settings=(scope.full and label == "1"),
                            timelines=label in timeline_bots, only_symbols=symbols or None, max_crosses=max_crosses,
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.exception("bot %s facts for chat failed", label)
                    facts["bots"].append({"bot": label, "error": f"could not read: {exc}"})
            if timeline_bots:
                sections.append("crosses (bot " + ", ".join(sorted(timeline_bots)) + ")")
            facts["bots_note"] = (
                "Each bot has its own book, Trade list, settings and status. `stocks_today[].crosses_today` (on the bots "
                "the question is about) lists every closed-candle SMA cross on that bot's candle size today with what "
                "the bot did on it (entered, closed, refused and why, cut-off, not armed, cross exit off, gap mode, caps). "
                + ("Bot 1's `settings` are complete; the other bots show only the settings that differ from the defaults."
                   if scope.full else
                   "Each bot shows only the settings that differ from the defaults (`settings` at the top, when present, "
                   "is bot 1's full set).")
            )
            if scope.wants("past"):
                bot_filter = {int(b) for b in scope.bots if b.isdigit()} if scope.bots else None
                facts["recent_trades"], facts["strategies_used"] = _recent_trades(
                    session_factory, TradeLog, _trade_dict, today, symbols or None, bot_filter
                )
                facts["recent_trades_note"] = (
                    "Trades of the last days (newest first, every bot, PAPER / LIVE / RESEARCH"
                    + (", only the stocks asked about" if symbols else "")
                    + "). Each carries `strategy_id`; "
                    "`strategies_used[strategy_id]` is the exact strategy settings saved at that trade's entry (the fields "
                    "of the bot's strategy then). `entry_reason` says what opened it (SMA_CROSS, GAP_MODE, JOIN_TREND, "
                    "SMA9_TURN, FAST_MOVE, NEWS ...), `exit_reason` what closed it. A trade without a strategy_id was booked "
                    "before settings were recorded per trade: then use `settings_history` by time."
                )
                sections.append("past trades")
            if scope.wants("change"):
                facts["settings_catalog"] = settings_catalog(mod)
                sections.append("settings catalog")
            presets = getattr(mod, "strategy_presets", None)
            if presets is not None and scope.wants("past", "settings", "change"):
                try:
                    facts["settings_history"] = settings_history(presets)
                    sections.append("settings history")
                except Exception:  # noqa: BLE001
                    logger.exception("settings history for chat failed")
        except Exception as exc:  # noqa: BLE001
            logger.exception("bot facts for chat failed")
            facts["bots_error"] = f"Could not read the bots: {exc}"
    except Exception as exc:  # noqa: BLE001
        logger.exception("SMA facts for chat failed")
        facts["error"] = f"Could not read the SMA terminal: {exc}"
    facts["sections"] = sections
    return facts


def screen_facts(page: str | None, screen: dict | None, scope: Scope | None = None) -> dict | None:
    """What the page showed when the question was asked, capped in size. With a trimmed `scope` the page's full
    settings block goes only with a settings question, and the cap is tighter."""
    if not page and not screen:
        return None
    out: dict = {"page": (page or "")[:200]}
    trimmed = scope is not None and not scope.full
    if trimmed and isinstance(screen, dict) and "settings" in screen and not scope.wants("settings", "howto", "change"):
        screen = {k: v for k, v in screen.items() if k != "settings"}
        screen["settings"] = "(left out: not a settings question)"
    if trimmed and isinstance(screen, dict) and "todays_trades" in screen and not scope.wants("today"):
        screen = {k: v for k, v in screen.items() if k != "todays_trades"}
    cap = MAX_SCREEN_CHARS_TRIMMED if trimmed else MAX_SCREEN_CHARS
    if screen:
        text = json.dumps(screen, default=str)
        if len(text) > cap:
            out["data_truncated"] = True
            text = text[:cap]
            out["data_json_prefix"] = text
        else:
            out["data"] = screen
    return out
