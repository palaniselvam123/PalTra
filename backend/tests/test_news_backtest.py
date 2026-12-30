"""News backtest: past news read with its real minute (news_events.py), picked by tag and traded from then on
(news_picks.py). A fake NSE / Google answers in the shape of the real records; no network, no order."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
from urllib.parse import parse_qs, unquote, urlparse

import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
import news_events
import news_picks
import replay
import run_source
import scalp_picks
from groww_client import IST
from tests.test_cross_picks import _day_rows

Rule = news_picks.NewsRule
GOOD = "bags an order worth Rs 500 crore; profit jumps to a record"       # HIGH_POSITIVE
FAIR = "bags an order worth Rs 20 crore"                                  # MEDIUM_POSITIVE
BAD = "USFDA issues warning letter; profit falls"                         # HIGH_NEGATIVE
PLAIN = "Newspaper publication"                                           # neutral


def _nse(symbol, clock, text, day="2026-11-20", late=0):
    """One record as NSE sends it (see tests/test_announcement_snapshot.py)."""
    at = dt.datetime.fromisoformat(f"{day}T{clock}")
    out = at + dt.timedelta(seconds=late)
    return {"symbol": symbol, "desc": "General Updates", "attchmntText": f"{symbol} Limited {text}", "sm_name": symbol,
            "an_dt": at.strftime("%d-%b-%Y %H:%M:%S"), "exchdisstime": out.strftime("%d-%b-%Y %H:%M:%S"),
            "sort_date": at.strftime("%Y-%m-%d %H:%M:%S"), "attchmntFile": "https://nsearchives.nseindia.com/x.pdf",
            "seq_id": "1", "old_new": None}


class World:
    """A fake NSE and Google News, with every request it was asked."""

    def __init__(self, rows, broken=(), empty=(), rss=None):
        self.rows, self.broken, self.empty, self.rss = rows, set(broken), set(empty), rss or {}
        self.asked: list[str] = []

    def __call__(self, request):
        url = urlparse(str(request.url))
        if url.netloc == "www.nseindia.com" and url.path == "/":
            return httpx.Response(200, text="home")
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.netloc == "news.google.com":
            self.asked.append("google " + q["q"])
            hit = next((v for k, v in self.rss.items() if k in unquote(q["q"])), "")
            return httpx.Response(200, text=f"<rss><channel>{hit}</channel></rss>")
        day = lambda k: dt.datetime.strptime(q[k], "%d-%m-%Y").date().isoformat()  # noqa: E731
        a, b, symbol = day("from_date"), day("to_date"), q.get("symbol")
        self.asked.append(f"nse {symbol or '*'} {a} {b}")
        if not symbol and a in self.broken:
            return httpx.Response(503, text="busy")
        if not symbol and a in self.empty:
            return httpx.Response(200, json=[])
        iso = lambda r: dt.datetime.strptime(r["an_dt"], "%d-%b-%Y %H:%M:%S").date().isoformat()  # noqa: E731
        return httpx.Response(200, json=[r for r in self.rows if a <= iso(r) <= b and (not symbol or r["symbol"] == symbol)])


@pytest.fixture(autouse=True)
def _files(monkeypatch, tmp_path):
    monkeypatch.setenv("NEWS_EVENTS_FILE", str(tmp_path / "news.db"))
    monkeypatch.setattr(news_events, "NSE_GAP_SEC", 0)
    monkeypatch.setattr(news_events, "GOOGLE_GAP_SEC", 0)
    monkeypatch.setattr(news_events, "RETRY_SEC", (0, 0))


async def _read(world, start="2026-11-20", end="2026-11-20", symbols=("AAA", "BBB"), google=False):
    async with httpx.AsyncClient(transport=httpx.MockTransport(world)) as client:
        return await news_events.read(dt.date.fromisoformat(start), dt.date.fromisoformat(end), list(symbols), google, client=client)


# every weekday needs at least one filing, else it is asked for again stock by stock
FILLER = [_nse("ZZZ", "11:00:00", PLAIN, d) for d in ("2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20")]


@pytest.mark.asyncio
async def test_filings_are_tagged_timed_by_nses_release_and_kept():
    world = World([*FILLER, _nse("AAA", "10:12:40", GOOD, late=95), _nse("BBB", "11:00:00", BAD), _nse("AAA", "12:00:00", PLAIN),
                   _nse("CCC", "10:00:00", GOOD), _nse("BBB", "13:00:00", FAIR)])
    found = await _read(world)
    got = [(i["symbol"], i["tag"], i["at"][11:19]) for i in found.items]
    assert got == [("AAA", "HIGH_POSITIVE", "10:14:15"), ("BBB", "HIGH_NEGATIVE", "11:00:00"), ("AAA", None, "12:00:00"),
                   ("BBB", "MEDIUM_POSITIVE", "13:00:00")]
    assert found.counts()["HIGH_POSITIVE"] == 1 and found.counts()["NEUTRAL"] == 1 and not found.failed
    assert found.per_day["2026-11-20"] == {"filings": 6, "yours": 4}
    # One request a day for the whole market, from five days before (a long weekend's news trades on day one).
    assert len(world.asked) == 6 and world.asked[0] == "nse * 2026-11-15 2026-11-15"
    again = World([], broken=["2026-11-20"])
    assert [i["at"] for i in (await _read(again)).items] == [i["at"] for i in found.items]
    assert again.asked == []  # finished days are never asked for twice


@pytest.mark.asyncio
async def test_a_day_nse_fails_or_is_empty_for_is_read_stock_by_stock():
    rows = [*FILLER, _nse("AAA", "10:00:00", GOOD), _nse("BBB", "10:30:00", BAD, "2026-11-18")]
    world = World(rows, broken=["2026-11-20"], empty=["2026-11-18"])
    found = await _read(world)
    assert [(i["symbol"], i["at"][:10]) for i in found.items] == [("BBB", "2026-11-18"), ("AAA", "2026-11-20")]
    assert not found.failed and "2 day(s) were read from NSE stock by stock" in found.notes[0]
    assert [a for a in world.asked if a.startswith("nse AAA")] == ["nse AAA 2026-11-18 2026-11-20"]


@pytest.mark.asyncio
async def test_nse_down_names_the_days_instead_of_showing_no_news():
    days = [f"2026-11-{d}" for d in range(15, 21)]

    class Down(World):
        def __call__(self, request):
            return httpx.Response(403) if "api" in str(request.url) else httpx.Response(200)

    found = await _read(Down([]))
    assert sorted(found.failed) == days and "403" in found.failed["2026-11-20"] and not found.items


@pytest.mark.asyncio
async def test_newspaper_headlines_must_name_the_company_and_old_results_stories_go(monkeypatch):
    from app.services import stock_news

    monkeypatch.setattr(stock_news, "_name_of", lambda s: {"AAA": "Alpha Steel Limited"}.get(s, s))
    item = lambda t, when: (f"<item><title>{t} - Mint</title><link>http://x/{len(t)}</link><source>Mint</source>"  # noqa: E731
                            f"<pubDate>{when}</pubDate></item>")
    rss = {"Alpha Steel": item("Alpha Steel bags order worth Rs 900 crore, shares surge", "Fri, 20 Nov 2026 05:00:00 GMT")
           + item("Beta wins order", "Fri, 20 Nov 2026 05:30:00 GMT")
           + item("Alpha Steel Q2 results: profit jumps 40%", "Fri, 20 Nov 2026 06:00:00 GMT")}
    filed = _nse("AAA", "17:00:00", "", "2026-10-22") | {"desc": "Financial Results"}
    world = World([*FILLER, filed], rss=rss)
    found = await _read(world, symbols=["AAA"], google=True)
    assert [(i["title"], i["tag"], i["at"][11:16]) for i in found.items] == [
        ("Alpha Steel bags order worth Rs 900 crore, shares surge", "HIGH_POSITIVE", "10:30")]
    assert sum(a.startswith("google") for a in world.asked) == 2  # the two weeks the days touch
    monkeypatch.setattr(news_events, "GOOGLE_MAX_REQUESTS", 3)
    with pytest.raises(ValueError, match="at most 3"):
        await _read(world, symbols=["B1", "B2"], google=True)


# ---- the picks ----
MON, FRI = dt.date(2026, 11, 23), dt.date(2026, 11, 20)


def _frames(price=lambda i: 100.0, names=("AAA", "BBB", "CCC"), days=(FRI, MON)):
    return {n: pd.DataFrame([r for d in days for r in _day_rows(d, price)]) for n in names}


def _e(symbol, at, tag="HIGH_POSITIVE"):
    return {"symbol": symbol, "at": f"{at}+05:30", "tag": tag, "title": f"{symbol} news", "url": "u", "source": "NSE"}


def test_each_stock_is_picked_once_from_the_minute_its_news_could_be_traded():
    rule = Rule(events=[
        _e("CCC", "2026-11-20T14:00:00"),                    # Friday's session: Monday must not trade it
        _e("BBB", "2026-11-21T18:00:00", "MEDIUM_NEGATIVE"),  # Saturday: Monday 09:20
        _e("AAA", "2026-11-23T10:12:40"),
        _e("AAA", "2026-11-23T11:00:00", "HIGH_NEGATIVE"),    # its first news counts
        _e("CCC", "2026-11-23T14:50:00"),                    # after `last` (14:45)
    ])
    picks = scalp_picks.picks_for_day(_frames(), MON, rule)
    assert [(p["symbol"], p["at"], p["side"], p["tag"]) for p in picks] == [
        ("BBB", "09:20", "SHORT", "MEDIUM_NEGATIVE"), ("AAA", "10:14", "LONG", "HIGH_POSITIVE")]
    assert "Medium negative news 21 Nov 18:00: BBB news" == picks[0]["why"]
    assert news_picks.orders_on_arm(rule, picks) == {"BBB": ("SHORT", "NEWS:MEDIUM_NEGATIVE"), "AAA": ("LONG", "NEWS:HIGH_POSITIVE")}
    assert replay.pick_sources(rule, picks) == {"BBB": "News", "AAA": "News"}

    fade = Rule(events=rule.events, enter="AGAINST")
    assert [p["side"] for p in news_picks.picks_for_day(_frames(), MON, fade)] == ["LONG", "SHORT"]
    assert news_picks.orders_on_arm(fade, picks)["AAA"][1] == "NEWS_FADE:HIGH_POSITIVE"
    wait = Rule(events=rule.events, enter="WAIT")
    assert news_picks.orders_on_arm(wait, picks) == {} and news_picks.only_news(wait, picks) == set()
    assert [p["symbol"] for p in news_picks.picks_for_day(_frames(), MON, Rule(events=rule.events, overnight=False))] == ["AAA"]
    assert [p["symbol"] for p in news_picks.picks_for_day(_frames(), MON, Rule(events=rule.events, session=False))] == ["BBB"]
    assert [p["symbol"] for p in news_picks.picks_for_day(_frames(), MON, Rule(events=rule.events, tags=["HIGH_NEGATIVE"]))] == ["AAA"]


def test_news_on_a_holiday_is_traded_the_next_morning():
    thu, holiday = dt.date(2026, 11, 19), FRI
    rule = Rule(events=[_e("AAA", f"{holiday}T11:00:00"), _e("BBB", f"{thu}T16:00:00"), _e("CCC", f"{thu}T15:00:00")])
    picks = news_picks.picks_for_day(_frames(days=(thu, MON)), MON, rule)
    assert [(p["symbol"], p["at"]) for p in picks] == [("BBB", "09:20"), ("AAA", "09:20")]


def test_the_filters_leave_a_stock_out_with_the_reason():
    events = [_e("AAA", "2026-11-23T10:00:00"), _e("BBB", "2026-11-23T10:01:00"), _e("CCC", "2026-11-23T10:02:00")]
    rising = _frames(lambda i: 100.0 + max(0, i - 44))  # +1 a minute from 09:59
    rule = Rule(events=events, delay=5, max_move=2.0)
    assert news_picks.picks_for_day(rising, MON, rule) == []
    assert "already moved" in rule.left_out["2026-11-23"][0]["why"]
    down = Rule(events=[{**e, "tag": "HIGH_NEGATIVE"} for e in events], delay=5, max_move=2.0, top_n=2)
    assert len(news_picks.picks_for_day(rising, MON, down)) == 2  # it moved against the news: not chased
    assert "already picked" in down.left_out["2026-11-23"][0]["why"]
    dear = Rule(events=events, price_max=50)
    assert news_picks.picks_for_day(_frames(), MON, dear) == [] and "outside your range" in dear.left_out["2026-11-23"][0]["why"]


def test_a_stock_whose_price_goes_the_other_way_is_skipped():
    falling = _frames(lambda i: 100.0 - max(0, i - 44) * 0.1)  # 0.1 a minute down from 10:00
    good, bad = [_e("AAA", "2026-11-23T10:05:00")], [_e("AAA", "2026-11-23T10:05:00", "HIGH_NEGATIVE")]

    def picked(events, **more):
        rule = Rule(events=events, **more)
        return [p["side"] for p in news_picks.picks_for_day(falling, MON, rule)], rule.left_out["2026-11-23"]

    assert picked(good)[0] == ["LONG"]                                   # off by default
    sides, left = picked(good, max_against=0.5)
    assert sides == [] and left[0]["why"] == "price was falling: 0.70% in 15 minutes"  # out at 10:07, against 09:52
    assert picked(good, max_against=1.0)[0] == ["LONG"]                  # it fell less than that
    assert picked(bad, max_against=0.5)[0] == ["SHORT"]                  # bad news, falling price: they agree
    assert picked(good, max_against=0.5, enter="AGAINST")[0] == ["SHORT"]  # judged on the order's side, not the news'
    assert "price was rising" not in str(picked(bad, max_against=0.5)[1])
    assert len(picked(good, max_against=0.5, enter="WAIT")[0]) == 1      # the bot picks its own side: not read


def test_at_the_open_the_other_way_is_read_from_the_last_close():
    frames = _frames()
    today = frames["AAA"]["ts"] >= int(dt.datetime.combine(MON, dt.time(0, 0), tzinfo=IST).timestamp())
    frames["AAA"].loc[today, "close"] = 98.0  # opened 2% under Friday's close
    rule = Rule(events=[_e("AAA", "2026-11-23T08:00:00")], max_against=1.0)
    assert news_picks.picks_for_day(frames, MON, rule) == []
    assert rule.left_out["2026-11-23"][0]["why"] == "price was falling: 2.00% since the last close"


def test_the_rule_survives_a_resume_and_only_needed_news_is_kept():
    items = [{"symbol": "AAA", "at": f"2026-11-23T{t}+05:30", "tag": tag, "title": "x", "detail": "y", "url": "u", "source": "NSE"}
             for t, tag in (("10:00:00", "HIGH_POSITIVE"), ("10:30:00", "HIGH_POSITIVE"), ("16:00:00", "HIGH_POSITIVE"),
                            ("11:00:00", "LOW_POSITIVE"), ("11:10:00", None))]
    kept = news_picks.keep_events(items, ["HIGH_POSITIVE"])
    assert [e["at"][11:16] for e in kept] == ["10:00", "16:00"]
    rule = Rule(tags=["HIGH_POSITIVE"], enter="AGAINST", delay=3, hold_min=30, only=False, max_move=1.5, max_against=0.4, qty=7,
                until=dt.time(14, 0), events=kept, scan_list=["AAA"], overnight=False)
    back = scalp_picks.rule_from_dict(json.loads(json.dumps(rule.as_dict())))
    assert back == rule
    assert run_source.describe({"scalp_pick": rule.as_dict()})["label"] == "News backtest"


# ---- the whole run ----
async def _play(monkeypatch, tmp_path, rule, symbols, price, settings=None):
    import database
    import replay as replay_mod
    from database import session_factory
    from models import ReplayRun, TradeLog

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    database.reset_engine()
    database.init_db()

    async def fake_fetch(broker, symbol, start, end):  # noqa: ARG001
        return pd.DataFrame(_day_rows(FRI, lambda i: price(i - 375)) + _day_rows(MON, price))

    monkeypatch.setattr(replay_mod, "fetch_frame", fake_fetch)
    monkeypatch.setattr(replay_mod, "SESSION_END", dt.time(12, 0))
    monkeypatch.setattr(replay_mod, "STEP_SECONDS", 60)
    monkeypatch.setattr(replay_mod, "CPU_SHARE", 1000.0)
    monkeypatch.setattr(replay_mod, "LOOP_SECONDS", 0.01)
    session = replay_mod.ReplaySession()
    await session.begin(object(), symbols, MON, dt.time(9, 20), 1_000_000, end_day=MON,
                        settings={"qty": 10, "use_stop": False, **(settings or {})}, rule=rule)
    for _ in range(1200):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    assert "events" not in session.info()["pick_rule"]  # asked for every second: never the whole headline list
    with session_factory()() as s:
        run = s.get(ReplayRun, session.run_id)
        saved = json.loads(run.settings)["scalp_pick"]
        trades = s.query(TradeLog).filter(TradeLog.run_id == run.id).order_by(TradeLog.entry_time).all()
        s.expunge_all()
    detail = replay_mod.get_run(session.run_id)
    database.reset_engine()
    return saved, trades, detail


@pytest.mark.asyncio
async def test_a_run_trades_each_headline_at_its_minute_and_adds_up_the_tags(monkeypatch, tmp_path):
    rule = Rule(qty=7, events=[_e("BBB", "2026-11-21T18:00:00", "MEDIUM_NEGATIVE"), _e("AAA", "2026-11-23T10:12:40")])
    saved, trades, detail = await _play(monkeypatch, tmp_path, rule, ["AAA", "BBB"], lambda i: 1000.0 + 0.05 * i)
    got = [(t.symbol, t.direction, t.entry_reason, t.qty, t.entry_time.strftime("%H:%M")) for t in trades]
    assert got[0][:4] == ("BBB", "SHORT", "NEWS:MEDIUM_NEGATIVE", 7) and "09:20" <= got[0][4] <= "09:22"
    assert got[1][:4] == ("AAA", "LONG", "NEWS:HIGH_POSITIVE", 7) and "10:14" <= got[1][4] <= "10:16"
    assert len(got) == 2
    assert saved["kind"] == "NEWS" and all(p["result"].startswith("opened") for p in saved["picks"][MON.isoformat()])
    tags = {t["tag"]: t for t in detail["news"]["tags"]}
    assert tags["HIGH_POSITIVE"]["wins"] == 1 and tags["HIGH_POSITIVE"]["gross"] > 0
    assert tags["MEDIUM_NEGATIVE"]["wins"] == 0 and tags["MEDIUM_NEGATIVE"]["gross"] < 0
    rows = detail["news"]["headlines"]
    assert [r["symbol"] for r in rows] == ["BBB", "AAA"] and rows[1]["title"] == "AAA news" and rows[1]["trades"] == 1
    assert detail["news"]["other"] is None
    assert "events" not in detail["settings"]["scalp_pick"] and detail["source"]["code"] == "NEWS"


@pytest.mark.asyncio
async def test_only_the_news_trades_and_the_hold_time_closes_it(monkeypatch, tmp_path):
    import math

    wave = lambda i: 1000.0 + 8 * math.sin(i / 9)  # noqa: E731 - many SMA crosses the bot would trade
    events = [_e("AAA", "2026-11-23T10:00:00")]
    settings = {"cross_exit": False}
    _, trades, _ = await _play(monkeypatch, tmp_path, Rule(events=events, hold_min=15), ["AAA"], wave, settings)
    assert [t.entry_reason for t in trades] == ["NEWS:HIGH_POSITIVE"]
    assert trades[0].exit_reason == news_picks.HOLD_EXIT
    held = (trades[0].exit_time - trades[0].entry_time).total_seconds() / 60
    assert 15 <= held <= 17
    (tmp_path / "b").mkdir()
    _, free, detail = await _play(monkeypatch, tmp_path / "b", Rule(events=events, hold_min=15, only=False), ["AAA"], wave, settings)
    assert len(free) > 1 and detail["news"]["other"]["trades"] >= 1


# ---- the routes ----
def test_the_page_reads_the_news_and_starts_the_run(monkeypatch, tmp_path):
    import database

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    database.reset_engine()
    database.init_db()
    started = []

    async def fake_start(bot, names, day, end_day, *a, **k):
        started.append((bot, names, day, end_day, k["rule"]))
        return {"status": "LOADING"}

    items = news_events.score([{"symbol": "AAA", "title": GOOD, "detail": None, "url": "u", "at": "2026-11-20T10:00:00+05:30", "source": "NSE"},
                               {"symbol": "BBB", "title": BAD, "detail": None, "url": "u", "at": "2026-11-20T11:00:00+05:30", "source": "NSE"}])
    found = news_events.Found(items=items, per_day={"2026-11-20": {"filings": 500, "yours": 2}})

    async def fake_read(start, end, symbols, google=False, on_step=None, should_stop=None, client=None):  # noqa: ARG001
        if on_step:
            on_step(1, 2, "NSE filings")
        return found

    monkeypatch.setattr(news_events, "read", fake_read)
    monkeypatch.setattr(news_events, "_reader", None)
    monkeypatch.setattr(main, "_start_trend_picks", fake_start)
    monkeypatch.setattr(main, "_refuse_desk_replay_in_market", lambda: None)
    body = {"date": "2026-11-20", "end_date": "2026-11-20", "universe": ["aaa", "BBB"]}
    with TestClient(main.app) as client:
        assert client.post("/api/news-backtest/read", json={**body, "universe": []}).status_code == 400
        assert client.post("/api/news-backtest/read", json=body).status_code == 200
        for _ in range(50):
            view = client.get("/api/news-backtest").json()
            if view["status"] == "DONE":
                break
        assert view["counts"]["HIGH_POSITIVE"] == 1 and [i["symbol"] for i in view["items"]] == ["BBB", "AAA"]

        post = lambda **k: client.post("/api/replay/news", json={**body, **k})  # noqa: E731
        assert post(tags=[]).status_code == 400
        assert post(overnight=False, session=False).status_code == 400
        assert post(last="15:20").status_code == 400
        assert post(tags=["LOW_POSITIVE"]).status_code == 400  # no such news in those days
        got = post(tags=["HIGH_POSITIVE"], bot=2, hold_min=30)
        assert got.status_code == 200, got.text
        assert got.json()["headlines"] == 1 and "1 high positive" in got.json()["notes"][0]
        bot, names, _, _, rule = started[-1]
        assert bot == 2 and names == ["AAA"] and rule.scan_list == ["AAA", "BBB"] and rule.hold_min == 30
        found.failed["2026-11-20"] = "answered 403"
        refused = post()
        assert refused.status_code == 502 and "would look as if there was no news" in refused.json()["detail"]
    assert main._queue_route_model("/api/replay/news") is main.NewsPickStart
    assert main.NewsPickStart.model_fields["with_armed"].default is False
    database.reset_engine()


def test_news_entries_pass_the_other_only_rules():
    import skip_log
    import trend_trade

    assert news_picks.WHY_AGAINST.startswith(trend_trade.PASS_REASONS) and news_picks.WHY_WITH.startswith(trend_trade.PASS_REASONS)
    assert skip_log.reasons_of("only the news opens trades on this stock in this backtest")[0]["code"] == "only_rule"
    assert dt.datetime.now(IST).tzinfo is not None
