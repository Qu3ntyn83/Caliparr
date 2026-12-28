# Sicherheit

## Schwachstelle melden

Bitte kein öffentliches Issue mit Einzelheiten. Gibt es im Repository unter **Security** den Knopf **Report a vulnerability**,
nutze ihn. Sonst reicht ein Issue ohne Details mit der Bitte um Kontakt.

Unterstützt wird der aktuelle Stand von `main`.

## Betrieb

- Caliparr startet **ohne Anmeldung**. Wer die Adresse erreicht, kann Downloads auslösen und den eingebundenen Papierkorb leeren.
  `WEB_USER` und `WEB_PASS` in der `.env` setzen oder nur im internen Netz betreiben.
- HTTP Basic überträgt das Passwort nur kodiert. Von außen gehört ein Reverse Proxy mit HTTPS davor.
- Die API-Schlüssel von Radarr und Sonarr liegen im Klartext in `data/caliparr.db`. Das Verzeichnis `data` und die `.env` schützen.
- Der Container läuft ohne Root-Rechte und sieht von der Mediathek nur die ausdrücklich eingebundenen Papierkorb-Ordner.
