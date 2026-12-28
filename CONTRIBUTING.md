# Mitarbeiten

```bash
pip install -r requirements-dev.txt
python -m pytest -q tests
```

Die Tests laufen gegen eine nachgebildete Radarr-/Sonarr-API (`tests/mock_arr.py`) und brauchen weder Netz noch echte Instanzen.

- Jede Änderung an der Auswahl eines Releases (`app/rules.py`) braucht einen Test. Ein Fehler dort ersetzt echte Dateien.
- Oberfläche und Meldungen sind deutsch, die Oberfläche kommt ohne Build-Schritt und ohne externe Dateien aus.
- In Testdaten, Screenshots und Issues keine API-Schlüssel, Adressen oder Hostnamen aus dem eigenen Netz.
- Sichtbare Änderungen im `CHANGELOG.md` eintragen.
