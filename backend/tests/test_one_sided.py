"""One-sided stocks (one_sided.py): locked / near a circuit / one side only / one side heavy, live and past."""
import one_sided
from app.services.active_stocks import row_from_quote


def row(symbol="A", ltp=100.0, buy=500, sell=500, up=None, down=None, **more):
    return {"symbol": symbol, "ltp": ltp, "buy_qty": buy, "sell_qty": sell, "upper_circuit": up,
            "lower_circuit": down, "value_cr": 10.0, **more}


def test_groups_strongest_first():
    assert one_sided.classify(row(ltp=110.0, buy=9000, sell=0, up=110.0, down=90.0)) == "LOCKED_UP"
    assert one_sided.classify(row(ltp=90.0, buy=0, sell=9000, up=110.0, down=90.0)) == "LOCKED_DOWN"
    # Only one side waiting, but the circuit price is not known (older saved scans): not called locked.
    assert one_sided.classify(row(buy=9000, sell=0)) == "ONLY_BUYERS"
    assert one_sided.classify(row(buy=0, sell=9000)) == "ONLY_SELLERS"
    # One side only, price not at the circuit.
    assert one_sided.classify(row(ltp=105.0, buy=9000, sell=0, up=110.0)) == "ONLY_BUYERS"
    assert one_sided.classify(row(ltp=108.5, up=110.0, down=90.0)) == "NEAR_UP"
    assert one_sided.classify(row(ltp=91.0, up=110.0, down=90.0)) == "NEAR_DOWN"
    assert one_sided.classify(row(buy=950, sell=50)) == "HEAVY_BUY"
    assert one_sided.classify(row(buy=50, sell=950)) == "HEAVY_SELL"
    assert one_sided.classify(row(buy=600, sell=400, up=110.0, down=90.0)) is None
    assert one_sided.classify(row(buy=None, sell=None)) is None
    assert one_sided.classify(row(buy=850, sell=150), heavy=80) == "HEAVY_BUY"


def test_quote_reads_circuit_and_keeps_one_sided_quantities():
    quote = {"last_price": 110.0, "volume": 5000, "ohlc": {"close": 100.0, "open": 101.0, "high": 110.0, "low": 100.5},
             "total_buy_quantity": 80000, "total_sell_quantity": 0,
             "upper_circuit_limit": 110.0, "lower_circuit_limit": 90.0}
    r = row_from_quote("LOCKD", quote, None, 0.5)
    assert r.buy_share is None            # the other readers still see "unknown"
    assert (r.buy_qty, r.sell_qty) == (80000, 0)
    assert (r.upper_circuit, r.lower_circuit) == (110.0, 90.0)
    out = one_sided.live([r.as_dict()])
    assert out[0]["kind"] == "LOCKED_UP" and out[0]["buy_pct"] == 100.0 and out[0]["to_upper_pct"] == 0.0


def test_live_sorts_strongest_then_money():
    rows = [row("H", buy=950, sell=50, value_cr=500.0), row("L", ltp=110.0, buy=9, sell=0, up=110.0, value_cr=1.0),
            row("N", buy=500, sell=500)]
    out = one_sided.live(rows)
    assert [r["symbol"] for r in out] == ["L", "H"]


class FakeHistory:
    """Saved Most active scans every 10 minutes 10:00-15:20 on two days."""

    def __init__(self, book):
        self.book = book  # {day: {(h, m): [rows]}}
        self.metas, self.by_id = {}, {}
        n = 0
        for day, scans in book.items():
            self.metas[day] = []
            for t in sorted(scans):
                n += 1
                self.metas[day].append({"id": n, "as_of": f"{day}T{t[0]:02d}:{t[1]:02d}:00+05:30"})
                self.by_id[n] = scans[t]

    def days(self, kind, limit=20):
        return [{"day": d} for d in sorted(self.book, reverse=True)][:limit]

    def runs(self, day, kind):
        return self.metas.get(day, [])

    def get(self, run_id):
        return {"rows": self.by_id[run_id]}


def times():
    return [(h, m) for h in range(10, 16) for m in range(0, 60, 10) if (h, m) <= (15, 20)]


def test_past_follows_price_after_first_read_and_next_day():
    one_sided._cache.clear()
    d1, d2 = "2026-11-10", "2026-11-11"

    def day1(t):
        mins = t[0] * 60 + t[1]
        if mins < 11 * 60:
            up = row("UP", ltp=100.0)
        else:
            up = row("UP", ltp=100.0 + (mins - 660) * 0.01, buy=9000, sell=0)   # buyers only from 11:00, rising
        return [up, row("FLAT", ltp=50.0)]

    hist = FakeHistory({
        d1: {t: day1(t) for t in times()},
        d2: {t: [row("UP", ltp=106.0), row("FLAT", ltp=50.0)] for t in times()},
    })
    out = one_sided.past(days=1, history=hist)
    assert [d["day"] for d in out["days"]] == [d2]   # only the newest day; d2 is flat
    out = one_sided.past(days=1, day=d1, history=hist)
    rows = out["rows"]
    assert len(rows) == 1
    r = rows[0]
    assert (r["symbol"], r["side"], r["kind"], r["first_at"]) == ("UP", "BUY", "ONLY_BUYERS", "11:00")
    assert r["after_30"] == 0.3 and r["after_60"] == 0.6
    assert r["close_pct"] > 2.5
    assert r["next_day"] == d2 and r["next_day_pct"] == 6.0
    s = out["summary"][0]
    assert s["kind"] == "ONLY_BUYERS" and s["kept_going_pct"] == 100.0 and s["next_day_up_pct"] == 100.0
    assert any("no circuit prices" in a for a in out["answer"])


def test_routes_answer(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.api import routes_scalp
    from app.main import app
    from app.services.active_stocks import active_scanner

    monkeypatch.setenv("SCAN_HISTORY_FILE", str(tmp_path / "scan_history.db"))
    monkeypatch.setattr(routes_scalp, "_groww_session", lambda: None)
    quote = {"last_price": 90.0, "volume": 5000, "ohlc": {"close": 100.0}, "total_buy_quantity": 0,
             "total_sell_quantity": 7000, "upper_circuit_limit": 110.0, "lower_circuit_limit": 90.0}
    monkeypatch.setattr(active_scanner, "rows", [row_from_quote("DOWN", quote, None, 0.5)])
    client = TestClient(app)
    body = client.get("/api/scalp/one-sided").json()
    assert body["rows"][0]["kind"] == "LOCKED_DOWN" and body["with_circuit"] == 1
    past = client.get("/api/scalp/one-sided/past", params={"days": 3}).json()
    assert past["rows"] == [] and past["answer"]
    assert client.get("/api/scalp/one-sided", params={"heavy": 10}).status_code == 422
