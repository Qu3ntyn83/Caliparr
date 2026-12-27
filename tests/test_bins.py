"""Papierkorb-Ordner vor Emby verstecken: Ignore-Dateien anlegen und frisch halten."""
import os
import time

import pytest

from app import bins, db


@pytest.fixture
def root(tmp_path, monkeypatch):
    db.init()
    db.conn().execute("DELETE FROM events")
    monkeypatch.setattr(bins, "ROOT", str(tmp_path))
    monkeypatch.setattr(bins, "_last", {})
    for name in ("RADARR_BIN", "SONARR_BIN", "EXTRA_BIN"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def events():
    return [(r["level"], r["msg"]) for r in db.conn().execute("SELECT level, msg FROM events ORDER BY id")]


def test_marks_configured_bin_for_emby(root, monkeypatch):
    monkeypatch.setenv("RADARR_BIN", "/medien/filme/.papierkorb")
    (root / "radarr").mkdir()
    bins.protect()
    assert (root / "radarr" / ".ignore").read_text() == ""            # Emby bis 4.8, Jellyfin
    assert (root / "radarr" / ".embyignore").read_text() == "*\n"     # Emby ab 4.9
    assert [lvl for lvl, _ in events()] == ["info"]


def test_unconfigured_slot_stays_untouched(root):
    (root / "sonarr").mkdir()                                         # Platzhalter-Mount ohne SONARR_BIN
    bins.protect()
    assert os.listdir(root / "sonarr") == []
    assert events() == []


def test_recreates_files_after_bin_was_emptied(root, monkeypatch):
    monkeypatch.setenv("EXTRA_BIN", "/medien/serien/.aussortiert")
    (root / "extra").mkdir()
    bins.protect()
    os.remove(root / "extra" / ".ignore")
    os.remove(root / "extra" / ".embyignore")
    bins.protect()
    assert sorted(os.listdir(root / "extra")) == [".embyignore", ".ignore"]


def test_refreshes_age_so_arr_cleanup_keeps_files(root, monkeypatch):
    """Radarr/Sonarr löschen im Papierkorb alles, was älter ist als die eingestellte Frist."""
    monkeypatch.setenv("RADARR_BIN", "/x")
    (root / "radarr").mkdir()
    bins.protect()
    old = time.time() - 2 * 86400
    for name in (".ignore", ".embyignore"):
        os.utime(root / "radarr" / name, (old, old))
    bins.protect()
    for name in (".ignore", ".embyignore"):
        assert time.time() - os.path.getmtime(root / "radarr" / name) < 60


def test_fresh_files_are_left_alone(root, monkeypatch):
    monkeypatch.setenv("RADARR_BIN", "/x")
    (root / "radarr").mkdir()
    bins.protect()
    stamp = time.time() - 3600
    os.utime(root / "radarr" / ".ignore", (stamp, stamp))
    bins.protect()
    assert abs(os.path.getmtime(root / "radarr" / ".ignore") - stamp) < 1
    assert len(events()) == 1                                         # kein zweiter Eintrag ohne Änderung


def test_repairs_wrong_content(root, monkeypatch):
    monkeypatch.setenv("RADARR_BIN", "/x")
    (root / "radarr").mkdir()
    (root / "radarr" / ".embyignore").write_text("")                  # leer wirkt in Emby 4.9 nicht
    bins.protect()
    assert (root / "radarr" / ".embyignore").read_text() == "*\n"


def test_missing_mount_warns_once_and_does_not_raise(root, monkeypatch):
    monkeypatch.setenv("SONARR_BIN", "/medien/serien/.papierkorb")   # gesetzt, aber Ordner nicht eingebunden
    bins.protect()
    bins.protect()
    warns = [msg for lvl, msg in events() if lvl == "warn"]
    assert len(warns) == 1 and "/medien/serien/.papierkorb" in warns[0]


def test_read_only_mount_warns_and_recovers(root, monkeypatch):
    monkeypatch.setenv("RADARR_BIN", "/x")
    (root / "radarr").mkdir()
    real_open = open

    def deny(path, mode="r", *a, **kw):
        if "w" in mode and str(path).startswith(str(root)):
            raise PermissionError(13, "Permission denied")
        return real_open(path, mode, *a, **kw)

    monkeypatch.setattr("builtins.open", deny)
    bins.protect()
    assert [lvl for lvl, _ in events()] == ["warn"]
    monkeypatch.setattr("builtins.open", real_open)
    bins.protect()
    assert (root / "radarr" / ".embyignore").read_text() == "*\n"
    assert [lvl for lvl, _ in events()] == ["warn", "info"]


def test_scheduler_tick_protects_even_without_nightly_run(root, monkeypatch):
    """Nach „Papierkorb leeren“ in Radarr sollen die Dateien binnen einer Minute zurück sein, nicht erst nachts."""
    from app import main
    db.conn().execute("DELETE FROM settings")
    db.conn().execute("DELETE FROM items")
    db.save_settings({"auto_enabled": False})
    monkeypatch.setenv("RADARR_BIN", "/x")
    (root / "radarr").mkdir()
    main._tick("")
    assert (root / "radarr" / ".embyignore").read_text() == "*\n"


def test_scheduler_tick_survives_bin_failure(root, monkeypatch):
    from app import main
    db.conn().execute("DELETE FROM settings")
    db.conn().execute("DELETE FROM items")
    db.save_settings({"auto_enabled": False})
    monkeypatch.setattr(bins, "protect", lambda: 1 / 0)
    assert main._tick("gestern") == "gestern"                         # Zeitplan läuft weiter
    assert any("ZeroDivisionError" in msg for _, msg in events())


def test_empty_bin_keeps_markers_and_young_files(root, monkeypatch):
    monkeypatch.setenv("RADARR_BIN", "/medien/filme/papierkorb")
    b = root / "radarr"
    (b / "Film A").mkdir(parents=True)
    bins.protect()
    old, young = b / "Film A" / "alt.mkv", b / "neu.mkv"
    old.write_bytes(b"x" * 3000)
    young.write_bytes(b"y" * 500)
    os.utime(old, (time.time() - 5 * 86400,) * 2)
    outside = root / "draussen.mkv"
    outside.write_bytes(b"z")
    (b / "link").symlink_to(outside)
    os.utime(b / "link", (time.time() - 5 * 86400,) * 2, follow_symlinks=False)
    u = bins.usage()[0]
    assert u["slot"] == "radarr" and u["mounted"] and u["files"] == 3 and u["bytes"] >= 3500
    r = bins.empty("radarr", older_than_days=2)
    assert r["files"] == 2 and r["kept"] == 1 and not old.exists() and young.exists()
    assert outside.exists() and not (b / "link").is_symlink()          # Verknüpfung weg, Ziel unberührt
    assert not (b / "Film A").exists()                                 # leerer Unterordner entfernt
    r = bins.empty("radarr")
    assert r["files"] == 1 and not young.exists()
    assert (b / ".ignore").exists() and (b / ".embyignore").exists()   # Emby-Marker bleiben
    assert bins.usage()[0]["files"] == 0
    with pytest.raises(ValueError):
        bins.empty("sonarr")                                           # nicht eingebunden
    with pytest.raises(ValueError):
        bins.empty("../etc")


def test_bins_api(root, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    monkeypatch.setenv("SONARR_BIN", "/medien/serien/papierkorb")
    (root / "sonarr").mkdir()
    (root / "sonarr" / "a.mkv").write_bytes(b"x" * 10)
    with TestClient(app) as c:
        assert c.get("/api/bins").json()[0]["files"] == 1
        assert c.post("/api/bins/radarr/empty").status_code == 404
        assert c.post("/api/bins/sonarr/empty").json()["files"] == 1


def test_bin_keep_days_is_saved():
    from fastapi.testclient import TestClient
    from app.main import app
    db.conn().execute("DELETE FROM settings")
    with TestClient(app) as c:
        assert c.get("/api/settings").json()["bin_keep_days"] == 0
        assert c.put("/api/settings", json={"bin_keep_days": 3}).status_code == 200
        assert c.get("/api/settings").json()["bin_keep_days"] == 3
        assert c.put("/api/settings", json={"bin_keep_days": 999}).status_code == 422
