"""Papierkorb-Ordner vor Emby verstecken.

Liegt der Papierkorb von Radarr/Sonarr innerhalb der Medienbibliothek, liest Emby ihn mit ein und zeigt ersetzte
Fassungen doppelt. Emby überspringt einen Ordner, in dem `.ignore` (bis 4.8, auch Jellyfin) bzw. `.embyignore` mit
dem Inhalt `*` (ab 4.9) liegt. Radarr/Sonarr räumen im Papierkorb alles weg, was älter ist als ihre Aufbewahrungsfrist,
also auch diese Dateien. Deshalb werden sie hier nicht einmalig angelegt, sondern laufend frisch gehalten.

Aktiv ist nur, was über RADARR_BIN, SONARR_BIN oder EXTRA_BIN eingebunden wurde (siehe docker-compose.yml).
"""
import os
import time

from . import db

ROOT = "/bins"
SLOTS = {"radarr": "RADARR_BIN", "sonarr": "SONARR_BIN", "extra": "EXTRA_BIN"}
FILES = {".ignore": "", ".embyignore": "*\n"}
PROBE = ".caliparr-probe"     # Messdatei der Überwachung, siehe watch.py
MAX_AGE = 12 * 3600          # deutlich unter der kleinsten Aufbewahrungsfrist von Radarr/Sonarr (1 Tag)
_last = {}                   # je Ordner der zuletzt gemeldete Zustand, damit das Protokoll nicht jede Minute wächst


def _ensure(folder):
    """Legt fehlende oder falsch befüllte Dateien an und frischt alte auf. Liefert True, wenn etwas angelegt wurde."""
    created = False
    for name, content in FILES.items():
        path = os.path.join(folder, name)
        try:
            with open(path, encoding="utf-8") as fh:
                ok = fh.read() == content
        except FileNotFoundError:
            ok = False
        if not ok:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(content)
            created = True
        elif time.time() - os.path.getmtime(path) > MAX_AGE:
            os.utime(path, None)
    return created


def protect():
    for slot, env in SLOTS.items():
        host = os.environ.get(env, "").strip()
        if not host:
            continue
        system = "" if slot == "extra" else slot
        folder = os.path.join(ROOT, slot)
        try:
            if not os.path.isdir(folder):
                raise FileNotFoundError(f"{folder} ist nicht eingebunden")
            created = _ensure(folder)
        except OSError as e:
            if _last.get(slot) != "fehler":
                db.log("warn", system, "", f"Papierkorb {host} lässt sich nicht vor Emby verstecken: "
                                           f"{e.strerror or e} (Einbindung und Schreibrecht prüfen)")
            _last[slot] = "fehler"
            continue
        if created or _last.get(slot) == "fehler":
            db.log("info", system, "", f"Papierkorb {host} vor Emby versteckt (.ignore, .embyignore)")
        _last[slot] = "ok"


def _slots():
    return [(slot, os.environ.get(env, "").strip(), os.path.join(ROOT, slot)) for slot, env in SLOTS.items()
            if os.environ.get(env, "").strip()]


def _walk(folder):
    """Alle Dateien im Papierkorb außer den Emby-Markern in der obersten Ebene; Verknüpfungen werden nicht verfolgt."""
    for root, dirs, files in os.walk(folder, followlinks=False):
        for name in files:
            if root == folder and (name in FILES or name == PROBE):
                continue
            path = os.path.join(root, name)
            try:
                st = os.lstat(path)
            except OSError:
                continue
            yield path, st.st_size, st.st_mtime


def usage():
    """Je eingebundenem Papierkorb: Ordner auf dem Host, Anzahl Dateien, Größe, Alter der jüngsten Datei in Stunden."""
    out, now = [], time.time()
    for slot, host, folder in _slots():
        info = {"slot": slot, "host": host, "mounted": os.path.isdir(folder), "files": 0, "bytes": 0, "newest_h": None}
        if info["mounted"]:
            newest = 0
            for _, size, mtime in _walk(folder):
                info["files"] += 1
                info["bytes"] += size
                newest = max(newest, mtime)
            info["newest_h"] = round((now - newest) / 3600, 1) if newest else None
        out.append(info)
    return out


def empty(slot, older_than_days=0):
    """Löscht den Inhalt eines eingebundenen Papierkorbs endgültig. Mit older_than_days bleibt Jüngeres liegen.
    Die Emby-Marker bleiben stehen. Liefert Anzahl und Größe des Gelöschten und was liegen blieb."""
    match = [s for s in _slots() if s[0] == slot]
    if not match:
        raise ValueError("Dieser Papierkorb ist nicht eingebunden")
    _, host, folder = match[0]
    if not os.path.isdir(folder) or os.path.islink(folder):
        raise ValueError(f"{host} ist nicht eingebunden")
    cutoff = time.time() - max(0, float(older_than_days)) * 86400
    done = {"files": 0, "bytes": 0, "kept": 0, "errors": 0}
    for path, size, mtime in list(_walk(folder)):
        if mtime > cutoff:
            done["kept"] += 1
            continue
        try:
            os.unlink(path)
            done["files"] += 1
            done["bytes"] += size
        except OSError:
            done["errors"] += 1
    for root, dirs, _ in os.walk(folder, topdown=False, followlinks=False):      # leere Unterordner mit entfernen
        for d in dirs:
            try:
                os.rmdir(os.path.join(root, d))
            except OSError:
                pass
    db.log("warn" if done["errors"] else "ok", "" if slot == "extra" else slot, "",
           f"Papierkorb {host} geleert: {done['files']} Dateien, {done['bytes'] / 1024 ** 3:.1f} GB"
           + (f"; {done['kept']} jüngere behalten" if done["kept"] else "")
           + (f"; {done['errors']} ließen sich nicht löschen" if done["errors"] else ""))
    return done
