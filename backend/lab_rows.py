"""Strategy lab base trades in little memory.

A big run (218 stocks, 30 days, 86,166 trades) took 2.1 GB as plain JSON rows, and "Find the best" loaded a second copy
in its own process: more than the whole 4 GB server (owner's case of 13 Dec: pritra ran out of memory and restarted).
Most of it was the same [minute, price] pairs and numbers stored again and again. `Sharer` keeps one copy of each, and
`load` reads the file a row at a time, so the whole text is never in memory either. The rows compare equal to the plain
ones (that run: 0.6 GB) and are read-only: nothing in strategy_lab.py changes a kept trade in place.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from sys import intern

CHUNK = 1 << 20
#: Memory one MB of the saved (gzip) file takes once loaded, for the memory guard: measured, rounded up.
MB_PER_FILE_MB = 30


class Sharer:
    """One copy of each number, text and short list met. Keep one per load and drop it afterwards."""

    def __init__(self) -> None:
        self._one: dict = {}
        self._lists: dict = {}
        self._symbol = None

    def trade(self, row: dict) -> dict:
        """One trade. Prices repeat within a stock, hardly across stocks, so the notes start again at each stock."""
        if row.get("symbol") != self._symbol:
            self._symbol = row.get("symbol")
            self._one, self._lists = {}, {}
        return self.row(row)

    def row(self, value):
        kind = type(value)
        if kind is dict:
            # The field names too: JSON read a row at a time gives every row its own copy of all of them.
            row = self.row
            return {intern(k): v if v is None or v is True or v is False else row(v) for k, v in value.items()}
        if kind is list or kind is tuple:
            if any(type(v) in (list, dict, tuple) for v in value):
                return [self.row(v) for v in value]
            # The types are part of the key: 1, 1.0 and True are equal but are not the same answer in JSON.
            key = (tuple(value), tuple(map(type, value)))
            kept = self._lists.get(key)
            if kept is None:
                kept = self._lists[key] = [self.row(v) for v in value]
            return kept
        if kind is float or kind is int or kind is str:
            return self._one.setdefault((kind, value), value)
        return value

    def rows(self, rows: list[dict]) -> list[dict]:
        return [self.trade(r) for r in rows]


def need_mb(path: Path | str) -> float:
    """Memory the trades saved at `path` will take, about."""
    try:
        return Path(path).stat().st_size / (1 << 20) * MB_PER_FILE_MB
    except OSError:
        return 0.0


def load(path: Path | str) -> list[dict] | None:
    """The saved trades, read a row at a time with their repeats shared. None when the file is not a list of rows;
    OSError / ValueError when it cannot be read."""
    decoder = json.JSONDecoder()
    share = Sharer()
    out: list[dict] = []
    with gzip.open(path, "rt") as fh:
        text = fh.read(CHUNK).lstrip()
        if not text.startswith("["):
            json.loads(text + fh.read())  # broken: says so; fine but no list: None
            return None
        at, ended = 1, False
        while True:
            while at < len(text) and text[at] in " \t\r\n,":
                at += 1
            if at < len(text):
                if text[at] == "]":
                    return out
                try:
                    row, end = decoder.raw_decode(text, at)
                except ValueError:
                    if ended:
                        raise
                else:
                    # A number cut by the chunk's end would still parse; a row ({…}) cannot.
                    if not isinstance(row, dict):
                        raise ValueError("not a list of trades")
                    out.append(share.trade(row))
                    at = end
                    continue
            if ended:
                raise ValueError("the file ends in the middle")
            more = fh.read(CHUNK)
            ended = not more
            text, at = text[at:] + more, 0
