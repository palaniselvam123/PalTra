"""Groww margin parsing for the manual desk wallet."""
from app.brokers.groww_client import parse_margin_payload


def test_margin_payload_reads_cash_and_mis_buying_power():
    parsed = parse_margin_payload(
        {
            "status": "SUCCESS",
            "payload": {
                "clear_cash": 5000,
                "net_margin_used": 35000,
                "equity_margin_details": {
                    "cnc_balance_available": 9000,
                    "mis_balance_available": 1000.5,
                },
            },
        }
    )
    assert parsed["clear_cash"] == 5000.0
    assert parsed["mis_balance_available"] == 1000.5
    assert parsed["cnc_balance_available"] == 9000.0
    assert parsed["net_margin_used"] == 35000.0


def test_margin_payload_accepts_an_unwrapped_body():
    parsed = parse_margin_payload(
        {
            "clear_cash": 96.21,
            "net_margin_used": 1.8,
            "equity_margin_details": {"mis_balance_available": 94.41, "cnc_balance_available": 94.41},
        }
    )
    assert parsed["clear_cash"] == 96.21
    assert parsed["mis_balance_available"] == 94.41


def test_missing_fields_are_zero():
    parsed = parse_margin_payload({"payload": {}})
    assert parsed == {
        "clear_cash": 0.0,
        "mis_balance_available": 0.0,
        "cnc_balance_available": 0.0,
        "net_margin_used": 0.0,
    }


def test_desk_shows_growws_own_balance(monkeypatch):
    """Groww's app shows "Stocks, F&O balance" = cash less the margin open trades block (15 Dec: 19,026.52 cash,
    1,194.19 blocked, 17,832.33 shown). The desk passes that figure on, to the paisa."""
    import asyncio

    from app.services import groww_funds, manual_desk

    raw = {
        "clear_cash": 19026.52,
        "net_margin_used": 1194.19,
        "equity_margin_details": {"cnc_balance_available": 17832.33, "mis_balance_available": 17832.33},
    }

    async def funds():
        return {"connected": True, "funds": parse_margin_payload(raw), "error": None}

    async def summary(_account):
        return {"balance": 100000.0, "open_exposure": 0.0, "unrealised": 0.0}

    from app.services import trade_ledger

    monkeypatch.setattr(groww_funds, "groww_desk_funds", funds)
    monkeypatch.setattr(trade_ledger, "get_account_summary", summary)
    snap = asyncio.run(manual_desk.margin_snapshot())
    assert snap["groww_balance"] == 17832.33
    assert snap["clear_cash"] == 19026.52
    assert snap["net_margin_used"] == 1194.19
