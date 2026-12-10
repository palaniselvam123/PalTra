const L = require("../lib");

const KICKER = "PalTra · Learn · Trading basics";
const FOOT =
  "This guide only explains. Nothing changes until you press Save on the Settings page. Every setting it names works the same in PAPER (practice), in LIVE and in a replay, so try a change in a replay of past days first. The ₹1,000 stock and its prices are made up to keep the arithmetic easy.";
const FLOW_CSS = `<style>table{break-inside:auto} tr{break-inside:avoid} thead{display:table-header-group} .keep{break-inside:avoid}</style>`;
// A small table that should never be split across two pages.
const keep = (html) => `<div class="keep">${html}</div>`;

// ---- 1. A range: the price keeps turning at the same two levels --------------------------------------------
const rangeCloses = [1000, 996, 992, 991.2, 995, 1000, 1005, 1008, 1008.8, 1004, 999, 994, 991, 993, 998, 1003, 1007, 1008.9, 1005, 1001];
const rangeFig = () =>
  L.candles({
    candles: L.series(rangeCloses, 1.1),
    levels: [
      { v: 1010, text: "Resistance", color: "#dc2626" },
      { v: 990, text: "Support", color: "#059669" },
    ],
    marks: [
      { i: 3, text: "buyers step in", color: "#059669", y: "below", lift: 2 },
      { i: 8, text: "sellers step in", color: "#dc2626", lift: 2 },
      { i: 12, text: "again", color: "#059669", y: "below", lift: 2 },
      { i: 17, text: "again", color: "#dc2626", lift: 2 },
    ],
    xLabels: [[0, "09:15"], [5, "10:05"], [10, "10:55"], [15, "11:45"], [19, "12:25"]],
    height: 220,
  });

// ---- 2. Break and retest: old resistance becomes new support ----------------------------------------------
const breakCloses = [1000, 1004, 1008, 1009.2, 1005, 1002, 1006, 1009.3, 1016, 1019, 1015, 1012, 1011.4, 1016, 1020, 1024, 1027];
const breakFig = () =>
  L.candles({
    candles: L.series(breakCloses, 1.0),
    levels: [{ v: 1010, text: "₹1,010", color: "#b45309" }],
    marks: [
      { i: 3, text: "stopped", color: "#dc2626", lift: 2 },
      { i: 7, text: "stopped", color: "#dc2626", lift: 2 },
      { i: 8, text: "closes above: breakout", color: "#059669", anchor: "end", lift: 14 },
      { i: 12, text: "comes back, holds: retest", color: "#059669", y: "below", lift: 2 },
    ],
    xLabels: [[0, "09:15"], [8, "10:00"], [16, "10:40"]],
    height: 220,
    title: "Role reversal: once ₹1,010 is broken it acts as support on the way back",
  });

// ---- 3. A false breakout: a wick above, a close below -----------------------------------------------------
const fakeFig = () =>
  L.candles({
    candles: [
      { o: 1000, h: 1003, l: 998.5, c: 1002 },
      { o: 1002, h: 1006, l: 1001, c: 1005 },
      { o: 1005, h: 1009, l: 1004, c: 1008 },
      { o: 1008, h: 1015, l: 1007, c: 1007.5 },
      { o: 1007.5, h: 1008, l: 1001, c: 1002 },
      { o: 1002, h: 1003, l: 996, c: 997 },
      { o: 997, h: 999, l: 992, c: 993 },
    ],
    levels: [{ v: 1010, text: "₹1,010", color: "#b45309" }],
    marks: [
      { i: 3, text: "wick above, closed below: false breakout", color: "#dc2626", anchor: "start", lift: 2 },
      { i: 5, text: "the buyers who chased are stopped out", color: "#475569", y: "below", anchor: "end", lift: 2 },
    ],
    xLabels: [[0, "11:00"], [3, "11:15"], [6, "11:30"]],
    height: 200,
  });

// ---- 4. The worked example: a buy refused under yesterday's high, bought on the break, sold at R2 ----------
const exCloses = [1003, 1006, 1009, 1012, 1016, 1018, 1017, 1019, 1018.5, 1024, 1027, 1025, 1030, 1034, 1037, 1040.5];
const exFig = () =>
  L.candles({
    candles: L.series(exCloses, 0.9),
    levels: [
      { v: 1040.33, text: "R2 1,040.33", color: "#7c3aed" },
      { v: 1020, text: "Yest. high", color: "#dc2626" },
      { v: 1000.33, text: "P 1,000.33", color: "#475569" },
    ],
    marks: [
      { i: 4, text: "signal at 1,016: only ₹4 to 1,020, skipped", color: "#b45309", y: "below", anchor: "start", lift: 4 },
      { i: 9, text: "closes 1,024 above 1,020: bought", color: "#059669", y: "below", anchor: "start", lift: 4 },
      { i: 15, text: "R2 reached: sold 1,040.33", color: "#7c3aed", anchor: "end" },
    ],
    xLabels: [[0, "09:15"], [4, "09:35"], [9, "10:00"], [15, "10:30"]],
    height: 240,
  });

module.exports = {
  id: "support-resistance",
  file: "support-resistance-guide.pdf",
  title: "Support and resistance: what they are and how to use them intraday",
  html: () =>
    L.page({
      kicker: KICKER,
      foot: FOOT,
      title: "Support and resistance, for intraday trading",
      lead: "Support is a price where falls keep stopping; resistance is a price where rises keep stopping. This guide explains why they work, where an intraday trader finds them (yesterday's high and low, pivot points, CPR, the opening range, round numbers, VWAP), the three ways to trade them, and which PalTra settings do each of those for you.",
      body: `${FLOW_CSS}
${L.box("blue", "In one minute", `<ul style="margin:2px 0 0 16px">
<li><b>Support</b>: a level where buyers stepped in before. A fall that reaches it often slows, stops or turns up.</li>
<li><b>Resistance</b>: a level where sellers stepped in before. A rise that reaches it often slows, stops or turns down.</li>
<li>They are <b>zones</b>, not exact prices: allow a little room around them (a fraction of an ATR).</li>
<li>A level that <b>breaks</b> on a candle close often <b>swaps roles</b>: broken resistance becomes support, broken support becomes resistance.</li>
<li>Intraday you use them three ways: <b>don't enter straight into one</b>, <b>trade the bounce or the break</b>, and <b>book profit at the next one</b>.</li>
</ul>`)}

<h2>1. What support and resistance are</h2>
${L.fig(rangeFig(), "A range on 10-minute candles: falls stop near ₹990 (support), rises stop near ₹1,010 (resistance). Below ₹990 there were buyers waiting; above ₹1,010 there were sellers.")}
<p>Prices do not move freely in empty space. At some prices many traders <b>remember</b> what happened before and act again, and many <b>orders wait</b> there:</p>
${L.table(["Why a level holds", "What it means"], [
  ["Memory", "Traders remember that the price turned at ₹990 yesterday. Those who missed it buy there this time; those who bought higher sell at ₹1,010 to get out at break-even."],
  ["Waiting orders", "Buy limit orders sit just above a known low; sell orders and profit targets sit just under a known high. Big orders take time to fill, so the price stalls."],
  ["Stop-losses", "Short sellers' stops sit just above resistance. When it breaks, those stops become buy orders, which is why a real break can move fast."],
  ["Round numbers", "₹1,000, ₹2,500 and ₹5,000 attract orders simply because people like round prices."],
])}
${L.box("amber", "A zone, not a line", `On a ₹1,000 stock the low may have been ₹989.20 yesterday, ₹990.40 an hour ago and ₹990.10 now. Treat support as roughly <b>₹989-₹991</b>. In PalTra's terms: one candle's normal size is its <b>ATR</b>; a level is usually good to within <b>a quarter to half an ATR</b>. A stock with a ₹6 ATR may dip ₹2-3 below a support and still be "holding" it.`)}

<h3>When a level breaks: role reversal</h3>
${L.fig(breakFig(), "Twice the rise stopped at ₹1,010. The third time a candle closed above it. When the price came back down to ₹1,011, the old resistance held as support and the move carried on.")}
<p>Once a candle <b>closes</b> beyond a level (not just a wick), the traders who sold there are now losing and buy back, and those who missed the break buy the first dip back to it. That is why the <b>retest</b> of a broken level is one of the cleanest entries.</p>

<h3>A false breakout</h3>
${L.fig(fakeFig(), "A candle that pokes above a level and closes back below it is not a breakout. Here the price spiked to ₹1,015, but sellers pushed it back under ₹1,010 before the candle closed; the price then fell to ₹993.")}
<p>A wick through a level, a close back on the old side, and low volume are the signs of a <b>false breakout</b> (also called a fake-out). Always judge a break on the <b>candle close</b>, and prefer breaks with more volume than usual.</p>

<h2 class="page">2. Where intraday levels come from</h2>
<p>For a day trade, a few strong levels beat many weak ones. In order of how much traders watch them:</p>
${L.table(["Level", "How it is found", "Why it matters intraday"], [
  ["<b>Yesterday's high, low and close</b>", "Yesterday's highest high, lowest low and last close.", "The most watched levels of the day. A break of yesterday's high often starts a trending day."],
  ["<b>Pivot P, R1 / R2, S1 / S2</b>", "From yesterday's high, low and close (formulas below).", "Many traders' charts show the same pivots, so they behave like real levels."],
  ["<b>CPR</b> (central pivot range)", "Two lines around P: BC = (H + L) ÷ 2, TC = 2 × P − BC.", "Above it = buyers in control, below = sellers. Narrow often means a trending day, wide a sideways one."],
  ["<b>Opening range</b>", "The high and low of 09:15-09:30.", "A close beyond it after 09:30 often sets the morning's direction."],
  ["<b>Today's high and low so far</b>", "The day's highest high and lowest low until now.", "Breakout traders watch it; the first test of it often stalls."],
  ["<b>Recent swing high / low</b>", "The highest high / lowest low of the last few candles.", "The nearest level in the way of a new trade."],
  ["<b>Round numbers</b>", "₹1,000, ₹1,500, ₹2,000…", "Orders cluster there."],
  ["<b>VWAP</b> (moving level)", "The day's average price weighted by volume.", "Big buyers judge their fills against it; trends often pull back to it and bounce."],
  ["<b>SMA 21 / Bollinger middle</b> (moving levels)", "Averages of recent closes.", "In a trend the price often bounces off the slower average."],
  ["<b>Fibonacci retracements</b>", "38.2 %, 50 % and 61.8 % of the last swing.", "Common pullback zones inside a trend."],
  ["<b>52-week high / low</b>", "The highest high / lowest low of the past year.", "Above it, nobody who bought in the past year is waiting to sell at break-even, so a break can run."],
])}

<h3>Pivot points, worked out</h3>
<p>Yesterday our ₹1,000 stock made a high H = 1,020, a low L = 980 and closed C = 1,001.</p>
${keep(L.table(["Line", "Formula", "Value", "Read it as"], [
  ["R2", "P + (H − L)", "1,040.33", "Second resistance: the target of a strong up day."],
  ["R1", "2 × P − L", "1,020.67", "First resistance (here almost the same as yesterday's high, 1,020)."],
  ["TC (CPR top)", "2 × P − BC", "1,000.67", "Above it, buyers have the upper hand."],
  [{ v: "<b>P</b>", cls: "b" }, "(H + L + C) ÷ 3", { v: "1,000.33", cls: "n b" }, "The day's balance point."],
  ["BC (CPR bottom)", "(H + L) ÷ 2", "1,000.00", "Below it, sellers have the upper hand."],
  ["S1", "2 × P − H", "980.67", "First support (almost yesterday's low, 980)."],
  ["S2", "P − (H − L)", "960.33", "Second support: the target of a strong down day."],
]))}
${L.box("", "Reading the CPR", `Its width is |TC − BC| ÷ P = 0.67 ÷ 1,000.33 = <b>0.07 %</b>: a <b>narrow</b> CPR (PalTra calls ≤ 0.2 % narrow and ≥ 0.5 % wide). Yesterday closed near the middle of its range. A narrow CPR like this often comes before a trending day: once the price leaves it, it tends to keep going. Had yesterday closed at 1,018 (near the high), the CPR would be 1.2 % wide, and a wide CPR more often means a slow, sideways day.`)}

<h2>3. Three ways to trade a level</h2>
${L.cols([
  ["A. The bounce", `<p>In a range or a pullback inside a trend.</p><ul><li><b>Wait</b> for the price to reach support.</li><li><b>Enter</b> when a candle shows buyers: a long lower wick, or a green candle closing back above.</li><li><b>Stop</b> a little below the support zone.</li><li><b>Target</b> the next resistance.</li></ul><div class="ex">Support 990, buy 992 on a green close, stop 987, target 1,008: risk ₹5, reward ₹16.</div>`],
  ["B. The breakout", `<p>When the trend is strong and the level has been tested.</p><ul><li><b>Wait</b> for a candle to <b>close</b> beyond the level, better with volume above usual.</li><li><b>Enter</b> on that close.</li><li><b>Stop</b> back on the other side of the level.</li><li><b>Target</b> the next level (R2, the next round number).</li></ul><div class="ex">Close 1,016 above 1,010, buy, stop 1,007, target 1,040: risk ₹9, reward ₹24.</div>`],
  ["C. The retest", `<p>The calmest entry, after a breakout.</p><ul><li><b>Wait</b> for the price to come back to the broken level.</li><li><b>Enter</b> when it holds there (a candle closing back away from it).</li><li><b>Stop</b> just beyond the level.</li><li><b>Target</b> the next level.</li></ul><div class="ex">Back to 1,011 after the break of 1,010, buy 1,013, stop 1,006, target 1,040: risk ₹7, reward ₹27.</div>`],
], 3)}
${L.box("green", "The rule that matters most: room before the next level", `Before any entry, find <b>the nearest level in the trade's way</b> and compare it with your stop. A buy at ₹1,016 with yesterday's high at ₹1,020 has ₹4 of room; with a ₹9 stop you risk ₹9 to make ₹4. Most traders want at least <b>1.5 times the stop</b> as room (reward : risk 1.5 : 1) and at least <b>one ATR</b> of room. If there is less, wait for the level to break, or for a pullback that gives more room. This is exactly what PalTra's <b>room and reward check</b> does (section 4).`)}
${L.table(["Situation", "Prefer", "Avoid"], [
  ["Price above the CPR, narrow CPR, above VWAP", "Buys: bounces off VWAP / P, breaks of yesterday's high", "Shorting into the CPR or VWAP"],
  ["Price below the CPR, narrow CPR, below VWAP", "Sells: rejections at VWAP / P, breaks of yesterday's low", "Buying into the CPR or VWAP"],
  ["Wide CPR, price inside it, midday", "Bounces between the edges, smaller size, or no trade", "Breakout trades: most fail in a range"],
  ["A level tested 3 or more times", "The break (each test uses up the orders waiting there)", "A fourth bounce"],
  ["Opening gap above yesterday's high", "Yesterday's high as support on the first dip", "Shorting the gap only because it is up"],
])}

<h2>4. Using it in PalTra</h2>
<p>You do not have to draw lines by hand: the bots can read the levels themselves. Apart from the first row (the chart) and the last (the Scalp page), each row is a strategy setting you can switch on for a whole bot or for one stock (<b>Settings for</b> at the top of the strategy form).</p>
${L.table(["What you want", "Setting", "Where", "A good start"], [
  ["<b>See the levels</b> on the chart", "Indicators → <b>Pivot points (P, R1/S1, R2/S2)</b>", "Terminal chart, Indicators panel", "On: draws P, R1 / S1, R2 / S2, CPR top / bottom and yesterday's high / low."],
  ["<b>Don't buy right under resistance or sell right above support</b>", "<b>Room and reward check</b>: \"Don't enter straight into a nearby support / resistance\"", "Settings → Strategy → 2. Checks before entering", "Room at least <b>1 ATR</b>, reward : risk at least <b>1.5</b>, wait <b>30</b> min for a break / retest, all levels ticked."],
  ["<b>Trade only breakouts</b> of a level", "<b>Enter only beyond a price level</b>", "2. Checks before entering", "\"Yesterday's high for a buy, yesterday's low for a sell\", or \"CPR: above its top for a buy, below its bottom for a sell\"."],
  ["<b>Book the profit at the next level</b>", "<b>Pivot target</b>", "5. Stop-loss and target", "\"R1 for a buy, S1 for a sell (then R2 / S2)\"."],
  ["<b>Book the profit at today's / yesterday's high or low</b>", "<b>Day high / low target: book the profit at today's or yesterday's high / low</b>", "5. Stop-loss and target", "Level at least 0.2 % beyond the entry; on gap days, ignore today's high / low from the first 15 min."],
  ["<b>Don't chase at the day's high</b>", "<b>Don't buy at the day's high or short at the day's low: wait for a pullback</b>", "1. When to enter", "Within 0.15 %, pull back 0.15 %, wait 3 candles."],
  ["<b>Buy the pullback to a level</b> in a trend", "<b>Fibonacci</b>: zone check, wait for a pullback, extension target", "2. Checks / 1. When to enter / 5. Stop-loss and target", "Zone 38.2-61.8 %, pullback order at 50 %, target 161.8 %."],
  ["<b>Trade the opening range</b>", "Opening 15 min: <b>Break check (first 09:15–09:30 high or low broken at 09:30)</b>, or the technical setups <b>Opening-range breakout</b> / <b>High / low breakout</b>", "2. Checks before entering / 1. When to enter", "Range 09:15-09:30, enter on the first close beyond it."],
  ["<b>Use VWAP as moving support / resistance</b>", "<b>Price on the right side of VWAP</b>, stop type <b>VWAP + ATR buffer</b>, setup <b>VWAP pullback</b>", "2. Checks / 5. Stop-loss and target / 1. When to enter", "Buy only above VWAP; stop at VWAP − 0.5 ATR."],
  ["<b>Trade new 52-week highs</b>", "<b>Enter only at the 52-week high</b>, and the Scalp page's 52-week high tab to find them", "2. Checks before entering", "\"Buys only, at the 52-week high\", band 0 %."],
  ["<b>Pick stocks by their levels</b>", "Trend quality columns <b>CPR</b> and <b>vs Nifty</b>, filters <b>Market &amp; levels</b>", "Scalp page → Trend quality", "CPR width at most 0.2 %, price above the CPR and yesterday's high."],
])}

<h3>How the room and reward check decides</h3>
${L.steps([
  "A signal comes (an SMA cross, a colour candle…). The check looks for the <b>nearest level in the trade's way</b> among the ones you ticked: today's high / low so far, the last few candles' high / low, yesterday's high / low / close, and the pivot levels and CPR. A level the price has already closed through does not count.",
  "It measures the <b>room</b> from the signal candle's close to that level, and compares it with the stock's <b>ATR</b> and with the <b>stop</b> the bot would place.",
  "Enough room (at least the ATRs and at least reward : risk times the stop), or no level in the way at all = the entry goes ahead. Too little = the entry is skipped.",
  "With <b>Wait for a break / retest</b>, the skipped signal is read again on every closed candle for that many minutes: a candle that <b>closes through</b> the level makes the next level the target (more room); a <b>bounce back toward VWAP or SMA 9</b> also leaves more room. The bot then enters on the break or the retest instead of into the level.",
  "The chart's why line shows the level, the room and the reward for each signal, so you can see why a trade was taken or skipped.",
])}

<h2>5. A worked example</h2>
${L.fig(exFig(), "5-minute candles. Yesterday: high 1,020, low 980, close 1,001, so P 1,000.33, R1 1,020.67, R2 1,040.33. The stock's ATR is ₹6 and the bot's stop is 1.5 ATR = ₹9. The room check waited for the break; the pivot target booked R2.")}
${keep(L.table(["Time", "What happened", "Room check", "Result"], [
  ["09:35", "SMA cross: buy signal, candle closed at 1,016", "Next level up: yesterday's high 1,020. Room ₹4 = 0.67 ATR (needs 1). Reward : risk 4 ÷ 9 = 0.44 (needs 1.5).", { v: "Skipped, kept waiting 30 min", cls: "a" }],
  ["09:40-09:55", "Price stalls at 1,017-1,019 under 1,020", "Same level, still too little room.", "Still waiting"],
  ["10:00", "A candle closes at 1,024, above 1,020", "1,020 is broken; the next level is R2 1,040.33. Room ₹16.33 = 2.7 ATR. Reward : risk 16.33 ÷ 9 = 1.8.", { v: "Bought at 1,024, stop 1,015", cls: "g" }],
  ["10:30", "Price reaches 1,040.33", "Pivot target R2 for a buy that started above R1.", { v: "Sold at 1,040.33: +₹16.33 a share", cls: "g" }],
]))}
<p>Without the check the bot would have bought at 1,016, right under yesterday's high, with about ₹4 of room against ₹9 at risk, and then sat through 20 minutes of stalling. With it, it bought later and higher, but with the old resistance now under it as support and ₹16 of clear room above. On 100 shares: <b class="g" style="white-space:nowrap">+₹1,633</b> before charges.</p>

<h2>6. A checklist for each trading day</h2>
${L.steps([
  "<b>Before 09:15</b>: note yesterday's high, low and close, P, R1 / S1 and the CPR (turn on Pivot points on the chart). Note any round number near the price.",
  "<b>Read the day</b>: price above the CPR and VWAP = favour buys; below = favour sells; inside a wide CPR = expect a range.",
  "<b>Before each entry</b>: find the nearest level in the way. Room at least 1 ATR and at least 1.5 times the stop, or wait.",
  "<b>Enter on a close</b>, never on a wick: a bounce candle, a breakout close (with volume), or a retest that holds.",
  "<b>Stop</b> a little beyond the level that would prove you wrong (a quarter to half an ATR past it), not exactly on it, where everyone's stop is.",
  "<b>Target</b> the next level. Book profit there, or move the stop up once it is reached.",
  "<b>Two failures at the same level</b>: step aside. The stock is choppy there.",
])}

<h2>7. Common mistakes</h2>
${L.table(["Mistake", "Instead"], [
  ["Treating a level as an exact price", "Treat it as a zone: a quarter to half an ATR either side."],
  ["Buying right under resistance, shorting right above support", "Measure the room first (the room and reward check does it for you)."],
  ["Buying a wick that pokes through resistance", "Wait for the candle to close beyond it; prefer more volume than usual."],
  ["Putting the stop exactly on the level", "A little beyond it, so a normal test does not stop you out."],
  ["Drawing twenty lines", "Use a few strong ones: yesterday's high / low, P and the CPR, the opening range, round numbers, VWAP."],
  ["Ignoring the trend", "In a strong uptrend resistance breaks more often and support holds more often; in a downtrend the other way round."],
  ["Expecting a level to hold forever", "Each test uses up the orders waiting there; the third or fourth test often breaks."],
])}

<h2>8. Words used here</h2>
${L.words([
  ["Support", "A price where falls have stopped before, because buyers stepped in.", "₹990 in the range picture."],
  ["Resistance", "A price where rises have stopped before, because sellers stepped in.", "₹1,010 in the range picture."],
  ["Zone", "The few rupees around a level where it usually holds.", "₹989-₹991."],
  ["Breakout / breakdown", "A candle closing beyond resistance (up) or support (down).", "A close at 1,016 above 1,010."],
  ["False breakout", "A move through a level that closes back on the old side.", "A wick to 1,015, a close at 1,007.50."],
  ["Retest", "The price coming back to a level it just broke.", "Back to 1,011 after breaking 1,010."],
  ["Role reversal", "Broken resistance acting as support, or broken support as resistance.", "1,010 held as support on the retest."],
  ["Pivot P, R1, R2, S1, S2", "Levels worked out from yesterday's high, low and close.", "P 1,000.33, R1 1,020.67."],
  ["CPR", "Central pivot range: the two lines TC and BC around P.", "1,000.00-1,000.67, width 0.07 %."],
  ["ATR", "Average true range: one candle's normal high-to-low size.", "₹6 on 5-minute candles."],
  ["Reward : risk", "The room to the target divided by the distance to the stop.", "₹16.33 ÷ ₹9 = 1.8."],
  ["VWAP", "The day's average price, weighted by volume.", "Buy above it, sell below it."],
])}
`,
    }),
};
