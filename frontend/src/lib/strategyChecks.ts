import type { SmaConfig } from "./smaApi";

/** A setting that repeats another one or looks like a slip, with an optional one-click fix. */
export type StrategyNote = {
  id: string;
  text: string;
  fix?: { label: string; values: Partial<SmaConfig> };
};

const num = (v: unknown, fallback: number): number => {
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
};
const round = (v: number) => Math.round(v * 1000) / 1000;

/** Both sides on one level: enter at ±in, exit at ±(40% of in), from the wider of the two entries. */
function balanced(inLong: number, inShort: number): StrategyNote["fix"] {
  const enter = round(Math.max(Math.abs(inLong), Math.abs(inShort)) || 0.05);
  const out = round(enter * 0.4);
  return {
    label: `Balance both: enter ±${enter}%, exit ±${out}%`,
    values: { gap_entry_long: enter, gap_exit_long: out, gap_entry_short: -enter, gap_exit_short: -out },
  };
}

/** The SMA cross exit is on unless set off (older servers do not send it). */
export const crossExitOn = (cfg: Partial<SmaConfig>): boolean => cfg.cross_exit !== false;

/**
 * No exit is on: SMA entries with the cross exit, stop-loss, gap mode and
 * Bollinger exit and counter-candle exit all off, so a trade is held until the square-off. (Candle
 * patterns always close at the end of their candle; candle colour on the other colour.)
 */
export function noExitOn(cfg: Partial<SmaConfig> | null | undefined): boolean {
  if (!cfg) return false;
  return (
    ((cfg.entry_mode ?? "SMA") === "FLOW" || ((cfg.entry_mode ?? "SMA") === "SMA" && !crossExitOn(cfg))) &&
    cfg.use_stop === false &&
    !cfg.use_gap_mode &&
    String(cfg.bb_exit ?? "OFF").toUpperCase() === "OFF" &&
    !(Number(cfg.counter_exit_count ?? 0) > 0) &&
    !cfg.ema_exit &&
    !cfg.macd_exit &&
    !cfg.macd_shrink_exit &&
    !cfg.pc_exit &&
    !String(cfg.ind_exit ?? "").trim() &&
    !(cfg.triple_exit && cfg.sma_medium != null) &&
    !cfg.cvd_div_exit &&
    !cfg.st_exit &&
    !cfg.slope_exit &&
    !cfg.vturn_exit &&
    !cfg.decel_exit &&
    !(cfg.pivot_target === "R1" || cfg.pivot_target === "R2") &&
    !cfg.day_target &&
    !cfg.fib_target &&
    !cfg.target_net &&
    !(cfg.flow_exit && String(cfg.flow_exit_mode ?? "EXIT").toUpperCase() !== "CONFIRM") &&
    !cfg.og_exit_exec &&
    !cfg.og_exit_wait &&
    !cfg.slow_sma_exit &&
    !cfg.tq_exit
  );
}

/**
 * Overlaps and slips in the strategy settings (mostly gap mode). Nothing here
 * changes a trade; it only points out settings that do the same job twice, are
 * lopsided, or leave a trade with no exit.
 */
export function strategyNotes(cfg: Partial<SmaConfig> | null | undefined): StrategyNote[] {
  if (!cfg) return [];
  const notes: StrategyNote[] = [];
  if (noExitOn(cfg)) {
    notes.push({
      id: "no-exit",
      text: "No exit is on: the SMA cross exit, stop-loss, gap mode and Bollinger exit are all off. A trade opened on a cross is held, with no stop, until the square-off.",
      fix: { label: "Turn the SMA cross exit on", values: { cross_exit: true } },
    });
  }
  if (!cfg.use_gap_mode) return notes;
  const crossCloses = crossExitOn(cfg);
  const inLong = num(cfg.gap_entry_long, 0.05);
  const outLong = num(cfg.gap_exit_long, 0.02);
  const inShort = num(cfg.gap_entry_short, -0.05);
  const outShort = num(cfg.gap_exit_short, -0.02);

  // With the cross exit off, a fade exit at 0% is the only thing that closes at the cross, so it is not a repeat.
  if (crossCloses && outLong <= 0) {
    notes.push({
      id: "buy-exit-zero",
      text: `Buy exit at ${outLong}% is the SMA cross itself: the gap reaches 0% where SMA 9 crosses back below SMA 21, and that cross already closes the trade. This fade exit never fires first.`,
      fix: inLong > 0.02 ? { label: `Set buy exit to ${round(inLong * 0.4)}%`, values: { gap_exit_long: round(inLong * 0.4) } } : undefined,
    });
  }
  if (crossCloses && outShort >= 0) {
    notes.push({
      id: "sell-exit-zero",
      text: `Sell exit at ${outShort}% is the SMA cross itself: the opposite cross already closes the trade there, so this fade exit never fires first.`,
      fix: inShort < -0.02 ? { label: `Set sell exit to ${round(inShort * 0.4)}%`, values: { gap_exit_short: round(inShort * 0.4) } } : undefined,
    });
  }
  const roomLong = round(inLong - outLong);
  const roomShort = round(outShort - inShort);
  // A lock-in level (exit beyond entry) is chosen on purpose, so "balance both" would undo it.
  const lockIn = roomLong < 0 || roomShort < 0;
  if (!lockIn && (Math.abs(inLong + inShort) > 1e-9 || Math.abs(outLong + outShort) > 1e-9)) {
    notes.push({
      id: "lopsided",
      text: `Buys and sells are not mirror images: a buy enters at ${inLong}% and exits at ${outLong}% (room ${roomLong}), a sell enters at ${inShort}% and exits at ${outShort}% (room ${roomShort}). One side is held much longer than the other.`,
      fix: balanced(inLong, inShort),
    });
  }
  for (const [side, inLevel, outLevel, room] of [
    ["buy", inLong, outLong, roomLong],
    ["sell", inShort, outShort, roomShort],
  ] as const) {
    if (room < 0) {
      notes.push({
        id: `lock-in-${side}`,
        text: `The ${side} exit (${outLevel}%) is beyond the ${side} entry (${inLevel}%): a lock-in level. The gap exit only arms once the gap has reached ${outLevel}%, then closes when it comes back to it${num(cfg.gap_giveback_pct, 0) > 0 ? " (the give-back waits for that too)" : ""}. A ${side} whose gap never gets that wide is closed only by ${crossCloses ? "the stop, the opposite cross or square-off" : "the stop or square-off"}.`,
      });
    }
  }
  for (const [side, room] of [
    ["buy", roomLong],
    ["sell", roomShort],
  ] as const) {
    if (room > 0 && room < 0.02) {
      notes.push({
        id: `tight-${side}`,
        text: `The ${side} exit is only ${room} from its entry level, so a ${side} closes on the first small narrowing of the gap.`,
      });
    }
  }
  if (cfg.use_gap_long || cfg.use_gap_short) {
    notes.push({
      id: "gap-range",
      text: "The SMA gap range filter is on too. In gap mode it is read on the candle where the order goes, so its minimum repeats the entry level; only its maximum (don't chase a gap that is already wide) adds anything.",
      fix: { label: "Turn the gap range check off", values: { use_gap_long: false, use_gap_short: false } },
    });
  }
  if (num(cfg.gap_giveback_pct, 0) > 0 && (num(cfg.gap_fade_min_candles, 0) > 0 || cfg.gap_fade_confirm_sma)) {
    notes.push({
      id: "exit-mix",
      text: "Give-back makes the fade exit sooner while “narrowing N candles” / “ride out pullbacks” make it wait. They pull the same exit in opposite directions; change one at a time and compare in Replay.",
    });
  }
  if (cfg.slow_sma_exit && cfg.gap_fade_confirm_sma) {
    notes.push({
      id: "slow-sma-fade",
      text: "“Ride out pullbacks” waits for a close past the slow SMA, and the slow-SMA exit closes the trade on that same candle first, so the gap fade never fires. Keep one of the two.",
      fix: { label: "Turn “Ride out pullbacks” off", values: { gap_fade_confirm_sma: false } },
    });
  }
  if (cfg.gap_fade_intrabar && cfg.gap_fade_minute) {
    notes.push({
      id: "fade-two-speeds",
      text: "The fade is checked every second and every 1-minute candle. In market hours the every-second check already covers each minute; only replays and after-hours use the 1-minute one. Keeping just the 1-minute check makes live trading match your backtests.",
      fix: { label: "Keep only the 1-minute check", values: { gap_fade_intrabar: false } },
    });
  }
  if (num(cfg.late_entry_min, 0) > 0) {
    notes.push({
      id: "late-entry-ignored",
      text: "Late entry is ignored in gap mode: gap mode already keeps a refused cross waiting until the checks agree (up to “Give up after the cross”).",
      fix: { label: "Set late entry to 0", values: { late_entry_min: 0 } },
    });
  }
  if (num(cfg.gap_giveback_pct, 0) > 0 && cfg.slope_exit && num(cfg.slope_bend_pct, 60) > 0) {
    notes.push({
      id: "giveback-bend",
      text: "Give-back and the SMA 9 bend exit do the same job (the trend is losing strength), one on the gap and one on the SMA 9 slope. Whichever reacts first closes the trade; keep one.",
    });
  }
  if (num(cfg.gap_fade_min_candles, 0) > 0 && num(cfg.counter_exit_count, 0) > 0) {
    notes.push({
      id: "narrow-counter",
      text: "“Gap narrowing N candles in a row” and “Close after N candles against the trade” both count a run of candles going the wrong way. Keep one.",
    });
  }
  return notes;
}

/** One exit that is switched on, in the order the bot checks it (backend `StrategyEngine.tick`). */
export type ExitStep = { name: string; when: string; code: string };

/**
 * The exits switched on for these settings, in the order the bot checks them on each pass (about once a
 * second): stop and target first on the live price, then the candle-close exits, then gap fade and the pivot
 * target, then (as each candle of the stock closes) square-off, candle modes, breakout and the SMA cross, and
 * last the 1-minute review. The first one that fires closes the trade. Display only: mirrors the engine.
 */
export function exitOrder(cfg: Partial<SmaConfig> | null | undefined): ExitStep[] {
  if (!cfg) return [];
  const out: ExitStep[] = [];
  const price = "every price";
  const candle = "candle close";
  const stopOn = cfg.use_stop !== false;
  const type = String(cfg.stop_type ?? "ATR").toUpperCase();
  const pct = cfg.tsl_mode === "PERCENT";
  if (stopOn) {
    if (type === "TSL") out.push({ name: `Trailing stop (${pct ? "%" : "₹"})`, when: price, code: "TSL_HIT" });
    else if (type === "SUPERTREND") out.push({ name: "Supertrend stop (moves each candle)", when: price, code: "ST_SL_HIT" });
    else if (type === "SMART") out.push({ name: "Smart stop (each stock's own room, trails the best price)", when: price, code: "SMART_SL_HIT" });
    else if (type === "VWAP") out.push({ name: `VWAP ∓ ${num(cfg.vwap_stop_atr, 0.5)}× ATR stop (moves each candle)`, when: price, code: "VWAP_SL_HIT" });
    else if (type === "SMA_GAP") out.push({ name: "SMA-gap moving stop (PAPER; LIVE uses ATR)", when: price, code: "GAP_SL_HIT" });
    else out.push({ name: `ATR stop (${cfg.atr_multiplier ?? 1.5}× ATR)`, when: price, code: "ATR_SL_HIT" });
    if (type !== "TSL" && type !== "SMA_GAP" && num(cfg.atr_target_mult, 0) > 0)
      out.push({ name: `ATR target (${num(cfg.atr_target_mult, 0)}× ATR)`, when: price, code: "TARGET_HIT" });
    const tslTarget = type === "TSL" && num(pct ? cfg.tsl_target_pct : cfg.tsl_target_points, 0) > 0;
    if (tslTarget || type === "SMA_GAP") out.push({ name: type === "TSL" ? "Trailing-stop target" : "SMA-gap target", when: price, code: "TARGET_HIT" });
  }
  const bb = String(cfg.bb_exit ?? "OFF").toUpperCase();
  if (bb !== "OFF") out.push({ name: `Bollinger exit (${bb.toLowerCase()})`, when: candle, code: bb === "MIDDLE" ? "BB_MIDDLE" : bb === "BAND" ? "BB_TARGET" : "BB_TARGET / BB_MIDDLE" });
  if (num(cfg.counter_exit_count, 0) > 0 && !cfg.slow_sma_exit)
    out.push({ name: `Counter candles (${cfg.counter_exit_count} against the trade)`, when: candle, code: "COUNTER_CANDLES" });
  if (cfg.ema_exit) out.push({ name: `EMA cross exit (${cfg.ema_fast ?? 9}/${cfg.ema_slow ?? 200})`, when: candle, code: "EMA_CROSS" });
  if (cfg.macd_exit) out.push({ name: `MACD cross exit (${cfg.macd_fast ?? 12}/${cfg.macd_slow ?? 26}/${cfg.macd_signal ?? 9})`, when: candle, code: "MACD_CROSS" });
  if (cfg.macd_shrink_exit) out.push({ name: `MACD histogram exit (${cfg.macd_shrink_candles ?? 2} candles against)`, when: candle, code: "MACD_SHRINK" });
  if (cfg.triple_exit && cfg.sma_medium != null)
    out.push({ name: `Fast / medium SMA cross (${cfg.sma_fast ?? 9} / ${cfg.sma_medium})`, when: candle, code: "FAST_MEDIUM_CROSS" });
  if (cfg.own_exit) out.push({ name: "Each stock's own exit (only for stocks with a learned exit)", when: candle, code: "OWN_EXIT" });
  if (String(cfg.ind_exit ?? "").trim()) out.push({ name: `A chart indicator turns against the trade (${String(cfg.ind_exit).toUpperCase().replace(/,/g, ", ")})`, when: candle, code: "INDICATOR_EXIT" });
  if (cfg.pc_exit) out.push({ name: `Candle pattern against the trade`, when: candle, code: "PATTERN_EXIT" });
  if (cfg.cvd_div_exit) out.push({ name: `Cumulative delta divergence (${cfg.cvd_div_lookback ?? 10} candles)`, when: candle, code: "CVD_DIVERGENCE" });
  const exitCandle = num(cfg.exit_candle_minutes, 0);
  const ownCandle = num(cfg.candle_minutes, 1);
  const mixed = crossExitOn(cfg) && exitCandle > 0 && exitCandle !== ownCandle;
  if (mixed) out.push({ name: `SMA cross on the ${exitCandle}-minute candle`, when: candle, code: "EXIT_CANDLE_CROSS" });
  const small = [
    ...String(cfg.small_exit_minutes ?? "").split(",").map((s) => Number(s.trim())).filter((n) => n > 0 && n < ownCandle),
    ...String(cfg.small_exit_upper ?? "").split(",").map((s) => Number(s.trim())).filter((n) => n > ownCandle),
  ];
  if (small.length) out.push({ name: `Smaller / bigger candles turned (${small.join(" / ")}-min)${cfg.small_exit_when === "TROUBLE" ? ", only in a loss or giving back profit" : ""}`, when: candle, code: "SMALL_CANDLE_EXIT" });
  if (cfg.st_exit) out.push({ name: "Supertrend flip (candle closes beyond it)", when: candle, code: "SUPERTREND" });
  if (cfg.slope_exit) out.push({ name: "SMA 9 slope turn / bend", when: candle, code: "SMA9_TURN / SMA9_BEND" });
  if (cfg.vturn_exit) out.push({ name: "SMA 9 V-turn", when: candle, code: "SMA9_VTURN" });
  if (cfg.decel_exit) out.push({ name: "SMA 9 deceleration guard", when: candle, code: "SMA9_DECEL" });
  if (cfg.turn_entry && crossExitOn(cfg))
    out.push({
      name: cfg.turn_exit_candle ? "SMA 9 turn against the trade (on a candle of the other colour)" : "SMA 9 turn against the trade",
      when: candle,
      code: "SMA9_TURN_AGAINST",
    });
  if (cfg.turn_entry && cfg.turn_colour_exit) out.push({ name: "Turn trade: first candle of the other colour", when: candle, code: "COLOUR_TURN" });
  if (cfg.reverse_on_exit && cfg.reverse_colour_exit) out.push({ name: "Reversed trade: first candle of the other colour", when: candle, code: "COLOUR_TURN" });
  if (cfg.slow_sma_exit) out.push({ name: "Close beyond the slow SMA", when: candle, code: "SLOW_SMA_BREACH" });
  if (cfg.recovery_hold && crossExitOn(cfg))
    out.push({ name: "Recovery rules (a losing trade held past the cross)", when: candle, code: "RECOVERY_TARGET_HIT / EMERGENCY_RECOVERY_ABORT" });
  if (cfg.use_gap_mode)
    out.push({
      name: "Gap-mode fade",
      when: cfg.gap_fade_intrabar ? "every second" : cfg.gap_fade_minute ? "each 1-minute candle" : candle,
      code: "GAP_FADE",
    });
  if (cfg.pivot_target === "R1" || cfg.pivot_target === "R2") out.push({ name: `Pivot target (${cfg.pivot_target})`, when: price, code: "PIVOT_TARGET" });
  if (cfg.day_target) out.push({ name: "Day high / low target (today's or yesterday's)", when: price, code: "DAY_LEVEL_TARGET" });
  if (cfg.fib_target) out.push({ name: `Fibonacci target (${cfg.fib_target_ext ?? 161.8}% extension of the last swing)`, when: price, code: "FIB_TARGET" });
  if (Number(cfg.trade_loss_rs ?? 0) > 0)
    out.push({ name: `Loss limit per trade: the trade is down ₹${Number(cfg.trade_loss_rs).toLocaleString("en-IN")}`, when: price, code: "TRADE_LOSS_LIMIT" });
  if (cfg.target_net)
    out.push({ name: "Profit safety net on every trade (keeps part of the best profit)", when: price, code: "TARGET_NET" });
  if (cfg.flow_exit && String(cfg.flow_exit_mode ?? "EXIT").toUpperCase() !== "CONFIRM")
    out.push({ name: `Executed volume: the other side did ${cfg.flow_exit_pct ?? 60}% of the shares traded`, when: Number(cfg.flow_exit_window ?? 3) === 0 ? candle : "each closed minute", code: "FLOW_EXIT" });
  if (cfg.og_exit_exec || cfg.og_exit_wait)
    out.push({
      name: `Order-flow check: own side ${[cfg.og_exit_exec ? `executed ≤ ${cfg.og_exit_exec_pct ?? 45}%` : "", cfg.og_exit_wait ? `waiting ≤ ${cfg.og_exit_wait_pct ?? 45}%` : ""].filter(Boolean).join(" and ")}`,
      when: candle,
      code: "ORDER_FLOW_EXIT",
    });
  if (cfg.tq_exit)
    out.push({
      name: `Trend quality: ${cfg.tq_exit_phase === false ? "" : "phase turns or "}trend score under ${cfg.tq_exit_score ?? 40}`,
      when: "each closed candle",
      code: "TREND_FADE",
    });
  if (cfg.pressure_exit) out.push({ name: `Most active stocks: buyers / sellers fade to ${cfg.pressure_exit_pct ?? 55}%`, when: "each Most active scan", code: "PRESSURE_FADE" });
  out.push({ name: `Square-off at ${cfg.square_off_time ?? "15:15"}`, when: "time", code: "EOD_SQUARE_OFF" });
  const mode = String(cfg.entry_mode ?? "SMA").toUpperCase();
  if (mode === "PATTERN") out.push({ name: "Candle pattern: each candle closes the trade", when: candle, code: "CANDLE_END" });
  if (mode === "COLOUR")
    out.push({
      name: cfg.colour_exit_on
        ? `Candle colour (own exit rule): ${cfg.colour_exit_count ?? 2} candle(s) of the other colour${Number(cfg.colour_exit_body ?? 0.2) > 0 ? `, bodies ≥ ${cfg.colour_exit_body ?? 0.2}%` : ""}`
        : "Candle colour: a candle of the other colour",
      when: candle,
      code: "COLOUR_TURN",
    });
  if (mode === "FLOW") out.push({ name: "Executed volume only: no exit of its own (the stop, target, ticked exits and square-off close it)", when: "—", code: "" });
  if (mode === "NTH_CANDLE") out.push({ name: "Second candle: no exit of its own (the stop, target, ticked exits and square-off close it)", when: "—", code: "" });
  if (cfg.breakout_handoff && cfg.breakout_cut && String(cfg.breakout_when ?? "ANY").toUpperCase() !== "IN_PROFIT") out.push({ name: "Breakout: cut and move the stock on", when: candle, code: "BREAKOUT_STOP" });
  if (mode === "SMA" && crossExitOn(cfg) && !mixed)
    out.push({ name: cfg.recovery_hold ? "Opposite SMA cross (a loser is held for recovery)" : "Opposite SMA cross (then reverse)", when: candle, code: "MA_CROSS" });
  if (cfg.review_on && String(cfg.review_default_answer ?? "PROMPT").toUpperCase() === "EXIT")
    out.push({ name: "1-minute review answers EXIT by itself", when: candle, code: "AUTO_REVIEW_EXIT" });
  if (cfg.review_on && String(cfg.review_default_answer ?? "PROMPT").toUpperCase() === "REVERSE")
    out.push({ name: "1-minute review exits and reverses by itself", when: candle, code: "AUTO_REVIEW_REVERSE" });
  return out;
}
