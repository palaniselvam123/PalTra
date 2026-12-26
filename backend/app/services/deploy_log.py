"""When each feature went live on this server (the What's new page's "Live …" time; display only).

The exported site carries `features.json` (the feature ids of that build, written by
frontend/scripts/features-json.mjs). At start-up `note_boot` reads it: an id this server has not seen before went live
with this start, so it gets the start time. A restart of the same version adds nothing, so the time stays the deploy's.
The first start that keeps the log marks every id already there as "before the log" (None): the page then shows the time
worked out from the deploy history (`deployed` in lib/features.ts). Kept in `deploy_log.json` next to the desk's SQLite
file (`DEPLOY_LOG_FILE`). No order path, nothing in the strategy reads it.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
KEEP_VERSIONS = 200


def _path() -> Path:
    explicit = os.environ.get("DEPLOY_LOG_FILE", "").strip()
    if explicit:
        return Path(explicit)
    url = os.environ.get("DATABASE_URL", "")
    if "sqlite" in url and ":///" in url:
        return Path(url.split(":///", 1)[1]).with_name("deploy_log.json")
    return Path("deploy_log.json")


def _site_ids(static_dirs: list[Path]) -> list[str] | None:
    for d in static_dirs:
        f = d / "features.json"
        if f.is_file():
            try:
                ids = json.loads(f.read_text()).get("ids")
            except (OSError, ValueError, AttributeError):
                return None
            return [str(i) for i in ids if isinstance(i, str) and i] if isinstance(ids, list) else None
    return None


def _read() -> dict:
    try:
        data = json.loads(_path().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def note_boot(static_dirs: list[Path], version: str, now: dt.datetime | None = None) -> dict:
    """Record this start: the version and the time every feature id first seen now went live."""
    ids = _site_ids(static_dirs)
    if ids is None:
        return _read()
    now = (now or dt.datetime.now(IST)).astimezone(IST)
    stamp = now.strftime("%Y-%m-%d %H:%M")
    data = _read()
    first = "features" not in data
    features: dict = data.get("features") if isinstance(data.get("features"), dict) else {}
    added = 0
    for fid in ids:
        if fid not in features:
            features[fid] = None if first else stamp
            added += 1
    versions = [v for v in data.get("versions") or [] if isinstance(v, dict)]
    if not versions or versions[-1].get("version") != version:
        versions.append({"version": version, "at": stamp})
    out = {"tracked_from": data.get("tracked_from") or stamp, "features": features, "versions": versions[-KEEP_VERSIONS:]}
    try:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, indent=1))
        tmp.replace(path)
    except OSError as exc:  # a note only: never stops the app
        log.warning("deploy log not saved: %s", exc)
    if added and not first:
        log.info("deploy log: %d new feature(s) live with %s", added, version)
    return out


def view() -> dict:
    data = _read()
    feats = data.get("features") if isinstance(data.get("features"), dict) else {}
    return {
        "features": {k: v for k, v in feats.items() if isinstance(v, str)},
        "tracked_from": data.get("tracked_from"),
        "versions": (data.get("versions") or [])[-20:],
    }
