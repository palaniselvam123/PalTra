"""Fixed stocks plus auto-armed extra stocks, with the fixed stocks' P&L exact (owner's request, 6 Dec 2026: "my fixed
stocks' P&L for the day and the auto-armed run's must match exactly").

A stock's trades depend only on its own candles and its bot's settings, except for rules that one bot's (or every bot's)
stocks share: the practice wallet (one for every bot: a locked wallet cuts or refuses an entry once other trades hold the
margin), the bot's daily loss limit, its trade cap, its pause after losses in a row, its open-profit lock, its armed
cap, and the hand-offs that move a stock to Bot 2 / 3 / 5. So the fixed stocks keep their own bot and the auto-arm puts
the extra stocks on another bot with a copy of the same settings, never picking a fixed stock (scalp_alerts
arm_exclude / the replay's `exclude`).

`check` lists what to change for that to hold, in plain words; the Trend quality card's "Fixed stocks + auto-arm" panel
shows it. Read-only: nothing here is saved, armed or ordered.
"""
from __future__ import annotations

import json

#: Bots the fixed bot's own hand-offs can send a stock to (recovery / losing V-turn / choppy / stop → 2, breakout /
#: strong trend / stop → 3, fast mover → 5): a stock handed there would trade next to the extra stocks.
HANDOFF_BOTS = (2, 3, 5)

#: Settings that only matter per stock and never couple stocks: left out of "same settings".
NOT_STRATEGY = {"qty"}


def _on(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() not in ("", "0", "false", "off", "no", "none")
    return bool(v)


def _stocks(settings: dict) -> dict:
    own = settings.get("stock_settings")
    if isinstance(own, str):
        try:
            own = json.loads(own or "{}")
        except ValueError:
            own = {}
    return own if isinstance(own, dict) else {}


def handoff_targets(settings: dict, symbols: list[str] | None = None, fast: dict | None = None, bot: int = 1) -> dict:
    """{target bot: why} for the hand-offs the fixed bot (or a fixed stock's own settings) has on."""
    out: dict[int, str] = {}
    layers = [settings] + [{**settings, **(_stocks(settings).get(s) or {})} for s in (symbols or [])]
    for cfg in layers:
        if _on(cfg.get("recovery_hold")) and _on(cfg.get("recovery_handoff", True)):
            out.setdefault(2, "recovery hold sends a stock to Bot 2")
        if _on(cfg.get("vturn_exit")) and _on(cfg.get("vturn_handoff")):
            out.setdefault(2, "a losing V-turn exit sends a stock to Bot 2")
        if int(cfg.get("chop_losses") or 0) > 0:
            out.setdefault(2, "choppy after losing trades sends a stock to Bot 2")
        stop = str(cfg.get("stop_handoff") or "OFF").upper()
        if stop == "BOT2":
            out.setdefault(2, "a stop-loss exit sends a stock to Bot 2")
        if stop == "BOT3":
            out.setdefault(3, "a stop-loss exit sends a stock to Bot 3")
        if _on(cfg.get("breakout_handoff")):
            out.setdefault(3, "the trend breakout sends a stock to Bot 3")
    if fast and _on(fast.get("on")) and bot in (fast.get("sources") or []):
        out.setdefault(5, "the fast-mover hand-off sends a stock to Bot 5")
    return out


def differing(a: dict, b: dict) -> list[str]:
    """Strategy fields whose values differ between two bots (both already `_strategy_fields`)."""
    keys = (set(a) | set(b)) - NOT_STRATEGY
    return sorted(k for k in keys if a.get(k) != b.get(k))


def _item(key: str, ok: bool, title: str, now: str, fix: str = "", live_only: bool = False) -> dict:
    return {"key": key, "ok": bool(ok), "title": title, "now": now, "fix": "" if ok else fix, "live_only": live_only}


def check(*, fixed_bot: int, extra_bot: int, fixed: list[str], fixed_cfg: dict, extra_cfg: dict, fixed_trade_list: list[str],
          extra_mode: str, wallet: dict, guard: dict, alerts: dict, fast: dict | None = None,
          run: dict | None = None) -> dict:
    """What stands between the fixed stocks' P&L and an exact match. Each item: ok, what it is now, what to change.

    `fixed_cfg` / `extra_cfg` are the two bots' strategy fields (main._strategy_fields) plus `stock_settings`;
    `wallet` paper_wallet.summary(); `guard` the all-bots row-1 fields; `alerts` scalp_alerts settings; `run` (optional)
    the fixed-stock backtest: {"id", "settings", "symbols"}."""
    items: list[dict] = []
    fixed = [s.upper() for s in fixed]
    items.append(_item(
        "own_bot", extra_bot != fixed_bot, "Extra stocks on their own bot",
        f"fixed stocks on Bot {fixed_bot}, extra stocks on Bot {extra_bot}",
        f"Pick another bot for the extra stocks: on one bot they share its daily loss limit, trade cap and armed cap.",
    ))
    targets = handoff_targets(fixed_cfg, fixed, fast, fixed_bot)
    items.append(_item(
        "handoff", extra_bot not in targets, f"Bot {extra_bot} receives no hand-offs from Bot {fixed_bot}",
        targets.get(extra_bot, "no hand-off goes there"),
        f"Use a bot no hand-off goes to (Bot 4 is usually free), or turn that hand-off off on Bot {fixed_bot}.",
    ))
    diff = differing({k: v for k, v in fixed_cfg.items() if k != "stock_settings"},
                     {k: v for k, v in extra_cfg.items() if k != "stock_settings"})
    items.append(_item(
        "same_settings", not diff, f"Bot {extra_bot} trades with Bot {fixed_bot}'s settings",
        "the same" if not diff else f"{len(diff)} setting(s) differ: {', '.join(diff[:8])}{' …' if len(diff) > 8 else ''}",
        f"Settings → Copy settings from Bot {fixed_bot} to Bot {extra_bot} (the panel's \"Copy Bot {fixed_bot}'s settings\").",
    ))
    items.append(_item(
        "extra_paper", (extra_mode or "PAPER").upper() == "PAPER", f"Bot {extra_bot} is in PAPER",
        (extra_mode or "PAPER").upper(), f"Switch Bot {extra_bot} to PAPER: the auto-arm only arms PAPER bots.",
    ))
    locked = bool(wallet.get("active")) and bool(wallet.get("locked"))
    items.append(_item(
        "wallet", not locked, "Practice wallet not locked",
        "locked: an entry is cut or refused once other bots' trades hold the margin" if locked else
        ("unlocked" if wallet.get("active") else "not in use"),
        "Unlock the practice wallet (top right, Wallet → untick \"Lock the wallet\"). It is shared by every bot.",
    ))
    missing = [s for s in fixed if s not in {x.upper() for x in fixed_trade_list}]
    items.append(_item(
        "fixed_armed", bool(fixed) and not missing, f"Fixed stocks armed on Bot {fixed_bot}",
        "no fixed stocks picked" if not fixed else ("all armed" if not missing else f"not armed: {', '.join(missing[:10])}"),
        f"Arm the fixed stocks on Bot {fixed_bot} (the panel's \"Arm the fixed stocks\").",
    ))
    excluded = {x.upper() for x in alerts.get("arm_exclude") or []}
    gap = [s for s in fixed if s not in excluded]
    items.append(_item(
        "excluded", bool(fixed) and not gap, "The auto-arm never picks a fixed stock",
        "all kept out" if fixed and not gap else f"not kept out: {', '.join(gap[:10]) or '-'}",
        "Save the panel (it keeps the fixed stocks out of the auto-arm).",
    ))
    target = int(alerts.get("arm_strong_bot") or 1)
    items.append(_item(
        "arm_bot", target == extra_bot, f"The Trend quality auto-arm arms Bot {extra_bot}",
        f"arms Bot {target}" + ("" if alerts.get("arm_strong_on") else " (off)"),
        "Save the panel (it points the auto-arm at the extra stocks' bot).", live_only=True,
    ))
    guard_on = bool(float(guard.get("all_bots_target") or 0) or float(guard.get("all_bots_stop") or 0)
                    or _on(guard.get("all_bots_trail")) or (guard.get("all_bots_squareoff") or "").strip())
    items.append(_item(
        "all_bots_guard", not guard_on, "No all-bots day target / stop / profit safety net",
        "on: in live trading it adds every bot's P&L, so the extra stocks' losses can square off the fixed ones"
        if guard_on else "off",
        "Settings → Bots → All bots: day target and stop loss / profit safety net: set to 0 / off. (Backtests judge each "
        "bot alone, so they still match.)", live_only=True,
    ))
    if run is not None:
        saved = run.get("settings") or {}
        rdiff = differing({k: v for k, v in run.get("strategy", {}).items()}, {k: v for k, v in fixed_cfg.items()
                                                                                if k != "stock_settings"})
        items.append(_item(
            "run_settings", not rdiff, f"Bot {fixed_bot} still has run #{run['id']}'s settings",
            "the same" if not rdiff else f"{len(rdiff)} changed since: {', '.join(rdiff[:8])}{' …' if len(rdiff) > 8 else ''}",
            f"Use this run's strategy on Bot {fixed_bot} (the run's \"Use this strategy on a bot\"), or back-test the "
            "fixed stocks again with today's settings.",
        ))
        items.append(_item(
            "run_wallet", not saved.get("wallet_locked"), f"Run #{run['id']} was played with the wallet unlocked",
            "played locked: its quantities depended on the wallet balance then" if saved.get("wallet_locked") else "unlocked",
            "Back-test the fixed stocks again with the wallet unlocked and compare with that run.",
        ))
        rset = {s.upper() for s in run.get("symbols") or []}
        items.append(_item(
            "run_stocks", rset == set(fixed), f"Fixed stocks are run #{run['id']}'s stocks",
            "the same" if rset == set(fixed) else f"{len(rset ^ set(fixed))} differ",
            "Fill the fixed stocks from the run.",
        ))
    bad = [i for i in items if not i["ok"]]
    return {"items": items, "ok": not [i for i in bad if not i["live_only"]], "ok_live": not bad,
            "to_change": len(bad)}
