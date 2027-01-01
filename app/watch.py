"""Pause, solange das Netzlaufwerk überlastet ist (z. B. RAID-Bereinigung, die viele Stunden dauert).

Gemessen wird, wie lange ein kleiner Schreibvorgang samt Bestätigung des Servers in einem eingebundenen Papierkorb dauert.
Das läuft in eigenen Threads: Ein hängendes Netzlaufwerk blockiert den Aufruf minutenlang, der Rest soll weiterlaufen.
Ohne eingebundenen Papierkorb (siehe bins.py) gibt es nichts zu messen, dann greift die Pause nicht.
"""
import errno
import os
import threading
import time

from . import bins, db

SLOW_SEC = 10                # so lange dauert ein kleiner Schreibvorgang nur unter starker Last
HANG_SEC = 45                # keine Antwort: sofort pausieren
SLOW_ROW = 3                 # so viele langsame Messungen in Folge lösen die Pause aus
CALM_SEC = 15 * 60           # so lange muss alles glatt laufen, bevor es weitergeht
# falsch eingerichtet oder voll, aber nicht überlastet: dafür gibt es die Meldung aus bins.protect
SETUP = {errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOSPC, errno.EDQUOT}

STATE = {"since": 0.0, "why": "", "calm": 0.0, "slow": 0}
_probes = {}                 # Ordner -> laufende oder fertige Messung


def paused():
    return bool(STATE["since"])


def info():
    """Für die Anzeige: None oder Beginn, Grund und frühestes Ende der Pause."""
    if not paused():
        return None
    left = CALM_SEC - (time.time() - STATE["calm"]) if STATE["calm"] else None
    return {"since": STATE["since"], "why": STATE["why"], "left_min": None if left is None else max(1, round(left / 60))}


def _write(folder):
    with open(os.path.join(folder, bins.PROBE), "wb") as fh:
        fh.write(os.urandom(65536))
        fh.flush()
        os.fsync(fh.fileno())


def _measure(folder, p):
    try:
        _write(folder)
    except OSError as e:
        p["err"] = e
    p["end"] = time.time()


def _probe(folder):
    """Ergebnis der letzten Messung als (Sekunden, Fehler) und die nächste anstoßen. Hängt eine noch, keine weitere starten."""
    p, result = _probes.get(folder), None
    if p:
        result = ((p["end"] or time.time()) - p["start"], p["err"])
        if not p["end"]:
            return result
    p = _probes[folder] = {"start": time.time(), "end": 0.0, "err": None}
    threading.Thread(target=_measure, args=(folder, p), daemon=True).start()
    return result


def judge(results, now=None):
    """Messergebnisse bewerten, Pause beginnen oder beenden."""
    now = now or time.time()
    results = [(s, e) for s, e in results if not (e and e.errno in SETUP)]
    broken = next((e for _, e in results if e), None)
    worst = max((s for s, _ in results), default=0)
    bad = bool(broken) or worst >= HANG_SEC
    slow = worst >= SLOW_SEC
    STATE["slow"] = STATE["slow"] + 1 if slow else 0
    if not paused():
        if bad or STATE["slow"] >= SLOW_ROW:
            why = (f"Netzlaufwerk nicht erreichbar ({broken.strerror or broken})" if broken else
                   "Netzlaufwerk antwortet nicht" if bad else f"Netzlaufwerk sehr langsam ({worst:.0f} s je Schreibvorgang)")
            STATE.update(since=now, why=why, calm=0.0)
            from . import engine            # engine nutzt dieses Modul selbst
            if engine.STATUS["running"]:
                engine.STOP.set()
                engine.STATUS["stopping"] = True
            db.log("warn", "", "", f"{why}: Pause. Es wird nichts gesucht, geladen oder importiert, bis es {CALM_SEC // 60} min stabil läuft")
        return
    if bad or slow:
        STATE["calm"] = 0.0
    elif not STATE["calm"]:
        STATE["calm"] = now
    elif now - STATE["calm"] >= CALM_SEC:
        _resume(now)


def _resume(now):
    took = now - STATE["since"]
    STATE.update(since=0.0, why="", calm=0.0, slow=0)
    # Fristen laufender Downloads um die Pause verlängern, sonst gälten sie sofort als verschollen
    db.conn().execute("UPDATE items SET grab_ts=grab_ts+?, paused_ts=CASE WHEN paused_ts>0 THEN paused_ts+? ELSE 0 END "
                      "WHERE state='geladen'", (took, took))
    db.log("ok", "", "", f"Netzlaufwerk läuft wieder stabil, Pause beendet nach {took / 3600:.1f} h")


def check():
    """Jede Minute. Gemessen wird nur, wenn Caliparr etwas zu tun hat, damit eine NAS sonst schlafen kann."""
    cfg = db.settings()
    if not cfg["nas_guard"]:
        if paused():
            _resume(time.time())
        return
    if not (paused() or cfg["auto_enabled"] or db.items("state='geladen'")):
        _probes.clear()
        return
    results = [_probe(folder) for _, _, folder in bins._slots()]
    judge([r for r in results if r])


def loop(stop):
    while not stop.wait(60):
        try:
            check()
        except Exception as e:  # Überwachung am Leben halten
            db.log("warn", "", "", f"Überwachung Netzlaufwerk: {type(e).__name__}: {e}")
