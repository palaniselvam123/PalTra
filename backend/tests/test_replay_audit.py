"""Backtest auditor (tests/replay_audit.py): no rule reads the future, backtests trade what the live engine trades,
and the same backtest gives the same trades twice. Tests only: local fills, made-up candles, no network.

The everyday run checks a handful of set-ups. The whole sweep (every switch and choice of the Settings model, the
set-ups and random mixes) takes a few core-hours:

    AUDIT_SEEDS=1 python -m pytest tests/test_replay_audit.py -k sweep -s -n auto
"""
from __future__ import annotations

import datetime as dt
import os

import pytest

from tests import replay_audit as ra


@pytest.fixture(autouse=True)
def _own_db(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/audit.db")
    import database

    database.reset_engine()
    database.init_db()
    monkeypatch.setattr("strategy_engine._schedule_whatsapp", lambda msg: None)
    yield
    database.reset_engine()


def _say(findings) -> str:
    return "\n".join(str(f) for f in findings)


# ------------------------------------------------------------------------------------------- the harness itself


def test_the_tapes_are_the_same_for_a_seed_and_differ_only_after_the_cut():
    a, b = ra.tapes(3), ra.tapes(3)
    cut = ra.cut_for(3)
    other = ra.other_future(a, cut, 3)
    for symbol in a:
        assert a[symbol].equals(b[symbol])
        before = a[symbol][a[symbol]["ts"] < int(cut.timestamp())]
        assert other[symbol].iloc[: len(before)].equals(before)
        after = other[symbol].iloc[len(before):]
        assert len(after) and not after["close"].reset_index(drop=True).equals(
            a[symbol].iloc[len(before):]["close"].reset_index(drop=True))
        day = after[after["ts"] >= int(dt.datetime.combine(ra.DAY, ra.OPEN, tzinfo=cut.tzinfo).timestamp())]
        assert day["volume"].is_monotonic_increasing  # Groww's running total never falls inside a day


def test_every_switch_of_the_settings_model_gets_a_case():
    import main
    from models import BotConfig

    cases = ra.switches()
    assert len(cases) > 150
    columns = {c.name for c in BotConfig.__table__.columns}
    for name, settings in {**cases, **ra.RECIPES}.items():
        unknown = set(settings) - columns
        assert not unknown, f"{name}: no such setting {unknown}"
        main.ConfigUpdate(**settings)  # the values pass the Settings page's own checks
    stale = [k for k in ra.NEEDS if k not in main.ConfigUpdate.model_fields]
    assert not stale, f"NEEDS names settings that no longer exist: {stale}"


@pytest.mark.asyncio
async def test_the_auditor_catches_a_rule_that_reads_the_future(monkeypatch):
    """A planted bug: a signal is taken only when the day will end its way. FUTURE must see it."""
    from replay import ReplayEngine

    real = ReplayEngine.apply_signal

    async def knows_the_close(self, signal, frame, *a, **k):
        last = float(self.feed._arrays[self._focus]["close"][-1])
        now = float(frame["close"].iloc[-1])
        if (signal == "BULLISH") != (last > now):
            return "ignored — planted"
        return await real(self, signal, frame, *a, **k)

    monkeypatch.setattr(ReplayEngine, "apply_signal", knows_the_close)
    findings = await ra.audit("planted", {}, 1, checks=("FUTURE",), until=dt.time(11, 30))
    assert any(f.check == "FUTURE" for f in findings), "the planted look-ahead was not caught"


@pytest.mark.asyncio
async def test_the_auditor_catches_a_backtest_only_rule(monkeypatch):
    """A planted bug: backtests skip every short. LIVE must see it."""
    from replay import ReplayEngine

    real = ReplayEngine.apply_signal

    async def no_shorts(self, signal, *a, **k):
        if str(signal).upper() in ("SELL", "SHORT", "BEARISH"):
            return "ignored — planted"
        return await real(self, signal, *a, **k)

    monkeypatch.setattr(ReplayEngine, "apply_signal", no_shorts)
    findings = await ra.audit("planted", {}, 1, checks=("LIVE",), until=dt.time(11, 30))
    assert any(f.check == "LIVE" for f in findings), "the planted backtest-only rule was not caught"


# ------------------------------------------------------------------------------------------- the everyday set

EVERYDAY = [
    ("plain SMA cross", 1),
    ("5-minute candles", 2),
    ("trailing stop in ATRs with a target", 3),
    ("candle colour, 5-minute", 4),
    ("every classic check", 5),
]


@pytest.mark.parametrize("name,seed", EVERYDAY, ids=[n for n, _ in EVERYDAY])
@pytest.mark.asyncio
async def test_a_backtest_can_be_trusted(name, seed):
    findings = await ra.audit(name, ra.RECIPES[name], seed, until=dt.time(11, 45))
    assert not findings, _say(findings)


# What the sweep found and is not fixed yet: (case, seed, check). Strict: take a row out with its fix.
FOUND: list[tuple[str, int, str]] = [
]


@pytest.mark.parametrize("name,seed,check", FOUND, ids=[f"{c}: {n}" for n, _, c in FOUND])
@pytest.mark.xfail(strict=True, reason="found by the backtest auditor; not fixed yet")
@pytest.mark.asyncio
async def test_found_by_the_auditor(name, seed, check):
    settings = ra.mixed(int(name.split()[1].rstrip(":")))[1] if name.startswith("mix ") else ra.cases()[name]
    findings = await ra.audit(name, settings, seed, checks=(check,), until=ra.SWEEP_UNTIL)
    assert not [f for f in findings if f.check == check], _say(findings)


# ------------------------------------------------------------------------------------------- the whole sweep

_SEEDS = int(os.environ.get("AUDIT_SEEDS", "0") or 0)
_MIXES = int(os.environ.get("AUDIT_MIXES", "40") or 0)

def _sweep_cases():
    if not _SEEDS:
        return []
    names = list(ra.cases())
    out = [(name, seed) for seed in range(1, _SEEDS + 1) for name in names]
    return out + [(f"mix {i}", 1 + i % max(1, _SEEDS)) for i in range(_MIXES)]


@pytest.mark.skipif(not _SEEDS, reason="set AUDIT_SEEDS=1 (or more) to run the whole sweep")
@pytest.mark.parametrize("name,seed", _sweep_cases())
@pytest.mark.asyncio
async def test_sweep(name, seed):
    if name.startswith("mix "):
        name, settings = ra.mixed(int(name.split()[1]))
    else:
        settings = ra.cases()[name]
    known = {(n, s, c) for n, s, c in FOUND}
    findings = [f for f in await ra.audit(name, settings, seed, until=ra.SWEEP_UNTIL) if (name, seed, f.check) not in known]
    assert not findings, _say(findings)
