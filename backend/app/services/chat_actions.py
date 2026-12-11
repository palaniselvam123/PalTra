"""Changes the chat assistant may propose. It never applies them.

The model can only describe a change through one of these tools. The server
checks every proposal here and hands it to the page as a card; nothing is
saved until the person taps Apply, and the page then saves it through the same
terminal routes the Settings page uses. There is no tool for orders, closing a
position, the LIVE switch or the kill switch, so a reply cannot reach them.

`propose_settings_change` covers any strategy setting in plain words ("turn
on the VWAP check on bot 3", "5-minute candles for SBIN"): the field names come
from the terminal's own `ConfigUpdate` (the facts carry a catalog of them), the
values are checked by that model when the terminal runs in this process, and
the bookkeeping fields (Trade list, PAPER / LIVE, name, the all-bots rows) can
never be sent through it.
"""
from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

MAX_SYMBOLS = 20
_SYMBOL = re.compile(r"^[A-Z0-9&\-]{1,20}$")


def _symbols(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for raw in values or []:
        name = str(raw).strip().upper()
        if not _SYMBOL.match(name):
            raise ValueError(f"'{raw}' is not an NSE symbol")
        if name not in out:
            out.append(name)
    return out


class TradeListProposal(BaseModel):
    bot: Literal[1, 2, 3, 4, 5] = 1
    arm: list[str] = Field(default_factory=list, max_length=MAX_SYMBOLS)
    unarm: list[str] = Field(default_factory=list, max_length=MAX_SYMBOLS)
    reason: str = Field(default="", max_length=500)

    @field_validator("arm", "unarm", mode="before")
    @classmethod
    def _clean(cls, value):
        return _symbols(value)


# Same bounds as the terminal's ConfigUpdate, so a card never offers a value the save would refuse.
class StopProposal(BaseModel):
    bot: Literal[1, 2, 3, 4, 5] = 1
    symbol: str | None = None
    use_stop: bool | None = None
    stop_type: Literal["ATR", "SMA_GAP", "TSL", "SUPERTREND", "VWAP", "SMART"] | None = None
    atr_multiplier: float | None = Field(default=None, gt=0, le=10)
    vwap_stop_atr: float | None = Field(default=None, ge=0, le=5)
    atr_target_mult: float | None = Field(default=None, ge=0, le=50)
    tsl_mode: Literal["POINTS", "PERCENT"] | None = None
    tsl_sl_points: float | None = Field(default=None, gt=0, le=100000)
    tsl_trail_points: float | None = Field(default=None, gt=0, le=100000)
    tsl_target_points: float | None = Field(default=None, ge=0, le=100000)
    tsl_sl_pct: float | None = Field(default=None, gt=0, le=50)
    tsl_trail_pct: float | None = Field(default=None, gt=0, le=50)
    tsl_target_pct: float | None = Field(default=None, ge=0, le=100)
    gap_sl_mult: float | None = Field(default=None, gt=0, le=10)
    gap_tp_mult: float | None = Field(default=None, gt=0, le=20)
    gap_min_pct: float | None = Field(default=None, ge=0.01, le=5)
    reason: str = Field(default="", max_length=500)

    @field_validator("symbol", mode="before")
    @classmethod
    def _clean_symbol(cls, value):
        if value in (None, "", "ALL", "all"):
            return None
        return _symbols([value])[0]


STOP_FIELDS = [name for name in StopProposal.model_fields if name not in ("bot", "symbol", "reason")]

# Never through the chat, whatever the model sends: the row's identity, its Trade list, its PAPER / LIVE
# switch, its name, the desk-wide rows kept on bot 1, and the auto-start.
SETTINGS_NEVER = frozenset({
    "id", "symbol", "exchange", "trade_symbols", "trade_sources", "trading_mode", "bot_name", "stock_settings",
    "second_ticks", "trade_count_reset_id", "trade_count_reset_date", "max_trades_bumped", "auto_start",
    "confirm_live",
    "own_exit_profile",  # learned by the job (own_exit.py): never typed or invented
})
SETTINGS_NEVER_PREFIX = ("all_bots_", "pnl_alert_", "news_entry_")
MAX_SETTINGS_CHANGES = 40
_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,60}$")


def settings_allowed(name: str) -> bool:
    return bool(_FIELD.match(name)) and name not in SETTINGS_NEVER and not name.startswith(SETTINGS_NEVER_PREFIX)


def _terminal_model():
    """The terminal's own ConfigUpdate when it runs in this process, else None."""
    try:
        from app.sma_host import load_terminal

        mod = load_terminal()
        return getattr(mod, "ConfigUpdate", None) if mod is not None else None
    except Exception:  # noqa: BLE001
        return None


def check_settings(changes: dict) -> dict:
    """The changes a settings proposal may carry, in the terminal's own types; raises ValueError."""
    if not isinstance(changes, dict) or not changes:
        raise ValueError("no settings were given")
    if len(changes) > MAX_SETTINGS_CHANGES:
        raise ValueError(f"more than {MAX_SETTINGS_CHANGES} settings in one change")
    clean: dict = {}
    for raw_key, value in changes.items():
        key = str(raw_key).strip()
        if not settings_allowed(key):
            raise ValueError(f"'{key}' cannot be changed from the chat")
        if isinstance(value, (list, tuple)):
            value = [v for v in value if isinstance(v, (bool, int, float, str))][:20]
        elif not isinstance(value, (bool, int, float, str)) and value is not None:
            raise ValueError(f"'{key}' has a value of the wrong kind")
        if isinstance(value, str) and len(value) > 60:
            raise ValueError(f"'{key}' has a value that is too long")
        clean[key] = value
    model = _terminal_model()
    if model is not None:
        unknown = [k for k in clean if k not in model.model_fields]
        if unknown:
            raise ValueError(f"unknown setting '{unknown[0]}'")
        checked = model.model_validate(clean)
        out = {k: getattr(checked, k) for k in clean}
    else:
        out = clean
    if "sma_fast" in out and "sma_slow" in out and out["sma_fast"] is not None and out["sma_slow"] is not None:
        if int(out["sma_fast"]) >= int(out["sma_slow"]):
            raise ValueError("the fast SMA must be shorter than the slow one")
    return out


class SettingsProposal(BaseModel):
    bot: Literal[1, 2, 3, 4, 5] = 1
    symbol: str | None = None
    changes: dict = Field(default_factory=dict)
    reason: str = Field(default="", max_length=500)

    @field_validator("symbol", mode="before")
    @classmethod
    def _clean_symbol(cls, value):
        if value in (None, "", "ALL", "all"):
            return None
        return _symbols([value])[0]

_BOT = {"type": "integer", "enum": [1, 2, 3, 4, 5], "description": "Which SMA bot: 1 = main desk, 2-5 = bots 2-5."}
_REASON = {"type": "string", "description": "One short line on why, quoting the facts used."}

TOOLS = [
    {
        "type": "function",
        "name": "propose_trade_list_change",
        "description": (
            "Propose arming or unarming stocks on an SMA bot's Trade list. The user sees a card and must tap "
            "Apply; nothing changes before that. Arming a stock lets the bot trade it; it does not place an order."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "bot": _BOT,
                "arm": {"type": "array", "items": {"type": "string"}, "description": "NSE symbols to arm."},
                "unarm": {"type": "array", "items": {"type": "string"}, "description": "NSE symbols to unarm."},
                "reason": _REASON,
            },
            "required": ["bot"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "propose_stop_change",
        "description": (
            "Propose stop-loss settings for an SMA bot, for all stocks (symbol omitted) or one stock. Only include "
            "the fields that change. The user sees old -> new values and must tap Apply. ATR: stop at "
            "atr_multiplier x ATR. TSL: trailing stop; tsl_mode POINTS uses tsl_sl_points / tsl_trail_points / "
            "tsl_target_points in rupees, PERCENT uses tsl_sl_pct / tsl_trail_pct / tsl_target_pct (% of entry); "
            "target 0 = none. A fixed stop plus target (no trailing) is TSL with the trail step equal to the "
            "target distance (tsl_trail_points = tsl_target_points, or the % fields), so the target closes the "
            "trade before the stop can move. SMA_GAP: gap_sl_mult / gap_tp_mult / gap_min_pct, PAPER only. "
            "For several stocks, call this once per stock."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "bot": _BOT,
                "symbol": {"type": "string", "description": "One stock, or omit for all stocks."},
                "use_stop": {"type": "boolean"},
                "stop_type": {"type": "string", "enum": ["ATR", "SMA_GAP", "TSL", "SUPERTREND", "VWAP", "SMART"]},
                "atr_multiplier": {"type": "number"},
                "vwap_stop_atr": {"type": "number"},
                "atr_target_mult": {"type": "number", "description": "Target at this x ATR from the entry (0 = no target); with stop type ATR, SUPERTREND or VWAP."},
                "tsl_mode": {"type": "string", "enum": ["POINTS", "PERCENT"]},
                "tsl_sl_points": {"type": "number"},
                "tsl_trail_points": {"type": "number"},
                "tsl_target_points": {"type": "number"},
                "tsl_sl_pct": {"type": "number"},
                "tsl_trail_pct": {"type": "number"},
                "tsl_target_pct": {"type": "number"},
                "gap_sl_mult": {"type": "number"},
                "gap_tp_mult": {"type": "number"},
                "gap_min_pct": {"type": "number"},
                "reason": _REASON,
            },
            "required": ["bot"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "propose_settings_change",
        "description": (
            "Propose any strategy setting change on an SMA bot, for all stocks (symbol omitted) or one stock, "
            "from the user's plain words: entry checks (use_vwap, use_rsi, use_adx_filter ...), candle size "
            "(candle_minutes), exits (cross_exit, bb_exit, slope_exit, vturn_exit, counter_exit_count ...), gap "
            "mode, join trend, size and times (qty, max_trades_per_day, max_trades_per_stock, entry_cutoff_time, "
            "square_off_time, max_daily_loss), stops too. `changes` maps field name -> new value, using only the "
            "field names and value kinds listed in the facts' sma_terminal.settings_catalog, and only the fields "
            "the user asked to change. The user sees old -> new values and must tap Apply; nothing changes before "
            "that. It can never change the Trade list, PAPER / LIVE, the bot's name or the all-bots rows."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "bot": _BOT,
                "symbol": {"type": "string", "description": "One stock, or omit for all stocks."},
                "changes": {
                    "type": "object",
                    "description": "Field name -> new value (number, true/false, or a choice from the catalog).",
                    "additionalProperties": {"type": ["number", "string", "boolean"]},
                },
                "reason": _REASON,
            },
            "required": ["bot", "changes"],
            "additionalProperties": False,
        },
    },
]


def parse_proposal(name: str, arguments: str) -> tuple[dict | None, str | None]:
    """A checked proposal for the page, or why it was dropped."""
    try:
        args = json.loads(arguments or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments are not an object")
        if name == "propose_trade_list_change":
            p = TradeListProposal.model_validate(args)
            if not p.arm and not p.unarm:
                return None, "The Trade list change named no stocks."
            if set(p.arm) & set(p.unarm):
                return None, "The same stock was both armed and unarmed."
            return {"kind": "trade_list", "bot": p.bot, "arm": p.arm, "unarm": p.unarm, "reason": p.reason}, None
        if name == "propose_stop_change":
            p = StopProposal.model_validate(args)
            changes = {k: getattr(p, k) for k in STOP_FIELDS if getattr(p, k) is not None}
            if not changes:
                return None, "The stop change had no settings in it."
            return {"kind": "stop", "bot": p.bot, "symbol": p.symbol, "changes": changes, "reason": p.reason}, None
        if name == "propose_settings_change":
            p = SettingsProposal.model_validate(args)
            changes = check_settings(p.changes)
            return {"kind": "settings", "bot": p.bot, "symbol": p.symbol, "changes": changes, "reason": p.reason}, None
    except (ValueError, ValidationError) as exc:
        first = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
        return None, f"A proposed change was not valid ({first})."
    return None, f"Unknown action '{name}'."


def summary(proposals: list[dict]) -> str:
    """Plain lines naming each proposed change, for the reply text."""
    lines = []
    for p in proposals:
        if p["kind"] == "trade_list":
            parts = [f"arm {', '.join(p['arm'])}" if p["arm"] else "", f"unarm {', '.join(p['unarm'])}" if p["unarm"] else ""]
            lines.append(f"- Bot {p['bot']}: " + "; ".join(x for x in parts if x))
        else:
            where = p["symbol"] or "all stocks"
            fields = ", ".join(f"{k} {v}" for k, v in p["changes"].items())
            lines.append(f"- Bot {p['bot']}, {where}: {fields}")
    count = "this change" if len(proposals) == 1 else f"these {len(proposals)} changes"
    return (
        f"I prepared {count}:\n" + "\n".join(lines) + "\n\nTap Apply on each card below; nothing is saved before "
        "that. If no card shows, reload the page."
    )


def proposals_from(data: dict) -> tuple[list[dict], list[str]]:
    """Every function call in a Responses API reply, checked."""
    found: list[dict] = []
    dropped: list[str] = []
    for item in data.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "function_call":
            continue
        proposal, why = parse_proposal(str(item.get("name") or ""), str(item.get("arguments") or ""))
        if proposal is not None:
            found.append(proposal)
        elif why:
            dropped.append(why)
    return found, dropped
