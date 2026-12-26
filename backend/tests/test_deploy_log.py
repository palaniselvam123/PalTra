"""What's new: when each feature went live on this server (app/services/deploy_log.py)."""
from __future__ import annotations

import datetime as dt
import json

from app.services import deploy_log

IST = deploy_log.IST


def _site(tmp_path, ids):
    site = tmp_path / "static"
    site.mkdir(exist_ok=True)
    (site / "features.json").write_text(json.dumps({"ids": ids}))
    return [site]


def test_new_features_get_the_start_time_and_a_restart_keeps_it(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_LOG_FILE", str(tmp_path / "deploy_log.json"))
    t1 = dt.datetime(2026, 12, 26, 21, 21, tzinfo=IST)
    # the first start that keeps the log: the features already there are "before the log"
    deploy_log.note_boot(_site(tmp_path, ["a", "b"]), "v1", t1)
    assert deploy_log.view()["features"] == {}
    # the next deploy carries a new feature: it went live with that start
    t2 = dt.datetime(2026, 12, 27, 18, 5, tzinfo=IST)
    deploy_log.note_boot(_site(tmp_path, ["a", "b", "c"]), "v2", t2)
    assert deploy_log.view()["features"] == {"c": "2026-12-27 18:05"}
    # a restart of the same version later changes nothing
    deploy_log.note_boot(_site(tmp_path, ["a", "b", "c"]), "v2", t2 + dt.timedelta(hours=3))
    view = deploy_log.view()
    assert view["features"] == {"c": "2026-12-27 18:05"}
    assert [v["version"] for v in view["versions"]] == ["v1", "v2"]


def test_no_site_list_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_LOG_FILE", str(tmp_path / "deploy_log.json"))
    deploy_log.note_boot([tmp_path / "missing"], "v1")
    assert not (tmp_path / "deploy_log.json").exists()
    assert deploy_log.view()["features"] == {}
