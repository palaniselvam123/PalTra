"""Groww's chart indicators as entry checks and exits (indicator_lib.py)."""
from __future__ import annotations

from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest

import indicator_lib as lib
import strategy_lab as lab
from tests.test_strategy_lab import D1, D2, _cfg, _tape


def _candles(closes, start=1_765_251_900, step=300) -> pd.DataFrame:
    c = np.asarray(closes, dtype=float)
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame(
        {
            "ts": start + np.arange(len(c)) * step,
            "open": o,
            "high": np.maximum(o, c) + 0.2,
            "low": np.minimum(o, c) - 0.2,
            "close": c,
            "volume": np.cumsum(np.full(len(c), 500)),
        }
    )


def _random(n=1500, seed=3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return _candles(1000 + np.cumsum(rng.normal(0, 2, n)))


def test_the_catalogue_explains_every_indicator():
    rows = lib.catalog()
    assert len(rows) >= 40 and len({r["key"] for r in rows}) == len(rows)
    for r in rows:
        assert r["label"] and len(r["about"]) > 30 and r["reads"] and r["group"] in lib.GROUPS
    assert "chop" in lib.KEYS and "chop" not in lib.EXIT_KEYS  # no direction: an entry check, never an exit


def test_a_steady_rise_reads_bullish_and_a_steady_fall_bearish():
    up = lib.read(_candles(1000 + np.arange(400) * 1.5 + np.sin(np.arange(400)) * 0.3))
    down = lib.read(_candles(1600 - np.arange(400) * 1.5 + np.sin(np.arange(400)) * 0.3))
    # timing tools that cross their own signal line flip inside a trend; the rest must name the trend
    timing = {"stoch", "stochrsi", "smi", "kst", "rvgi", "fisher", "trix", "hma", "keltner", "obv", "pvt", "adl", "chaikin", "eom", "dpo", "crsi", "dema", "tema"}
    for key in set(lib.KEYS) - timing:
        assert up[key][0][-1], f"{key} should be bullish in a rise"
        if key != "chop":
            assert not up[key][1][-1] and down[key][1][-1] and not down[key][0][-1], key


def test_no_indicator_looks_ahead():
    frame = _random()
    whole, part = lib.read(frame), lib.read(frame.iloc[:1000])
    for key in lib.KEYS:
        for side in (0, 1):
            assert np.array_equal(whole[key][side][400:1000], part[key][side][400:1000]), key


def test_bad_candles_never_raise():
    frame = _random(300)
    frame.loc[50:60, ["high", "low", "close"]] = np.nan
    frame["volume"] = 0
    got = lib.read(frame)
    assert set(got) == set(lib.KEYS) and all(len(v[0]) == 300 for v in got.values())
    assert lib.read(None) == {} and lib.read(frame.iloc[:0]) == {}


def test_the_lists_are_checked_and_kept_in_catalogue_order():
    assert lib.clean("mfi, CCI ,mfi") == "cci,mfi"
    assert lib.clean("") == "" and lib.clean(None) == ""
    with pytest.raises(ValueError, match="not an indicator"):
        lib.clean("cci,nope")
    with pytest.raises(ValueError, match="cannot close a trade"):
        lib.clean("chop", exits=True)
    with pytest.raises(ValueError, match="At most"):
        lib.clean(",".join(lib.KEYS))
    assert lib.entry_keys(NS(ind_entry="psar,junk,cci")) == ["cci", "psar"]
    assert not lib.entry_on(NS()) and not lib.exit_on(NS(ind_exit=None))


def test_entry_check_and_exit_read_the_last_closed_candle():
    rise = _candles(1000 + np.arange(300) * 1.5)
    cfg = NS(ind_entry="roc,dmi", ind_exit="roc")
    assert lib.entry_reason(rise, "LONG", cfg) is None
    why = lib.entry_reason(rise, "SHORT", cfg)
    assert why.startswith("Indicators:") and "Rate of Change" in why and "not bearish" in why
    assert lib.entry_reason(None, "LONG", cfg) == "Indicators: no closed candles yet"
    assert lib.entry_reason(rise, "SHORT", NS()) is None  # nothing ticked
    # the exit fires only on the candle the indicator turns against the trade
    assert lib.exit_note(rise, "LONG", cfg) is None
    turn = _candles(np.r_[1000 + np.arange(200) * 1.5, 1300 - np.arange(1, 12) * 4.0])
    notes = [lib.exit_note(turn.iloc[:n], "LONG", cfg) for n in range(200, len(turn) + 1)]
    fired = [n for n in notes if n]
    assert len(fired) == 1 and "Rate of Change" in fired[0] and "turned bearish" in fired[0]
    assert lib.exit_note(turn, "SHORT", cfg) is None


def test_the_lab_answers_every_indicator_and_round_trips_the_bots_lists():
    trades, settings = lab.analyze_stock("TEST", _tape(), _cfg(), [D1, D2])
    first = trades[0]
    for key in lib.KEYS:
        assert isinstance(first["checks"][f"i_{key}"], bool)
    assert all(f"i_{key}" in first["exits"] for key in lib.EXIT_KEYS) and "i_chop" not in first["exits"]
    for t in trades:
        for key in lib.EXIT_KEYS:
            hit = t["exits"][f"i_{key}"]
            assert hit is None or t["entry_ts"] <= hit[0] < t["square"][0]
    cfg = _cfg(ind_entry="cci,mfi", ind_exit="psar")
    choice = lab.choice_from_cfg(cfg)
    assert {"i_cci", "i_mfi"} <= set(choice["entries"]) and "i_psar" in choice["exits"]
    back = lab.settings_for_choice(lab.clean_choice(choice), settings)
    assert back["ind_entry"] == "cci,mfi" and back["ind_exit"] == "psar"
    assert lab.settings_for_choice(lab.clean_choice({}), settings)["ind_entry"] == ""
    assert {"ind_entry", "ind_exit"} <= lab.played_fields()
    assert lab.EXIT_REASONS["i_psar"] == lib.REASON
    # an indicator entry check refuses the trades it disagrees with
    plain = lab.evaluate(trades, {"entries": [], "exits": ["cross"], "stop": "NONE"}, settings)
    picked = lab.evaluate(trades, {"entries": ["i_cci"], "exits": ["cross"], "stop": "NONE"}, settings)
    assert picked["totals"]["trades"] <= plain["totals"]["trades"]


def test_recommend_tries_the_indicators_alone_and_together(monkeypatch):
    monkeypatch.setattr(lab, "SEARCH_MIN_TRADES", 1)
    trades, settings = lab.analyze_stock("TEST", _tape(), _cfg(), [D1, D2])
    rec = lab.recommend(trades, {"entries": ["i_cci"], "exits": ["cross"], "stop": "ATR"}, settings)
    names = {(r["kind"], r["name"]) for r in rec["rows"]}
    assert ("entry", "i_mfi") in names and ("exit", "i_psar") in names and ("exit", "i_chop") not in names
    ind = rec["indicators"]
    assert ind["base"]["entries"] == [] and len(ind["singles"]) == len(lib.KEYS)  # its own indicator checks taken off first
    assert ind["combos"] and all(2 <= len(r["keys"]) <= lab.COMBO_SIZE for r in ind["combos"])
    assert len(ind["combos"]) <= lab.COMBO_ROWS and ind["tried"] >= len(lib.KEYS)
    for r in ind["singles"] + ind["combos"]:
        assert r["entries"] == sorted(f"i_{k}" for k in r["keys"]) and len(r["halves"]) == 2
        assert r["delta_net"] == round(r["net"] - ind["base"]["net"], 2)
        assert r["holds"] == (r["halves"][0] > ind["base"]["halves"][0] and r["halves"][1] > ind["base"]["halves"][1])
    got = [r["net"] for r in ind["singles"] if not r["few"]]
    assert got == sorted(got, reverse=True)
    assert ind["split"] == D2.isoformat() and {c["key"] for c in ind["catalog"]} == set(lib.KEYS)
    if ind["best"]:
        assert ind["best"]["net"] > ind["base"]["net"]
    assert "holds" in rec["best"] and rec["best"]["split"] == D2.isoformat()
