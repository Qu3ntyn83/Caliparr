"""Pause bei überlastetem Netzlaufwerk."""
import errno
import os
import threading
import time

import pytest

from app import bins, db, engine, main, watch


@pytest.fixture
def nas(tmp_path, monkeypatch):
    db.init()
    for t in ("items", "events", "settings"):
        db.conn().execute(f"DELETE FROM {t}")
    monkeypatch.setattr(bins, "ROOT", str(tmp_path))
    for name in ("RADARR_BIN", "SONARR_BIN", "EXTRA_BIN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SONARR_BIN", "/x")
    (tmp_path / "sonarr").mkdir()
    db.save_settings({"auto_enabled": True})
    fresh = {"since": 0.0, "why": "", "calm": 0.0, "slow": 0}
    watch.STATE.update(fresh)
    watch._probes.clear()
    yield tmp_path / "sonarr"
    watch.STATE.update(fresh)
    watch._probes.clear()
    main.MISSED["night"] = False


OK, SLOW, HANG = (0.1, None), (12, None), (60, None)


def test_pause_and_resume(nas):
    watch.judge([OK], 1000)
    watch.judge([SLOW], 1060)
    watch.judge([SLOW], 1120)
    assert not watch.paused()                       # einzelne Spitzen zählen nicht
    watch.judge([OK], 1180)
    watch.judge([HANG], 1240)
    assert watch.paused()
    watch.judge([OK], 1300)
    watch.judge([OK], 1300 + 800)
    watch.judge([HANG], 1300 + 860)                 # zwischendurch wieder ein Aussetzer: Uhr beginnt neu
    watch.judge([OK], 3000)
    watch.judge([OK], 3000 + watch.CALM_SEC - 1)
    assert watch.paused()
    watch.judge([OK], 3000 + watch.CALM_SEC)
    assert not watch.paused()


def test_three_slow_writes_pause(nas):
    for i in range(3):
        watch.judge([OK, SLOW], 1000 + 60 * i)
    assert watch.paused() and "langsam" in watch.info()["why"]


def test_errors(nas):
    watch.judge([(0, OSError(errno.EACCES, "kein Schreibrecht")), (0, OSError(errno.ENOENT, "fehlt"))], 1000)
    assert not watch.paused()                       # falsch eingerichtet ist nicht überlastet
    watch.judge([(0, OSError(errno.EHOSTDOWN, "Host is down"))], 1060)
    assert watch.paused()


def test_hanging_write_is_noticed_without_blocking(nas, monkeypatch):
    gate, calls = threading.Event(), []
    monkeypatch.setattr(watch, "_write", lambda f: (calls.append(f), gate.wait(10)))
    watch.check()
    watch._probes[str(nas)]["start"] -= 100
    t = time.time()
    watch.check()
    watch.check()
    assert time.time() - t < 2 and watch.paused() and len(calls) == 1      # keine zweite Messung, solange eine hängt
    gate.set()


def test_real_probe_is_hidden_and_idle_writes_nothing(nas):
    watch.check()
    for _ in range(100):
        if watch._probes[str(nas)]["end"]:
            break
        time.sleep(0.02)
    watch.check()
    assert not watch.paused() and (nas / bins.PROBE).exists() and bins.usage()[0]["files"] == 0
    time.sleep(0.2)
    os.remove(nas / bins.PROBE)
    db.save_settings({"auto_enabled": False})
    watch.check()
    time.sleep(0.1)
    assert not (nas / bins.PROBE).exists()          # nichts zu tun: Platten schlafen lassen


def test_pause_stops_work_and_catches_up(nas, monkeypatch):
    runs = []
    monkeypatch.setattr(engine, "run", lambda **k: runs.append(k))
    monkeypatch.setattr(engine.arr, "queue", lambda s: pytest.fail("Nachverfolgung trotz Pause"))
    monkeypatch.setattr(engine.arr, "enabled", lambda s: True)
    db.upsert_item("sonarr", "1:1", title="X", state="geladen", grab_ts=500, paused_ts=0)
    now = time.time()
    db.save_settings({"schedule": "daily", "dry_run": False, "run_at": main.datetime.now().strftime("%H:%M")})
    watch.judge([HANG], now - 7200)
    assert main._tick("") == "" and not runs
    engine.track_all(db.settings())
    with pytest.raises(engine.arr.ArrError, match="Pause"):
        engine.grab(db.items()[0], db.settings())
    watch.judge([OK], now - watch.CALM_SEC)
    watch.judge([OK], now)
    assert abs(db.items()[0]["grab_ts"] - 7700) < 1  # Frist um die Pause verlängert
    db.save_settings({"run_at": "00:00" if main.datetime.now().hour > 1 else "12:00"})
    main._tick("")
    assert len(runs) == 1 and not main.MISSED["night"]


def test_switching_off_ends_pause(nas):
    watch.judge([HANG], time.time())
    db.save_settings({"nas_guard": False})
    watch.check()
    assert not watch.paused()
