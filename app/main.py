"""Caliparr: Weboberfläche, API und Zeitplan."""
import base64
import json
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import arr, bins, db, engine, rules, watch

VERSION = "0.15.0"
STATIC = os.path.join(os.path.dirname(__file__), "static")
WEB_USER, WEB_PASS = os.environ.get("WEB_USER", ""), os.environ.get("WEB_PASS", "")
_stop = threading.Event()


PACE = {"credit": 0.0, "next_scan": 0.0}     # Dauerbetrieb: angespartes Suchkontingent, nächstes Einlesen
MISSED = {"night": False}                     # Nachtlauf fiel in eine Pause und wird nachgeholt


def _mode(cfg):
    if not cfg["auto_enabled"]:
        return "manual"
    return "test" if cfg["dry_run"] else "night" if cfg.get("schedule") == "daily" else "auto"


def _plus_hour(hhmm):
    h, m = (int(x) for x in hhmm.split(":"))
    return "24:00" if h >= 23 else f"{h + 1:02d}:{m:02d}"


def _tick(last_day=""):
    """Ein Takt des Zeitplans (jede Minute): Papierkorb verstecken, Downloads nachverfolgen und im Dauerbetrieb
    das Suchkontingent ansparen. Ist genug für einen Durchgang beisammen, wird gesucht. Ist das Netzlaufwerk überlastet,
    ruht alles; ein dabei verpasster Nachtlauf wird nachgeholt."""
    if watch.paused():
        cfg = db.settings()
        now = datetime.now()
        if _mode(cfg) == "night" and cfg["run_at"] <= now.strftime("%H:%M") < _plus_hour(cfg["run_at"]) and last_day != now.strftime("%F"):
            MISSED["night"] = True
        return last_day
    try:
        bins.protect()
    except Exception as e:  # darf den Zeitplan nicht aufhalten
        db.log("warn", "", "", f"Papierkorb verstecken: {type(e).__name__}: {e}")
    cfg = db.settings()
    if engine.STATUS["running"]:
        return last_day
    rate = max(0, int(cfg.get("per_hour") or 0))
    if _mode(cfg) == "night":
        now = datetime.now()                       # einmal täglich ein voller Lauf, innerhalb einer Stunde nach der Startzeit
        due = cfg["run_at"] <= now.strftime("%H:%M") < _plus_hour(cfg["run_at"]) and last_day != now.strftime("%F")
        if due or MISSED["night"]:
            MISSED["night"] = False
            engine.run()
            return now.strftime("%F")
    elif cfg["auto_enabled"] and rate and any(arr.enabled(s) for s in ("radarr", "sonarr")):
        full = not cfg["dry_run"] and len(db.items("state='geladen'")) >= cfg["max_active"]
        PACE["credit"] = min(PACE["credit"] + rate / 60, max(rate, engine.PASS_MIN))
        if PACE["credit"] >= engine.PASS_MIN and not full:
            rescan = time.time() >= PACE["next_scan"]
            engine.run(budget=int(PACE["credit"]), rescan=rescan, quiet=True)
            if rescan:
                PACE["next_scan"] = time.time() + max(1, float(cfg.get("scan_every_h") or 6)) * 3600
            done = engine.STATUS.get("last_searched", 0)
            PACE["credit"] = PACE["credit"] - done if done else 0.0       # nichts zu suchen: neu ansparen statt jede Minute laufen
            return last_day
    if db.items("state='geladen'"):
        engine.track_all(cfg)
    return last_day


def _pace(cfg):
    """Für die Anzeige: Takt des Dauerbetriebs und Minuten bis zum nächsten Durchgang."""
    rate = max(0, int(cfg.get("per_hour") or 0))
    if _mode(cfg) == "night":
        return {"per_hour": 0, "next_min": None, "full": False, "run_at": cfg["run_at"]}
    if not cfg["auto_enabled"] or not rate:
        return {"per_hour": rate, "next_min": None, "full": False}
    full = not cfg["dry_run"] and len(db.items("state='geladen'")) >= cfg["max_active"]
    return {"per_hour": rate, "full": full,
            "next_min": max(0, round((engine.PASS_MIN - PACE["credit"]) / (rate / 60)))}


def _scheduler():
    """Jede Minute ein Takt, siehe _tick."""
    last_day = ""
    while not _stop.wait(60):
        try:
            last_day = _tick(last_day)
        except Exception as e:  # Zeitplan am Leben halten
            db.log("warn", "", "", f"Zeitplan: {type(e).__name__}: {e}")


@asynccontextmanager
async def lifespan(_app):
    db.init()
    threading.Thread(target=_scheduler, daemon=True).start()
    threading.Thread(target=watch.loop, args=(_stop,), daemon=True).start()
    yield
    _stop.set()


app = FastAPI(title="Caliparr", version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def auth(request: Request, call_next):
    if WEB_USER and request.url.path != "/api/health":
        try:
            scheme, token = request.headers.get("authorization", "").split(" ", 1)
            user, _, pw = base64.b64decode(token).decode().partition(":")
            ok = scheme.lower() == "basic" and secrets.compare_digest(user, WEB_USER) \
                and secrets.compare_digest(pw, WEB_PASS)
        except Exception:
            ok = False
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Caliparr"'})
    return await call_next(request)


@app.exception_handler(arr.ArrError)
async def arr_error(_request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=502)


def _public(item):
    for key in ("cand", "rejected", "old_files"):
        try:
            item[key] = json.loads(item[key]) if item[key] else None
        except ValueError:
            item[key] = None
    return item


@app.get("/api/health")
def health():
    return {"ok": True, "version": VERSION}


@app.get("/api/status")
def status():
    c = db.conn()
    counts = {r["state"]: r["n"] for r in c.execute("SELECT state, COUNT(*) n FROM items GROUP BY state")}
    tot = {r["kind"]: r for r in c.execute("SELECT * FROM totals")}

    def total(kind, key):
        return tot[kind][key] if kind in tot else 0
    fo = c.execute("SELECT COUNT(*) n, COALESCE(SUM(foreign_n),0) files FROM items WHERE foreign_n > 0").fetchone()
    pot = c.execute("SELECT COALESCE(SUM(json_extract(cand,'$.size')),0) cand, COALESCE(SUM(cur_size),0) cur "
                    "FROM items WHERE state='vorschlag' AND kind='shrink'").fetchone()
    lib = c.execute("SELECT COALESCE(SUM(cur_size),0) size, COUNT(*) n, COALESCE(SUM(eligible),0) el FROM items").fetchone()
    cfg = db.settings()
    return {"version": VERSION, **engine.STATUS, "counts": counts, "saved": total("shrink", "saved"), "before": total("shrink", "before"),
            "proposed_savings": pot["cur"] - pot["cand"], "library": lib["size"], "titles": lib["n"],
            "eligible": lib["el"], "upgraded": total("upgrade", "n"), "grown": -total("upgrade", "saved"),
            "recoded": total("recode", "n"), "recode_grown": -total("recode", "saved"), "german_fixed": total("german", "n"),
            "foreign_titles": fo["n"], "foreign_files": fo["files"], "dry_run": cfg["dry_run"], "auto_enabled": cfg["auto_enabled"],
            "mode": _mode(cfg), "pace": _pace(cfg), "nas_pause": watch.info(), "backlog": engine.backlog(cfg),
            "configured": {s: arr.enabled(s) for s in ("radarr", "sonarr")}}


SORTS = {"potenzial": "cur_size - floor_size DESC", "groesse": "cur_size DESC",
         "groesse_auf": "cur_size ASC", "bitrate": "kbps DESC", "titel": "title COLLATE NOCASE", "neu": "updated DESC"}


@app.get("/api/items")
def list_items(state: str = "", system: str = "", q: str = "", sort: str = "", limit: int = 300):
    where, args = ["1=1"], []
    if state == "offen":
        where.append("eligible=1 AND kind='shrink' AND state IN ('neu','kein_treffer')")
    elif state == "aufwerten":
        where.append("eligible=1 AND kind='upgrade' AND state IN ('neu','kein_treffer')")
    elif state == "deutsch":
        where.append("foreign_n > 0 AND state IN ('neu','kein_treffer')")
    elif state == "av1":
        where.append("eligible=1 AND kind='recode' AND state IN ('neu','kein_treffer')")
    elif state == "fertig":
        where.append("state IN ('importiert','warnung')")
    elif state == "ruht":
        where.append("eligible=0 AND state IN ('neu','kein_treffer')")
    elif state:
        where.append("state=?")
        args.append(state)
    if system:
        where.append("system=?")
        args.append(system)
    if q:
        where.append("title LIKE ?")
        args.append(f"%{q}%")
    order = SORTS.get(sort) or (SORTS["neu"] if state in ("fertig", "geladen", "fehler") else SORTS["potenzial"])
    rows = db.items(" AND ".join(where), args, f"{order} LIMIT {max(1, min(int(limit), 1000))}")
    return [_public(r) for r in rows]


def _item(item_id):
    it = db.item(item_id)
    if not it:
        raise HTTPException(404, "Titel nicht gefunden")
    return it


@app.post("/api/items/{item_id}/search")
def item_search(item_id: int):
    it = _item(item_id)
    if it["state"] == "geladen":
        raise HTTPException(409, "Download läuft bereits")
    cfg = db.settings()
    engine.search(it, cfg, cfg["max_searches"])
    return _public(db.item(item_id))


@app.post("/api/items/{item_id}/grab")
def item_grab(item_id: int):
    it = _item(item_id)
    if it["state"] == "geladen":
        raise HTTPException(409, "Download läuft bereits")
    engine.grab(it, db.settings())
    return _public(db.item(item_id))


@app.post("/api/items/{item_id}/exclude")
def item_exclude(item_id: int):
    it = _item(item_id)
    if it["state"] == "geladen":
        raise HTTPException(409, "Download läuft bereits")
    db.update_item(item_id, state="ausgeschlossen", cand="", note="von Hand ausgeschlossen")
    return _public(db.item(item_id))


@app.post("/api/items/{item_id}/reset")
def item_reset(item_id: int):
    _item(item_id)
    db.update_item(item_id, state="neu", cand="", rejected="", note="", last_search=0, grab_ts=0, blocked_ts=0, forced=0, fails=0, tried="")
    return _public(db.item(item_id))


@app.post("/api/items/{item_id}/retry-import")
def item_retry_import(item_id: int):
    """Fehlgeschlagenen Import erneut versuchen, ohne neu zu laden (der Download liegt noch in der Warteschlange)."""
    it = _item(item_id)
    if it["state"] != "fehler" or not it["grab_ts"]:
        raise HTTPException(409, "Nur für geladene Titel mit Importfehler")
    db.update_item(item_id, state="geladen", forced=0, blocked_ts=1, imports="", note="Import wird erneut versucht")
    return _public(db.item(item_id))


@app.post("/api/reset")
def reset_state(state: str = "kein_treffer"):
    """Alle Titel eines Zustands zurück auf 'neu', z. B. nach geänderten Regeln."""
    if state not in ("kein_treffer", "vorschlag", "fehler"):
        raise HTTPException(422, "Nur kein_treffer, vorschlag oder fehler")
    cur = db.conn().execute("UPDATE items SET state='neu', cand='', rejected='', note='', last_search=0, fails=0, tried='' WHERE state=?",
                            (state,))
    return {"reset": cur.rowcount}


@app.post("/api/run")
def run(background: BackgroundTasks, scan_only: bool = False):
    if engine.STATUS["running"]:
        raise HTTPException(409, "Lauf läuft bereits")
    background.add_task(engine.run, scan_only)
    return {"started": True}


# Einstellungen, die an der Auswahl eines Releases nichts ändern
NEUTRAL = {"radarr_url", "radarr_api_key", "sonarr_url", "sonarr_api_key", "dry_run", "auto_enabled", "run_at", "per_hour", "scan_every_h", "schedule", "bin_keep_days", "paused_give_up_min",
           "max_searches", "max_grabs", "max_active", "cooldown_days", "recheck_days", "require_recycle_bin", "force_import",
           "import_wait_min", "nas_guard", "reserve_gb", "give_up_hours", "exclude_tag", "german_ep_per_run"}


@app.post("/api/stop")
def stop_run():
    """Bricht den laufenden Lauf nach dem aktuellen Titel ab. Schon übergebene Downloads laufen weiter."""
    if not engine.STATUS["running"]:
        raise HTTPException(409, "Es läuft gerade nichts")
    engine.STOP.set()
    engine.STATUS["stopping"] = True
    return {"stopping": True}


@app.post("/api/mode")
async def set_mode(request: Request):
    """Betriebsart: auto (dauernd suchen und laden), night (einmal täglich zur Startzeit suchen und laden),
    test (dauernd suchen, nur Vorschläge), manual (nur auf Knopfdruck, nur Vorschläge)."""
    mode = str((await request.json()).get("mode", ""))
    if mode not in ("auto", "night", "test", "manual"):
        raise HTTPException(422, "Betriebsart: auto, night, test oder manual")
    db.save_settings({"dry_run": mode in ("test", "manual"), "auto_enabled": mode != "manual",
                      "schedule": "daily" if mode == "night" else "continuous"})
    db.log("info", "", "", "Betriebsart: " + {"auto": "Automatik", "night": "Nachtlauf", "test": "Testlauf", "manual": "Manuell"}[mode])
    return {"mode": mode}


@app.get("/api/bins")
def bins_usage():
    return bins.usage()


@app.post("/api/bins/{slot}/empty")
def bins_empty(slot: str, older_than_days: float = 0):
    if engine.STATUS["running"]:
        raise HTTPException(409, "Während eines Laufs wird nichts geleert")
    try:
        return bins.empty(slot, older_than_days)
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.get("/api/settings")
def get_settings():
    cfg = db.settings()
    for k in db.SECRET:
        cfg[k + "_set"] = bool(cfg.pop(k))
    return cfg


@app.put("/api/settings")
async def put_settings(request: Request):
    body = await request.json()
    run_at = str(body.get("run_at", "00:00"))
    try:
        time.strptime(run_at, "%H:%M")
    except ValueError:
        raise HTTPException(422, "Uhrzeit bitte als HH:MM")
    if "bin_keep_days" in body and not 0 <= float(body["bin_keep_days"]) <= 365:
        raise HTTPException(422, "Papierkorb: 0 bis 365 Tage")
    if "per_hour" in body and not 0 <= int(body["per_hour"]) <= 240:
        raise HTTPException(422, "Titel je Stunde: 0 bis 240")
    if "scan_every_h" in body and not 1 <= float(body["scan_every_h"]) <= 168:
        raise HTTPException(422, "Bibliothek einlesen: alle 1 bis 168 Stunden")
    if str(body.get("upgrade_target", "1080")) not in ("720", "1080", "2160"):
        raise HTTPException(422, "Zielauflösung: 720, 1080 oder 2160")
    if str(body.get("upgrade_scope", "both")) not in ("both", "movies", "series"):
        raise HTTPException(422, "Aufwerten für: both, movies oder series")
    if "reserve_gb" in body and int(body["reserve_gb"]) < 0:
        raise HTTPException(422, "Platzreserve: 0 oder mehr GB")
    if "recheck_days" in body and not 0 <= int(body["recheck_days"]) <= 3650:
        raise HTTPException(422, "Ersetzte Titel erneut prüfen: 0 bis 3650 Tage")
    for k in ("recode_max_gb", "recode_ep_max_gb", "german_max_gb", "german_ep_max_gb"):
        if k in body and float(body[k]) <= 0:
            raise HTTPException(422, "Größenbereich muss größer als 0 sein")
    for lo, hi in (("upgrade_min_gb", "upgrade_max_gb"), ("upgrade_ep_min_gb", "upgrade_ep_max_gb")):
        if lo in body and hi in body and not 0 <= float(body[lo]) < float(body[hi]):
            raise HTTPException(422, "Größenbereich: Minimum muss kleiner als Maximum sein")
    for k in ("min_savings_pct", "max_savings_pct"):
        if k in body and not 1 <= int(body[k]) <= 95:
            raise HTTPException(422, "Ersparnis-Grenzen müssen zwischen 1 und 95 % liegen")
    before = db.settings()
    try:
        db.save_settings(body)
    except (TypeError, ValueError):
        raise HTTPException(422, "Ungültiger Wert")
    after = db.settings()
    if any(before[k] != after[k] for k in after if k not in NEUTRAL):
        # Regeln geändert: alte Vorschläge passen nicht mehr und werden neu gesucht
        db.conn().execute("UPDATE items SET state='neu', cand='', rejected='', note='' WHERE state='vorschlag'")
    if any(before[k] != after[k] for k in after if k.startswith("upgrade_")):
        # Titel unter der Zielauflösung neu einstufen und sofort suchen statt erst nach der Abklingzeit
        db.conn().execute("UPDATE items SET state='neu', last_search=0, note='', rejected='' WHERE state='kein_treffer' "
                          "AND kind IN ('upgrade','german') AND resolution < ?",
                          ({"720": 700, "1080": 1000, "2160": 2000}[after["upgrade_target"]],))
        # auch schon ersetzte Titel: fällig ist, wer jetzt aufgewertet werden kann
        for system in ("radarr", "sonarr"):
            if rules.upgrades(after, system == "sonarr"):
                db.conn().execute("UPDATE items SET last_search=0 WHERE state IN ('importiert','warnung') AND system=? "
                                  "AND resolution>0 AND resolution < ?",
                                  (system, {"720": 700, "1080": 1000, "2160": 2000}[after["upgrade_target"]]))
        PACE["next_scan"] = 0.0
    return get_settings()


@app.post("/api/test/{system}")
def test(system: str):
    if system not in ("radarr", "sonarr"):
        raise HTTPException(404)
    return arr.test(system)


@app.get("/api/events")
def events(limit: int = 200):
    rows = db.conn().execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (max(1, min(limit, 1000)),))
    return [dict(r) for r in rows]


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
