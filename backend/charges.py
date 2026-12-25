"""Groww intraday statutory charges for NSE cash MIS.

Rates are the Groww intraday schedule (not a generic approximation):

- Brokerage: ₹20 or 0.1% of the leg's turnover, whichever is lower, never under ₹5, per leg (₹40 max round-trip)
- STT: 0.025% of sell-side turnover only
- NSE transaction charge: 0.00307% of total turnover (Groww's calculator: ₹7.67 on ₹2.5 lakh)
- SEBI turnover fee: 0.0001% of total turnover
- Stamp duty: 0.003% of buy-side turnover only
- GST: 18% of (brokerage + exchange charge + SEBI fee)

`gross_pnl` is (sell_price - buy_price) * qty, which is the round-trip result
whether the buy leg was the entry (long) or the cover (short).
"""
from __future__ import annotations


#: Groww's equity brokerage per executed order: ₹20 or 0.1 % of its value, whichever is lower, at least ₹5.
BROKERAGE_CAP = 20.0
BROKERAGE_PCT = 0.001
BROKERAGE_MIN = 5.0
#: NSE transaction charge on the whole turnover (0.00307 %, as Groww's calculator bills it).
EXCHANGE_PCT = 0.0000307


def leg_brokerage(turnover: float) -> float:
    """One order's brokerage: ₹20 or 0.1 % of its value, whichever is lower, never under ₹5 (₹0 for no order)."""
    if turnover <= 0:
        return 0.0
    return max(BROKERAGE_MIN, min(BROKERAGE_CAP, BROKERAGE_PCT * turnover))


def calculate_charges(buy_price: float, sell_price: float, qty: int) -> dict:
    qty = int(qty)
    buy_turnover = float(buy_price) * qty
    sell_turnover = float(sell_price) * qty
    total_turnover = buy_turnover + sell_turnover

    brokerage_buy = leg_brokerage(buy_turnover)
    brokerage_sell = leg_brokerage(sell_turnover)
    brokerage = brokerage_buy + brokerage_sell

    stt = 0.00025 * sell_turnover
    exchange_charge = EXCHANGE_PCT * total_turnover
    sebi_fee = 0.000001 * total_turnover
    stamp_duty = 0.00003 * buy_turnover
    gst = 0.18 * (brokerage + exchange_charge + sebi_fee)

    total_charges = brokerage + stt + exchange_charge + sebi_fee + stamp_duty + gst
    gross_pnl = (float(sell_price) - float(buy_price)) * qty
    net_pnl = gross_pnl - total_charges

    return {
        "buy_turnover": buy_turnover,
        "sell_turnover": sell_turnover,
        "total_turnover": total_turnover,
        "brokerage_buy": brokerage_buy,
        "brokerage_sell": brokerage_sell,
        "brokerage": brokerage,
        "stt": stt,
        "exchange_charge": exchange_charge,
        "sebi_fee": sebi_fee,
        "stamp_duty": stamp_duty,
        "gst": gst,
        "total_charges": total_charges,
        "gross_pnl": gross_pnl,
        "net_pnl": net_pnl,
    }


#: Delivery (CNC) charges, for the Strategy lab's "hold for N days" (a trade carried overnight is a delivery trade):
#: STT 0.1 % on both legs, stamp duty 0.015 % on the buy, the depository's charge on the sell day.
DELIVERY_STT_PCT = 0.001
DELIVERY_STAMP_PCT = 0.00015
DP_CHARGE = 13.5


def delivery_charges(buy_price: float, sell_price: float, qty: int) -> dict:
    """A delivery round trip's charges (same brokerage, exchange and SEBI fees as intraday; delivery STT, stamp and the
    DP charge, GST on brokerage + exchange + SEBI + DP)."""
    qty = int(qty)
    buy_turnover = float(buy_price) * qty
    sell_turnover = float(sell_price) * qty
    total_turnover = buy_turnover + sell_turnover
    brokerage = leg_brokerage(buy_turnover) + leg_brokerage(sell_turnover)
    stt = DELIVERY_STT_PCT * total_turnover
    exchange_charge = EXCHANGE_PCT * total_turnover
    sebi_fee = 0.000001 * total_turnover
    stamp_duty = DELIVERY_STAMP_PCT * buy_turnover
    dp = DP_CHARGE if sell_turnover > 0 else 0.0
    gst = 0.18 * (brokerage + exchange_charge + sebi_fee + dp)
    total = brokerage + stt + exchange_charge + sebi_fee + stamp_duty + dp + gst
    return {"brokerage": brokerage, "stt": stt, "exchange_charge": exchange_charge, "sebi_fee": sebi_fee,
            "stamp_duty": stamp_duty, "dp_charge": dp, "gst": gst, "total_charges": total,
            "net_pnl": (float(sell_price) - float(buy_price)) * qty - total}


def legs_for(direction: str, entry_price: float, exit_price: float) -> tuple[float, float]:
    """Return (buy_price, sell_price) for a closed long or short."""
    if direction == "LONG":
        return float(entry_price), float(exit_price)
    return float(exit_price), float(entry_price)
