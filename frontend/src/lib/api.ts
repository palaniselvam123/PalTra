import { onSignedOut } from "./session";
import type { StockConfig } from "./smaApi";

export type BotConfig = {
  session_mode: "demo" | "market";
  candle_interval_sec: number;
  range_duration_sec: number;
  rvol_threshold: number;
  risk_reward: number;
  trailing_enabled: boolean;
  adx_filter_enabled: boolean;
  adx_period: number;
  adx_threshold: number;
  strategy: "orb" | "gainers" | "scanner";
  scanner_close_on_sell: boolean;
  last_entry_buffer_min: number;
  scanner_min_hold_sec: number;
  gainers_top_n: number;
  gainers_allocation_pct: number;
  gainers_stop_loss_pct: number;
  gainers_target_pct: number;
  gainers_min_gain_pct: number;
  gainers_max_positions: number;
  gainers_scan_interval_sec: number;
};

export type OpeningRangeRow = {
  symbol: string;
  high: number;
  low: number;
  rvol: number;
  qualifies: boolean;
  adx: number | null;
  adx_trending: boolean | null;
  bb_squeeze: boolean | null;
  bb_bandwidth_pct: number | null;
};

export type BotStatus = {
  enabled: boolean;
  status: "STOPPED" | "WAITING_FOR_OPEN" | "BUILDING_RANGE" | "ARMED" | "NO_RANGE" | "HALTED";
  config: BotConfig;
  range_ready: boolean;
  range_ends_in_sec: number | null;
  opening_ranges: OpeningRangeRow[];
  symbols_traded: string[];
  gainers_candidates?: { symbol: string; pct_from_open: number }[];
  gainers_source?: string | null;
  scanner_running?: boolean;
  scanner_intrabar?: boolean;
  late_start: boolean;
  range_window: string | null;
};

export type FeedStatus = {
  source: "simulated" | "live";
  session: "OPEN" | "PRE_OPEN" | "CLOSED" | "WEEKEND";
  market_open: boolean;
  connected: boolean;
  stale: boolean;
  error: string | null;
  symbols: number;
  poll_interval_sec: number;
  last_tick_at: string | null;
  seconds_until_open: number | null;
  broker_session: boolean;
};

export type AccountSummary = {
  starting_capital: number;
  balance: number;
  realised_all_time: number;
  realised_today: number;
  unrealised: number;
  equity: number;
  open_exposure: number;
  exposure_ratio: number;
  open_positions: number;
  return_pct: number;
  buying_power_total?: number;
  buying_power_used?: number;
  buying_power_available?: number;
  leverage?: number;
  feed_scope?: string;
  realised_by_feed?: Record<string, number>;
};

export type Transaction = {
  id: number;
  /** The id people see, on SMA trades (N-12, P2-4, R7-3). */
  ref?: string | null;
  mode: string;
  /** Wallet (ORB desk) or book (SMA bots). */
  account?: string;
  symbol: string;
  side: "BUY" | "SELL";
  quantity: number;
  entry_price: number;
  exit_price: number | null;
  stop_loss: number;
  target: number;
  status: "OPEN" | "CLOSED" | "CANCELLED";
  strategy: string;
  source: string;
  exit_reason: string | null;
  turnover: number;
  risk_per_share: number;
  planned_risk: number;
  planned_reward: number;
  planned_rr: number | null;
  entry_charges: number;
  exit_charges: number;
  charges: number;
  charges_recorded: boolean;
  opened_at: string | null;
  closed_at: string | null;
  trade_date: string | null;
  entry_hour_ist: number | null;
  weekday: string | null;
  gross_pnl: number | null;
  net_pnl: number | null;
  pnl: number | null;
  charges_drag_pct: number | null;
  return_on_turnover_pct: number | null;
  r_multiple: number | null;
  holding_sec: number | null;
  outcome: "WIN" | "LOSS" | "BREAKEVEN" | "OPEN" | "VOID";
  ltp?: number | null;
  unrealised_pnl: number | null;
};

export type ReportSummary = {
  trades_total: number;
  trades_closed: number;
  trades_open: number;
  wins: number;
  losses: number;
  breakeven: number;
  win_rate_pct: number;
  net_pnl: number;
  gross_profit: number;
  gross_loss: number;
  profit_factor: number;
  expectancy: number;
  expectancy_r: number | null;
  avg_win: number;
  avg_loss: number;
  payoff_ratio: number | null;
  largest_win: number | null;
  largest_loss: number;
  max_win_streak: number;
  max_loss_streak: number;
  max_drawdown: number;
  max_drawdown_pct: number;
  avg_holding_sec: number | null;
  total_charges: number;
  charges_coverage: string;
  total_turnover: number;
  unrealised_open: number;
};

export type Breakdown = {
  key: string;
  trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  net_pnl: number;
  avg_pnl: number;
  avg_r: number | null;
  best: number;
  worst: number;
};

export type EquityPoint = {
  trade_id: number;
  at: string | null;
  pnl: number | null;
  cumulative: number;
  drawdown: number;
};

export type FullReport = {
  summary: ReportSummary;
  equity_curve: EquityPoint[];
  daily: (Breakdown & { date: string })[];
  by_symbol: Breakdown[];
  by_side: Breakdown[];
  by_source: Breakdown[];
  by_account: Breakdown[];
  by_strategy: Breakdown[];
  by_exit_reason: Breakdown[];
  by_weekday: Breakdown[];
  by_hour: Breakdown[];
  transactions: Transaction[];
  generated_at: string;
};

export type ReportFilters = {
  date_from?: string;
  date_to?: string;
  symbols?: string;
  side?: string;
  source?: string;
  strategy?: string;
  status?: string;
  outcome?: string;
  search?: string;
  account?: string;
};

export type ExpertView = {
  symbol: string;
  stance: "BULLISH" | "BEARISH" | "NEUTRAL";
  conviction: number;
  sentiment_label: string;
  sentiment_score: number;
  thesis: string;
  catalysts: string[];
  risks: string[];
  invalidation: string;
  recency_note: string;
  sources: { title: string; url: string }[];
  model: string;
  web_search_used: boolean;
  latency_ms: number;
  created_at: string;
  analysis_id: number | null;
  age_sec: number;
};

export type ChatTurn = { role: "user" | "assistant"; content: string };

/** A change the assistant proposed. Nothing is saved until the person taps Apply. */
export type ChatProposal =
  | { kind: "trade_list"; bot: 1 | 2 | 3 | 4 | 5; arm: string[]; unarm: string[]; reason: string }
  | { kind: "stop"; bot: 1 | 2 | 3 | 4 | 5; symbol: string | null; changes: Record<string, string | number | boolean>; reason: string }
  /** Any strategy setting, from plain words ("turn on VWAP on bot 3"); saved through the same Settings routes. */
  | { kind: "settings"; bot: 1 | 2 | 3 | 4 | 5; symbol: string | null; changes: Record<string, string | number | boolean | null>; reason: string };


export type ChartCandle = {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
};

/** Indicator series arrive aligned index-for-index with the candles, using
 *  null during warm-up so "not computable yet" stays visually honest. */
export type IndicatorSeries = (number | null)[];

export type ChartPayload = {
  symbol: string;
  interval: string;
  candles: ChartCandle[];
  indicators: {
    sma?: IndicatorSeries;
    ema_fast?: IndicatorSeries;
    ema_slow?: IndicatorSeries;
    vwap?: IndicatorSeries;
    bollinger?: { upper: IndicatorSeries; middle: IndicatorSeries; lower: IndicatorSeries; bandwidth_pct: IndicatorSeries };
    supertrend?: { value: IndicatorSeries; direction: IndicatorSeries };
    rsi?: IndicatorSeries;
    macd?: { macd: IndicatorSeries; signal: IndicatorSeries; histogram: IndicatorSeries };
    adx?: { adx: IndicatorSeries; plus_di: IndicatorSeries; minus_di: IndicatorSeries };
    atr?: IndicatorSeries;
  };
  note: string | null;
  source: string;
};

export type ChartMarker = {
  time: number;
  kind: "ENTRY" | "EXIT";
  side: "BUY" | "SELL";
  price: number;
  quantity: number;
  account: string;
  source: string;
  trade_id: number;
  pnl: number | null;
  exit_reason?: string | null;
};

export type CandlePattern = {
  time: number;
  name: string;
  label: string;
  bias: "BULLISH" | "BEARISH" | "INDECISION";
  close: number;
  trend: string;
  note: string;
};

export type ChartConfig = {
  intervals: string[];
  overlays: string[];
  oscillators: string[];
};


export type ScanConfig = {
  timeframe: string;
  fast_period: number;
  fast_type: "EMA" | "SMA";
  slow_period: number;
  slow_type: "EMA" | "SMA";
  signal_type: "GOLDEN_CROSS" | "DEATH_CROSS" | "BOTH";
  trend_filter: boolean;
  trend_period: number;
  volume_filter: boolean;
  volume_multiplier: number;
  volume_lookback: number;
  pattern_filter: boolean;
  pattern_lookback: number;
  adx_filter: boolean;
  adx_threshold: number;
  rsi_filter: boolean;
  rsi_overbought: number;
  min_price: number;
  max_price: number;
  cooldown_minutes: number;
  once_per_session: boolean;
  universe: "WATCHLIST" | "CORE" | "CUSTOM" | "GAINERS";
  custom_symbols: string;
};

export type ScanOptions = {
  timeframes: string[];
  ma_types: string[];
  signal_types: string[];
  universes: string[];
  patterns: string[];
};

export type ScanChannel = { provider: string; enabled: boolean; configured: boolean };

/** GET /api/role: "scanner" and "backtest" never send orders; Arm opens the desk at desk_url. */
export type ServerRole = {
  role: "desk" | "scanner" | "backtest";
  /** False on a desk with SCANS=off: its Scalp scans run on the scanner server. */
  scans_enabled: boolean;
  desk_url: string;
  scanner_url: string | null;
  link: boolean;
  /** The backtest server's address (desk only, BACKTEST_URL), for the "Open backtest server" link. */
  backtest_url?: string | null;
  backtest_link?: boolean;
  /** Scanner only: Arm can also arm on the backtest server (BACKTEST_URL and the link token set). */
  backtest_arm?: boolean;
  /** Backtest server only: Arm can also arm the desk's bots over the link (the link token set there). */
  desk_arm?: boolean;
  /** The git commit this server's image was built from ("dev" locally). */
  version?: string;
};

/** Where the scanner's Arm goes: the trading desk's bots, or the backtest server's (always PAPER). */
export type LinkServer = "desk" | "backtest";
// The backtest server may be stopped: Fly starts it on the first request, and an arm waits for its
// start-up copy of the desk's settings.
const BACKTEST_LINK_MS = 75_000;
const linkQuery = (server: LinkServer, first: boolean) => (server === "backtest" ? `${first ? "?" : "&"}server=backtest` : "");
const linkMs = (server: LinkServer) => (server === "backtest" ? BACKTEST_LINK_MS : REQUEST_MS);

export type DeskArmedBot = { bot: number; name: string; mode: "PAPER" | "LIVE"; armed: string[] };

export type ScanStatus = {
  running: boolean;
  timeframe: string;
  next_bar_close: string | null;
  universe_size: number;
  scanned_symbols: number;
  last_scan_at: string | null;
  last_error: string | null;
  signals_today: number;
  notes: string[];
  feed_source: string;
  channels: ScanChannel[];
};

export type ScanSignal = {
  id: number;
  symbol: string;
  timeframe: string;
  side: "BUY" | "SELL";
  price: number;
  fast_label: string;
  slow_label: string;
  fast_value: number;
  slow_value: number;
  volume_ratio: number | null;
  adx_value: number | null;
  pattern: string | null;
  candle_pattern: string | null;
  candle_desc: string;
  candle_ohlc: [number, number, number, number] | null;
  plain_english: string[];
  reasons: string[];
  alert_status: "SENT" | "FAILED" | "PENDING" | "SKIPPED";
  alert_error: string | null;
  alert_provider: string | null;
  feed_source: string;
  created_at: string | null;
};

export type WatchRow = {
  symbol: string;
  ltp: number;
  bid: number;
  ask: number;
  spread: number;
  spread_pct: number | null;
  volume: number;
  in_universe: boolean;
  has_position: boolean;
  intraday_allowed: boolean | null;
};

export type InstrumentResult = {
  symbol: string;
  name: string;
  series: string;
  intraday_allowed: boolean;
};

export type WatchlistState = {
  core: string[];
  added: { symbol: string; name: string; added_at: string | null }[];
};

export type DeskAccount = AccountSummary & {
  max_leverage: number;
  buying_power: number;
  margin_available: number;
  funds_source?: "groww" | "paper";
  execution?: "groww" | "paper";
  groww_connected?: boolean;
  funds_error?: string | null;
  clear_cash?: number | null;
  mis_balance_available?: number | null;
  /** Groww's own "Stocks, F&O balance": cash less the margin open trades block. */
  groww_balance?: number | null;
  net_margin_used?: number | null;
};

export type DeskPosition = {
  symbol: string;
  side: "BUY" | "SELL";
  quantity: number;
  entry_price: number;
  stop_loss: number;
  target: number;
  order_id: string;
  on_groww?: boolean;
  trade_id: number | null;
  ltp: number;
  value: number;
  unrealised: number;
  unrealised_pct: number;
};

export type OrderPreview = {
  symbol: string;
  side: string;
  quantity: number;
  ltp: number;
  expected_fill: number;
  order_value: number;
  estimated_charges: number;
  estimated_round_trip_charges: number;
  slippage_round_trip: number;
  total_round_trip_cost: number;
  breakeven_move_per_share: number;
  breakeven_move_pct: number | null;
};

export type AiStatus = {
  configured: boolean;
  provider: string;
  model: string;
  web_search_enabled: boolean;
  gate_enabled: boolean;
  min_conviction: number;
  require_agreement: boolean;
  cache_ttl_sec: number;
  cached_symbols: string[];
  in_flight: string[];
  last_error: string | null;
};

export type MoverRow = {
  symbol: string;
  name?: string;
  open_price: number;
  last_price: number;
  pct_from_open: number;
  high_price: number;
  low_price: number;
  last_ts: number;
  last_time_ist: string;
  points: number;
  first_time_ist: string;
  baseline_is_session_open: boolean;
  /** Shares traded in the window (today so far); null when not recorded. */
  volume?: number | null;
};

export type MoversResponse = {
  day: string;
  as_of: string | null;
  source: string;
  session: string;
  symbols_tracked: number;
  requested_top: number;
  gainers_total: number;
  window_start_ist?: string;
  symbols_after_filter?: number;
  price_range?: { min: number; max: number } | null;
  pct_range?: { min: number; max: number } | null;
  window_end_ist?: string;
  empty_reason?: string | null;
  live_coverage?: { covered: boolean; in_session?: boolean; symbols?: number; first_ist?: string; last_ist?: string };
  losers_total: number;
  unchanged_total: number;
  origin: string;
  resolution_min: number | null;
  baseline_is_session_open: boolean;
  gainers: MoverRow[];
  losers: MoverRow[];
  recorder: { running: boolean; last_run_at: string | null };
};

export type FastMoverRow = {
  symbol: string;
  name?: string;
  pct_from_open: number;
  speed_pct_per_min: number;
  window_move_pct: number;
  last_price: number;
  last_ts: number;
  last_time_ist: string;
  direction: "UP" | "DOWN";
  origin: string;
  resolution_min: number;
  /** Shares traded today up to `last_ts`, and inside the speed window; null when not recorded. */
  volume?: number | null;
  window_volume?: number | null;
};

export type ScalpRow = {
  symbol: string;
  ltp: number | null;
  bars: number;
  change_pct: number | null;
  atr_pct: number | null;
  spread_pct: number | null;
  volume_ratio: number | null;
  value_cr: number | null;
  move_1m_pct: number | null;
  move_5m_pct: number | null;
  vwap: number | null;
  vwap_dist_pct: number | null;
  range_pct: number | null;
  bias: "LONG" | "SHORT" | "NONE";
  score: number;
  ready: boolean;
  reasons: string[];
  as_of: number | null;
};

export type ScalpAlerts = {
  enabled: boolean;
  min_score: number;
  cooldown_minutes: number;
  last_run: string | null;
  last_error: string | null;
  sent_today: string[];
};

export type ActiveStock = {
  symbol: string;
  ltp: number;
  change_pct: number | null;
  volume: number;
  value_cr: number;
  avg_price: number | null;
  vwap_dist_pct: number | null;
  rvol: number | null;
  buy_qty: number | null;
  sell_qty: number | null;
  buy_share: number | null;
  range_pct: number | null;
  bias: "LONG" | "SHORT" | "NONE";
  /** % per minute since the previous scan (signed); null on the first scan or after a long gap. */
  speed_pct_min?: number | null;
  /** Executed buy % of the shares traded over the last flow minutes (0-100, estimated; backend active_stocks.flow_read). */
  flow_buy?: number | null;
  /** The same since 09:15. */
  flow_day_buy?: number | null;
  /** "ticks", "candles" or "ticks + candles": how the split was read. */
  flow_src?: string | null;
  flow_from?: string | null;
  flow_to?: string | null;
};

/** A buyers' share worth showing: a one-sided order book (no buy or no sell orders waiting, exactly 0 or 1) is a
 * bad quote, not 0 % / 100 % (backend pressure_exit.usable_share). Older saved scans still hold such reads. */
export function usableShare(v: number | null | undefined): number | null {
  return v != null && Number.isFinite(v) && v > 0 && v < 1 ? v : null;
}

export type ActiveSort = "value" | "rvol" | "change" | "pressure" | "flow" | "speed" | "vwap";

/** One saved most-active scan (without its rows). */
export type ActiveHistoryRun = {
  id: number;
  day: string;
  as_of: string;
  total: number | null;
  failed: number | null;
  row_count: number;
  meta: { universe?: number; scanned?: number; missed?: ActiveMissed[] };
};

/** A stock a Most active pass could not read, and why (saved scans from 16 Nov 2026 on). */
export type ActiveMissed = { symbol: string; why: string };

/** The Most active trend test (backend active_study.py): which column's top stocks kept trending. */
export type ActiveStudyStats = {
  n: number;
  hour_n: number;
  hour_hit: number | null;
  hour_avg: number | null;
  close_n: number;
  close_hit: number | null;
  close_avg: number | null;
};
export type ActiveStudyParam = {
  key: string;
  label: string;
  help: string;
  top: ActiveStudyStats;
  bottom: ActiveStudyStats;
  edge_close: number | null;
  edge_hour: number | null;
  spread_close: number | null;
  spread_hour: number | null;
  verdict: "strong" | "some" | "weak" | "none" | "few";
};
export type ActiveStudy = {
  days: { day: string; scans: number; closed: boolean }[];
  times: string[];
  top: number;
  samples: number;
  tolerance_min: number;
  tables: { time: string; side: "BOTH" | "LONG" | "SHORT"; base: ActiveStudyStats; params: ActiveStudyParam[] }[];
  answer: string[];
};
export type ActiveHistoryResponse = {
  days: { day: string; runs: number }[];
  day: string | null;
  runs: ActiveHistoryRun[];
  keep_days: number;
};

export type ActiveStocksResponse = {
  as_of: string | null;
  universe: number;
  scanned: number;
  failed: number;
  /** The stocks the last pass could not read, with why. */
  missed?: ActiveMissed[];
  running: boolean;
  error: string | null;
  sort: ActiveSort;
  connected: boolean;
  market_open: boolean;
  rows: ActiveStock[];
  /** The server's auto scan (on / every N minutes), saved on the server. */
  auto?: ActiveAuto;
};

export type ActiveAuto = {
  on: boolean;
  every_min: number;
  every_choices: number[];
  /** Next automatic pass (IST, ISO); null while off, paused or the market is shut. */
  next_at: string | null;
  last_error: string | null;
  /** Executed buy % read in each pass: on, over the last N minutes (0 = since 09:15), for the busiest `flow_top`. */
  flow_on?: boolean;
  flow_minutes?: number;
  flow_top?: number;
  flow_choices?: number[];
};

export type ScalpMonitorResponse = {
  /** Scans are paused from the Scalp page: no rows are scored. */
  paused?: boolean;
  as_of: string;
  source: string;
  market_open: boolean;
  universe: number;
  ready: number;
  settings: { min_atr_pct: number; max_spread_pct: number; min_value_cr: number };
  rows: ScalpRow[];
  notes: string[];
  alerts: ScalpAlerts;
};

export type FastMoversResponse = {
  day: string;
  source: string;
  window_min: number;
  peak: boolean;
  until: string | null;
  min_speed_pct_per_min: number;
  min_move_pct: number;
  count: number;
  movers: FastMoverRow[];
};

export type RecorderStatus = {
  running: boolean;
  interval_sec: number;
  last_run_at: string | null;
  last_written: number;
  total_written: number;
  last_error: string | null;
  session: string;
  source: string;
  store: { points: number; symbols: number; first: string | null; last: string | null; last_time_ist: string | null };
};

export type PriceAtResponse = {
  found: boolean;
  symbol: string;
  name?: string;
  day: string;
  asked_for: string;
  recorded_at_ist?: string;
  price?: number;
  origin?: string;
  resolution_min?: number;
  fetched_now?: boolean;
  fetch_attempted?: boolean;
  open_price?: number | null;
  pct_from_open?: number | null;
  source: string;
  reason?: string;
  in_live_universe?: boolean;
  in_history_universe?: boolean;
  live_points?: number;
  live_first_ist?: string | null;
  live_last_ist?: string | null;
  history_bars?: number;
  history_first_ist?: string | null;
  history_last_ist?: string | null;
};

export type AlertScanResponse = {
  day: string;
  source: string;
  dry_run: boolean;
  candidates: number;
  alerted: number;
  already_alerted_today: number;
  results: { symbol: string; direction: string; message: string; delivery: any }[];
};

function stringifyParams(params: Record<string, string | number | boolean | undefined>): Record<string, string | undefined> {
  const out: Record<string, string | undefined> = {};
  for (const [k, v] of Object.entries(params)) out[k] = v === undefined ? undefined : String(v);
  return out;
}

/** On the deployed site the browser must call this host, not the build machine. */
/** One stock's news (app/services/stock_news.py): NSE announcements and Google News headlines. */
export interface StockNewsItem {
  kind: "news" | "announcement";
  title: string;
  detail?: string | null;
  url: string;
  source: string;
  /** ISO time in IST, or null when the source gave none. */
  at: string | null;
}

export interface StockNews {
  symbol: string;
  name: string | null;
  items: StockNewsItem[];
  /** A source that could not be read, with why ("nse", "google_news"). */
  errors: Record<string, string>;
  fetched_at?: string;
}

export function resolveApiBase(): string {
  if (typeof window !== "undefined") {
    const host = window.location.hostname;
    if (host && host !== "localhost" && host !== "127.0.0.1") return window.location.origin;
  }
  return (process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000").replace(/\/$/, "");
}

export function resolveWsUrl(): string {
  return resolveApiBase().replace(/^http/, "ws") + "/ws/live";
}

/** Drops empty values so an untouched filter never narrows the query. */
function queryString(params: Record<string, string | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, value);
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

const REQUEST_MS = 12000;

/** US practice desk (desk `/api/us/*`): the SMA cross on US stocks, New York time, practice fills only. */
export type UsConfig = {
  symbols: string[];
  candle_minutes: number;
  sma_fast: number;
  sma_slow: number;
  atr_period: number;
  stop_on: boolean;
  atr_mult: number;
  allow_short: boolean;
  dollars_per_trade: number;
  max_trades_per_day: number;
  daily_loss_limit: number;
  entry_start: string;
  entry_cutoff: string;
  square_off: string;
  groww_check_symbol: string;
  running: boolean;
};
export type UsTrade = {
  id: number;
  symbol: string;
  direction: "LONG" | "SHORT";
  qty: number;
  entry_price: number;
  stop_price: number | null;
  entry_reason: string;
  feed: "alpaca" | "simulated";
  status: "OPEN" | "CLOSED";
  exit_price: number | null;
  exit_reason: string | null;
  pnl: number | null;
  charges: number | null;
  trade_day: string;
  opened_at: string | null;
  closed_at: string | null;
  last?: number | null;
  open_pnl?: number | null;
};
export type UsMarket = {
  open: boolean;
  et: string;
  ist: string;
  trading_day: boolean;
  close_et: string;
  close_ist: string;
  next_open_et: string;
  next_open_ist: string;
  dst: boolean;
};
export type UsGrowwCheck = { symbol: string; checked_at: string | null; ok: boolean; note: string | null; session: boolean };
export type UsState = {
  config: UsConfig;
  feed: "alpaca" | "simulated";
  key_source: "saved" | "env" | null;
  market: UsMarket;
  running: boolean;
  error: string | null;
  last_pass: string | null;
  prices: Record<string, number | null>;
  positions: UsTrade[];
  trades: UsTrade[];
  kpis: { day: string; closed_pnl: number; open_pnl: number; charges: number; trades: number; wins: number; losses: number };
  events: { at: string; level: string; text: string }[];
  groww: UsGrowwCheck;
};
export type UsChart = {
  symbol: string;
  candle_minutes: number;
  feed: string;
  candles: { time: number; open: number; high: number; low: number; close: number; fast: number | null; slow: number | null }[];
  markers: { time: number; kind: "entry" | "exit"; side: "LONG" | "SHORT"; price: number | null; reason?: string | null; pnl?: number | null }[];
};
export type UsGrowwResult = {
  symbol: string;
  ok: boolean;
  note: string;
  tries: { call: string; ok: boolean; price: number | null; note: string | null }[];
};

/** MCX practice desk (desk `/api/mcx/*`): auto-trades MCX commodity futures with practice money. No order path. */
export type McxConfig = {
  symbols: string[];
  feed_pref: "AUTO" | "SIMULATED";
  sim_any_hour: boolean;
  candle_minutes: number;
  entry_rule: "MA_CROSS" | "SUPERTREND" | "BREAKOUT";
  ma_type: "EMA" | "SMA";
  ma_fast: number;
  ma_slow: number;
  breakout_candles: number;
  st_period: number;
  st_mult: number;
  late_entry_candles: number;
  use_trend: boolean;
  trend_ma: number;
  use_adx: boolean;
  adx_min: number;
  use_vwap: boolean;
  use_st: boolean;
  use_htf: boolean;
  htf_minutes: number;
  htf_ma: number;
  use_news_guard: boolean;
  news_guard_min: number;
  news_times: string;
  allow_short: boolean;
  atr_period: number;
  atr_mult: number;
  target_r: number;
  breakeven_r: number;
  trail_start_r: number;
  trail_atr: number;
  exit_on_opposite: boolean;
  reverse_on_signal: boolean;
  size_mode: "RISK" | "FIXED";
  risk_per_trade: number;
  fixed_lots: number;
  max_lots: number;
  capital: number;
  max_margin_pct: number;
  max_positions: number;
  max_trades_per_day: number;
  max_trades_per_symbol: number;
  daily_loss_limit: number;
  daily_profit_target: number;
  loss_streak_max: number;
  loss_streak_pause_min: number;
  entry_start: string;
  entry_stop_before_min: number;
  square_off_before_min: number;
  roll_days: number;
  running: boolean;
};
export type McxCheck = { key: string; label: string; ok: boolean; text: string };
export type McxRead = {
  symbol: string;
  candle_minutes: number;
  at: string | null;
  bias: "LONG" | "SHORT" | null;
  signal: "BUY" | "SELL" | null;
  state: string | null;
  trigger: string | null;
  checks: McxCheck[];
  verdict: string;
  idle: string | null;
  pending: { side: "LONG" | "SHORT"; left: number; ts: number } | null;
  atr: number | null;
  close: number | null;
};
export type McxContract = {
  symbol: string;
  trading_symbol: string | null;
  expiry: string | null;
  days_left: number | null;
  multiplier: number;
  tick: number;
  next_symbol: string | null;
  next_expiry: string | null;
  roll_on: string | null;
  from_list: boolean;
  note: string | null;
};
export type McxTrade = {
  id: number;
  symbol: string;
  contract: string | null;
  expiry: string | null;
  multiplier: number;
  lots: number;
  direction: "LONG" | "SHORT";
  entry_price: number;
  stop_price: number | null;
  initial_stop: number | null;
  target_price: number | null;
  risk: number | null;
  atr: number | null;
  best_price: number | null;
  stop_stage: "INITIAL" | "BREAKEVEN" | "TRAIL";
  stop_log: string | null;
  margin: number | null;
  entry_reason: string;
  entry_note: { why?: string; trigger?: string | null; checks?: McxCheck[]; lots?: string | null; late?: boolean } | null;
  feed: "groww" | "simulated";
  status: "OPEN" | "CLOSED";
  exit_price: number | null;
  exit_reason: string | null;
  pnl: number | null;
  charges: number | null;
  net: number | null;
  r_multiple: number | null;
  trade_day: string;
  opened_at: string | null;
  closed_at: string | null;
  last?: number | null;
  open_pnl?: number | null;
  r_now?: number | null;
};
export type McxCommodity = {
  symbol: string;
  name: string;
  group: "BULLION" | "ENERGY" | "BASE";
  unit: string;
  lot_text: string;
  armed: boolean;
  contract: McxContract;
  price: number | null;
  tick: number;
  multiplier: number;
  margin_pct: number;
  lot_value: number | null;
  margin_lot: number | null;
  bar_age_sec: number | null;
  stale: boolean;
  read: McxRead | null;
  position: McxTrade | null;
  trades_today: number;
  /** Today's news pauses not over yet (IST); `now` = entries are paused at this moment. */
  news: { at: string; from: string; until: string; label: string; now: boolean }[];
};
export type McxMarket = {
  open: boolean;
  ist: string;
  ny: string;
  trading_day: boolean;
  open_ist: string;
  close_ist: string;
  entries_from_ist: string;
  entries_until_ist: string;
  square_off_ist: string;
  us_daylight: boolean;
  next_open_ist: string;
  minutes_to_close: number | null;
};
export type McxState = {
  config: McxConfig;
  running: boolean;
  feed: "groww" | "simulated";
  feed_note: string | null;
  session_rules: boolean;
  market: McxMarket;
  halted: { day: string; reason: string } | null;
  paused_until: string | null;
  error: string | null;
  wait_note: string | null;
  last_pass: string | null;
  commodities: McxCommodity[];
  positions: McxTrade[];
  trades: McxTrade[];
  kpis: {
    day: string;
    closed_gross: number;
    charges: number;
    closed_net: number;
    open_pnl: number;
    day_net: number;
    trades: number;
    wins: number;
    losses: number;
    win_rate: number | null;
    avg_r: number | null;
    margin_used: number;
    margin_limit: number;
    capital: number;
  };
  supported: { symbol: string; name: string; group: string; lot_text: string }[];
  events: { at: string; level: string; text: string }[];
};
export type McxChart = {
  symbol: string;
  contract: string | null;
  candle_minutes: number;
  feed: string;
  candles: {
    time: number;
    open: number;
    high: number;
    low: number;
    close: number;
    fast: number | null;
    slow: number | null;
    trend: number | null;
    vwap: number | null;
    st: number | null;
    st_dir: number | null;
  }[];
  markers: { time: number; kind: "entry" | "exit"; side: "LONG" | "SHORT"; price: number | null; lots?: number; reason?: string | null; pnl?: number | null }[];
  levels: { side: "LONG" | "SHORT"; entry: number; stop: number | null; target: number | null } | null;
};
export type McxBtRow = { trades: number; wins: number; win_rate: number; net: number; avg_r: number | null };
export type McxBacktest = {
  feed: "groww" | "simulated";
  days: string[];
  notes: string[];
  rule: string;
  ran_at: string;
  candle_minutes: number;
  symbols: string[];
  totals: {
    trades: number;
    signals: number;
    wins: number;
    losses: number;
    win_rate: number | null;
    gross: number;
    charges: number;
    net: number;
    profit_factor: number | null;
    avg_r: number | null;
    avg_win: number | null;
    avg_loss: number | null;
    best: number | null;
    worst: number | null;
    max_drawdown: number;
    days_traded: number;
    green_days: number;
    red_days: number;
  };
  by_day: (McxBtRow & { day: string })[];
  by_symbol: (McxBtRow & { symbol: string })[];
  by_reason: (McxBtRow & { reason: string })[];
  refused: { checks: Record<string, number>; guards: Record<string, number> };
  equity: { time: number; net: number }[];
  trades: {
    symbol: string;
    direction: "LONG" | "SHORT";
    lots: number;
    entry_price: number;
    exit_price: number;
    entry_at: number;
    exit_at: number;
    reason: string;
    entry_reason: string;
    pnl: number;
    charges: number;
    net: number;
    r: number | null;
    day: string;
  }[];
};

/** Options page (desk `/api/options/*`): Groww's option chain and a practice book. */
export type OptionLeg = {
  symbol: string;
  ltp: number | null;
  oi: number | null;
  volume: number | null;
  iv: number | null;
  delta: number | null;
  gamma: number | null;
  theta: number | null;
  vega: number | null;
};
export type OptionChainRow = { strike: number; ce: OptionLeg | null; pe: OptionLeg | null };
export type OptionChain = {
  underlying: string;
  expiry: string;
  source: "groww" | "simulated";
  spot: number | null;
  rows: OptionChainRow[];
  summary: {
    atm: number | null;
    pcr: number | null;
    ce_oi: number;
    pe_oi: number;
    max_pain: number | null;
    resistance: number | null;
    support: number | null;
    atm_iv: number | null;
    straddle: number | null;
  };
  error: string | null;
  note: string | null;
  days_to_expiry?: number;
  fetched_at: string;
};
export type OptionExpiries = {
  underlying: string;
  source: "groww" | "simulated";
  expiries: { date: string; lot_size: number | null }[];
  error: string | null;
};
export type OptionTrade = {
  id: number;
  underlying: string;
  expiry: string;
  strike: number;
  option_type: "CE" | "PE";
  symbol: string;
  side: "BUY" | "SELL";
  lots: number;
  lot_size: number;
  quantity: number;
  entry_price: number;
  entry_spot: number | null;
  feed: "groww" | "simulated";
  status: "OPEN" | "CLOSED";
  exit_price: number | null;
  exit_reason: string | null;
  pnl: number | null;
  charges: number | null;
  opened_at: string | null;
  closed_at: string | null;
  ltp?: number | null;
};
export type OptionBook = {
  positions: OptionTrade[];
  closed: OptionTrade[];
  totals: {
    open_pnl: number;
    open_unpriced: number;
    closed_today_pnl: number;
    closed_today_charges: number;
    closed_today: number;
  };
};
export type OptionOrder = {
  underlying: string;
  expiry: string;
  strike: number;
  option_type: "CE" | "PE";
  side: "BUY" | "SELL";
  lots: number;
};

/** News impact (desk `/api/news-impact/*`): headlines scored, overall view, what to do. Information only. */
export type NewsSentiment = "POSITIVE" | "NEGATIVE" | "NEUTRAL" | "MIXED";
export type NewsImpact = "LOW" | "MEDIUM" | "HIGH";
export type NewsAction = { code: string; label: string; why: string };
/** What the news says to do in every case: a new entry while flat, and an open long or short. */
export type NewsPlan = { flat: NewsAction; long: NewsAction; short: NewsAction };
export type ScoredNewsItem = StockNewsItem & {
  score: number;
  sentiment: "POSITIVE" | "NEGATIVE" | "NEUTRAL";
  impact: NewsImpact;
  critical: boolean;
  why: string;
  by: "ai" | "rules";
  /** False once past its validity: 15:30 IST on the next trading day after it came out (`valid_until`). */
  valid?: boolean;
  valid_until?: string | null;
  /** An old results story re-posted later: the company filed its results with NSE at `filed_at`. Not counted. */
  stale?: boolean;
  filed_at?: string | null;
  /** A results story's minutes after the company's NSE results filing (`filed_at`): how late it came. */
  late_min?: number | null;
};
export type NewsOverall = {
  score: number;
  sentiment: NewsSentiment;
  impact: NewsImpact;
  critical: boolean;
  counted: number;
  summary?: string;
};
export type NewsAnalysis = {
  symbol: string;
  name: string | null;
  items: ScoredNewsItem[];
  overall: NewsOverall;
  action: NewsAction;
  plan?: NewsPlan;
  side: "LONG" | "SHORT" | null;
  /** A past day's news (YYYY-MM-DD), read as of that day's close (`as_of`); null = today's live news. */
  day?: string | null;
  as_of?: string;
  method: "ai" | "rules";
  ai_error: string | null;
  errors: Record<string, string>;
  fetched_at: string | null;
  disclaimer: string;
};
export type NewsDayRow = {
  symbol: string;
  name?: string | null;
  armed: string[];
  overall?: NewsOverall;
  plan?: NewsPlan;
  /** When to act while flat: buy now / later / don't, and the same for a short (news_impact.timing). */
  timing?: NewsTiming | null;
  count?: number;
  items?: (Pick<ScoredNewsItem, "title" | "source" | "at" | "url" | "sentiment" | "impact" | "critical" | "why" | "stale" | "filed_at" | "late_min">)[];
  method?: "ai" | "rules";
  errors?: Record<string, string>;
  error?: string;
};
export type NewsTimingCall = { code: string; label: string; why: string };
export type NewsTiming = { buy: NewsTimingCall; short: NewsTimingCall; fresh_hours: number | null };
export type NewsCheckRow = {
  symbol: string;
  /** The trading day the headline was measured on (YYYY-MM-DD). */
  day?: string;
  /** A results write-up measured from its NSE filing (`at`): when the story itself appeared, and how late. */
  story_at?: string | null;
  late_min?: number | null;
  title: string;
  url?: string | null;
  source?: string | null;
  at: string | null;
  sentiment: string;
  impact: string;
  critical?: boolean;
  from: "alert" | "news";
  verdict: "WITH" | "AGAINST" | "FADED" | "NO_EFFECT" | "NEUTRAL" | "AFTER_CLOSE" | "PENDING" | "NO_DATA";
  timing?: "BEFORE_OPEN" | "IN_SESSION";
  base?: number;
  last?: number;
  gap_pct?: number | null;
  move_15m?: number | null;
  move_30m?: number | null;
  move_60m?: number | null;
  move_close?: number;
  best_up?: number;
  worst_down?: number;
  signed_close?: number;
  best_with?: number;
  worst_against?: number;
  peak_after_min?: number;
  range_pct?: number;
  so_far?: boolean;
  error?: string;
};
export type NewsCheckGroup = {
  group: string;
  sentiment: string | null;
  impact: string | null;
  headlines: number;
  with: number;
  against: number;
  faded: number;
  no_effect: number;
  hit_rate: number | null;
  avg_signed_30m: number | null;
  avg_signed_close: number | null;
  avg_best: number | null;
  avg_worst: number | null;
  avg_peak_min: number | null;
};
export type NewsCheck = {
  day: string;
  /** Last day of the range (the same as `day` for one day). */
  end?: string;
  days?: number;
  as_of: string;
  so_far: boolean;
  min_move: number;
  rows: NewsCheckRow[];
  summary: NewsCheckGroup[];
  stocks: number;
  skipped_stocks: string[];
  disclaimer: string;
};
/** One results board meeting from NSE's event calendar, joined with the real filing (desk `results_calendar.py`). */
export type ResultsRow = {
  symbol: string;
  company: string | null;
  meeting_date: string;
  purpose: string;
  desc: string | null;
  status: "UPCOMING" | "TODAY" | "FILED" | "NOT_SEEN";
  filed_at?: string;
  /** Whether the market could trade it that day: filed before 09:15, in market hours, or after 15:30 / a weekend. */
  session?: "BEFORE_OPEN" | "IN_MARKET" | "AFTER_CLOSE";
  /** The first session whose prices can carry the results. */
  trades_on?: string;
  filing_title?: string | null;
  filing_url?: string | null;
  filings?: number;
  /** A results filing with no board meeting in the range. */
  from_filing?: boolean;
  /** Armed or held on a bot. */
  armed?: boolean;
};
export type ResultsCalendar = {
  from: string;
  to: string;
  scope: "fno" | "all" | "mine";
  rows: ResultsRow[];
  errors: Record<string, string>;
  fetched_at: string;
  disclaimer: string;
};
/** One stock of the after-close orders scan (desk `close_orders.py`). */
export type CloseOrderRow = {
  symbol: string;
  ltp: number | null;
  prev_close: number | null;
  volume: number | null;
  day_volume?: number | null;
  buy_qty: number | null;
  sell_qty: number | null;
  buy_orders_top5: number | null;
  sell_orders_top5: number | null;
  buy_sell_ratio: number | null;
  buy_vs_volume_pct: number | null;
  move_to_1430_pct?: number | null;
  last_hour_pct?: number | null;
  day_move_pct?: number | null;
  close_in_range?: number | null;
  end_rush?: number | null;
  end_volume_share_pct?: number | null;
  delivery_pct?: number | null;
  delivery_usual_pct?: number | null;
  fno: boolean;
  oi_change_pct: number | null;
  short_qty?: number;
  short_pct?: number | null;
  demand_points: number;
  cover_points: number;
  verdict: "DEMAND" | "SHORT_COVER" | "MIXED" | "QUIET";
  demand_why: string[];
  cover_why: string[];
  missing: string[];
  unusual_buy: boolean;
};
export type CloseOrders = {
  running: boolean;
  done: number;
  total: number;
  error: string | null;
  as_of: string | null;
  day: string | null;
  notes: string[];
  rows: CloseOrderRow[];
};
export type CloseOrderRun = { id: number; day: string; as_of: string; row_count?: number };
export type NewsDayReport = { day: string; window: { from: string; to: string }; stocks: NewsDayRow[]; disclaimer: string };
export type NewsHolding = { bot: number; name: string; mode: string; side: "LONG" | "SHORT"; qty: number };
export type NewsAlertRow = {
  id: number;
  /** "fno": from the all-F&O NSE filings pass (a stock not armed or held). */
  scope?: string | null;
  symbol: string;
  sentiment: NewsSentiment;
  impact: NewsImpact;
  critical: boolean;
  action: string;
  action_label: string | null;
  action_why: string | null;
  title: string;
  popup: boolean;
  created_at: string | null;
  text?: string | null;
  items?: { title: string; url: string; source: string; at: string | null; sentiment: string; impact: string; why: string }[] | null;
  method?: string | null;
  held?: NewsHolding[] | null;
  armed?: string[] | null;
  /** News watch lists the stock is on. */
  lists?: string[] | null;
  /** The stock's last price when the alert was made. */
  price?: number | null;
  /** The headline counts until then (the next trading day's close). */
  valid_until?: string | null;
};
export type NewsWatchSettings = {
  enabled: boolean;
  every_min: number;
  min_impact: NewsImpact;
  use_ai: boolean;
  popup: boolean;
  telegram: boolean;
  call_critical: boolean;
  /** Every F&O stock's NSE filings too (one market-wide request a pass); pop-up for HIGH / critical ones. */
  all_fno: boolean;
  /** Also Telegram those F&O-wide alerts (never a call). */
  fno_telegram: boolean;
  extra_symbols: string[];
  ai_key?: boolean;
  status?: {
    last_run: string | null;
    last_error: string | null;
    watched: number;
    alerts_sent: number;
    fno_last_run?: string | null;
    fno_error?: string | null;
    fno_items?: number;
  };
};
/** One NSE filing of an F&O stock from the watcher's market-wide pass (`GET /api/news-impact/feed`). */
export type NewsFeedItem = {
  symbol: string;
  title: string;
  detail?: string | null;
  url: string;
  at: string | null;
  sentiment: string;
  impact: NewsImpact;
  critical?: boolean;
  watched?: boolean;
  valid?: boolean;
  valid_until?: string | null;
  price?: number | null;
};
/** A named list of stocks whose news is watched (desk `news_lists.py`). */
export type NewsWatchList = { id: number; name: string; symbols: string[] };
export type NewsWatchStock = {
  symbol: string;
  armed: string[];
  held: NewsHolding[];
  lists?: string[];
  latest: {
    overall: NewsOverall;
    action: NewsAction;
    method: string;
    at: string;
    top: string | null;
    count?: number;
    errors?: Record<string, string>;
  } | null;
};

async function request<T>(path: string, options?: RequestInit, timeoutMs = REQUEST_MS): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const parent = options?.signal;
  if (parent) {
    if (parent.aborted) controller.abort();
    else parent.addEventListener("abort", () => controller.abort(), { once: true });
  }
  try {
    const res = await fetch(`${resolveApiBase()}${path}`, {
      ...options,
      signal: controller.signal,
      headers: { "Content-Type": "application/json", ...(options?.headers ?? {}) },
    });
    if (!res.ok) {
      onSignedOut(res.status);
      const body = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(body.detail ?? `Request failed: ${res.status}`);
    }
    return res.json();
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new Error("The server did not answer. This is not an empty account.");
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}


/** Citation back into an uploaded course document. */
export type CourseSource = {
  documentFilename: string;
  page: number | null;
  section: string | null;
  snippet: string;
};

export type CourseAnalysis = {
  setup: string;
  bias: "bullish" | "bearish" | "neutral" | "unclear";
  market_summary: string;
  entry: {
    guidance: string;
    conditions_met: string[];
    conditions_not_met: string[];
    trigger_level: number | null;
  };
  exit: {
    guidance: string;
    stop_loss_level: number | null;
    target_levels: number[];
    trail_rule: string | null;
  };
  risk: { position_sizing_note: string; risk_reward: string | null; invalidation: string };
  teaching_notes: string[];
  cautions: string[];
  confidence: "low" | "medium" | "high";
  grounded: boolean;
};

/** What OUR pattern engine found — the RAG is told this, it does not re-detect. */
export type EnginePattern = {
  name: string;
  label: string;
  bias: string;
  trend: string;
  note: string;
  close: number;
};

export type CourseExplanation = {
  symbol: string;
  analysis: CourseAnalysis;
  sources: CourseSource[];
  disclaimer: string;
  engine_pattern: EnginePattern | null;
  engine_description: string;
};

export type CourseStatus = {
  configured: boolean;
  reachable: boolean;
  documents_ready: number;
  model: string | null;
  error: string | null;
};

/** The automatic morning Groww login (backend app/services/auto_login.py). Times are IST ISO strings. */
export type AutoLoginView = {
  on: boolean;
  at: string;
  done_today: boolean;
  last_ok: string | null;
  last_ok_source: string | null;
  last_try: string | null;
  last_error: string | null;
  fails: number;
  next_at: string | null;
  running: boolean;
  /** The Scalp scans' own key (broker "groww_scan"), logged in on the same morning run. */
  scan_keys?: boolean;
  scan_done_today?: boolean;
  scan_last_ok?: string | null;
  scan_last_error?: string | null;
  scan_next_at?: string | null;
};

export const api = {
  /** When each feature went live on this server (backend app/services/deploy_log.py): id → IST "YYYY-MM-DD HH:MM". */
  whatsNewDeployed: () =>
    request<{ features: Record<string, string>; tracked_from: string | null }>("/api/whats-new/deployed"),
  health: () => request<{ status: string; mode: string }>("/api/health"),

  getMode: () => request<{ mode: string; kill_switch_active: boolean }>("/api/orders/mode"),
  setMode: (mode: "paper" | "live") =>
    request("/api/orders/mode", { method: "POST", body: JSON.stringify({ mode }) }),

  getPositions: () => request<any[]>("/api/orders/positions"),
  placeOrder: (body: {
    symbol: string;
    side: "BUY" | "SELL";
    entry_price: number;
    stop_loss: number;
    target: number;
  }) => request("/api/orders/place", { method: "POST", body: JSON.stringify(body) }),
  closePosition: (symbol: string) => request(`/api/orders/close/${symbol}`, { method: "POST" }),

  killSwitch: () => request("/api/orders/kill-switch", { method: "POST" }),
  resetKillSwitch: () => request("/api/orders/kill-switch/reset", { method: "POST" }),

  getRiskConfig: () => request<any>("/api/orders/risk-config"),
  setRiskConfig: (body: any) =>
    request("/api/orders/risk-config", { method: "POST", body: JSON.stringify(body) }),
  loadVirtualMoney: (amount: number) =>
    request<{ ok: boolean; loaded: number; account_capital: number }>("/api/orders/capital/load", {
      method: "POST",
      body: JSON.stringify({ amount }),
    }),

  getSummary: (feed?: string) =>
    request<{
      total_pnl: number;
      trades_closed: number;
      win_rate_pct: number;
      profit_factor: number;
      max_drawdown: number;
      by_feed?: Record<string, { pnl: number; trades: number; win_rate_pct: number; profit_factor: number }>;
    }>(`/api/orders/summary${queryString({ feed })}`),
  getHistory: () => request<any[]>("/api/orders/history"),
  getAccount: (feed?: string) =>
    request<AccountSummary>(`/api/orders/account${queryString({ feed })}`),

  getBotStatus: () => request<BotStatus>("/api/bot/status"),
  startBot: () => request<BotStatus>("/api/bot/start", { method: "POST" }),
  stopBot: () => request<BotStatus>("/api/bot/stop", { method: "POST" }),
  setBotConfig: (body: Partial<BotConfig>) =>
    request<BotStatus>("/api/bot/config", { method: "POST", body: JSON.stringify(body) }),

  getFeedStatus: () => request<FeedStatus>("/api/marketdata/status"),
  setFeedSource: (source: "simulated" | "live", poll_interval_sec = 2.0) =>
    request<FeedStatus>("/api/marketdata/source", {
      method: "POST",
      body: JSON.stringify({ source, poll_interval_sec }),
    }),
  probeSdk: () => request<any>("/api/marketdata/probe"),
  diagnoseMarketData: () =>
    request<{
      verdict: string;
      detail: string;
      checks: { name: string; kind: string; ok: boolean; forbidden?: boolean; error: string | null }[];
    }>("/api/marketdata/diagnose"),

  getScanner: () => request<{ universe_size: number; qualifying: any[] }>("/api/scanner/opening-range"),

  saveCredentials: (body: { broker: string; api_key: string; api_secret: string; totp_secret: string; key_type?: "totp" | "approval" }) =>
    request("/api/auth/credentials", { method: "POST", body: JSON.stringify(body) }),
  getCredentialStatus: (broker: string) => request<any>(`/api/auth/credentials/${broker}`),
  login: (broker: string) => request<any>(`/api/auth/login/${broker}`, { method: "POST" }),
  testTotp: (broker: string) => request<any>(`/api/auth/test-totp/${broker}`, { method: "POST" }),
  autoLogin: () => request<AutoLoginView>("/api/auth/auto-login"),
  saveAutoLogin: (body: { on?: boolean; at?: string }) =>
    request<AutoLoginView>("/api/auth/auto-login", { method: "PUT", body: JSON.stringify(body) }),
  autoLoginNow: () => request<AutoLoginView>("/api/auth/auto-login/now", { method: "POST" }),

  getReport: (filters: ReportFilters = {}) => request<FullReport>(`/api/reports/full${queryString(filters)}`),
  getReportOptions: () =>
    request<{
      symbols: string[];
      sources: string[];
      strategies: string[];
      exit_reasons: string[];
      date_min: string | null;
      date_max: string | null;
    }>("/api/reports/options"),
  getTransaction: (id: number) =>
    request<{ transaction: Transaction; ai_analyses: any[] }>(`/api/reports/transaction/${id}`),
  // Not a JSON endpoint — the browser downloads it, so hand back a URL.
  reportCsvUrl: (filters: ReportFilters = {}) => `${resolveApiBase()}/api/reports/export.csv${queryString(filters)}`,

  getAiStatus: () => request<AiStatus>("/api/ai/status"),
  saveAiKey: (api_key: string) => request("/api/ai/key", { method: "POST", body: JSON.stringify({ api_key }) }),
  deleteAiKey: () => request("/api/ai/key", { method: "DELETE" }),
  testAiKey: (model?: string) =>
    request<{ ok: boolean; model: string; model_available: boolean; detail: string }>("/api/ai/test", {
      method: "POST",
      body: JSON.stringify({ model }),
    }),
  setAiConfig: (body: Partial<Omit<AiStatus, "configured" | "provider" | "cached_symbols" | "in_flight" | "last_error">>) =>
    request("/api/ai/config", { method: "POST", body: JSON.stringify(body) }),
  analyzeSymbol: (symbol: string, force = false) =>
    request<{ cached: boolean; view: ExpertView }>("/api/ai/analyze", {
      method: "POST",
      body: JSON.stringify({ symbol, force }),
    }),
  getCachedView: (symbol: string) => request<{ view: ExpertView | null }>(`/api/ai/view/${symbol}`),
  // --- Manual trading desk (its own virtual wallet, separate from the bot) ---
  // --- Charting ---
  // --- Automated scanner & alert engine ---
  scanConfig: () => request<{ config: ScanConfig; options: ScanOptions }>("/api/scan/config"),
  setScanConfig: (body: Partial<ScanConfig>) =>
    request<{ config: ScanConfig }>("/api/scan/config", { method: "POST", body: JSON.stringify(body) }),
  moversRecorder: () => request<RecorderStatus>("/api/movers/recorder"),
  moversRecorderStart: () => request<RecorderStatus>("/api/movers/recorder/start", { method: "POST" }),
  moversRecorderStop: () => request<RecorderStatus>("/api/movers/recorder/stop", { method: "POST" }),
  moversFlush: () => request<any>("/api/movers/recorder/flush", { method: "POST" }),
  movers: (
    params: {
      day?: string; at?: string; since?: string; top?: number;
      min_price?: number; max_price?: number; min_pct?: number; max_pct?: number;
    } = {},
  ) =>
    request<MoversResponse>(`/api/movers${queryString(stringifyParams(params))}`),
  moversMorning: (params: { day?: string; top?: number } = {}) =>
    request<MoversResponse>(`/api/movers/morning${queryString(stringifyParams(params))}`),
  moversFast: (params: { day?: string; window_min?: number; min_speed?: number; min_move?: number; peak?: boolean; until?: string } = {}) =>
    request<FastMoversResponse>(`/api/movers/fast${queryString(stringifyParams(params))}`),
  scalpMonitor: (params: { min_atr_pct?: number; max_spread_pct?: number; min_value_cr?: number; only_ready?: boolean; top?: number } = {}) =>
    request<ScalpMonitorResponse>(`/api/scalp/monitor${queryString(stringifyParams(params))}`),
  scalpAlerts: (body: { enabled: boolean; min_score: number; cooldown_minutes: number }) =>
    request<ScalpAlerts>("/api/scalp/alerts", { method: "POST", body: JSON.stringify(body) }),
  scalpActive: (params: { sort?: ActiveSort; top?: number; bias?: "LONG" | "SHORT"; min_value_cr?: number } = {}) =>
    request<ActiveStocksResponse>(`/api/scalp/active${queryString(stringifyParams(params))}`),
  scalpActiveHistory: (day?: string) =>
    request<ActiveHistoryResponse>(`/api/scalp/active/history${day ? `?day=${day}` : ""}`),
  scalpActiveHistoryRun: (id: number) =>
    request<ActiveHistoryRun & { rows: ActiveStock[] }>(`/api/scalp/active/history/${id}`),
  /** Which Most active column finds the trend, from the saved scans (read-only). */
  scalpActiveStudy: (params: { days: number; times: string[]; top: number }) =>
    request<ActiveStudy>(
      `/api/scalp/active/study?days=${params.days}&times=${encodeURIComponent(params.times.join(","))}&top=${params.top}`,
      undefined,
      60000
    ),
  /** Buyers / sellers test on the saved Most active scans (pressure_study.py; read-only). */
  scalpPressureTest: (params: { days: number; pct: number; gap_min: number }) =>
    request<PressureTest>(`/api/scalp/active/pressure-test?days=${params.days}&pct=${params.pct}&gap_min=${params.gap_min}`, undefined, 90000),
  /** Stocks that reached a buyers / sellers share on a day, and whether the price then moved (pressure_study.reached). */
  scalpPressureDay: (params: { days: number; pct: number; move_pct: number; day?: string }) =>
    request<PressureDay>(
      `/api/scalp/active/pressure-day?days=${params.days}&pct=${params.pct}&move_pct=${params.move_pct}${params.day ? `&day=${params.day}` : ""}`,
      undefined,
      90000
    ),
  /** One-sided stocks now, from the Most active scan's last pass (one_sided.py; read-only). */
  oneSided: (params: { heavy: number; near: number }) =>
    request<OneSidedLive>(`/api/scalp/one-sided?heavy=${params.heavy}&near=${params.near}`),
  /** Stocks whose price has gone one way so far today (one_way.py; read-only, today's saved scans). */
  oneWay: (params: { move: number; back: number }) =>
    request<OneWayLive>(`/api/scalp/one-way?min_move=${params.move}&max_back=${params.back}`),
  /** Stocks whose price went one way all day on past days, and the next day (read-only). */
  oneWayPast: (params: { days: number; move: number; back: number; day?: string }) =>
    request<OneWayPast>(
      `/api/scalp/one-way/past?days=${params.days}&min_move=${params.move}&max_back=${params.back}${params.day ? `&day=${params.day}` : ""}`,
    ),
  /** Stocks that went one-sided in the saved Most active scans, and what the price did after (read-only). */
  oneSidedPast: (params: { days: number; heavy: number; near: number; day?: string }) =>
    request<OneSidedPast>(
      `/api/scalp/one-sided/past?days=${params.days}&heavy=${params.heavy}&near=${params.near}${params.day ? `&day=${params.day}` : ""}`,
      undefined,
      90000
    ),
  scalpActiveScan: () => request<{ started: boolean }>("/api/scalp/active/scan", { method: "POST" }),
  /** Stop the Most active pass that is running; the last finished scan stays. */
  scalpActiveStop: () => request<{ stopped: boolean }>("/api/scalp/active/stop", { method: "POST" }),
  /** The most-active auto scan: on / off and every N minutes (saved on the server). */
  scalpActiveAuto: (body: { on?: boolean; every_min?: number; flow_on?: boolean; flow_minutes?: number; flow_top?: number }) =>
    request<ActiveAuto>("/api/scalp/active/auto", { method: "PUT", body: JSON.stringify(body) }),
  /** Pause / resume the desk's Scalp work (monitor scoring + history fill, alerts, most-active scan). */
  scalpPause: (paused: boolean) =>
    request<{ paused: boolean }>("/api/scalp/pause", { method: "POST", body: JSON.stringify({ paused }) }),
  scalpPauseStatus: () => request<{ paused: boolean }>("/api/scalp/pause"),
  /** The F&O stock names (for scans on the SMA terminal). `error` says why the list is empty. */
  /** The stocks to scan: F&O (default) and / or NSE index lists, joined (`lists` e.g. ["nifty50", "nifty100"]). */
  /** Delivery % per stock from NSE's end-of-day file (the latest published session) and its average before. */
  scalpDelivery: (symbols: string[], days = 5) =>
    request<DeliveryReport>(`/api/scalp/delivery?days=${days}&symbols=${encodeURIComponent(symbols.join(","))}`),
  scalpUniverse: (lists: string[] = ["fno"]) =>
    request<{ symbols: string[]; error: string | null; counts?: Record<string, number>; errors?: Record<string, string> }>(
      `/api/scalp/universe?lists=${encodeURIComponent(lists.join(","))}`
    ),
  /** Which server this is: the trading desk, or the scan-only scanner server. */
  serverRole: () => request<ServerRole>("/api/role"),
  /** Scanner server only: one stock's settings on a desk bot (bot 1-4 or "research"), through the link. */
  deskStock: (target: number | "research", symbol: string, server: LinkServer = "desk") =>
    request<StockConfig>(
      `/api/link/desk-stock/${target}/${encodeURIComponent(symbol)}${linkQuery(server, true)}`,
      undefined,
      linkMs(server)
    ),
  /** Scanner server only: save quantity / trailing stop for a stock on a desk bot. LIVE needs confirmLive. */
  deskSaveStock: (
    target: number | "research",
    symbol: string,
    body: Record<string, unknown>,
    confirmLive: boolean,
    server: LinkServer = "desk"
  ) =>
    request<unknown>(
      `/api/link/desk-stock/${target}/${encodeURIComponent(symbol)}${confirmLive ? "?confirm_live=true" : ""}${linkQuery(server, !confirmLive)}`,
      { method: "PUT", body: JSON.stringify(body) },
      linkMs(server)
    ),
  /** Scanner server only: arm a stock on a desk bot. LIVE needs confirmLive (asked in the page first). */
  deskArm: (
    body: { target: number | "research"; symbol: string; source?: string | null; confirm_live: boolean; auto_qty?: boolean },
    server: LinkServer = "desk"
  ) =>
    request<unknown>(
      `/api/link/desk-arm${linkQuery(server, true)}`,
      { method: "POST", body: JSON.stringify({ ...body, target: String(body.target), source: body.source ?? null }) },
      linkMs(server)
    ),
  /** Scanner server only: the desk's (or the backtest server's) Trade lists (read-only link). */
  deskArmed: (server: LinkServer = "desk") =>
    request<{ bots: DeskArmedBot[]; research: string[] | null; error: string | null }>(
      `/api/link/desk-armed${linkQuery(server, true)}`,
      undefined,
      linkMs(server)
    ),
  scalpAlertPreview: () => request<{ messages: { symbol: string; message: string }[] }>("/api/scalp/alerts/preview"),
  moversPriceAt: (params: { symbol: string; at: string; day?: string }) =>
    request<PriceAtResponse>(`/api/movers/price-at${queryString(params)}`),
  moversDays: () => request<{ source: string; days: string[]; stats: any }>("/api/movers/days"),

  // A day for the whole tracked universe. Fires and returns; progress is polled,
  // because 125 symbols against a shared rate limit is minutes, not one request.
  moversFetchDay: (day: string, interval = "5m") =>
    request<{ started: boolean; day: string; symbols: number }>("/api/movers/fetch-day", {
      method: "POST",
      body: JSON.stringify({ day, interval }),
    }),

  moversFetchDayStatus: () =>
    request<{
      running: boolean; day: string | null; done: number; total: number;
      stored: number; failures: string[]; error: string | null;
    }>("/api/movers/fetch-day/status"),
  moversWidenUniverse: () => request<any>("/api/movers/universe/widen", { method: "POST" }),
  moversAlertScan: (body: { dry_run: boolean; window_min?: number; min_speed?: number; min_move?: number }) =>
    request<AlertScanResponse>("/api/movers/alerts/scan", { method: "POST", body: JSON.stringify(body) }),
  scanStatus: () => request<ScanStatus>("/api/scan/status"),
  scanStart: () => request<ScanStatus>("/api/scan/start", { method: "POST" }),
  scanStop: () => request<ScanStatus>("/api/scan/stop", { method: "POST" }),
  scanNow: () => request<any>("/api/scan/scan-now", { method: "POST" }),
  scanSignals: (limit = 50) => request<ScanSignal[]>(`/api/scan/signals?limit=${limit}`),
  scanChannels: () => request<ScanChannel[]>("/api/scan/channels"),
  saveScanChannel: (body: { provider: string; enabled: boolean; target: string; secret: string; extra?: string }) =>
    request<ScanChannel[]>("/api/scan/channels", { method: "POST", body: JSON.stringify(body) }),
  deleteScanChannel: (provider: string) =>
    request<ScanChannel[]>(`/api/scan/channels/${provider}`, { method: "DELETE" }),
  testScanAlert: () => request<{ ok: boolean; provider: string }>("/api/scan/test-alert", { method: "POST" }),

  chartConfig: () => request<ChartConfig>("/api/chart/config"),
  chartCandles: (symbol: string, interval: string, indicators: string[], limit = 500) =>
    request<ChartPayload>(
      `/api/chart/candles?symbol=${encodeURIComponent(symbol)}&interval=${interval}&limit=${limit}` +
        (indicators.length ? `&indicators=${indicators.join(",")}` : "")
    ),
  chartMarkers: (symbol: string) =>
    request<ChartMarker[]>(`/api/chart/markers?symbol=${encodeURIComponent(symbol)}`),
  chartPatterns: (symbol: string, interval: string) =>
    request<{ patterns: CandlePattern[]; note: string | null }>(
      `/api/chart/patterns?symbol=${encodeURIComponent(symbol)}&interval=${interval}`
    ),

  deskWatchlist: () => request<WatchRow[]>("/api/manual/watchlist"),

  // --- Instrument search + editable watchlist (search any NSE stock, not just the bot's core 20) ---
  searchInstruments: (q: string, limit = 15) =>
    request<InstrumentResult[]>(`/api/instruments/search?q=${encodeURIComponent(q)}&limit=${limit}`),
  getWatchlist: () => request<WatchlistState>("/api/watchlist"),
  addToWatchlist: (symbol: string) =>
    request<{ symbol: string; name: string; was_new: boolean }>("/api/watchlist/add", {
      method: "POST",
      body: JSON.stringify({ symbol }),
    }),
  removeFromWatchlist: (symbol: string) =>
    request<{ removed: string }>(`/api/watchlist/${encodeURIComponent(symbol)}`, { method: "DELETE" }),
  usState: () => request<UsState>("/api/us/state"),
  usChart: (symbol: string) => request<UsChart>(`/api/us/chart?symbol=${encodeURIComponent(symbol)}`),
  usSaveConfig: (patch: Partial<Omit<UsConfig, "running">>) =>
    request<UsConfig>("/api/us/config", { method: "PUT", body: JSON.stringify(patch) }),
  usRun: (running: boolean) => request<{ running: boolean }>("/api/us/run", { method: "POST", body: JSON.stringify({ running }) }),
  /** Practice close at the last price. No broker is called. */
  usCloseTrade: (id: number) => request<UsTrade>(`/api/us/trades/${id}/close`, { method: "POST" }),
  usCloseAll: () => request<{ closed: number }>("/api/us/close-all", { method: "POST" }),
  usKeys: () => request<{ saved: boolean; env: boolean; source: "saved" | "env" | null }>("/api/us/keys"),
  usSaveKeys: (key_id: string, secret: string) =>
    request<{ saved: boolean; account: { status: string; currency: string } }>("/api/us/keys", {
      method: "PUT",
      body: JSON.stringify({ key_id, secret }),
    }),
  usDeleteKeys: () => request<{ saved: boolean }>("/api/us/keys", { method: "DELETE" }),
  usGrowwCheck: (symbol?: string) =>
    request<UsGrowwResult>("/api/us/groww-check", { method: "POST", body: JSON.stringify({ symbol: symbol || null }) }),
  mcxState: () => request<McxState>("/api/mcx/state"),
  mcxChart: (symbol: string) => request<McxChart>(`/api/mcx/chart?symbol=${encodeURIComponent(symbol)}`),
  mcxSaveConfig: (patch: Partial<Omit<McxConfig, "running">>) =>
    request<McxConfig>("/api/mcx/config", { method: "PUT", body: JSON.stringify(patch) }),
  mcxRun: (running: boolean) => request<{ running: boolean }>("/api/mcx/run", { method: "POST", body: JSON.stringify({ running }) }),
  /** Practice close at the last price. No broker is called. */
  mcxCloseTrade: (id: number) => request<McxTrade>(`/api/mcx/trades/${id}/close`, { method: "POST" }),
  mcxCloseAll: () => request<{ closed: number }>("/api/mcx/close-all", { method: "POST" }),
  mcxTrades: (limit = 300) => request<{ trades: McxTrade[] }>(`/api/mcx/trades?limit=${limit}`),
  /** The saved settings played over past days (reads candles; nothing is ordered). Can take a minute on Groww's feed. */
  mcxBacktest: (days: number, symbols?: string[]) =>
    request<McxBacktest>("/api/mcx/backtest", { method: "POST", body: JSON.stringify({ days, symbols: symbols ?? null }) }, 240_000),
  optionUnderlyings: () => request<{ indices: string[]; stocks: string[]; error: string | null }>("/api/options/underlyings"),
  optionExpiries: (underlying: string) =>
    request<OptionExpiries>(`/api/options/expiries?underlying=${encodeURIComponent(underlying)}`),
  optionChain: (underlying: string, expiry: string, force = false) =>
    request<OptionChain>(
      `/api/options/chain?underlying=${encodeURIComponent(underlying)}&expiry=${encodeURIComponent(expiry)}${force ? "&force=true" : ""}`
    ),
  optionBook: () => request<OptionBook>("/api/options/book"),
  /** A practice fill at the chain's last price. Never a Groww order. */
  optionOrder: (order: OptionOrder) =>
    request<OptionTrade>("/api/options/order", { method: "POST", body: JSON.stringify(order) }),
  optionClose: (id: number) => request<OptionTrade>(`/api/options/book/${id}/close`, { method: "POST" }),
  newsImpact: (symbol: string, force = false, date?: string | null) => {
    const q = new URLSearchParams();
    if (force) q.set("force", "true");
    if (date) q.set("date", date);
    const qs = q.toString();
    return request<NewsAnalysis>(`/api/news-impact/stock/${encodeURIComponent(symbol.toUpperCase())}${qs ? `?${qs}` : ""}`);
  },
  /** Every armed stock's news on a date (or the symbols given), with what to do flat, long or short. */
  newsDay: (date: string, symbols?: string[], ai = true) =>
    request<NewsDayReport>(
      `/api/news-impact/day?date=${encodeURIComponent(date)}${symbols?.length ? `&symbols=${encodeURIComponent(symbols.join(","))}` : ""}${ai ? "" : "&ai=false"}`,
      undefined,
      120_000
    ),
  /** Did the news move the stock? Each headline of the day against its 1-minute candles (news_validation.py). */
  newsCheck: (p: { date: string; end?: string; symbols?: string[]; alerts: boolean; armed: boolean; minMove: number }) => {
    const q = new URLSearchParams({ date: p.date, alerts: String(p.alerts), armed: String(p.armed), min_move: String(p.minMove) });
    if (p.end && p.end !== p.date) q.set("end", p.end);
    if (p.symbols?.length) q.set("symbols", p.symbols.join(","));
    return request<NewsCheck>(`/api/news-impact/validate?${q.toString()}`, undefined, 1_800_000);
  },
  newsAlerts: (afterId = 0, limit = 30) =>
    request<{ alerts: NewsAlertRow[] }>(`/api/news-impact/alerts?after_id=${afterId}&limit=${limit}`),
  newsSettings: () => request<NewsWatchSettings>("/api/news-impact/settings"),
  saveNewsSettings: (patch: Partial<NewsWatchSettings>) =>
    request<NewsWatchSettings>("/api/news-impact/settings", { method: "PUT", body: JSON.stringify(patch) }),
  /** Quarterly results: the calendar, NSE's latest filings, one company's numbers and verdict (results.py). */
  resultsDays: (days = 7) => request<ResultCalendar>(`/api/results/calendar?days=${days}`, undefined, 60_000),
  resultsFiled: (limit = 300) => request<{ rows: ResultFiled[]; error: string | null }>(`/api/results/filed?limit=${limit}`, undefined, 60_000),
  resultsStock: (symbol: string, force = false) =>
    request<ResultStock>(`/api/results/stock/${encodeURIComponent(symbol)}${force ? "?force=true" : ""}`, undefined, 60_000),
  resultsAnalyze: (symbols: string[], force = false) =>
    request<{ rows: ResultStock[] }>("/api/results/analyze", { method: "POST", body: JSON.stringify({ symbols, force }) }, 180_000),
  resultsProbe: (symbol = "ALKEM") => request<Record<string, unknown>>(`/api/results/probe?symbol=${encodeURIComponent(symbol)}`, undefined, 90_000),
  newsFeed: (limit = 100, validOnly = false, prices = false) =>
    request<{ items: NewsFeedItem[]; status: NewsWatchSettings["status"] }>(
      `/api/news-impact/feed?limit=${limit}${validOnly ? "&valid_only=true" : ""}${prices ? "&prices=true" : ""}`
    ),
  /** NSE's results calendar: board meetings for results and when each was really filed (desk results_calendar.py). */
  resultsCalendar: (p: { from: string; to: string; scope: "fno" | "all" | "mine"; force?: boolean }) =>
    request<ResultsCalendar>(
      `/api/news-impact/results?from=${p.from}&to=${p.to}&scope=${p.scope}${p.force ? "&force=true" : ""}`,
      undefined,
      120_000
    ),
  /** After-close orders scan (desk close_orders.py): read-only. */
  closeOrders: () => request<CloseOrders>("/api/scalp/close-orders"),
  closeOrdersScan: (symbols: string[]) =>
    request<{ started: boolean; stocks: number }>("/api/scalp/close-orders/scan", { method: "POST", body: JSON.stringify({ symbols }) }),
  closeOrdersStop: () => request<{ stopped: boolean }>("/api/scalp/close-orders/stop", { method: "POST" }),
  closeOrdersHistory: (day?: string) =>
    request<{ days: { day: string; runs: number }[]; day: string | null; runs: CloseOrderRun[] }>(
      `/api/scalp/close-orders/history${day ? `?day=${day}` : ""}`
    ),
  closeOrdersRun: (id: number) => request<CloseOrderRun & { rows: CloseOrderRow[]; meta?: Record<string, unknown> }>(`/api/scalp/close-orders/history/${id}`),
  newsLists: () => request<{ lists: NewsWatchList[]; max_lists: number; max_per_list: number }>("/api/news-impact/lists"),
  createNewsList: (name: string, symbols: string[]) =>
    request<NewsWatchList>("/api/news-impact/lists", { method: "POST", body: JSON.stringify({ name, symbols }) }),
  updateNewsList: (id: number, patch: { name?: string; symbols?: string[]; add?: string[]; remove?: string[] }) =>
    request<NewsWatchList>(`/api/news-impact/lists/${id}`, { method: "PUT", body: JSON.stringify(patch) }),
  deleteNewsList: (id: number) => request<{ ok: boolean }>(`/api/news-impact/lists/${id}`, { method: "DELETE" }),
  newsPrices: (symbols: string[]) =>
    request<{ prices: Record<string, number> }>(`/api/news-impact/prices?symbols=${encodeURIComponent(symbols.join(","))}`),
  /** Scanner server: the desk's news watch lists, over the link. */
  deskNewsLists: () => request<{ lists: NewsWatchList[] }>("/api/link/desk-news-lists"),
  deskNewsListAdd: (symbols: string[], listId: number | null, newName: string | null) =>
    request<NewsWatchList>("/api/link/desk-news-lists/add", {
      method: "POST",
      body: JSON.stringify({ symbols, list_id: listId, new_name: newName }),
    }),
  newsWatch: () => request<{ stocks: NewsWatchStock[]; status: NewsWatchSettings["status"] }>("/api/news-impact/watch"),
  newsRunNow: () => request<{ alerts: NewsAlertRow[] }>("/api/news-impact/run", { method: "POST" }),
  newsTest: () => request<{ alert: NewsAlertRow; telegram: boolean | null; skipped: string | null }>("/api/news-impact/test", { method: "POST" }),
  stockNews: (symbol: string, force = false) =>
    request<StockNews>(`/api/instruments/news/${encodeURIComponent(symbol.toUpperCase())}${force ? "?force=true" : ""}`),
  getInstrumentStats: () =>
    request<{ mainboard_equity: number; intraday_eligible: number }>("/api/instruments/stats"),
  deskAccount: () => request<DeskAccount>("/api/manual/account"),
  deskPositions: () => request<DeskPosition[]>("/api/manual/positions"),
  deskHistory: () => request<any[]>("/api/manual/history"),
  deskSummary: () =>
    request<{
      total_pnl: number;
      trades_closed: number;
      win_rate_pct: number;
      profit_factor: number;
      max_drawdown: number;
    }>("/api/manual/summary"),
  deskPreview: (symbol: string, side: "BUY" | "SELL", quantity: number) =>
    request<OrderPreview>("/api/manual/preview", {
      method: "POST",
      body: JSON.stringify({ symbol, side, quantity }),
    }),
  deskPlace: (body: {
    symbol: string;
    side: "BUY" | "SELL";
    quantity: number;
    stop_loss?: number | null;
    target?: number | null;
  }) => request<any>("/api/manual/place", { method: "POST", body: JSON.stringify(body) }),
  deskClose: (symbol: string) => request<any>(`/api/manual/close/${symbol}`, { method: "POST" }),
  deskSquareOffAll: () => request<any>("/api/manual/square-off-all", { method: "POST" }),
  deskSetCapital: (starting_capital: number) =>
    request<DeskAccount>("/api/manual/capital", {
      method: "POST",
      body: JSON.stringify({ starting_capital }),
    }),
  deskSetExecution: (mode: "paper" | "groww", confirmLive = false) =>
    request<DeskAccount>("/api/manual/execution", {
      method: "POST",
      body: JSON.stringify({ mode, confirm_live: confirmLive }),
    }),

  getChatStatus: () =>
    request<{ configured: boolean; model: string; suggestions: string[] }>("/api/chat/status"),
  askChat: (message: string, history: ChatTurn[], page?: string, screen?: Record<string, unknown> | null, full = false) =>
    request<{ reply: string; model: string; proposals?: ChatProposal[]; facts_summary: Record<string, unknown> }>("/api/chat/ask", {
      method: "POST",
      body: JSON.stringify({ message, history, page, screen: screen ?? undefined, full }),
    }),

  getAiAnalyses: (symbol?: string, limit = 25) =>
    request<any[]>(`/api/ai/analyses${queryString({ symbol, limit: String(limit) })}`),

  getCourseStatus: () => request<CourseStatus>("/api/course/status"),
  explainWithCourse: (symbol: string, interval = "5m") =>
    request<CourseExplanation>(`/api/course/explain${queryString({ symbol, interval })}`),
  askCourse: (question: string, conversation_id?: string) =>
    request<{ answer: string; sources: CourseSource[]; conversationId: string }>("/api/course/ask", {
      method: "POST",
      body: JSON.stringify({ question, conversation_id }),
    }),
  searchCourse: (q: string, top_k = 5) =>
    request<{ results: { documentFilename: string; page: number | null; content: string }[] }>(
      `/api/course/search${queryString({ q, top_k: String(top_k) })}`
    ),
};

/** One stock's delivery on NSE's latest published session (app/services/delivery.py). */
export type DeliveryRow = {
  pct: number | null;
  delivered: number | null;
  traded: number;
  intraday: number | null;
  avg_pct: number | null;
  vs_avg: number | null;
  history: { day: string; pct: number | null }[];
};
export type DeliveryReport = { day: string | null; days: string[]; rows: Record<string, DeliveryRow>; errors: string[] };

/** One row of the buyers / sellers test: what the price did `after` (minutes, or "close") a signal. */
export type PressureAfter = {
  after: string;
  signals: number;
  right_pct: number | null;
  avg_pct: number | null;
  median_pct: number | null;
  base_right_pct: number | null;
  edge: number | null;
  verdict: "strong" | "some" | "weak" | "none" | "few";
};

export type PressureSignal = {
  day: string;
  time: string;
  symbol: string;
  side: "BUY" | "SELL";
  share_pct: number;
  price: number;
  best: number | null;
  worst: number | null;
  close: number | null;
  [after: string]: string | number | null;
};

/** Buyers / sellers test (backend/pressure_study.py): saved Most active scans only, no order. */
export type PressureTest = {
  days: { day: string; scans: number }[];
  pct: number;
  gap_min: number;
  horizons: number[];
  tolerance_min: number;
  sides: { side: "BUY" | "SELL"; signals: number; after: PressureAfter[]; avg_best_pct: number | null; avg_worst_pct: number | null }[];
  by_threshold: { pct: number; side: "BUY" | "SELL"; signals: number; right_pct: number | null; avg_pct: number | null; edge: number | null; verdict: PressureAfter["verdict"] }[];
  answer: string[];
  signals: PressureSignal[];
  total_signals: number;
};

/** Quarterly results (backend app/services/results.py): money in ₹ crore, EPS in ₹. */
export type ResultQuarter = {
  start: string | null;
  end: string;
  label: string;
  revenue: number | null;
  total_income: number | null;
  pbt: number | null;
  net_profit: number | null;
  eps: number | null;
  audited: boolean | null;
  consolidated: boolean | null;
};
export type ResultAnalysis = {
  verdict: string;
  sentiment: "POSITIVE" | "NEGATIVE" | "MIXED" | "NEUTRAL" | "NO_DATA";
  impact: "HIGH" | "MEDIUM" | "LOW" | null;
  score: number | null;
  quarter?: string;
  compared_yoy?: string | null;
  compared_qoq?: string | null;
  growth?: {
    revenue_yoy: number | null;
    revenue_qoq: number | null;
    pbt_yoy: number | null;
    profit_yoy: number | null;
    profit_qoq: number | null;
    eps_yoy: number | null;
    margin: number | null;
    margin_yoy_pts: number | null;
    margin_qoq_pts: number | null;
  };
  points?: Record<string, number>;
  why: string;
};
export type ResultStock = {
  symbol: string;
  company: string | null;
  quarters: ResultQuarter[];
  analysis: ResultAnalysis;
  unit: string;
  read_at: string;
  error: string | null;
};
export type ResultCalendarRow = { symbol: string; company: string; date: string; purpose: string; fno: boolean };
export type ResultCalendar = {
  from: string;
  to: string;
  days: { date: string; count: number; fno: number; rows: ResultCalendarRow[] }[];
  total: number;
  fno_total: number;
  source: string | null;
  error: string | null;
};
export type ResultFiled = {
  symbol: string;
  company: string;
  period_end: string | null;
  quarter: string | null;
  filed_at: string | null;
  consolidated: boolean | null;
  audited: string | null;
  xbrl: string | null;
  fno: boolean;
};

export type PressureDayRow = {
  day: string;
  symbol: string;
  side: "BUY" | "SELL";
  first_at: string;
  below_at?: string | null;
  /** When an order could go: the open of the minute after that read (HH:MM). */
  trade_at?: string;
  share_pct: number;
  max_share_pct: number;
  scans_at: number;
  price: number;
  best_pct: number | null;
  best_at: string | null;
  worst_pct: number | null;
  last_pct: number | null;
  last_price: number;
  moved: boolean | null;
  moved_at: string | null;
  minutes_to_move: number | null;
};

/** Day list of the buyers / sellers test (backend/pressure_study.reached). */
export type PressureDay = {
  days: { day: string; scans: number; stocks: number }[];
  all_days: string[];
  day: string | null;
  pct: number;
  move_pct: number;
  /** Scans taken after the close (a Scan now in the evening) and days whose prices never moved (a holiday), left out. */
  left_out?: { day: string; why: "after_hours" | "closed"; scans: number }[];
  stats: { side: "ALL" | "BUY" | "SELL"; label: string; stocks: number; moved: number; correct_pct: number | null; avg_minutes: number | null; avg_best_pct: number | null; ended_right_pct: number | null }[];
  answer: string[];
  rows: PressureDayRow[];
  total_rows: number;
};

/** A stock whose price kept going one way (one_way.py). */
export type OneWayRow = {
  symbol: string;
  side: "UP" | "DOWN";
  /** Signed move from the first scan to the last, % of the first price. */
  move_pct: number;
  /** The biggest move back against it on the way, % of the first price, and as a share of the move. */
  back_pct: number;
  back_share: number;
  back_at: string | null;
  from_at: string;
  to_at: string;
  first_price: number;
  last_price: number;
  value_cr: number | null;
  /** US stocks: money traded that day, $ million. */
  value_m?: number | null;
  rvol: number | null;
  path: number[];
  /** Live only: how likely (%) it loses half of its move before 15:15, from past days; null when not known. */
  turn_pct?: number | null;
};

export type OneWayLive = {
  day: string;
  rows: OneWayRow[];
  stocks: number;
  from_at: string | null;
  to_at: string | null;
  late_start: boolean;
  note: string | null;
  /** What waiting N five-minute candles did on past days (one_way.WAIT). */
  wait?: { days: number; stocks: number; rows: { candles: number; at: string; reversed_pct: number; left_pct: number }[] };
  running: boolean;
  error: string | null;
  connected: boolean;
  market_open: boolean;
  auto: { on: boolean; every_min: number } & Record<string, unknown>;
};

export type OneWayPastRow = OneWayRow & { day: string; next_day: string | null; next_day_pct: number | null };

export type OneWayPast = {
  days: { day: string; stocks: number; up: number; down: number }[];
  left_out: { day: string; why: string }[];
  rows: OneWayPastRow[];
  answer: string[];
};

/** One-sided groups (one_sided.py), strongest first on each side. */
export type OneSidedKind =
  | "LOCKED_UP" | "ONLY_BUYERS" | "NEAR_UP" | "HEAVY_BUY"
  | "LOCKED_DOWN" | "ONLY_SELLERS" | "NEAR_DOWN" | "HEAVY_SELL";

export type OneSidedRow = {
  symbol: string;
  kind: OneSidedKind;
  label: string;
  side: "BUY" | "SELL";
  ltp: number | null;
  change_pct: number | null;
  value_cr: number | null;
  rvol: number | null;
  buy_qty: number | null;
  sell_qty: number | null;
  buy_pct: number | null;
  upper_circuit: number | null;
  lower_circuit: number | null;
  to_upper_pct: number | null;
  to_lower_pct: number | null;
  read_at: string | null;
};

export type OneSidedLive = {
  as_of: string | null;
  scanned: number;
  running: boolean;
  error: string | null;
  with_circuit: number;
  /** The scan's day was a market holiday: its leftover orders are not listed. */
  closed_day?: boolean;
  rows: OneSidedRow[];
  connected: boolean;
  paused: boolean;
  market_open: boolean;
  auto: { on: boolean; every_min: number } & Record<string, unknown>;
};

export type OneSidedPastRow = {
  day: string;
  symbol: string;
  side: "BUY" | "SELL";
  kind: OneSidedKind;
  label: string;
  first_kind: OneSidedKind;
  first_at: string;
  last_at: string;
  minutes: number;
  scans: number;
  price: number;
  buy_pct: number | null;
  after_30: number | null;
  after_60: number | null;
  close_pct: number | null;
  best_pct: number | null;
  worst_pct: number | null;
  last_price: number | null;
  next_day?: string;
  next_day_pct: number | null;
};

export type OneSidedSummary = {
  kind: OneSidedKind;
  label: string;
  side: "BUY" | "SELL";
  count: number;
  kept_going_pct: number | null;
  avg_close_pct: number | null;
  avg_after_60: number | null;
  avg_next_day_pct: number | null;
  next_day_up_pct: number | null;
};

export type OneSidedPast = {
  days: { day: string; stocks: number; with_circuit: boolean }[];
  left_out?: { day: string; why: string }[];
  heavy: number;
  near: number;
  rows: OneSidedPastRow[];
  summary: OneSidedSummary[];
  answer: string[];
};
