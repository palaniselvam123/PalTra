import datetime as dt

import stock_net_learned as snl


def test_note_view_stale_and_drop(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_NET_LEARNED_FILE", str(tmp_path / "learned.json"))
    snl.note(2, "sbin", {"first": "2026-12-10", "last": "2026-11-12", "days": 18, "source": "replay",
                         "runs": [212, 215], "values": {"stock_day_net": True, "stock_day_net_start": 500, "x": "bad"}})
    out = snl.view(2, dt.date(2026, 12, 16))
    row = out["rows"]["SBIN"]
    assert (row["first"], row["last"]) == ("2026-11-12", "2026-12-10")
    assert row["runs"] == [212, 215] and row["values"] == {"stock_day_net": True, "stock_day_net_start": 500}
    assert row["age_days"] == 6 and row["stale"] is False
    assert snl.view(2, dt.date(2026, 12, 25))["rows"]["SBIN"]["stale"] is True
    assert snl.view(3, dt.date(2026, 12, 16))["rows"] == {}
    snl.drop(2, "SBIN")
    assert snl.view(2)["rows"] == {}


def test_bot_of_config():
    assert [snl.bot_of_config(c) for c in (1, 2, 3, 6, 7)] == [1, None, 2, 5, None]


def test_routes_note_and_view(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_NET_LEARNED_FILE", str(tmp_path / "learned.json"))
    import asyncio

    import main

    body = main.StockNetLearned(bot=1, symbol="sbin", first="2026-12-01", last="2026-12-10", days=8,
                                source="market", runs=[], values={"stock_day_loss": 1000})
    row = asyncio.run(main.stock_net_learned_note(body))
    assert row["source"] == "market" and row["saved_at"]
    view = asyncio.run(main.stock_net_learned_view(bot=1))
    assert "SBIN" in view["rows"]
