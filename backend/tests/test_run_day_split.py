"""A backtest's profit days and loss days each added up on their own (replay._totals). Arithmetic only."""
from __future__ import annotations

import replay


def _days(rows):
    out, running = [], 0.0
    for i, (gross, charges) in enumerate(rows):
        net = gross - charges
        running += net
        out.append({"date": f"2026-12-0{i + 1}", "trades": 1, "wins": int(gross > 0), "losses": int(gross < 0),
                    "profit": max(gross, 0.0), "loss": min(gross, 0.0), "charges": charges, "net": net, "gross": gross,
                    "cumulative": running})
    return out


def test_profit_days_and_loss_days_are_added_up_apart():
    t = replay._totals(_days([(10000.0, 0.0), (-5000.0, 0.0), (4000.0, 0.0)]))
    assert (t["day_profit"], t["day_loss"], t["net"]) == (14000.0, -5000.0, 9000.0)
    assert (t["day_profit_gross"], t["day_loss_gross"], t["green_days_gross"], t["red_days_gross"]) == (14000.0, -5000.0, 2, 1)


def test_a_day_charges_turn_red_counts_on_its_own_side():
    t = replay._totals(_days([(100.0, 150.0), (500.0, 50.0), (0.0, 0.0)]))
    assert (t["day_profit_gross"], t["day_loss_gross"], t["green_days_gross"], t["red_days_gross"]) == (600.0, 0.0, 2, 0)
    assert (t["day_profit"], t["day_loss"], t["green_days"], t["red_days"]) == (450.0, -50.0, 1, 1)
    assert round(t["day_profit"] + t["day_loss"], 2) == t["net"]


def test_no_days():
    t = replay._totals([])
    assert (t["day_profit"], t["day_loss"], t["net"]) == (0.0, 0.0, 0)
