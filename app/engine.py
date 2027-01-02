"""Ablauf: Bibliothek einlesen, Ersatz suchen, laden, Import nachverfolgen und prüfen."""
import json
import re
import threading
import time
from collections import Counter
from datetime import datetime

from . import arr, db, rules, watch

LOCK = threading.Lock()
STATUS = {"running": False, "step": "", "last_run": 0, "last_result": ""}
STOP = threading.Event()        # Abbruchwunsch für den laufenden Lauf
OPEN = ("neu", "kein_treffer", "vorschlag")
_GER_AUDIO = re.compile(r"(?<![a-z])(ger|deu|de|german|deutsch)(?![a-z])", re.I)
GB = 1024 ** 3


# ---------- Bibliothek einlesen ----------

def _resolution(quality_res, media_res):
    """Tatsächliche Auflösung aus mediaInfo ('1920x800'); die Qualitätsstufe nur als Ersatz, weil sie aus dem
    Dateinamen stammt und danebenliegen kann."""
    try:
        w, h = (int(x) for x in str(media_res).lower().split("x")[:2])
    except ValueError:
        return int(quality_res or 0)
    return 2160 if w >= 3000 or h >= 2000 else 1080 if w >= 1700 or h >= 1000 else 720 if w >= 1100 or h >= 700 else 480


def _is_hdr(file):
    mi = file.get("mediaInfo") or {}
    return bool(mi.get("videoDynamicRange") or mi.get("videoDynamicRangeType"))


def _classify(size, runtime, resolution, tagged, cfg, complete=True, codec="", foreign=0, system="sonarr"):
    """(Art, Grund fürs Auslassen). Sonderarten nur, wenn eingeschaltet: 'german' = Tonspur ohne Deutsch,
    'upgrade' = unter der Zielauflösung, 'recode' = AV1-Datei. Sonst 'shrink'."""
    if tagged:
        return "shrink", f"Tag {cfg['exclude_tag']}"
    if runtime <= 0:
        return "shrink", "Laufzeit unbekannt"
    if cfg["german_enabled"] and foreign and resolution and (system == "sonarr" or cfg["german_movies"]):
        return "german", ""                   # auch bei unvollständigen Staffeln: ersetzt wird folgenweise
    if not complete:
        return "shrink", "Staffel unvollständig"
    if rules.upgrades(cfg, system == "sonarr") and resolution and int(rules.res_bucket(resolution)) < int(cfg["upgrade_target"]):
        return "upgrade", ""
    if cfg["recode_enabled"] and resolution and codec == "av1":
        return "recode", ""
    if not resolution:
        return "shrink", "Auflösung unbekannt"
    if cfg["skip_2160"] and rules.res_bucket(resolution) == "2160":
        return "shrink", "4K ausgenommen"
    if size < cfg["min_size_gb"] * GB:
        return "shrink", "unter Mindestgröße"
    if size * (1 - cfg["min_savings_pct"] / 100) < rules.lowest_floor_bytes(runtime, resolution, cfg["floors"], cfg["allow_av1"]):
        return "shrink", "schon nah an der Mindestbitrate"
    return "shrink", ""


def _store_scan(system, ref, title, size, q, resolution, codec, runtime, tagged, cfg, complete=True, episodes=1,
                langs=None, foreign=0):
    kind, reason = _classify(size, runtime, resolution, tagged, cfg, complete, codec, foreign, system)
    # andere Art (z. B. Aufwerten eingeschaltet): nach anderen Regeln suchen, nicht erst nach der Abklingzeit
    db.conn().execute("UPDATE items SET state='neu', last_search=0, note='', rejected='' WHERE system=? AND ref=? "
                      "AND state='kein_treffer' AND kind<>?", (system, ref, kind))
    db.upsert_item(system, ref, title=title, cur_size=size, quality=q.get("name", ""), quality_id=q.get("id"),
                   resolution=resolution, codec=codec, runtime_sec=runtime, source=q.get("source") or "",
                   floor_size=rules.lowest_floor_bytes(runtime, resolution or 1080, cfg["floors"], cfg["allow_av1"]) if runtime else 0,
                   kbps=int(size * 8 / runtime / 1000) if runtime else 0, kind=kind, episodes=episodes,
                   langs=None if langs is None else ",".join(langs), foreign_n=foreign,
                   eligible=0 if reason else 1, skip_reason=reason)


def _season_info(files, fallback_runtime):
    """Kennzahlen einer Staffel aus ihren Episodendateien; maßgeblich ist die häufigste Qualitätsstufe."""
    top = Counter(rules.quality_of(f)["id"] for f in files).most_common(1)[0][0]
    ref_file = next(f for f in files if rules.quality_of(f)["id"] == top)
    q = rules.quality_of(ref_file)
    mi = ref_file.get("mediaInfo") or {}
    runtimes = [rules.parse_runtime((f.get("mediaInfo") or {}).get("runTime")) for f in files]
    return {"q": q, "resolution": _resolution(q["resolution"], mi.get("resolution")),
            "codec": rules.codec_of(mi.get("videoCodec")), "hdr": _is_hdr(ref_file),
            "runtime": sum(runtimes) if all(runtimes) else fallback_runtime,
            "size": sum(int(f.get("size") or 0) for f in files),
            # jede Sprache, die in irgendeiner Folge vorkommt: hat eine Folge Deutsch, muss der Ersatz Deutsch haben
            "langs": sorted(set().union(*(rules.audio_langs(f) for f in files))),
            "foreign": sum(1 for f in files if rules.lacks_german(f))}


def scan(system, cfg):
    tag = arr.excluded_tag_id(system, cfg["exclude_tag"])
    seen = set()
    if system == "radarr":
        movies = arr.get("radarr", "/movie")
        SPACE["paths"]["radarr"] = [m["path"] for m in movies if m.get("path")]
        for m in movies:
            f = m.get("movieFile")
            if not (m.get("hasFile") and f):
                continue
            mi = f.get("mediaInfo") or {}
            q = rules.quality_of(f)
            runtime = rules.parse_runtime(mi.get("runTime")) or int(m.get("runtime") or 0) * 60
            ref = str(m["id"])
            seen.add(ref)
            title = f"{m.get('title', '?')} ({m.get('year')})" if m.get("year") else m.get("title", "?")
            _store_scan("radarr", ref, title, int(f.get("size") or 0), q,
                        _resolution(q["resolution"], mi.get("resolution")), rules.codec_of(mi.get("videoCodec")),
                        runtime, tag in (m.get("tags") or []), cfg,
                        langs=rules.audio_langs(f), foreign=int(rules.lacks_german(f)))
    else:
        known = {i["ref"]: i for i in db.items("system='sonarr'")}
        series = arr.get("sonarr", "/series")
        SPACE["paths"]["sonarr"] = [s["path"] for s in series if s.get("path")]
        for s in series:
            seasons = [x for x in s.get("seasons") or []
                       if x.get("seasonNumber") and int((x.get("statistics") or {}).get("episodeFileCount") or 0)]
            # Episodendateien nur holen, wenn eine Staffel neu ist oder sich ihre Größe geändert hat
            stale = [x for x in seasons if not (known.get(f"{s['id']}:{x['seasonNumber']}") or {}).get("resolution")
                     or known[f"{s['id']}:{x['seasonNumber']}"]["langs"] is None
                     or known[f"{s['id']}:{x['seasonNumber']}"]["cur_size"] != int(x["statistics"].get("sizeOnDisk") or 0)]
            by_season = {}
            if stale:
                STATUS["step"] = f"Einlesen: {s.get('title', '?')}"
                try:
                    for f in arr.get("sonarr", "/episodefile", seriesId=s["id"]):
                        by_season.setdefault(f.get("seasonNumber"), []).append(f)
                except arr.ArrError as e:
                    db.log("warn", "sonarr", s.get("title", "?"), f"Episodendateien: {e}")
            for season in seasons:
                st = season["statistics"]
                n = int(st["episodeFileCount"])
                ref = f"{s['id']}:{season['seasonNumber']}"
                seen.add(ref)
                old = known.get(ref) or {}
                fallback = int(s.get("runtime") or 0) * 60 * n
                files = by_season.get(season["seasonNumber"])
                if files:
                    info = _season_info(files, fallback)
                else:
                    info = {"q": {"name": old.get("quality", ""), "id": old.get("quality_id"),
                                  "source": old.get("source", "")}, "resolution": old.get("resolution") or 0,
                            "codec": old.get("codec") or "", "runtime": old.get("runtime_sec") or fallback,
                            "langs": old["langs"].split(",") if old.get("langs") else ([] if old.get("langs") == "" else None),
                            "foreign": old.get("foreign_n") or 0}
                _store_scan("sonarr", ref, f"{s.get('title', '?')} – Staffel {season['seasonNumber']}",
                            int(st.get("sizeOnDisk") or 0), info["q"], info["resolution"], info["codec"],
                            info["runtime"], tag in (s.get("tags") or []), cfg,
                            complete=n >= int(st.get("totalEpisodeCount") or 0), episodes=n,
                            langs=info["langs"], foreign=info["foreign"])
    # Vorschläge verwerfen, deren Art sich geändert hat (z. B. Verkleinern -> Deutsch nachziehen)
    db.conn().execute("UPDATE items SET state='neu', cand='', rejected='', note='' WHERE system=? AND state='vorschlag' "
                      "AND kind != COALESCE(NULLIF(json_extract(cand, '$.kind'), ''), 'shrink')", (system,))
    for it in db.items("system=?", (system,)):
        if it["ref"] not in seen and it["state"] in OPEN:
            db.conn().execute("DELETE FROM items WHERE id=?", (it["id"],))
    return len(seen)


# ---------- Suchen ----------

def _season_files(item):
    sid, season = (int(x) for x in item["ref"].split(":"))
    files = [f for f in arr.get("sonarr", "/episodefile", seriesId=sid) if f.get("seasonNumber") == season]
    return sid, season, files


def _lang_names(obj):
    return [l.get("name") for l in obj.get("languages") or [] if isinstance(l, dict) and l.get("name")]


def _prepare(item, cfg):
    """Aktuellen Stand genau holen. Gibt den Kontext für die Auswahl zurück oder None, wenn nichts zu tun ist."""
    if item["system"] == "radarr":
        m = arr.get("radarr", f"/movie/{item['ref']}")
        f = m.get("movieFile") or {}
        ctx = {"cur_size": int(f.get("size") or 0), "quality_id": item["quality_id"], "kind": item["kind"],
               "resolution": item["resolution"], "runtime_sec": item["runtime_sec"], "source": item["source"],
               "langs": rules.audio_langs(f), "files": [f.get("id")], "episodes": 1, "hdr": _is_hdr(f),
               "titles": [t for t in [m.get("title"), m.get("originalTitle")]
                          + [a.get("title") for a in m.get("alternateTitles") or []] if t],
               "years": [m.get("year"), m.get("secondaryYear")],
               "params": {"movieId": int(item["ref"])}}
        return ctx if f and item["eligible"] else None
    sid, season, files = _season_files(item)
    if not files:
        return None
    info = _season_info(files, item["runtime_sec"])
    q, runtime, size = info["q"], info["runtime"], info["size"]
    complete = item["skip_reason"] != "Staffel unvollständig"
    kind, reason = _classify(size, runtime, info["resolution"], False, cfg, complete, info["codec"], info["foreign"])
    db.update_item(item["id"], cur_size=size, quality=q["name"], quality_id=q["id"], resolution=info["resolution"],
                   source=q["source"], codec=info["codec"], runtime_sec=runtime, kind=kind, episodes=len(files),
                   langs=",".join(info["langs"]), foreign_n=info["foreign"],
                   floor_size=rules.lowest_floor_bytes(runtime, info["resolution"] or 1080, cfg["floors"], cfg["allow_av1"]) if runtime else 0,
                   kbps=int(size * 8 / runtime / 1000) if runtime else 0,
                   eligible=0 if reason else 1, skip_reason=reason)
    if reason:
        return None
    return {"cur_size": size, "quality_id": q["id"], "resolution": info["resolution"], "runtime_sec": runtime,
            "source": q["source"], "kind": kind, "hdr": info["hdr"], "langs": info["langs"], "season": season,
            "episodes": len(files), "files": [f["id"] for f in files], "file_objs": files, "series_id": sid,
            "params": {"seriesId": sid, "seasonNumber": season}}


def _cand(best, kind=""):
    return {"kind": kind, "guid": best["guid"], "indexerId": best["indexerId"], "indexer": best.get("indexer", ""),
            "title": best["title"], "size": int(best["size"]), "protocol": best.get("protocol", ""),
            "codec": rules.codec_of(best["title"]), "quality": rules.quality_of(best)["name"]}


PROBE = 3


def _search_episodes(item, ctx, cfg, budget):
    """Folgenweise deutsche Releases für die Folgen ohne deutsche Tonspur suchen (je Folge eine Indexer-Suche)."""
    foreign = [f for f in ctx["file_objs"] if rules.lacks_german(f)]
    by_file = {}
    for e in arr.get("sonarr", "/episode", seriesId=ctx["series_id"], seasonNumber=ctx["season"]):
        by_file.setdefault(e.get("episodeFileId"), []).append(e)
    budget = min(budget, cfg["german_ep_per_run"])
    picks, why, used, gave_up = [], [], 0, False
    for f in foreign:
        eps = sorted(by_file.get(f["id"]) or [], key=lambda e: e.get("episodeNumber") or 0)
        if len(eps) != 1:
            why.append({"title": f.get("relativePath") or "?", "size": int(f.get("size") or 0), "stage": 0,
                        "reason": "Doppelfolge oder keine Zuordnung, bitte von Hand"})
            continue
        if used >= budget:
            break
        if used >= PROBE and not picks:         # drei Folgen ohne deutsches Release: vermutlich gibt es keine Synchronfassung
            gave_up = True
            break
        used += 1
        mi = f.get("mediaInfo") or {}
        q = rules.quality_of(f)
        ectx = {"cur_size": int(f.get("size") or 0), "resolution": _resolution(q["resolution"], mi.get("resolution")),
                "runtime_sec": rules.parse_runtime(mi.get("runTime")) or ctx["runtime_sec"] // max(ctx["episodes"], 1),
                "source": q["source"], "langs": rules.audio_langs(f), "hdr": _is_hdr(f), "season": ctx["season"],
                "episode": eps[0].get("episodeNumber"), "episodes": 1}
        STATUS["step"] = f"Suche: {item['title']} Folge {ectx['episode']}"
        best, w = rules.choose_german([r for r in arr.releases("sonarr", episodeId=eps[0]["id"])
                                        if r.get("title") not in ctx["spent"]], ectx, cfg)
        why += w
        if best:
            picks.append((f, best))
    searchable = sum(1 for f in foreign if len(by_file.get(f["id"]) or []) == 1)
    return picks, why, used, 0 if gave_up else searchable - used


DONE = ("importiert", "warnung")


def _spent(item):
    """Titel der Releases, die für diesen Titel schon fehlgeschlagen sind oder nicht hielten, was sie versprachen."""
    tried = json.loads(item["tried"] or "[]")
    if item["state"] in ("fehler", "warnung"):
        cand = json.loads(item["cand"] or "{}") or {}
        names = json.loads(item["grabbed"] or "[]") + [c.get("title") for c in cand.get("multi") or [cand]]
        tried = list(dict.fromkeys(tried + [n for n in names if n]))
    return tried[-40:]


def search(item, cfg, budget=10 ** 6):
    """Sucht Ersatz. Rückgabe: (Kontext, Release | Liste von Releases | None). ctx['queries'] = Indexer-Suchen."""
    ctx = _prepare(item, cfg)
    done = item["state"] in DONE
    if ctx is None:
        if done:
            db.update_item(item["id"], last_search=time.time())
        else:
            db.update_item(item["id"], state="neu", cand="", note="aktuell nichts zu tun")
        return None, None
    ctx["queries"], found, best, why, cand = 0, [], None, [], ""
    ctx["spent"] = _spent(item)
    if ctx["spent"] and item["state"] in ("fehler", "warnung"):
        db.update_item(item["id"], tried=json.dumps(ctx["spent"]))
    whole = ctx["kind"] != "german" or item["system"] == "radarr" or \
        all(rules.lacks_german(f) for f in ctx["file_objs"])
    if whole:                                   # Film, oder Staffel als Ganzes
        found = [r for r in arr.releases(item["system"], **ctx["params"]) if r.get("title") not in ctx["spent"]]
        ctx["queries"] = 1
        pick = {"upgrade": rules.choose_upgrade, "recode": rules.choose_recode,
                "german": rules.choose_german}.get(ctx["kind"], rules.choose)
        best, why = pick(found, ctx, cfg)
        if best:
            cand = json.dumps(_cand(best, ctx["kind"]))
    note = f"{len(found)} Releases geprüft"
    if ctx["kind"] == "german" and item["system"] == "sonarr" and not best and budget - ctx["queries"] > 0:
        picks, why2, used, left = _search_episodes(item, ctx, cfg, budget - ctx["queries"])
        ctx["queries"] += used
        why += why2
        note = f"{used} Folge(n) einzeln gesucht, {len(picks)} mit deutschem Release" + \
            (f", {left} noch nicht gesucht" if left else "") + \
            (f", nach {PROBE} Folgen ohne Treffer abgebrochen" if not picks and used >= PROBE and not left else "")
        if picks:
            best = [rel for _, rel in picks]
            old = sum(int(f.get("size") or 0) for f, _ in picks)
            new = sum(int(rel["size"]) for rel in best)
            ctx["files"] = [f["id"] for f, _ in picks]          # nur diese Dateien werden ersetzt
            cand = json.dumps({"kind": "german", "multi": [_cand(rel) for rel in best], "size": ctx["cur_size"] - old + new,
                               "title": f"{len(best)} Folgen einzeln, z. B. {best[0]['title']}", "unsearched": left,
                               "indexer": best[0].get("indexer", ""), "protocol": best[0].get("protocol", ""),
                               "quality": rules.quality_of(best[0])["name"]})
        elif left and not done:                 # Suchkontingent erschöpft: nächster Lauf macht weiter
            db.update_item(item["id"], state="neu", cand="", note=note)
            return ctx, None
    if done and not best:                       # erneute Prüfung ohne Ergebnis: bleibt ersetzt
        db.update_item(item["id"], last_search=time.time())
        return ctx, None
    summary = rules.summarize(why)
    why.sort(key=lambda w: (-w["stage"], -w["size"]))      # Beinahe-Treffer zuerst
    db.update_item(item["id"], state="vorschlag" if best else "kein_treffer", cand=cand, last_search=time.time(),
                   rejected=json.dumps(why[:12]), note=note + (f": {summary}" if summary else ""))
    return ctx, best


# ---------- Laden ----------

KINDS = {"upgrade": "Aufwerten", "recode": "AV1 ersetzen", "german": "Deutsch nachziehen"}


# Freier Platz abzüglich Reserve und laufender Downloads, je System in Byte; None = unbekannt oder Reserve aus.
# paths: Ordner der Filme und Serien, damit nur Stammordner zählen, in denen auch etwas liegt.
SPACE = {"room": {"radarr": None, "sonarr": None}, "paths": {}, "tight": False}


def measure_space(cfg):
    """Freien Platz neu holen. Ersetzte Dateien liegen erst im Papierkorb, deshalb zählt die volle Größe jedes Downloads."""
    pending = sum(int((json.loads(i["cand"] or "{}") or {}).get("size") or 0) for i in db.items("state='geladen'"))
    for system in SPACE["room"]:
        SPACE["room"][system] = None
        if not cfg["reserve_gb"] or not arr.enabled(system):
            continue
        try:
            roots = [r for r in arr.get(system, "/rootfolder") or [] if r.get("freeSpace") is not None]
        except arr.ArrError:
            continue
        paths = SPACE["paths"].get(system) or []
        used = [r for r in roots if any(p.startswith(r["path"].rstrip("/\\")) for p in paths)] or roots
        if used:
            SPACE["room"][system] = min(int(r["freeSpace"]) for r in used) - cfg["reserve_gb"] * GB - pending


def _fits(system, size, cur_size):
    """Passt ein Release, ohne die Reserve anzutasten? Was kleiner wird, darf immer."""
    room = SPACE["room"][system]
    return size <= cur_size or room is None or size <= room


def _no_room(item, size):
    """Vorschlag stehen lassen, bis Platz ist. Gemeldet wird nur der Beginn, nicht jeder Titel."""
    db.update_item(item["id"], note=f"wartet auf freien Platz ({size / GB:.1f} GB)")
    if not SPACE["tight"]:
        SPACE["tight"] = True
        db.log("warn", item["system"], "", "Platzreserve erreicht: Was die Bibliothek vergrößert, wartet, bis wieder Platz ist. Verkleinern läuft weiter")


def grab(item, cfg, ctx=None, release=None):
    """Lädt den Vorschlag. Ohne frischen Suchtreffer wird neu gesucht, weil Sonarr/Radarr Suchergebnisse nur kurz vorhalten."""
    system = item["system"]
    if watch.paused():
        raise arr.ArrError(f"Pause: {watch.STATE['why']}. Geladen wird erst wieder, wenn es stabil läuft.")
    if cfg["require_recycle_bin"] and not arr.recycle_bin(system):
        raise arr.ArrError(f"{system.capitalize()}: kein Papierkorb konfiguriert (Einstellungen → Medienverwaltung). "
                           "Ohne Rückweg lädt Caliparr nichts.")
    if release is None:
        ctx, release = search(item, cfg, cfg["max_searches"])
        if release is None:
            raise arr.ArrError("Vorschlag nicht mehr verfügbar")
        measure_space(cfg)
    size = json.loads(db.item(item["id"])["cand"])["size"]
    if not _fits(system, size, ctx["cur_size"]):
        _no_room(item, size)
        raise arr.ArrError(f"Zu wenig Platz: {size / GB:.1f} GB würden die Reserve von {cfg['reserve_gb']} GB angreifen")
    releases = release if isinstance(release, list) else [release]
    for rel in releases:
        arr.grab(system, rel)
    new = json.loads(db.item(item["id"])["cand"])["size"]
    db.update_item(item["id"], state="geladen", grab_ts=time.time(), blocked_ts=0, forced=0, paused_ts=0,
                   imports="", grabbed=json.dumps([r.get("title", "") for r in releases]),
                   old_size=ctx["cur_size"], old_files=json.dumps(ctx["files"]), new_size=0, saved=0,
                   note="an den Download-Client übergeben")
    db.log("info", system, item["title"],
           f"{KINDS.get(ctx['kind'], 'Verkleinern')}: {releases[0]['title']}"
           + (f" und {len(releases) - 1} weitere" if len(releases) > 1 else "")
           + f" ({new / GB:.1f} GB statt {ctx['cur_size'] / GB:.1f} GB)")


# ---------- Nachverfolgen ----------

def _fail(item, msg, **fields):
    db.update_item(item["id"], state="fehler", note=msg[:300], last_search=time.time(), fails=(item["fails"] or 0) + 1, **fields)


def _german_audio(files):
    """True/False, oder None wenn Sonarr/Radarr keine Sprachangaben liefern."""
    verdicts = []
    for f in files:
        audio = (f.get("mediaInfo") or {}).get("audioLanguages") or ""
        names = [n.lower() for n in _lang_names(f)]
        if not audio and not names:
            verdicts.append(None)
        else:
            verdicts.append("german" in names or bool(_GER_AUDIO.search(audio.replace("/", " "))))
    if False in verdicts:
        return False
    return None if None in verdicts else True


def _finish(item, files, cfg):
    db.update_item(item["id"], fails=0)
    new_size = sum(int(f.get("size") or 0) for f in files)
    saved = item["old_size"] - new_size
    kind = item["kind"]
    problems = []
    mi = files[0].get("mediaInfo") or {}
    q = rules.quality_of(files[0])
    resolution = _resolution(q["resolution"], mi.get("resolution")) or item["resolution"]
    if kind == "upgrade":
        got = re.search(r"(2160|1080|720)p", str((json.loads(item["cand"] or "{}") or {}).get("quality")))
        if int(rules.res_bucket(resolution)) < min(int(cfg["upgrade_target"]), int(got[1]) if got else 9999):
            problems.append("Zielauflösung nicht erreicht")
    elif kind == "recode":
        if rules.codec_of(mi.get("videoCodec")) == "av1":
            problems.append("immer noch AV1")
    elif kind == "german":
        left = sum(1 for f in files if rules.lacks_german(f)) if item["system"] == "sonarr" else 0
        if left:                                # Rest bleibt offen: ohne Treffer bis zur Abklingzeit, sonst sofort
            more = (json.loads(item["cand"] or "{}") or {}).get("unsearched")
            db.update_item(item["id"], state="neu" if more else "kein_treffer", last_search=time.time(),
                           new_size=new_size, saved=saved, cur_size=new_size, foreign_n=left, cand="",
                           langs=",".join(sorted(set().union(*(rules.audio_langs(f) for f in files)))),
                           note=f"{left} Folge(n) weiter ohne deutsche Tonspur")
            return db.log("ok", item["system"], item["title"],
                          f"Deutsch nachgezogen, {left} Folge(n) noch offen")
    elif saved <= 0:
        problems.append("neue Datei ist nicht kleiner")
    codec = rules.codec_of(mi.get("videoCodec"))
    if new_size < 0.9 * rules.floor_bytes(item["runtime_sec"], resolution, codec, cfg["floors"]):
        problems.append("liegt unter der Mindestbitrate")
    if (cfg["language_mode"] == "german" or kind == "german") and _german_audio(files) is False:
        problems.append("keine deutsche Tonspur erkannt")
    state = "warnung" if problems else "importiert"
    note = ("Bitte prüfen: " + ", ".join(problems) + ". Die alte Datei liegt im Papierkorb."
            if problems else {"upgrade": "aufgewertet auf " + q["name"],
                              "recode": "AV1 ersetzt durch " + codec.upper(),
                              "german": "deutsche Tonspur nachgezogen"}.get(kind, "ersetzt")) \
        + (" (Import erzwungen)" if item["forced"] else "")
    db.add_total(kind, saved, item["old_size"])
    if not problems:
        db.update_item(item["id"], tried="")
    db.update_item(item["id"], state=state, new_size=new_size, saved=saved, cur_size=new_size, note=note,
                   quality=q["name"], resolution=resolution, codec=codec,
                   langs=",".join(sorted(set().union(*(rules.audio_langs(f) for f in files)))),
                   foreign_n=sum(1 for f in files if rules.lacks_german(f)))
    db.log("warn" if problems else "ok", item["system"], item["title"],
           f"{note} – {abs(saved) / GB:.1f} GB {'gespart' if saved > 0 else 'mehr'}")


class ImportBlocked(arr.ArrError):
    """Der Import geht aus inhaltlichen Gründen nicht, ein weiterer Versuch ändert daran nichts."""


def _episode_files(item):
    """Folge -> Datei, die Sonarr dort jetzt führt (0 = keine)."""
    sid, season = (int(x) for x in item["ref"].split(":"))
    return {e["id"]: e.get("episodeFileId") or 0 for e in arr.get("sonarr", "/episode", seriesId=sid, seasonNumber=season) or []}


def _force_import(item, download_id):
    """Setzt den Import eines Downloads durch. Liefert die Zahl der übergebenen Dateien; 0 = alles darin ist schon ersetzt."""
    system = item["system"]
    found = arr.call(system, "GET", "/manualimport", timeout=180, downloadId=download_id, filterExistingFiles="false") or []
    files, skipped, done = [], 0, 0
    old = set(json.loads(item["old_files"] or "[]"))
    now_files = _episode_files(item) if system == "sonarr" else {}
    for f in found:
        other = rules.blocking_rejections({"rejections": [r.get("reason", "") if isinstance(r, dict) else r
                                                           for r in f.get("rejections") or []]})
        entry = {"path": f.get("path"), "quality": f.get("quality"), "languages": f.get("languages"),
                 "releaseGroup": f.get("releaseGroup"), "downloadId": download_id}
        if system == "radarr":
            if not f.get("movie") or str(f["movie"].get("id")) != item["ref"]:
                continue
            entry["movieId"] = f["movie"]["id"]
        else:
            sid = int(item["ref"].split(":")[0])
            if not f.get("series") or f["series"].get("id") != sid or not f.get("episodes"):
                continue
            entry["seriesId"] = sid
            entry["episodeIds"] = [e["id"] for e in f["episodes"]]
            # nur Folgen ersetzen, die noch die alte Datei haben (oder keine): Der Rest ist fertig oder war nicht gemeint
            held = [now_files.get(e, 0) for e in entry["episodeIds"]]
            if old and any(held) and not any(h in old for h in held):
                done += 1
                continue
        if other and all("sample" in r.lower() or "already imported" in r.lower() for r in other):
            skipped += 1                # Sample oder schon importierte Datei: auslassen, den Rest importieren
            continue
        if other:
            raise ImportBlocked("Import blockiert: " + other[0])
        files.append(entry)
    if not files:
        if done:
            return 0
        raise ImportBlocked("Import blockiert, keine zuordenbaren Dateien")
    arr.call(system, "POST", "/command", body={"name": "ManualImport", "files": files, "importMode": "auto"})
    db.update_item(item["id"], forced=1, note="Import erzwungen, warte auf Abschluss")
    db.log("info", system, item["title"], f"Blockierten Import durchgesetzt ({len(files)} Datei(en))" + (f", {skipped} Sample oder schon importierte übergangen" if skipped else ""))
    return len(files)


IMPORT_TRIES, IMPORT_RETRY_SEC, IMPORT_KEEP_SEC = 6, 1800, 86400


def _retry_wait(n):
    """Wartezeit nach dem n-ten Versuch: 0,5 / 1 / 2 / 4 / 8 / 16 Stunden, zusammen gut 31. Das übersteht auch eine
    RAID-Bereinigung, während der das Netzlaufwerk stundenlang hängt."""
    return IMPORT_RETRY_SEC * 2 ** max(n - 1, 0)


def _is_blocked(q):
    return (str(q.get("trackedDownloadState", "")).lower() in ("importblocked", "importpending")
            and str(q.get("trackedDownloadStatus", "")).lower() != "ok")


def _by_download(recs):
    """Sonarr führt ein Staffelpaket je Folge: auf einen Eintrag je Download zusammenfassen."""
    return {q.get("downloadId") or str(q["id"]): q for q in recs}


def _drop_rest(system, title, recs, why, block=False):
    """Übrig gebliebenen Download aus der Warteschlange nehmen. Torrents bleiben im Client (Seeding)."""
    for q in _by_download(recs).values():
        try:
            arr.call(system, "DELETE", f"/queue/{q['id']}", blocklist="true" if block else "false",
                     removeFromClient="false" if str(q.get("protocol", "")).lower() == "torrent" else "true")
        except arr.ArrError as e:
            db.log("warn", system, title, f"Rest des Downloads nicht aus der Warteschlange entfernt: {e}")
    db.log("info", system, title, why)


def _work_imports(item, blocked, mine):
    """Blockierte Importe durchsetzen, jeden Download für sich und mit Wiederholung (Sonarr kann gerade neu starten oder das
    Netzlaufwerk fehlen). Aufgegeben wird ein Titel erst, wenn nichts anderes mehr unterwegs ist."""
    system, now = item["system"], time.time()
    tries = json.loads(item["imports"] or "{}")
    groups = _by_download(blocked)
    for did, q in groups.items():
        t = tries.setdefault(did, {"n": 0, "ts": 0, "err": ""})
        if t["n"] >= IMPORT_TRIES or now - t["ts"] < _retry_wait(t["n"]):
            continue
        t["n"], t["ts"] = t["n"] + 1, now
        try:
            if not _force_import(item, q.get("downloadId")):
                _drop_rest(system, item["title"], [q], "Alles in diesem Download ist schon ersetzt, aus der Warteschlange entfernt")
        except ImportBlocked as e:
            t.update(n=IMPORT_TRIES, ts=0, err=str(e), content=True)
        except arr.ArrError as e:
            t["err"] = str(e)
            db.log("warn", system, item["title"], f"Importversuch {t['n']} von {IMPORT_TRIES}: {e}")
    gone = [t for d, t in tries.items() if d in groups and t["n"] >= IMPORT_TRIES and now - t["ts"] >= _retry_wait(t["n"])]
    for t in gone:
        t.setdefault("end", now)
    db.update_item(item["id"], imports=json.dumps(tries))
    if len(gone) == len(groups) and len(blocked) == len(mine):
        msg = next((t["err"] for t in gone if t["err"]), f"Import nach {IMPORT_TRIES} Versuchen nicht abgeschlossen")
        _fail(item, msg)
        db.log("warn", system, item["title"], msg)


def _ours(item, title):
    """Hat Caliparr dieses Release selbst geladen? Ein bloßer Vorschlag zählt nicht."""
    def norm(s):
        return re.sub(r"[\s._-]+", ".", s or "").lower()
    if not title or not item["grab_ts"]:
        return False
    if norm(title) in {norm(n) for n in json.loads(item["grabbed"] or "[]")}:
        return True
    # vor 0.10.3 geladen: steht nur im Protokoll ("Verkleinern: <Release> (… GB statt … GB)")
    return any(norm(": " + title) in norm(r["msg"]) for r in db.conn().execute(
        "SELECT msg FROM events WHERE system=? AND title=? AND msg LIKE '% GB statt %'", (item["system"], item["title"])))


def _importing(system):
    """Läuft oder wartet gerade ein Import? Sonarr löscht erst die alte Datei und kopiert dann: nicht dazwischenfunken."""
    return any(c.get("name") == "ManualImport" and str(c.get("status", "")).lower() in ("queued", "started")
               for c in arr.get(system, "/command") or [])


def sweep(system, queue):
    """Eigene Downloads, die nach Abschluss oder Fehler ihres Titels in der Warteschlange hängen: nachholen oder entfernen.
    Downloads, die Caliparr nicht selbst geladen hat, bleiben unberührt."""
    now = time.time()
    key = (lambda q: str(q.get("movieId"))) if system == "radarr" else (lambda q: f"{q.get('seriesId')}:{q.get('seasonNumber')}")
    stuck = _by_download([q for q in queue if _is_blocked(q)])
    if not stuck or _importing(system):
        return
    for did, q in stuck.items():
        row = db.items("system=? AND ref=?", (system, key(q)))
        if not row or row[0]["state"] == "geladen" or not _ours(row[0], q.get("title")):
            continue
        it = row[0]
        t = json.loads(it["imports"] or "{}").get(did) or {}
        old = set(json.loads(it["old_files"] or "[]"))
        if not old:
            continue
        if system == "radarr":
            f = (arr.get("radarr", f"/movie/{it['ref']}") or {}).get("movieFile") or {}
            current = {f.get("id")}
        else:
            current = {f["id"] for f in _season_files(it)[2]}
        if old & current and t.get("n", 0) < IMPORT_TRIES:
            db.update_item(it["id"], state="geladen", grab_ts=it["grab_ts"] or now, blocked_ts=1, forced=0,
                           note="Liegengebliebener Import wird nachgeholt")
            db.log("info", system, it["title"], f"Liegengebliebener Import wird nachgeholt: {q.get('title')}")
        elif not old & current:
            _drop_rest(system, it["title"], [q], f"Rest eines fertigen Downloads entfernt: {q.get('title')}")
        elif t.get("content") and now - t.get("end", now) >= IMPORT_KEEP_SEC:     # technische Fehler: liegen lassen
            _drop_rest(system, it["title"], [q], f"Nicht importierbarer Download nach einem Tag entfernt und gesperrt: {q.get('title')}", block=True)


def _queue_msg(rec):
    """Was Sonarr/Radarr selbst zu einem Warteschlangen-Eintrag meldet (erste Meldung, gekürzt)."""
    msgs = [rec.get("errorMessage") or ""] + [m for sm in rec.get("statusMessages") or [] for m in sm.get("messages") or []]
    return next((m.strip()[:160] for m in msgs if m and m.strip()), "")


def _channel(rec):
    """Über welchen Weg geladen wird: Usenet oder Torrent, Download-Client und Indexer, soweit Sonarr/Radarr sie nennen."""
    proto = {"usenet": "Usenet", "torrent": "Torrent"}.get(str(rec.get("protocol", "")).lower(), "")
    parts = [proto, str(rec.get("downloadClient") or "").strip()]
    indexer = str(rec.get("indexer") or "").strip()
    return " · ".join(p for p in parts if p) + (f" · von {indexer}" if indexer else "")


def _progress(mine):
    """Stand des Downloads aus der Warteschlange von Sonarr/Radarr, als kurzer Text für die Ansicht 'Unterwegs'."""
    recs = list({(q.get("downloadId") or id(q)): q for q in mine}.values())
    size, left = sum(q.get("size") or 0 for q in recs), sum(q.get("sizeleft") or 0 for q in recs)
    pct = f"{round(100 * (size - left) / size)} %" if size else ""
    q = recs[0]
    state, status = str(q.get("trackedDownloadState", "")).lower(), str(q.get("status", "")).lower()
    if state == "importing":
        return "fertig geladen, wird importiert"
    if state in ("importpending", "importblocked") or status == "completed":
        return "fertig geladen, Import steht an"
    if status == "paused":
        return "im Download-Client pausiert" + (f" ({pct})" if pct else "")
    if status in ("queued", "delay"):
        return "wartet im Download-Client"
    if status == "downloadclientunavailable":
        return "Download-Client nicht erreichbar"
    left_t = str(q.get("timeleft") or "").split(".")[0]
    return " · ".join(x for x in (f"lädt {pct}".strip(), f"noch {left_t}" if left_t and left_t != "00:00:00" else "") if x)


def _client_paused(queue, mine):
    """Hat jemand den ganzen Download-Client angehalten (dann abwarten) oder hängen die Downloads einzeln?
    Usenet-Clients laden der Reihe nach: Bei einer Pause ist höchstens einer angefangen, der Rest steht bei 0 %.
    Sind mehrere angefangen und angehalten, lief der Client nach jedem weiter, also hängt jeder für sich."""
    if len(queue) <= len(mine) or any(str(q.get("status", "")).lower() != "paused" for q in queue):
        return False
    started = {q.get("downloadId") or q.get("id") for q in queue if str(q.get("protocol", "")).lower() == "usenet"
               and 0 < (q.get("sizeleft") or 0) < (q.get("size") or 0)}
    return not (len(started) > 1 and any((q.get("downloadId") or q.get("id")) in started for q in mine))


def _failed_in_history(item, system):
    """Meldung, falls Sonarr/Radarr den Download seit dem Laden als fehlgeschlagen verbucht hat, sonst ''."""
    try:
        if system == "radarr":
            recs = arr.get("radarr", "/history/movie", movieId=int(item["ref"])) or []
        else:
            sid, season = (int(x) for x in item["ref"].split(":"))
            recs = arr.get("sonarr", "/history/series", seriesId=sid, seasonNumber=season) or []
    except (arr.ArrError, ValueError):
        return ""
    for r in recs:
        if "fail" not in str(r.get("eventType", "")).lower():
            continue
        try:
            when = datetime.fromisoformat(str(r.get("date", "")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if when >= item["grab_ts"] - 60:
            return "Download fehlgeschlagen: " + ((r.get("data") or {}).get("message") or "ohne Meldung")[:160]
    return ""


def track(item, cfg, queue):
    system, now = item["system"], time.time()
    old = set(json.loads(item["old_files"] or "[]"))
    if system == "radarr":
        f = (arr.get("radarr", f"/movie/{item['ref']}") or {}).get("movieFile")
        files, replaced = ([f] if f else []), bool(f) and f.get("id") not in old
        mine = [q for q in queue if str(q.get("movieId")) == item["ref"]]
    else:
        sid, season, files = _season_files(item)
        replaced = bool(files) and not old & {f["id"] for f in files}
        mine = [q for q in queue if q.get("seriesId") == sid and q.get("seasonNumber") == season]
    if replaced and not mine:
        return _finish(item, files, cfg)
    if not mine:
        # Sicherheitsnetz: derselbe Download hängt bei einem anderen Titel in der Warteschlange (falsch zugeordnetes Release).
        # Er würde sonst dort importiert. Entfernen und als Fehler melden.
        try:
            wanted = (json.loads(item["cand"] or "{}") or {}).get("title")
        except (ValueError, AttributeError):
            wanted = None
        strays = [q for q in queue if wanted and q.get("title") == wanted]
        if strays:
            for q in strays:
                try:
                    arr.call(system, "DELETE", f"/queue/{q['id']}", removeFromClient="true", blocklist="false")
                except arr.ArrError as e:
                    db.log("warn", system, item["title"], f"Falsch zugeordneten Download nicht entfernt: {e}")
            msg = f"{system.capitalize()} ordnet den Download einem anderen Titel zu, entfernt: {wanted}"
            _fail(item, msg)
            return db.log("warn", system, item["title"], msg)
    failed = [q for q in mine if "fail" in str(q.get("trackedDownloadState", "")).lower()
              or str(q.get("status", "")).lower() == "failed"]
    if failed:
        msg = failed[0].get("errorMessage") or "Download fehlgeschlagen"
        _fail(item, msg)
        return db.log("warn", system, item["title"], msg)
    blocked = [q for q in mine if _is_blocked(q)]
    if blocked and item["blocked_ts"] and _importing(system):
        return None
    if replaced and blocked and len(blocked) == len(mine):
        # alles ersetzt (von Caliparr erzwungen oder von Sonarr/Radarr selbst importiert); in der Warteschlange hängt nur
        # noch der Rest des Downloads (Samples, "already imported"): aufräumen, abschließen. Torrents bleiben im Client (Seeding).
        _drop_rest(system, item["title"], mine, "Rest des Downloads aus der Warteschlange entfernt")
        return _finish(item, files, cfg)
    if blocked:
        why = _queue_msg(blocked[0])
        why = f" – {system.capitalize()}: {why}" if why else ""
        if not item["blocked_ts"]:
            return db.update_item(item["id"], blocked_ts=now, note="Import wartet in der Warteschlange" + why)
        if item["forced"] and why and why not in (item["note"] or ""):
            db.update_item(item["id"], note="Import erzwungen, warte auf Abschluss" + why)
        if cfg["force_import"] and now - item["blocked_ts"] > cfg["import_wait_min"] * 60:
            _work_imports(item, blocked, mine)
        return None
    if mine:
        paused = [q for q in mine if str(q.get("status", "")).lower() == "paused"]
        # Angehalten heißt bei SABnzbd meist: verschlüsseltes Archiv oder fehlende Teile. Das löst sich nicht von selbst.
        if paused and len(paused) == len(mine) and not _client_paused(queue, mine):
            since = item["paused_ts"] or now
            limit = float(cfg.get("paused_give_up_min") or 0) * 60
            if not item["paused_ts"]:
                db.update_item(item["id"], paused_ts=now)
            elif limit and now - since >= limit:
                why = _queue_msg(mine[0])
                for q in {q.get("downloadId") or q["id"]: q for q in mine}.values():
                    try:
                        arr.call(system, "DELETE", f"/queue/{q['id']}", removeFromClient="true", blocklist="true")
                    except arr.ArrError as e:
                        db.log("warn", system, item["title"], f"Angehaltenen Download nicht entfernt: {e}")
                msg = (f"Download stand {round((now - since) / 60)} min angehalten im Download-Client"
                       + (f" ({why})" if why else "") + ", entfernt und gesperrt")
                _fail(item, msg, paused_ts=0)
                return db.log("warn", system, item["title"], msg)
        elif item["paused_ts"]:
            db.update_item(item["id"], paused_ts=0)                 # läuft wieder: Uhr zurückstellen
        note = " · ".join(x for x in (_channel(mine[0]), _progress(mine)) if x)
        if paused and (why := _queue_msg(mine[0])):
            note += f" · {why}"
        if note and note != item["note"]:
            db.update_item(item["id"], note=note)
        return None
    if not mine and not replaced and now - item["grab_ts"] > 600 and int(now // 60) % 10 == item["id"] % 10:
        msg = _failed_in_history(item, system)
        if msg:
            _fail(item, msg)
            return db.log("warn", system, item["title"], msg)
    current = {f.get("id") for f in (files if isinstance(files, list) else [files]) if f}
    if not mine and old and old <= current and now - item["grab_ts"] > 3600:
        # nichts ersetzt und seit einer Stunde kein Download mehr in der Warteschlange: nicht tagelang als unterwegs führen
        msg = "Download ist aus der Warteschlange verschwunden, ohne importiert zu werden"
        _fail(item, msg)
        return db.log("warn", system, item["title"], msg)
    if not mine and now - item["grab_ts"] > cfg["give_up_hours"] * 3600:
        if system == "sonarr" and files and old - {f["id"] for f in files}:
            return _finish(item, files, cfg)   # Staffel nur teilweise ersetzt: abschließen und Ergebnis prüfen
        _fail(item, "Download nie angekommen")
        db.log("warn", system, item["title"], "Download nie angekommen")
    return None


def track_all(cfg):
    if watch.paused():
        return                                  # keine Importe anstoßen, keine Versuche verbrauchen
    for system in ("radarr", "sonarr"):
        pending = db.items("system=? AND state='geladen'", (system,))
        tidy = cfg["force_import"] and int(time.time() // 60) % 10 == 0       # Reste nur alle zehn Minuten suchen
        if not (pending or tidy) or not arr.enabled(system):
            continue
        try:
            queue = arr.queue(system)
            for it in pending:
                track(it, cfg, queue)
            if tidy:
                sweep(system, queue)
        except arr.ArrError as e:
            db.log("warn", system, "", f"Nachverfolgung: {e}")


# ---------- Lauf ----------

RETRY_SEC, RETRY_MAX = 86400, 3
# Nach einem Fehlschlag mit einem anderen Release früher neu versuchen. Nicht, wenn nur der Import technisch scheiterte:
# Dann liegt der fertige Download noch in der Warteschlange.
_EARLY = f"(state='fehler' AND fails<={RETRY_MAX} AND note NOT LIKE 'Import nach %')"


def _waiting_sql():
    """Vorschläge, die die Datei vergrößern und gerade nicht neben die Reserve passen."""
    size = "COALESCE(json_extract(NULLIF(cand,''),'$.size'),0)"
    parts = [f"(system='{s}' AND {size}>{int(room)})" for s, room in SPACE["room"].items() if room is not None]
    return f"(state='vorschlag' AND {size}>cur_size AND ({' OR '.join(parts) or '0'}))"


def _kinds(cfg):
    return ["shrink"] + [k for k in ("german", "upgrade", "recode") if cfg[k + "_enabled"]]


def backlog(cfg):
    """Für die Anzeige: wie viele Titel jetzt zu suchen sind und wann der nächste wieder dran ist (None = keiner)."""
    now, cool = time.time(), cfg["cooldown_days"] * 86400
    kinds, systems = _kinds(cfg), [s for s in ("radarr", "sonarr") if arr.enabled(s)]
    if not systems:
        return {"open": 0, "next": None, "waiting": 0, "no_room": 0, "growth": 0}
    no_room, growth = db.conn().execute(
        f"""SELECT COALESCE(SUM({_waiting_sql()}),0), COALESCE(SUM(MAX(json_extract(cand,'$.size')-cur_size,0)),0)
            FROM items WHERE eligible=1 AND state='vorschlag' AND cand<>''""").fetchone()
    row = db.conn().execute(
        f"""SELECT COALESCE(SUM(due<=?),0) n, MIN(CASE WHEN due>? THEN due END) nxt, COALESCE(SUM(due>?),0) w FROM (
              SELECT CASE WHEN state='neu' OR (state='vorschlag' AND ?) THEN 0
                          WHEN {_EARLY} THEN last_search+{RETRY_SEC} WHEN state IN ('importiert','warnung') THEN last_search+{int(cfg['recheck_days']) * 86400}
                          ELSE last_search+? END due
              FROM items WHERE eligible=1 AND (state IN ('neu','vorschlag','kein_treffer','fehler')
                     OR ({int(cfg['recheck_days'])}>0 AND state IN ('importiert','warnung')))
                AND NOT (state='vorschlag' AND ?) AND NOT {_waiting_sql()}
                AND kind IN ({",".join("?" * len(kinds))}) AND system IN ({",".join("?" * len(systems))}))""",
        (now, now, now, not cfg["dry_run"], cool, bool(cfg["dry_run"]), *kinds, *systems)).fetchone()
    return {"open": row["n"], "next": row["nxt"], "waiting": row["w"], "no_room": no_room, "growth": growth}


def candidates(cfg, limit):
    """Offene Vorschläge zuerst (nur außerhalb des Testlaufs). Verkleinern nach größter möglicher Ersparnis in GB,
    Aufwerten und AV1-Ersatz nach niedrigster Auflösung; sind sie an, bekommen sie zusammen die Hälfte der Suchen."""
    cutoff = time.time() - cfg["cooldown_days"] * 86400
    states = "state='neu'" if cfg["dry_run"] else "state IN ('neu','vorschlag')"
    where = f"eligible=1 AND NOT {_waiting_sql()} AND kind IN (%s) AND ({states} OR (state IN ('kein_treffer','fehler') AND last_search < ?) " \
            "OR (" + _EARLY.replace("%", "%%") + f" AND last_search < {time.time() - RETRY_SEC})" \
            f" OR (state IN ('importiert','warnung') AND {int(cfg['recheck_days'])}>0 AND last_search < {time.time() - cfg['recheck_days'] * 86400}))"
    special = [k for k in ("german", "upgrade", "recode") if cfg[k + "_enabled"]]
    ups = db.items(where % ",".join("?" * len(special)), (*special, cutoff),
                   "state='vorschlag' DESC, kind, "
                   # Deutsch nachziehen: erst ganze Staffeln (ein Paket behebt viele Folgen, die größten zuerst),
                   # dann gemischte Staffeln mit den wenigsten offenen Folgen
                   "CASE WHEN kind='german' AND foreign_n < episodes THEN 1 ELSE 0 END, "
                   "CASE WHEN kind='german' AND foreign_n >= episodes THEN -foreign_n ELSE foreign_n END, "
                   "resolution, cur_size LIMIT %d" % (int(limit) // 2)) if special else []
    order = "state='vorschlag' DESC, cur_size - floor_size DESC LIMIT %d" % (int(limit) - len(ups))
    per = [db.items("system=? AND " + where % "?", (sys_, "shrink", cutoff), order) for sys_ in ("radarr", "sonarr")]
    shr = []                                    # Filme und Staffeln abwechselnd, sonst verdrängen große Staffeln alle Filme
    for i in range(max(map(len, per))):
        shr += per[0][i:i + 1] + per[1][i:i + 1]
    shr = shr[:int(limit) - len(ups)]
    out = []                                    # abwechselnd, damit die Download-Grenze keine Art aushungert
    for i in range(max(len(ups), len(shr))):
        out += shr[i:i + 1] + ups[i:i + 1]
    return out


PASS_MIN = 10        # ein Durchgang im Dauerbetrieb sucht mindestens so viele Titel, sonst reißt die Folgensuche ab


def run(scan_only=False, budget=None, rescan=True, quiet=False):
    if not LOCK.acquire(blocking=False):
        return "läuft bereits"
    STOP.clear()
    STATUS.update(running=True, step="Bibliothek einlesen", stopping=False)
    searched = grabbed = proposed = 0
    try:
        cfg = db.settings()
        systems = [s for s in ("radarr", "sonarr") if arr.enabled(s)]
        if not systems:
            raise arr.ArrError("Weder Radarr noch Sonarr eingerichtet")
        if watch.paused() and not scan_only:
            raise arr.ArrError(f"Pause, {watch.STATE['why']}")
        if rescan:
            for s in systems:
                if STOP.is_set():
                    break
                n = scan(s, cfg)
                db.log("info", s, "", f"{n} {'Filme' if s == 'radarr' else 'Staffeln'} eingelesen")
            STATUS["last_scan"] = time.time()
        track_all(cfg)
        if not scan_only:
            limit = int(budget) if budget else cfg["max_searches"]
            measure_space(cfg)
            if SPACE["tight"] and not db.items(_waiting_sql()):
                SPACE["tight"] = False
            max_grabs = limit if budget else cfg["max_grabs"]      # im Dauerbetrieb begrenzt nur "gleichzeitig offen"
            active = len(db.items("state='geladen'"))
            blocked, special = set(), 0
            for it in candidates(cfg, limit):
                if searched >= limit or STOP.is_set():
                    break
                room = limit - searched
                if it["kind"] != "shrink":                # Sonderarten zusammen höchstens die Hälfte der Suchen
                    room = min(room, limit // 2 - special)
                    if room <= 0:
                        continue
                if not cfg["dry_run"] and (grabbed >= max_grabs or active + grabbed >= cfg["max_active"]):
                    break
                if it["system"] in blocked:
                    continue
                STATUS["step"] = f"Suche: {it['title']}"
                try:
                    ctx, best = search(it, cfg, room)
                    searched += ctx["queries"] if ctx else 0
                    special += ctx["queries"] if ctx and it["kind"] != "shrink" else 0
                    if best and cfg["dry_run"]:
                        proposed += 1
                    elif best:
                        size = json.loads(db.item(it["id"])["cand"])["size"]
                        if not _fits(it["system"], size, ctx["cur_size"]):
                            _no_room(it, size)
                            continue
                        grab(it, cfg, ctx, best)
                        grabbed += 1
                        for s, room in SPACE["room"].items():
                            SPACE["room"][s] = None if room is None else room - size
                except arr.ArrError as e:
                    db.update_item(it["id"], note=str(e))
                    db.log("warn", it["system"], it["title"], str(e))
                    if "Papierkorb" in str(e) or "nicht erreichbar" in str(e):
                        blocked.add(it["system"])      # dieses System für den Rest des Laufs auslassen
        result = ("gestoppt, " if STOP.is_set() else "") + ("eingelesen" if scan_only else
                  f"{searched} gesucht, " + (f"{proposed} Vorschläge (Testlauf)" if cfg["dry_run"]
                                              else f"{grabbed} geladen"))
    except arr.ArrError as e:
        result = f"Abbruch: {e}"
        db.log("warn", "", "", result)
    except Exception as e:  # der Zeitplan darf an keinem Einzelfehler sterben
        result = f"Fehler: {type(e).__name__}: {e}"
        db.log("warn", "", "", result)
    finally:
        STATUS.update(running=False, step="", last_run=time.time(), last_searched=searched, stopping=False)
        LOCK.release()
    STATUS["last_result"] = result
    if not quiet or grabbed or proposed or not result[0].isdigit():      # Durchgänge ohne Ergebnis füllen das Protokoll nicht
        db.log("info", "", "", f"{'Durchgang' if quiet else 'Lauf'} beendet: {result}")
    return result
