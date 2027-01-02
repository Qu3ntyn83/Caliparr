"""Regeln einzeln, dann der ganze Ablauf gegen die nachgebildete API."""
import json
import os
import tempfile
import threading
import time

import httpx
import pytest
import uvicorn

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="caliparr-test-"))

from app import db, engine, rules  # noqa: E402
from tests import mock_arr  # noqa: E402

PORT = 18999
MOCK = f"http://127.0.0.1:{PORT}"
GB = 1024 ** 3
CFG = dict(db.DEFAULTS, quality_mode="same_quality")


# ---------- Regeln ----------

def r(title, gb, qid=7, res=1080, langs=("German",), source="bluray", modifier="none", **kw):
    return {"guid": title, "indexerId": 1, "title": title, "size": int(gb * GB),
            "quality": {"quality": {"id": qid, "name": "Q", "resolution": res, "source": source, "modifier": modifier}},
            "languages": [{"name": n} for n in langs], "protocol": "usenet", **kw}


CTX = {"cur_size": 40 * GB, "quality_id": 7, "resolution": 1080, "runtime_sec": 9300, "langs": ["German", "English"]}


def test_codec_and_floor():
    assert rules.codec_of("Film.1080p.BluRay.x265-GRP") == "h265"
    assert rules.codec_of("Film.1080p.H.265") == "h265" and rules.codec_of("HEVC") == "h265"
    assert rules.codec_of("Film.1080p.AV1") == "av1" and rules.codec_of("Film.x264") == "h264"
    assert rules.codec_of(None) == "h264"
    # 2 h bei 2500 kbit/s = 2,25 GB (dezimal)
    assert rules.floor_bytes(7200, 1080, "h265") == 7200 * 2500 * 1000 // 8
    assert rules.res_bucket(2160) == "2160" and rules.res_bucket(576) == "480" and rules.res_bucket(0) == "480"


def test_german_detection():
    assert rules.has_german({"title": "Film.2020.German.DL.1080p", "languages": []})
    assert rules.has_german({"title": "Film.2020.1080p", "languages": [{"name": "German"}]})
    assert not rules.has_german({"title": "Film.2020.1080p", "languages": [{"name": "English"}]})
    assert not rules.has_german({"title": "Film.2020.German.Subbed.1080p", "languages": [{"name": "German"}]})
    assert not rules.has_german({"title": "The.Germans.Burger.2020.1080p", "languages": []})


def test_keep_languages():
    rel = lambda title, *langs: {"title": title, "languages": [{"name": n} for n in langs]}
    cur = ("German", "English")
    assert rules.language_ok(rel("F.German.DL.1080p", "German"), "keep", cur)
    assert rules.language_ok(rel("F.1080p", "German", "English"), "keep", cur)
    assert not rules.language_ok(rel("F.German.AC3.1080p", "German"), "keep", cur)       # Originalton ginge verloren
    assert not rules.language_ok(rel("F.S03.1080p.x265.English-JBENT", "English"), "keep", cur)   # Deutsch ginge verloren
    assert not rules.language_ok(rel("F.DL.1080p", "English"), "keep", cur)
    assert not rules.language_ok(rel("F.MULTi.1080p", "French"), "keep", cur)
    assert rules.language_ok(rel("F.German.1080p"), "keep", ("German",))
    assert rules.language_ok(rel("F.1080p", "English"), "keep", ("English",))            # rein englische Vorlage
    assert not rules.language_ok(rel("F.1080p", "English"), "keep", ())                  # unbekannt -> Deutsch Pflicht
    assert rules.language_ok(rel("F.German.1080p"), "keep", ())
    # echte Tonspuren schlagen das Feld aus dem Dateinamen
    f = {"languages": [{"name": "English"}], "mediaInfo": {"audioLanguages": "ger/eng"}}
    assert rules.audio_langs(f) == ["English", "German"]
    assert rules.audio_langs({"languages": [{"name": "English"}], "mediaInfo": {"audioLanguages": "deu"}}) == ["German"]
    assert rules.audio_langs({"languages": [{"name": "English"}], "mediaInfo": {"audioLanguages": "und"}}) == ["English"]
    assert rules.audio_langs({"languages": [], "mediaInfo": {}}) == []
    assert rules.lowest_floor_bytes(6000, 1080, None, av1=False) == rules.floor_bytes(6000, 1080, "h265")


def test_rejections():
    assert rules.blocking_rejections({"rejections": ["Existing file meets cutoff: Bluray-1080p"]}) == []
    assert rules.blocking_rejections({"rejections": [{"reason": "Not an upgrade for existing movie file"}]}) == []
    assert rules.blocking_rejections({"rejections": ["Release in queue is of equal or higher preference"]})
    assert rules.blocking_rejections({"rejections": ["Release is blocklisted"]})
    assert rules.blocking_rejections({"rejections": ["Sample"]})


def test_choose_picks_smallest_valid():
    best, why = rules.choose([
        r("ok.German.x265", 9), r("mid.German.x264", 12), r("english.x265", 6, langs=("English",)),
        r("tiny.German.x265", 1.5), r("other.German.x265", 7, qid=3), r("big.German.x264", 38),
        r("h264-under-floor.German.x264", 4.5), r("gone.German.x265", 0.9),
    ], CTX, CFG)
    assert best["title"] == "ok.German.x265"
    reasons = {w["title"]: w["reason"] for w in why}
    assert reasons["english.x265"] == "Sprache passt nicht"
    assert reasons["gone.German.x265"] == "verdächtig klein"
    assert reasons["tiny.German.x265"] == "verdächtig klein"
    assert "Qualitätsstufe" in reasons["other.German.x265"]
    assert reasons["big.German.x264"] == "spart zu wenig"
    assert "Mindestbitrate" in reasons["h264-under-floor.German.x264"]


def test_choose_modes_and_torrents():
    cfg = dict(CFG, quality_mode="same_resolution")
    assert rules.choose([r("web.German.x265", 7, qid=3, source="tv")], CTX, cfg)[0]
    assert rules.choose([r("720.German.x265", 7, qid=5, res=720)], CTX, cfg)[0] is None
    assert rules.choose([r("t.German.x265", 9, protocol="torrent", seeders=1)], CTX, CFG)[0] is None
    assert rules.choose([r("t.German.x265", 9, protocol="torrent", seeders=9)], CTX, CFG)[0]
    assert rules.choose([r("e.x265", 9, langs=("English",))], CTX, dict(CFG, language_mode="any"))[0]
    assert rules.choose([r("e.x265", 9, langs=("English",))], CTX, dict(CFG, language_mode="keep"))[0] is None
    season = dict(CTX, season=1)
    assert rules.choose([r("ep.German.x265", 9, fullSeason=False, seasonNumber=1)], season, CFG)[0] is None
    assert rules.choose([r("s2.German.x265", 9, fullSeason=True, seasonNumber=2)], season, CFG)[0] is None
    assert rules.choose([r("s1.German.x265", 9, fullSeason=True, seasonNumber=1)], season, CFG)[0]


def test_same_tier_source_rules():
    cfg = dict(CFG, quality_mode="same_tier")
    remux = dict(CTX, source="remux", quality_id=30)
    pick = lambda rel, ctx=remux: rules.choose([rel], ctx, cfg)
    assert pick(r("enc.German.x264", 9))[0]                                   # Remux -> BluRay-Encode
    assert pick(r("web.German.x264", 9, qid=3, source="webdl"))[0]             # Remux -> WEB-DL
    assert pick(r("tv.German.x264", 9, qid=9, source="tv"))[1][0]["reason"].startswith("schlechtere Quelle")
    assert pick(r("rip.German.x264", 9, qid=15, source="webrip"))[0] is None
    assert pick(r("720.German.x264", 9, qid=6, res=720))[1][0]["reason"].startswith("andere Auflösung")
    assert pick(r("unk.German.x264", 9, qid=0, res=0, source="unknown"))[0] is None
    assert pick(r("disk.German", 9, qid=22, modifier="brdisk"))[0] is None
    hdtv = dict(CTX, source="tv", quality_id=9)
    assert pick(r("tv.German.x264", 9, qid=9, source="tv"), hdtv)[0]
    assert pick(r("rip.German.x264", 9, qid=15, source="webrip"), dict(CTX, source="webrip"))[0]
    assert rules.source_of({"source": "blurayRaw"}) == "remux" and rules.source_of({"source": "web"}) == "webdl"
    assert rules.summarize([{"reason": "andere Auflösung (DVD)"}, {"reason": "andere Auflösung (X)"},
                            {"reason": "abgelehnt: Sample"}]) == "2× andere Auflösung, 1× abgelehnt"


def test_compat_guards():
    pick = lambda title, ctx=CTX, **cfg: rules.choose([r(title, 9)], ctx, dict(CFG, **cfg))
    assert pick("F.German.DL.1080p.BluRay.AV1-G")[1][0]["reason"] == "AV1 nicht erlaubt"
    assert pick("F.German.DL.1080p.BluRay.AV1-G", allow_av1=True)[0]
    assert pick("F.German.DL.1080p.HDR.UHD.BDRip.x265-G")[1][0]["reason"] == "HDR-Release für SDR-Vorlage"
    assert pick("F.German.DL.DV.1080p.x265-G")[0] is None and pick("F.German.Dolby.Vision.1080p.x265-G")[0] is None
    assert pick("F.German.DL.1080p.HDR.x265-G", dict(CTX, hdr=True))[0]
    assert pick("F.German.DL.1080p.HDR.x265-G", hdr_guard=False)[0]
    assert pick("F.German.AC3MD.1080p.x265-G")[1][0]["reason"].startswith("Ton aus Mitschnitt")
    assert pick("F.German.LD.1080p.x265-G")[0] is None and pick("F.German.Line.Dubbed.1080p.x265-G")[0] is None
    assert pick("F.German.AC3D.DL.1080p.x265-G")[0] and pick("Old.Dvd.Hdready.German.1080p.x265-G")[0]
    from app.engine import _resolution
    assert _resolution(480, "1920x1080") == 1080 and _resolution(1080, "1920x800") == 1080
    assert _resolution(1080, "1440x1080") == 1080 and _resolution(720, "") == 720 and _resolution(0, "3840x1600") == 2160


# ---------- Ablauf ----------

@pytest.fixture(scope="module", autouse=True)
def server():
    srv = uvicorn.Server(uvicorn.Config(mock_arr.app, host="127.0.0.1", port=PORT, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(100):
        try:
            httpx.post(MOCK + "/_reset")
            break
        except httpx.HTTPError:
            time.sleep(0.05)
    yield
    srv.should_exit = True


@pytest.fixture
def fresh():
    httpx.post(MOCK + "/_reset")
    db.init()
    for t in ("items", "events", "settings", "totals"):
        db.conn().execute(f"DELETE FROM {t}")
    db.save_settings({"radarr_url": MOCK + "/radarr", "radarr_api_key": "testkey",
                      "sonarr_url": MOCK + "/sonarr", "sonarr_api_key": "testkey", "import_wait_min": 0})


def by_title():
    return {i["title"]: i for i in db.items()}


def test_dry_run_only_proposes(fresh):
    assert "Vorschläge" in engine.run()
    it = by_title()
    assert it["Dune (2021)"]["state"] == "vorschlag"
    assert json.loads(it["Dune (2021)"]["cand"])["guid"] == "d4"      # WEB-DL 7 GB schlägt BluRay 9 GB
    assert json.loads(it["Remux (2015)"]["cand"])["guid"] == "r1"     # HDTV 5 GB fällt als schlechtere Quelle raus
    assert "schlechtere Quelle" in it["Remux (2015)"]["note"]
    assert it["Blockiert (2020)"]["state"] == "vorschlag"
    assert it["Nur Englisch (2018)"]["state"] == "kein_treffer"
    assert it["Kurzfilm (2019)"]["eligible"] == 0 and it["Kurzfilm (2019)"]["skip_reason"] == "unter Mindestgröße"
    assert it["Geschützt (2017)"]["skip_reason"] == "Tag no-shrink"
    assert it["Schon klein (2022)"]["skip_reason"] == "schon nah an der Mindestbitrate"
    assert it["Dark – Staffel 1"]["state"] == "vorschlag"
    assert json.loads(it["Dark – Staffel 1"]["cand"])["guid"] == "s1"
    assert it["Dark – Staffel 2"]["skip_reason"] == "Staffel unvollständig"
    state = httpx.get(MOCK + "/_state").json()
    assert state["grabs"] == []
    assert state["searches"] == 5          # Dune, Blockiert, Nur Englisch, Remux, Dark S1: keine Suche für Ausgeschlossene
    # zweiter Lauf: Abklingzeit, keine neuen Indexer-Suchen
    engine.run()
    assert httpx.get(MOCK + "/_state").json()["searches"] == 5


def test_auto_replaces_and_verifies(fresh):
    db.save_settings({"dry_run": False, "quality_mode": "same_quality"})
    assert "3 geladen" in engine.run()
    assert sorted(httpx.get(MOCK + "/_state").json()["grabs"]) == ["b1", "d1", "s1"]
    assert all(i["state"] == "geladen" for i in db.items("state='geladen'")) and len(db.items("state='geladen'")) == 3
    httpx.post(MOCK + "/_advance")
    cfg = db.settings()
    engine.track_all(cfg)
    it = by_title()
    dune = it["Dune (2021)"]
    assert dune["state"] == "importiert" and dune["saved"] == 31 * GB and dune["new_size"] == 9 * GB
    dark = it["Dark – Staffel 1"]
    assert dark["state"] == "importiert" and abs(dark["saved"] - 42 * GB) < 100
    # Film 3: Import blockiert -> erster Durchgang merkt es sich, zweiter setzt ihn durch, dritter schließt ab
    assert it["Blockiert (2020)"]["state"] == "geladen" and it["Blockiert (2020)"]["blocked_ts"] > 0
    engine.track_all(cfg)
    cmds = httpx.get(MOCK + "/_state").json()["commands"]
    assert cmds and cmds[0]["name"] == "ManualImport" and cmds[0]["files"][0]["movieId"] == 3
    engine.track_all(cfg)
    b = by_title()["Blockiert (2020)"]
    assert b["state"] == "importiert" and b["forced"] == 1 and b["saved"] == 22 * GB
    # ersetzte Titel sind erst nach recheck_days wieder dran
    engine.run()        # holt nach, was im ersten Lauf wegen der Download-Grenze nicht mehr gesucht wurde
    before = httpx.get(MOCK + "/_state").json()["searches"]
    engine.run()
    assert httpx.get(MOCK + "/_state").json()["searches"] == before


def test_limits_recycle_bin_and_language_check(fresh):
    db.save_settings({"dry_run": False, "max_grabs": 1, "sonarr_url": ""})     # nur Filme
    assert "1 geladen" in engine.run()
    assert len(httpx.get(MOCK + "/_state").json()["grabs"]) == 1
    # falsche Tonspur nach dem Import -> Warnung statt Erfolg
    mock_arr.S["new_audio"] = "eng"
    for m in mock_arr.S["movies"].values():
        m["movieFile"]["languages"] = [mock_arr.EN]
    httpx.post(MOCK + "/_advance")
    engine.track_all(db.settings())
    warned = db.items("state='warnung'")
    assert len(warned) == 1 and "deutsche Tonspur" in warned[0]["note"]
    # ohne Papierkorb wird nichts geladen
    mock_arr.S["recycle"] = ""
    grabs = len(httpx.get(MOCK + "/_state").json()["grabs"])
    engine.run()
    assert len(httpx.get(MOCK + "/_state").json()["grabs"]) == grabs
    assert any("Papierkorb" in e["msg"] for e in db.conn().execute("SELECT msg FROM events"))


def test_upgrade_low_quality(fresh):
    engine.run()
    assert by_title()["Alt (1999)"]["skip_reason"] == "unter Mindestgröße"      # Aufwerten aus: bleibt liegen
    db.save_settings({"upgrade_enabled": True, "dry_run": False, "max_grabs": 10, "max_active": 10})
    engine.run()
    alt = by_title()["Alt (1999)"]
    assert alt["kind"] == "upgrade" and alt["state"] == "geladen"
    assert "u1" in httpx.get(MOCK + "/_state").json()["grabs"]       # kleinstes 1080p im Bereich 2-10 GB
    reasons = {w["title"].split("-")[-1]: w["reason"] for w in json.loads(alt["rejected"])}
    assert reasons["BIG"] == "über dem Größenbereich" and reasons["TINY"] == "unter dem Größenbereich"
    assert reasons["NOPE"].startswith("abgelehnt") and "Zielauflösung" in reasons["GRP"]
    httpx.post(MOCK + "/_advance")
    engine.track_all(db.settings())
    engine.track_all(db.settings()); engine.track_all(db.settings())
    alt = by_title()["Alt (1999)"]
    assert alt["state"] == "importiert" and alt["saved"] < 0 and "aufgewertet" in alt["note"]
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        st = c.get("/api/status").json()
        assert st["upgraded"] == 1 and st["saved"] > 0 and abs(st["grown"] - 1.6 * GB) < 100
        sizes = [i["cur_size"] for i in c.get("/api/items?sort=groesse").json()]
        assert sizes == sorted(sizes, reverse=True) and len(sizes) > 5
        sizes = [i["cur_size"] for i in c.get("/api/items?sort=groesse_auf").json()]
        assert sizes == sorted(sizes)
        assert c.put("/api/settings", json={"upgrade_min_gb": 5, "upgrade_max_gb": 2}).status_code == 422


def test_replace_av1(fresh):
    engine.run()
    assert by_title()["Avfilm (2023)"]["kind"] == "shrink" and httpx.get(MOCK + "/_state").json()["searches"] == 5
    db.save_settings({"recode_enabled": True, "dry_run": False, "max_grabs": 10, "max_active": 10, "allow_av1": True})
    engine.run()
    av = by_title()["Avfilm (2023)"]
    assert av["kind"] == "recode" and av["state"] == "geladen"
    assert "a1" in httpx.get(MOCK + "/_state").json()["grabs"]       # x265 5 GB; AV1 trotz allow_av1 ausgeschlossen
    reasons = {w["title"].split(".")[-1]: w["reason"] for w in json.loads(av["rejected"])}
    assert reasons["AV1-GRP"] == "AV1 nicht erlaubt" and reasons["x264-BIG"] == "über dem Größenbereich"
    httpx.post(MOCK + "/_advance")
    for _ in range(3):
        engine.track_all(db.settings())
    av = by_title()["Avfilm (2023)"]
    assert av["state"] == "importiert" and av["note"].startswith("AV1 ersetzt durch H265") and av["saved"] < 0
    engine.run()                                                     # jetzt x265: kein AV1-Kandidat mehr
    assert by_title()["Avfilm (2023)"]["state"] == "importiert"


def test_keep_mode_never_drops_german(fresh):
    """Sonarr führt die Staffel als 'English', die Dateien haben aber deutsche und englische Tonspur."""
    for f in mock_arr.S["epfiles"]:
        f["languages"] = [mock_arr.EN]
        f["mediaInfo"]["audioLanguages"] = "ger/eng"
    db.save_settings({"language_mode": "keep", "radarr_url": ""})
    engine.run()
    dark = by_title()["Dark – Staffel 1"]
    assert json.loads(dark["cand"])["guid"] == "s1"                 # German.DL, nicht das kleinere englische s3
    assert "Sprache passt nicht" in dark["note"]


def test_english_only_season_prefers_german_and_mixed_season_requires_it(fresh):
    db.save_settings({"language_mode": "keep", "radarr_url": ""})
    for f in mock_arr.S["epfiles"]:                                 # rein englische Staffel
        f["languages"] = [mock_arr.EN]
        f["mediaInfo"]["audioLanguages"] = "eng"
    engine.run()
    assert json.loads(by_title()["Dark – Staffel 1"]["cand"])["guid"] == "s1"     # deutsch 18 GB vor englisch 14 GB
    db.save_settings({"prefer_german": False})
    db.conn().execute("UPDATE items SET state='neu', last_search=0")
    engine.run()
    assert json.loads(by_title()["Dark – Staffel 1"]["cand"])["guid"] == "s3"     # ohne Vorrang: das kleinere englische
    mock_arr.S["epfiles"][0]["mediaInfo"]["audioLanguages"] = "ger/eng"           # eine Folge mit Deutsch genügt
    db.conn().execute("UPDATE items SET state='neu', last_search=0")
    engine.run()
    assert json.loads(by_title()["Dark – Staffel 1"]["cand"])["guid"] == "s1"


def _english(files):
    for f in files:
        f["languages"] = [mock_arr.EN]
        f["mediaInfo"]["audioLanguages"] = "eng"


def _ep_rel(ep, gb=2.0, german=True, guid=None):
    title = f"Dark.S01E{ep:02d}.{'German.DL.' if german else ''}1080p.WEB.x265-GRP"
    return mock_arr.rel(guid or f"e{ep}{'g' if german else 'x'}", title, gb, quality=mock_arr.WEBDL, rejections=(),
                        fullSeason=False, seasonNumber=1, episodeNumbers=[ep], langs=(mock_arr.DE,) if german else (mock_arr.EN,))


def test_german_fix_mixed_season_episode_by_episode(fresh):
    s1 = [f for f in mock_arr.S["epfiles"] if f["seasonNumber"] == 1]
    _english(s1[7:])                                            # Folgen 8, 9, 10 ohne Deutsch
    mock_arr.S["episode_rel"] = {1008: [_ep_rel(8), _ep_rel(8, 1.0, german=False)],
                                 1009: [_ep_rel(9, 30.0), _ep_rel(9, 2.5, guid="e9ok")],     # 30 GB über der Grenze
                                 1010: [_ep_rel(10, german=False)]}                           # nichts Deutsches
    db.save_settings({"radarr_url": "", "german_enabled": True, "dry_run": False})
    engine.run()
    dark = by_title()["Dark – Staffel 1"]
    assert dark["kind"] == "german" and dark["foreign_n"] == 3 and dark["state"] == "geladen"
    st = httpx.get(MOCK + "/_state").json()
    assert sorted(st["grabs"]) == ["e8g", "e9ok"] and st["searches"] == 3       # je Folge eine Suche, kein Staffelpaket
    assert json.loads(dark["old_files"]) == [s1[7]["id"], s1[8]["id"]]
    httpx.post(MOCK + "/_advance")
    engine.track_all(db.settings())
    dark = by_title()["Dark – Staffel 1"]
    assert dark["state"] == "kein_treffer" and dark["foreign_n"] == 1 and "1 Folge(n) weiter ohne" in dark["note"]
    files = [f for f in mock_arr.S["epfiles"] if f["seasonNumber"] == 1]
    assert sum(f["mediaInfo"]["audioLanguages"] == "eng" for f in files) == 1 and len(files) == 10
    engine.run()                                                # Abklingzeit: keine neue Suche für Folge 10
    assert httpx.get(MOCK + "/_state").json()["searches"] == 3


def test_german_fix_whole_season_uses_pack_and_budget_carries_over(fresh):
    s1 = [f for f in mock_arr.S["epfiles"] if f["seasonNumber"] == 1]
    _english(s1)
    db.save_settings({"radarr_url": "", "german_enabled": True})
    engine.run()
    dark = by_title()["Dark – Staffel 1"]
    assert dark["kind"] == "german" and json.loads(dark["cand"])["guid"] == "s1"    # deutsches Staffelpaket
    assert httpx.get(MOCK + "/_state").json()["searches"] == 1
    # ohne deutsches Staffelpaket: folgenweise, aber nur so weit das Suchkontingent reicht
    mock_arr.S["series_rel"] = [r for r in mock_arr.S["series_rel"] if r["guid"] != "s1"]
    mock_arr.S["episode_rel"] = {1000 + n: [_ep_rel(n)] for n in range(1, 11)}
    db.save_settings({"max_searches": 8})                           # Sonderarten bekommen die Hälfte: 4
    db.conn().execute("UPDATE items SET state='neu', last_search=0, cand=''")
    engine.run()
    cand = json.loads(by_title()["Dark – Staffel 1"]["cand"])
    assert len(cand["multi"]) == 3 and cand["unsearched"] == 7                   # 1 Staffelsuche + 3 Folgen = 4
    assert httpx.get(MOCK + "/_state").json()["searches"] == 1 + 4


def test_german_fix_movie_and_opt_out(fresh):
    m = mock_arr.S["movies"][1]["movieFile"]
    m["languages"], m["mediaInfo"]["audioLanguages"] = [mock_arr.EN], "eng"
    db.save_settings({"sonarr_url": "", "german_enabled": True, "language_mode": "keep", "prefer_german": False})
    engine.run()
    dune = by_title()["Dune (2021)"]
    assert dune["kind"] == "german" and json.loads(dune["cand"])["guid"] == "d4"     # kleinstes German.DL, nicht d2 (englisch)
    db.save_settings({"german_movies": False})
    engine.run()
    assert by_title()["Dune (2021)"]["kind"] == "shrink"
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        assert c.get("/api/status").json()["foreign_titles"] == 1
        assert [i["title"] for i in c.get("/api/items?state=deutsch").json()] == []      # Dune ist Vorschlag, nicht offen


def test_german_fix_gives_up_after_probe_and_keeps_half_budget(fresh):
    s1 = [f for f in mock_arr.S["epfiles"] if f["seasonNumber"] == 1]
    _english(s1)                                                    # ganze Staffel englisch, kein deutsches Paket,
    mock_arr.S["series_rel"] = [r for r in mock_arr.S["series_rel"] if r["guid"] != "s1"]
    mock_arr.S["episode_rel"] = {1000 + n: [_ep_rel(n, german=False)] for n in range(1, 11)}   # keine deutsche Folge
    db.save_settings({"german_enabled": True, "max_searches": 40})
    engine.run()
    dark = by_title()["Dark – Staffel 1"]
    assert dark["state"] == "kein_treffer" and "nach 3 Folgen ohne Treffer abgebrochen" in dark["note"]
    # 1 Staffelsuche + 3 Folgen für Deutsch, dazu die Film-Suchen fürs Verkleinern (Dune, Blockiert, Nur Englisch, Remux)
    assert httpx.get(MOCK + "/_state").json()["searches"] == 4 + 4
    assert by_title()["Dune (2021)"]["state"] == "vorschlag"


def test_stale_proposals_are_dropped(fresh):
    engine.run()
    assert by_title()["Dark – Staffel 1"]["state"] == "vorschlag"
    _english([f for f in mock_arr.S["epfiles"] if f["seasonNumber"] == 1][:2])
    for f in mock_arr.S["epfiles"]:
        f["size"] += 1                                              # Größe geändert -> Staffel wird neu eingelesen
    db.save_settings({"german_enabled": True, "max_searches": 0})   # Art wechselt auf Deutsch nachziehen
    engine.run()
    dark = by_title()["Dark – Staffel 1"]
    assert dark["kind"] == "german" and dark["state"] == "neu" and not dark["cand"]
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        assert by_title()["Dune (2021)"]["state"] == "vorschlag"
        c.put("/api/settings", json={"max_searches": 5})            # neutral: Vorschläge bleiben
        assert by_title()["Dune (2021)"]["state"] == "vorschlag"
        c.put("/api/settings", json={"min_savings_pct": 40})        # Regel geändert: Vorschläge verfallen
        assert by_title()["Dune (2021)"]["state"] == "neu"


def test_german_fix_order_whole_seasons_first(fresh):
    cfg = dict(db.settings(), german_enabled=True)
    row = dict(title="x", kind="german", eligible=1, resolution=1080, cur_size=1, floor_size=0)
    db.upsert_item("sonarr", "1:1", **dict(row, title="gemischt 5/10", episodes=10, foreign_n=5))
    db.upsert_item("sonarr", "2:1", **dict(row, title="ganz 8", episodes=8, foreign_n=8))
    db.upsert_item("sonarr", "3:1", **dict(row, title="gemischt 1/24", episodes=24, foreign_n=1))
    db.upsert_item("sonarr", "4:1", **dict(row, title="ganz 22", episodes=22, foreign_n=22))
    db.upsert_item("radarr", "9", **dict(row, title="Film", episodes=1, foreign_n=1))
    order = [i["title"] for i in engine.candidates(cfg, 20)]
    assert order == ["ganz 22", "ganz 8", "Film", "gemischt 1/24", "gemischt 5/10"]


def test_missing_recycle_bin_blocks_only_that_system(fresh):
    db.save_settings({"dry_run": False, "max_grabs": 10, "max_active": 10})
    mock_arr.S["recycle"] = "/x"
    import app.arr as arr_mod
    orig = arr_mod.recycle_bin
    arr_mod.recycle_bin = lambda system: "" if system == "sonarr" else "/x"
    try:
        engine.run()
    finally:
        arr_mod.recycle_bin = orig
    grabs = httpx.get(MOCK + "/_state").json()["grabs"]
    assert "s1" not in grabs and len(grabs) >= 3                   # Filme laufen trotz gesperrter Serien


def test_max_active_blocks_new_grabs(fresh):
    db.save_settings({"dry_run": False, "max_active": 2})
    engine.run()
    assert len(db.items("state='geladen'")) == 2
    engine.run()
    assert len(httpx.get(MOCK + "/_state").json()["grabs"]) == 2


def test_api_masks_keys(fresh):
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        s = c.get("/api/settings").json()
        assert "radarr_api_key" not in s and s["radarr_api_key_set"] is True
        assert c.put("/api/settings", json={"radarr_api_key": "", "max_grabs": 7}).status_code == 200
        assert db.get("radarr_api_key") == "testkey" and db.get("max_grabs") == 7
        assert c.put("/api/settings", json={"run_at": "25:99"}).status_code == 422
        assert c.post("/api/test/radarr").json()["ok"] is True
        assert c.get("/api/status").json()["dry_run"] is True
        assert c.get("/").status_code == 200
        db.upsert_item("radarr", "99", title="X", state="kein_treffer", last_search=time.time())
        assert c.post("/api/reset?state=kein_treffer").json() == {"reset": 1}
        assert db.items("ref='99'")[0]["state"] == "neu" and c.post("/api/reset?state=importiert").status_code == 422


def test_force_import_skips_sample_and_retry(fresh):
    """Liegt im Download ein Sample, wird nur dieses übergangen; ein alter Importfehler lässt sich ohne Neuladen wiederholen."""
    db.save_settings({"dry_run": False, "quality_mode": "same_quality"})
    engine.run()
    httpx.post(MOCK + "/_advance")
    mock_arr.S["with_sample"] = True
    cfg = db.settings()
    try:
        engine.track_all(cfg)
        b = by_title()["Blockiert (2020)"]
        # Zustand wie vor 0.6.4: Import am Sample gescheitert
        db.update_item(b["id"], state="fehler", note="Import blockiert: Sample")
        from fastapi.testclient import TestClient
        from app.main import app
        with TestClient(app) as c:
            assert c.post(f"/api/items/{b['id']}/retry-import").json()["state"] == "geladen"
            assert c.post(f"/api/items/{by_title()['Dune (2021)']['id']}/retry-import").status_code == 409
        engine.track_all(cfg)
        cmds = httpx.get(MOCK + "/_state").json()["commands"]
        assert cmds[0]["name"] == "ManualImport" and len(cmds[0]["files"]) == 1 and "ample" not in cmds[0]["files"][0]["path"]
        engine.track_all(cfg)       # Sample hält den Eintrag in der Warteschlange fest: trotzdem abschließen und aufräumen
        assert by_title()["Blockiert (2020)"]["state"] == "importiert"
        cmds = httpx.get(MOCK + "/_state").json()["commands"]
        assert cmds[-1]["name"] == "QueueDelete" and cmds[-1]["removeFromClient"] == "true"
    finally:
        mock_arr.S.pop("with_sample", None)


def test_progress_note_from_queue(fresh):
    """Unterwegs zeigt den Stand aus der Warteschlange von Sonarr/Radarr statt nur 'übergeben'."""
    db.save_settings({"dry_run": False, "quality_mode": "same_quality"})
    engine.run()
    for rec in mock_arr.S["queue"]["radarr"]:
        rec.update(size=4 * GB, sizeleft=1 * GB, timeleft="00:07:54")
    engine.track_all(db.settings())
    assert by_title()["Dune (2021)"]["note"] == "lädt 75 % · noch 00:07:54"
    assert engine._progress([{"status": "queued"}]) == "wartet im Download-Client"
    assert engine._progress([{"status": "completed", "trackedDownloadState": "importPending"}]) == "fertig geladen, Import steht an"
    assert engine._queue_msg({"statusMessages": [{"title": "x", "messages": ["Not an upgrade"]}]}) == "Not an upgrade"


def test_prefer_usenet():
    a = {"size": 3 * GB, "protocol": "torrent", "title": "X.German.DL.1080p"}
    b = {"size": 5 * GB, "protocol": "usenet", "title": "X.German.DL.1080p"}
    assert rules._smallest([a, b], {"prefer_usenet": True}) is b
    assert rules._smallest([a, b], {"prefer_usenet": False}) is a
    assert rules._smallest([a], {"prefer_usenet": True}) is a          # nur Torrent vorhanden: wird genommen


def test_3d_releases_rejected():
    for t in ("Avatar.2009.3D.German.DL.1080p.BluRay.x264-GRP", "Film.2012.German.DL.1080p.HSBS.x264", "Film.2012.H-SBS.1080p",
              "Film.2012.German.Half-OU.1080p.BluRay", "Film.2013.German.DL.1080p.BluRay.HOU.x264", "Film.3D.HOU.German"):
        assert rules.is_3d(t), t
        assert not all(ok for ok, _ in rules.compat_checks(t, {}, {"allow_av1": False, "hdr_guard": True}, "1080"))
    for t in ("Layer.Cake.2004.German.DL.1080p.BDRip.h265-WOTT", "Hours.2013.German.DL.1080p.BluRay.x264", "3.Days.to.Kill.2014.German.DL.1080p",
              "Soul.2020.German.DL.1080p.BluRay.x265", "Oui.ou.non.2010.German.1080p"):
        assert not rules.is_3d(t), t


def test_disc_images_rejected():
    """DVD-Abbilder sind keine Videodatei; Radarr meldet DVD-R als Quelle dvd mit Zusatz remux."""
    cfg = {"allow_av1": False, "hdr_guard": True}
    for t in ("127.Hours.GERMAN.2010.DL.PAL.DVDR-OldsMan", "Curse.of.Chucky.German.2013.DL.PAL.DVDR-MOViEiT", "Film.2010.German.DVD9-GRP",
              "Film.2010.German.COMPLETE.BLURAY-GRP", "Film.2012.German.DVD-R", "Film.2012.COMPLETE.UHD.BLURAY-X"):
        assert rules.is_disc(t) and not all(ok for ok, _ in rules.compat_checks(t, {}, cfg, "480")), t
    for t in ("Futurama.S03.Complete.German.DL.FS.DVDRip.XviD-TVS", "Futurama.S04.Complete.German.DL.FS.DVD.Rip.REPACK.X.viD-TVS",
              "Serie.S01.COMPLETE.German.BluRay.x264-GRP", "Serie.S01.German.COMPLETE.BluRay.1080p.x265-GRP", "Film.DVD-Rip.German.XviD"):
        assert not rules.is_disc(t), t
    q = {"quality": {"quality": {"id": 23, "name": "DVD-R", "source": "dvd", "resolution": 480, "modifier": "remux"}}}
    assert rules.quality_of(q)["source"] == ""
    assert rules.source_ok("", "dvd") and not rules.source_ok("dvd", "")


def test_vanished_download_and_self_import(fresh):
    """Verschwindet ein Download ohne Import, meldet der Verlauf den Fehlschlag; hat Sonarr/Radarr selbst importiert und
    der Eintrag hängt nur noch blockiert, wird abgeschlossen. Torrents bleiben dabei im Client."""
    from datetime import datetime, timezone
    db.save_settings({"dry_run": False, "quality_mode": "same_quality"})
    engine.run()
    dune = by_title()["Dune (2021)"]
    rec = next(r for r in mock_arr.S["queue"]["radarr"] if str(r["movieId"]) == dune["ref"])
    # a) Radarr importiert selbst, der Torrent bleibt als blockierter Eintrag stehen
    mock_arr.S["with_sample"] = True
    try:
        mock_arr._import("radarr", rec)
        rec["protocol"] = "torrent"
        engine.track_all(db.settings())
    finally:
        mock_arr.S.pop("with_sample", None)
    assert by_title()["Dune (2021)"]["state"] == "importiert"
    last = httpx.get(MOCK + "/_state").json()["commands"][-1]
    assert last["name"] == "QueueDelete" and last["removeFromClient"] == "false"
    # b) anderer Film: Download verschwindet, Verlauf meldet Fehlschlag
    other = next(i for i in db.items("state='geladen' AND system='radarr'"))
    mock_arr.S["queue"]["radarr"] = [r for r in mock_arr.S["queue"]["radarr"] if str(r["movieId"]) != other["ref"]]
    db.update_item(other["id"], grab_ts=time.time() - 3600)
    mock_arr.S["history"] = [{"eventType": "downloadFailed", "date": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                              "data": {"message": "Unpacking failed"}}]
    try:
        it = db.item(other["id"])
        assert engine._failed_in_history(it, "radarr") == "Download fehlgeschlagen: Unpacking failed"
        mock_arr.S["history"][0]["date"] = "2020-01-01T00:00:00Z"
        assert engine._failed_in_history(it, "radarr") == ""            # alter Fehlschlag vor dem Laden zählt nicht
    finally:
        mock_arr.S.pop("history", None)


def test_channel_in_progress_note(fresh):
    """Unterwegs nennt den Weg: Usenet oder Torrent, Download-Client und Indexer."""
    db.save_settings({"dry_run": False, "quality_mode": "same_quality"})
    engine.run()
    for rec in mock_arr.S["queue"]["radarr"]:
        rec.update(size=4 * GB, sizeleft=2 * GB, timeleft="00:05:00", protocol="usenet", downloadClient="SABnzbd", indexer="Beispiel (Prowlarr)")
    engine.track_all(db.settings())
    assert by_title()["Dune (2021)"]["note"] == "Usenet · SABnzbd · von Beispiel (Prowlarr) · lädt 50 % · noch 00:05:00"
    assert engine._channel({"protocol": "torrent", "downloadClient": "qBittorrent"}) == "Torrent · qBittorrent"
    assert engine._channel({}) == ""


def test_movie_check_rejects_other_films():
    mav = {"titles": ["Top Gun: Maverick", "Top Gun Maverick", "Top Gun 2"], "years": [2022, None]}
    ok = lambda title, ctx, **kw: rules.movie_check({"title": title, **kw}, ctx)[0]
    assert ok("Top.Gun.Maverick.2022.German.DL.2160p.UHD.BluRay.x265-GRP", mav)
    assert ok("Top.Gun.Maverick.German.DL.1080p.BluRay.x264-GRP", mav)                 # ohne Jahr, Titel passt
    assert not ok("Top.Gun.1986.German.DL.2160p.UHD.BluRay.x265-GRP", mav)             # Vorgänger
    assert not ok("Top.Gun.German.DL.2160p.UHD.BluRay.x265-GRP", mav)                  # Vorgänger ohne Jahr
    assert not ok("Top.Gun.Remastered.German.DL.1080p.BluRay.x264", mav)
    old = {"titles": ["Top Gun", "Top Gun - Sie fürchten weder Tod noch Teufel"], "years": [1986]}
    assert ok("Top.Gun.1986.German.DL.1080p.BluRay.x264", old) and ok("Top.Gun.German.DL.1080p.BluRay.x264", old)
    assert not ok("Top.Gun.Maverick.2022.German.DL.1080p.BluRay.x264", old)
    lotr = {"titles": ["Der Herr der Ringe - Die Gefährten", "The Lord of the Rings: The Fellowship of the Ring"], "years": [2001]}
    assert ok("Der.Herr.der.Ringe.Die.Gefaehrten.Extended.2001.German.DL.1080p.BluRay.x265-GRP", lotr)
    assert ok("Der.Herr.der.Ringe.Die.Gefahrten.EXTENDED.German.DL.1080p.BluRay.x264", lotr)
    assert ok("The.Lord.of.the.Rings.The.Fellowship.of.the.Ring.2001.EE.German.DL.1080p", lotr)
    assert not ok("Der.Herr.der.Ringe.1978.German.DL.1080p.BluRay.x264", lotr)         # Zeichentrickfilm
    assert not ok("Der.Herr.der.Ringe.Die.zwei.Tuerme.2002.Extended.German.DL.1080p", lotr)      # Fortsetzung, ein Jahr später
    towers = {"titles": ["Der Herr der Ringe - Die zwei Türme"], "years": [2002]}
    assert not ok("Der.Herr.der.Ringe.Die.Gefaehrten.2001.Extended.German.DL.1080p", towers)
    assert not ok("Der.Herr.der.Ringe.Die.Gefaehrten.Extended.German.DL.1080p", towers)
    assert not ok("Die.Gefaehrten.German.DL.1080p.WEB.x264", lotr)                     # Namensvetter ohne Jahr
    # Titel, die selbst wie ein Jahr aussehen
    assert ok("1917.2019.German.DL.1080p.BluRay.x264", {"titles": ["1917"], "years": [2019]})
    assert ok("1917.German.DL.1080p.BluRay.x264", {"titles": ["1917"], "years": [2019]})
    assert ok("Blade.Runner.2049.2017.German.DL.1080p", {"titles": ["Blade Runner 2049"], "years": [2017]})
    assert not ok("Blade.Runner.1982.Final.Cut.German.DL.1080p", {"titles": ["Blade Runner 2049"], "years": [2017]})
    # deutscher Titel, den Radarr nicht kennt: das Jahr genügt
    assert ok("Terminator.4.Die.Erloesung.2009.German.DL.1080p.BDRip.h265", {"titles": ["Terminator: Die Erlösung", "Terminator Salvation"], "years": [2009]})
    assert ok("Was.Radarr.anders.nennt.German.DL.1080p", {"titles": ["Titel A"], "years": [2010]}, movieTitles=["Titel A"])
    assert ok("Egal.German.1080p", {"season": 2, "titles": ["X"]}) and ok("Egal.German.1080p", {})   # Serien und alter Kontext: keine Prüfung


def test_download_mapped_to_other_title(fresh):
    """Release, das Radarr einem anderen Film zuordnet: wird nicht gewählt; hängt es doch dort in der Warteschlange,
    wird es entfernt und als Fehler gemeldet statt ewig als unterwegs zu stehen."""
    assert not rules.mapped_check({"mappedMovieId": 7}, {"params": {"movieId": 3}})[0]
    assert rules.mapped_check({"mappedMovieId": 3}, {"params": {"movieId": 3}})[0]
    assert rules.mapped_check({}, {"params": {"movieId": 3}})[0] and rules.mapped_check({"mappedMovieId": 0}, {"params": {"movieId": 3}})[0]
    assert not rules.mapped_check({"mappedSeriesId": 9}, {"params": {"seriesId": 2, "seasonNumber": 1}})[0]
    db.save_settings({"dry_run": False, "quality_mode": "same_quality"})
    engine.run()
    dune = by_title()["Dune (2021)"]
    rec = next(r for r in mock_arr.S["queue"]["radarr"] if str(r["movieId"]) == dune["ref"])
    rec["movieId"] = 999                                    # Radarr führt den Download unter einem anderen Film
    engine.track_all(db.settings())
    after = by_title()["Dune (2021)"]
    assert after["state"] == "fehler" and "anderen Titel" in after["note"]
    assert rec not in mock_arr.S["queue"]["radarr"]
    assert httpx.get(MOCK + "/_state").json()["commands"][-1]["name"] == "QueueDelete"


def test_vanished_download_becomes_error_after_an_hour(fresh):
    db.save_settings({"dry_run": False, "quality_mode": "same_quality"})
    engine.run()
    dune = by_title()["Dune (2021)"]
    mock_arr.S["queue"]["radarr"] = [r for r in mock_arr.S["queue"]["radarr"] if str(r["movieId"]) != dune["ref"]]
    engine.track_all(db.settings())
    assert by_title()["Dune (2021)"]["state"] == "geladen"                  # frisch geladen: noch Geduld
    db.update_item(dune["id"], grab_ts=time.time() - 3700)
    engine.track_all(db.settings())
    after = by_title()["Dune (2021)"]
    assert after["state"] == "fehler" and "verschwunden" in after["note"]
    from fastapi.testclient import TestClient
    from app.main import app
    other = next(i for i in db.items("state='geladen'"))
    with TestClient(app) as c:
        assert c.post(f"/api/items/{other['id']}/reset").json()["state"] == "neu"   # Verwerfen aus Unterwegs


def test_continuous_mode_and_mode_switch(fresh):
    """Dauerbetrieb: der Takt spart Kontingent an und sucht in Durchgängen; die Betriebsart schaltet Laden und Zeitplan."""
    from fastapi.testclient import TestClient
    from app import main
    main.PACE.update(credit=0.0, next_scan=0.0)
    with TestClient(main.app) as c:
        assert c.post("/api/mode", json={"mode": "quatsch"}).status_code == 422
        assert c.post("/api/mode", json={"mode": "manual"}).json() == {"mode": "manual"}
        cfg = db.settings()
        assert cfg["dry_run"] and not cfg["auto_enabled"] and c.get("/api/status").json()["mode"] == "manual"
        db.save_settings({"per_hour": 600, "quality_mode": "same_quality"})
        main._tick()
        assert main.PACE["credit"] == 0 and not db.items("state='vorschlag'")          # Manuell: kein Zeitplan
        assert c.post("/api/mode", json={"mode": "test"}).json() == {"mode": "test"}
        st = c.get("/api/status").json()
        assert st["mode"] == "test" and st["pace"]["per_hour"] == 600 and st["pace"]["next_min"] == 1
        main._tick()                                                                   # 600/h = 10 je Minute: reicht für einen Durchgang
        assert db.items("state='vorschlag'") and not db.items("state='geladen'")       # Testlauf: nur Vorschläge
        assert engine.STATUS["last_searched"] > 0 and main.PACE["next_scan"] > time.time()
        assert c.post("/api/mode", json={"mode": "auto"}).json() == {"mode": "auto"}
        assert not db.settings()["dry_run"] and c.get("/api/status").json()["mode"] == "auto"
        db.save_settings({"max_active": 1})
        main.PACE["credit"] = 30
        main._tick()
        assert len(db.items("state='geladen'")) == 1                                   # Automatik lädt, aber nie mehr als gleichzeitig erlaubt
        main.PACE["credit"] = 30
        before = engine.STATUS["last_run"]
        main._tick()
        assert engine.STATUS["last_run"] == before and c.get("/api/status").json()["pace"]["full"]   # alle Plätze belegt: kein Durchgang
        assert c.put("/api/settings", json={"per_hour": 999}).status_code == 422
    main.PACE.update(credit=0.0, next_scan=0.0)


def test_night_mode_runs_once_a_day(fresh, monkeypatch):
    from datetime import datetime as real
    from fastapi.testclient import TestClient
    from app import main
    main.PACE.update(credit=0.0, next_scan=0.0)
    db.save_settings({"quality_mode": "same_quality", "run_at": "02:30", "per_hour": 600})
    clock = {"t": real(2026, 12, 27, 1, 0)}
    monkeypatch.setattr(main, "datetime", type("D", (), {"now": staticmethod(lambda: clock["t"])}))
    with TestClient(main.app) as c:
        assert c.post("/api/mode", json={"mode": "night"}).json() == {"mode": "night"}
        st = c.get("/api/status").json()
        assert st["mode"] == "night" and st["pace"]["run_at"] == "02:30" and not db.settings()["dry_run"]
    assert main._tick("") == "" and not db.items("state='geladen'")       # vor der Startzeit: nichts, auch kein Dauerbetrieb
    clock["t"] = real(2026, 12, 27, 2, 31)
    assert main._tick("") == "2026-12-27" and db.items("state='geladen'")  # zur Startzeit: voller Lauf, lädt
    n, before = len(db.items("state='geladen'")), engine.STATUS["last_run"]
    assert main._tick("2026-12-27") == "2026-12-27" and engine.STATUS["last_run"] == before   # am selben Tag kein zweiter Lauf
    clock["t"] = real(2026, 12, 27, 4, 0)
    assert main._tick("") == "" and len(db.items("state='geladen'")) == n  # außerhalb der Stunde nach der Startzeit: nichts
    main.PACE.update(credit=0.0, next_scan=0.0)


def test_stop_running_pass(fresh, monkeypatch):
    """Stoppen bricht nach dem aktuellen Titel ab; ohne laufenden Lauf gibt es nichts zu stoppen."""
    from fastapi.testclient import TestClient
    from app.main import app
    db.save_settings({"dry_run": True, "quality_mode": "same_quality"})
    with TestClient(app) as c:
        assert c.post("/api/stop").status_code == 409
        real, calls = engine.search, []

        def search_then_stop(item, cfg, budget):
            calls.append(item["title"])
            assert c.post("/api/stop").json() == {"stopping": True}        # während des ersten Titels gedrückt
            return real(item, cfg, budget)
        monkeypatch.setattr(engine, "search", search_then_stop)
        result = engine.run()
    assert len(calls) == 1 and result.startswith("gestoppt") and not engine.STATUS["running"] and not engine.STATUS["stopping"]
    monkeypatch.setattr(engine, "search", real)
    assert not engine.run().startswith("gestoppt")                         # der nächste Lauf ist nicht mehr gestoppt


def test_paused_download_is_removed_and_blocklisted(fresh):
    """Steht ein Download dauerhaft angehalten (z. B. verschlüsseltes Archiv), wird er entfernt, gesperrt und als Fehler gemeldet.
    Ist dagegen die ganze Warteschlange angehalten, hat jemand den Client pausiert: dann bleibt alles stehen."""
    db.save_settings({"dry_run": False, "quality_mode": "same_quality", "paused_give_up_min": 180})
    engine.run()
    q = mock_arr.S["queue"]["radarr"]
    dune = by_title()["Dune (2021)"]
    rec = next(r for r in q if str(r["movieId"]) == dune["ref"])
    assert len(q) >= 2
    for r in q:
        r["status"] = "paused"                                  # alles angehalten: Client pausiert
    for it in db.items("state='geladen'"):
        db.update_item(it["id"], paused_ts=time.time() - 4 * 3600)
    engine.track_all(db.settings())
    assert by_title()["Dune (2021)"]["state"] == "geladen" and rec in q
    for r in q:
        r["status"] = "downloading"
    engine.track_all(db.settings())
    assert db.item(dune["id"])["paused_ts"] == 0                # läuft wieder: Uhr zurück
    rec.update(status="paused", statusMessages=[{"title": "x", "messages": ["Encrypted RAR"]}])
    engine.track_all(db.settings())
    it = db.item(dune["id"])
    assert it["state"] == "geladen" and it["paused_ts"] > 0 and "Encrypted RAR" in it["note"]   # erst merken, noch nichts tun
    db.update_item(dune["id"], paused_ts=time.time() - 181 * 60)
    engine.track_all(db.settings())
    it = db.item(dune["id"])
    assert it["state"] == "fehler" and "angehalten" in it["note"] and "Encrypted RAR" in it["note"]
    q = mock_arr.S["queue"]["radarr"]
    assert rec not in q
    last = httpx.get(MOCK + "/_state").json()["commands"][-1]
    assert last["name"] == "QueueDelete" and last["removeFromClient"] == "true" and last.get("blocklist") == "true"
    # abgeschaltet: nie entfernen
    db.save_settings({"paused_give_up_min": 0})
    other = next(i for i in db.items("state='geladen'"))
    rec2 = next(r for r in q if str(r["movieId"]) == other["ref"])
    rec2["status"] = "paused"
    db.update_item(other["id"], paused_ts=time.time() - 9 * 3600)
    engine.track_all(db.settings())
    assert db.item(other["id"])["state"] == "geladen" and rec2 in q


def test_all_downloads_stuck_is_not_a_paused_client(fresh):
    """Mehrere angefangene Usenet-Downloads stehen, sonst ist nichts in der Warteschlange: jeder für sich hängt (Indiana Jones,
    dreimal verschlüsselt). Ein pausierter Client hinterlässt dagegen höchstens einen angefangenen, der Rest steht bei 0 %."""
    db.save_settings({"dry_run": False, "quality_mode": "same_quality", "paused_give_up_min": 180})
    engine.run()
    q = mock_arr.S["queue"]["radarr"]
    mine = [i for i in db.items("state='geladen'") if i["system"] == "radarr"]
    assert len(q) >= 2 and len(mine) == len(q)
    for n, r in enumerate(q):                                   # Client pausiert: einer angefangen, die anderen warten
        r.update(status="paused", protocol="usenet", size=1000, sizeleft=500 if n == 0 else 1000)
    engine.track_all(db.settings())
    assert all(db.item(i["id"])["paused_ts"] == 0 for i in mine)
    for r in q:                                                 # Torrents laden nebeneinander: mehrere angefangene beweisen nichts
        r.update(protocol="torrent", sizeleft=500)
    engine.track_all(db.settings())
    assert all(db.item(i["id"])["paused_ts"] == 0 for i in mine)
    for r in q:
        r.update(protocol="usenet")
    engine.track_all(db.settings())
    assert all(db.item(i["id"])["paused_ts"] > 0 for i in mine)
    for i in mine:
        db.update_item(i["id"], paused_ts=time.time() - 181 * 60)
    engine.track_all(db.settings())
    assert all(db.item(i["id"])["state"] == "fehler" for i in mine) and not mock_arr.S["queue"]["radarr"]


def test_old_database_is_adopted(tmp_path, monkeypatch):
    """Datenbank aus der Zeit als Shrinkarr wird samt noch nicht eingearbeitetem Schreibprotokoll übernommen."""
    import shutil
    import sqlite3
    src, dst = tmp_path / "alt", tmp_path / "neu"
    src.mkdir(), dst.mkdir()
    c = sqlite3.connect(src / "shrinkarr.db")
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (x)")
    c.execute("INSERT INTO t VALUES (42)")
    c.commit()
    for f in src.iterdir():
        shutil.copy(f, dst)                          # Kopie bei offener Verbindung: Daten stehen noch im -wal
    c.close()
    monkeypatch.setattr(db, "DATA_DIR", str(dst))
    db._adopt_old_db()
    assert not (dst / "shrinkarr.db").exists()
    assert sqlite3.connect(dst / "caliparr.db").execute("SELECT x FROM t").fetchone() == (42,)
    db._adopt_old_db()                               # zweiter Aufruf ändert nichts


def _two_downloads():
    """Staffel 1 mit zwei einzeln geladenen Folgen, deren Import Sonarr beide blockiert."""
    s1 = [f for f in mock_arr.S["epfiles"] if f["seasonNumber"] == 1]
    _english(s1[7:9])
    mock_arr.S["episode_rel"] = {1008: [_ep_rel(8)], 1009: [_ep_rel(9)]}
    db.save_settings({"radarr_url": "", "german_enabled": True, "dry_run": False})
    engine.run()
    q = mock_arr.S["queue"]["sonarr"]
    assert len(q) == 2
    for r in q:
        r.update(trackedDownloadState="importBlocked", trackedDownloadStatus="warning")
    return by_title()["Dark – Staffel 1"], q


def _imports():
    return [c for c in mock_arr.S["commands"] if c["name"] == "ManualImport"]


def test_every_download_of_a_season_is_imported(fresh):
    """Zwei blockierte Downloads je Staffel: beide durchsetzen, auch wenn die Staffel aus 0.10.2 schon forced=1 trägt."""
    it, q = _two_downloads()
    db.update_item(it["id"], forced=1, blocked_ts=1)
    engine.track_all(db.settings())
    assert len(_imports()) == 2 and not q
    engine.track_all(db.settings())
    dark = by_title()["Dark – Staffel 1"]
    assert dark["state"] == "importiert" and dark["foreign_n"] == 0


def test_import_is_retried_and_gives_up(fresh):
    it, q = _two_downloads()
    db.update_item(it["id"], blocked_ts=1)
    mock_arr.S["manual_down"] = True                    # Sonarr startet gerade neu
    engine.track_all(db.settings())
    assert by_title()["Dark – Staffel 1"]["state"] == "geladen" and not _imports()
    mock_arr.S.pop("manual_down")
    engine.track_all(db.settings())
    assert not _imports()                               # erst nach der Wartezeit erneut

    def later():
        t = json.loads(db.item(it["id"])["imports"])
        for v in t.values():
            v["ts"] = 1
        db.update_item(it["id"], imports=json.dumps(t))
    mock_arr.S["import_lost"] = True
    for n in range(engine.IMPORT_TRIES):
        later()
        engine.track_all(db.settings())
    assert len(_imports()) == 2 * (engine.IMPORT_TRIES - 1)
    later()
    engine.track_all(db.settings())
    assert by_title()["Dark – Staffel 1"]["state"] == "fehler"
    t = json.loads(db.item(it["id"])["imports"])        # technischer Fehler: auch nach Tagen nicht löschen
    for v in t.values():
        v["end"] = 1
    db.update_item(it["id"], imports=json.dumps(t))
    engine.sweep("sonarr", list(q))
    assert not [c for c in mock_arr.S["commands"] if c["name"] == "QueueDelete"]
    assert sum(engine._retry_wait(n) for n in range(1, engine.IMPORT_TRIES + 1)) > 30 * 3600


def test_running_import_is_left_alone(fresh):
    it, q = _two_downloads()
    db.update_item(it["id"], blocked_ts=1)
    mock_arr.S["busy"] = True
    engine.track_all(db.settings())
    engine.sweep("sonarr", q)
    assert not mock_arr.S["commands"]


def test_sweep_picks_up_own_leftovers_only(fresh):
    it, q = _two_downloads()
    db.update_item(it["id"], state="fehler")
    foreign = {**q[0], "id": 77, "downloadId": "FREMD", "title": "Dark.S01E01.Selbst.Geladen"}
    engine.sweep("sonarr", [foreign])
    assert by_title()["Dark – Staffel 1"]["state"] == "fehler" and not mock_arr.S["commands"]
    db.update_item(it["id"], grabbed="", grab_ts=0)     # nie geladen, nur vorgeschlagen
    engine.sweep("sonarr", q)
    assert by_title()["Dark – Staffel 1"]["state"] == "fehler" and not mock_arr.S["commands"]
    db.update_item(it["id"], grab_ts=5)                 # vor 0.10.3 geladen: Herkunft aus dem Protokoll
    engine.sweep("sonarr", q)
    assert by_title()["Dark – Staffel 1"]["state"] == "geladen"
    engine.track_all(db.settings())
    engine.track_all(db.settings())
    assert len(_imports()) == 2 and by_title()["Dark – Staffel 1"]["state"] == "importiert"


def test_unmappable_download_is_removed_after_a_day(fresh):
    it, q = _two_downloads()
    db.update_item(it["id"], blocked_ts=1)
    mock_arr.S["unmapped"] = True
    engine.track_all(db.settings())
    assert by_title()["Dark – Staffel 1"]["state"] == "fehler" and not _imports()
    engine.sweep("sonarr", q)
    assert not mock_arr.S["commands"] and by_title()["Dark – Staffel 1"]["state"] == "fehler"
    t = json.loads(db.item(it["id"])["imports"])
    for v in t.values():
        v["end"] = 1
    db.update_item(it["id"], imports=json.dumps(t))
    engine.sweep("sonarr", list(q))
    cmds = mock_arr.S["commands"]
    assert [c["name"] for c in cmds] == ["QueueDelete"] * 2 and {c["blocklist"] for c in cmds} == {"true"}


def test_failed_download_is_retried_early_with_other_release(fresh):
    """Nach einem Tag ein anderes Release, höchstens dreimal; ein technisch gescheiterter Import zählt nicht dazu."""
    db.save_settings({"dry_run": False, "quality_mode": "same_quality", "sonarr_url": "", "max_active": 50, "max_grabs": 50, "max_searches": 50})
    engine.run()
    dune = by_title()["Dune (2021)"]
    first = json.loads(dune["grabbed"])[0]
    cfg, old = db.settings(), time.time() - engine.RETRY_SEC - 60

    def ids():
        return {i["id"] for i in engine.candidates(cfg, 50)}
    engine._fail(dune, "Download fehlgeschlagen: kaputt")
    mock_arr.S["queue"]["radarr"].clear()
    assert dune["id"] not in ids() and engine.backlog(cfg)["next"] < time.time() + engine.RETRY_SEC + 5
    db.update_item(dune["id"], last_search=old)
    assert dune["id"] in ids() and engine.backlog(cfg)["open"] >= 1
    engine.run()
    again = by_title()["Dune (2021)"]
    assert again["state"] == "geladen" and json.loads(again["grabbed"])[0] != first and json.loads(again["tried"]) == [first]
    db.update_item(dune["id"], state="fehler", last_search=old, note="Import nach 6 Versuchen nicht abgeschlossen")
    assert dune["id"] not in ids()
    db.update_item(dune["id"], note="Download fehlgeschlagen", fails=engine.RETRY_MAX + 1)
    assert dune["id"] not in ids()                     # Versuche verbraucht: normale Abklingzeit
    db.update_item(dune["id"], last_search=1)
    assert dune["id"] in ids()


def test_backlog_matches_candidates(fresh):
    engine.run(scan_only=True)
    cfg = db.settings()
    assert engine.backlog(cfg)["open"] == len(engine.candidates(cfg, 1000)) > 0
    db.conn().execute("UPDATE items SET state='kein_treffer', last_search=?", (time.time() - 86400,))
    b = engine.backlog(cfg)
    assert b["open"] == 0 == len(engine.candidates(cfg, 1000)) and b["waiting"] and abs(b["next"] - time.time() - 29 * 86400) < 60


def test_upgrade_falls_back_to_lower_resolution():
    def pick(have, rels, choose=rules.choose_upgrade, **kw):
        cfg = dict(CFG, upgrade_enabled=True, upgrade_target="2160", upgrade_max_gb=40, **kw)
        best, why = choose(rels, dict(CTX, resolution=have, source="dvd", cur_size=2 * GB, langs=["German"]), cfg)
        return best and best["title"], why
    hd = r("F.German.1080p.BluRay.x265-G", 9)
    sd = r("F.German.720p.BluRay.x265-G", 1.8, qid=6, res=720)            # unter upgrade_min_gb, über der Mindestbitrate
    dvd = r("F.German.DVDRip.x264-G", 1.5, qid=2, res=480, source="dvd")
    assert pick(480, [dvd, sd, hd])[0] == hd["title"]                     # 2160 fehlt: 1080 vor 720
    assert pick(480, [dvd, sd])[0] == sd["title"]
    assert pick(720, [dvd, sd])[0] is None                                # nie gleich oder kleiner als vorhanden
    best, why = pick(480, [dvd, sd, hd], upgrade_fallback=False)
    assert best is None and len(why) == 3                                 # Schalter aus; jedes Release nur einmal begründet
    assert pick(480, [dvd, hd], rules.choose_german)[0] == hd["title"]    # Deutsch nachziehen: Ziel zuerst
    assert pick(480, [dvd], rules.choose_german)[0] == dvd["title"]       # dann die vorhandene
    off = dict(CFG, upgrade_enabled=False)
    assert rules.choose_german([hd], dict(CTX, resolution=480, source="dvd", langs=[]), off)[0] is None


def test_switching_upgrade_on_searches_known_titles_again(fresh):
    from fastapi.testclient import TestClient
    from app import main
    db.save_settings({"min_size_gb": 0.5})
    engine.run(scan_only=True)
    db.conn().execute("UPDATE items SET state='kein_treffer', last_search=?", (time.time(),))
    with TestClient(main.app) as c:
        main.PACE["next_scan"] = 9e9
        assert c.put("/api/settings", json={"upgrade_enabled": True}).json()["upgrade_fallback"] is True
        assert main.PACE["next_scan"] == 0
    engine.run(scan_only=True)
    assert by_title()["Alt (1999)"]["state"] == "neu" and by_title()["Dune (2021)"]["state"] == "kein_treffer"
    main.PACE.update(credit=0.0, next_scan=0.0)


def test_space_reserve_holds_back_growth_only(fresh):
    db.save_settings({"upgrade_enabled": True, "dry_run": False, "max_grabs": 50, "max_active": 50, "max_searches": 50, "sonarr_url": "",
                      "quality_mode": "same_quality"})
    mock_arr.S["free_gb"] = 501                        # 1 GB über der Reserve, das Aufwerten braucht 3 GB
    engine.run()
    alt = by_title()["Alt (1999)"]
    assert alt["state"] == "vorschlag" and "freien Platz" in alt["note"]
    assert by_title()["Dune (2021)"]["state"] == "geladen"                       # Verkleinern läuft weiter
    cfg = db.settings()
    b = engine.backlog(cfg)
    assert b["no_room"] == 1 and b["growth"] > GB and b["open"] == len(engine.candidates(cfg, 1000))
    searches = mock_arr.S["searches"]
    engine.run()
    assert mock_arr.S["searches"] == searches          # wartende Vorschläge kosten keine Suchen und blockieren nichts
    assert sum("Platzreserve" in e["msg"] for e in db.conn().execute("SELECT msg FROM events")) == 1
    with pytest.raises(engine.arr.ArrError, match="Zu wenig Platz"):
        engine.grab(alt, cfg)
    mock_arr.S["free_gb"] = 9000
    engine.run()
    assert by_title()["Alt (1999)"]["state"] == "geladen"


def test_upgrade_scope(fresh):
    base = dict(CFG, upgrade_enabled=True)
    for scope, movie, season in (("both", "upgrade", "upgrade"), ("movies", "upgrade", "shrink"), ("series", "shrink", "upgrade")):
        cfg = dict(base, upgrade_scope=scope)
        assert engine._classify(9 * GB, 6000, 480, False, cfg, system="radarr")[0] == movie
        assert engine._classify(9 * GB, 6000, 480, False, cfg, system="sonarr")[0] == season
    sd = dict(CTX, resolution=480)
    assert rules.target_steps(sd, dict(base, upgrade_scope="movies"), own=True) == ["1080", "720", "480"]
    assert rules.target_steps(dict(sd, season=1), dict(base, upgrade_scope="movies"), own=True) == ["480"]


def test_replaced_titles_are_checked_again(fresh):
    """Nach der eingestellten Zeit: ohne Treffer bleibt der Titel ersetzt, sonst wird aufgewertet. Die Bilanz zählt beides."""
    from fastapi.testclient import TestClient
    from app.main import app
    db.save_settings({"upgrade_enabled": True, "dry_run": False, "max_grabs": 50, "max_active": 50, "max_searches": 50, "sonarr_url": "",
                      "quality_mode": "same_quality"})
    rels = mock_arr.S["movie_rel"][8]
    mock_arr.S["movie_rel"][8] = [x for x in rels if x["guid"] == "u4"]               # zunächst nur 720p
    engine.run()

    def finish():
        httpx.post(MOCK + "/_advance")
        for _ in range(3):
            engine.track_all(db.settings())
    finish()
    engine.run(scan_only=True)
    alt = by_title()["Alt (1999)"]
    assert alt["state"] == "importiert" and alt["resolution"] == 720 and alt["kind"] == "upgrade"
    cfg = db.settings()
    assert alt["id"] not in {i["id"] for i in engine.candidates(cfg, 1000)}
    db.update_item(alt["id"], last_search=time.time() - 91 * 86400)
    assert alt["id"] not in {i["id"] for i in engine.candidates(dict(cfg, recheck_days=0), 1000)}
    assert engine.backlog(cfg)["open"] == len(engine.candidates(cfg, 1000)) >= 1
    engine.run()                                                                      # noch nichts Besseres
    again = by_title()["Alt (1999)"]
    assert again["state"] == "importiert" and again["note"] == alt["note"] and time.time() - again["last_search"] < 60
    mock_arr.S["movie_rel"][8] = rels
    with TestClient(app) as c:
        before = c.get("/api/status").json()
        c.put("/api/settings", json={"upgrade_max_gb": 9})                            # Aufwerten geändert: sofort fällig
        engine.run()
        assert by_title()["Alt (1999)"]["state"] == "geladen"
        assert c.get("/api/status").json()["upgraded"] == before["upgraded"] == 1     # Bilanz geht nicht verloren
        finish()
        assert by_title()["Alt (1999)"]["resolution"] == 1080 and c.get("/api/status").json()["upgraded"] == 2
