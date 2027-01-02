<p align="center"><img src="docs/logo.svg" alt="Caliparr" width="180"></p>

<h1 align="center">Caliparr</h1>

<p align="center">Schafft Platz in einer Radarr- und Sonarr-Bibliothek: tauscht große Dateien gegen<br><strong>kleinere Releases gleicher Auflösung und gleichwertiger Quelle</strong>. Ohne Neukodieren.</p>

<p align="center">
  <a href="../../actions/workflows/ci.yml"><img src="../../actions/workflows/ci.yml/badge.svg" alt="Tests und Image"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/Lizenz-MIT-e2470d.svg" alt="Lizenz: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.13-1d5fa8.svg" alt="Python 3.13">
  <a href="https://buymeacoffee.com/quentyn83"><img src="https://img.shields.io/badge/Buy%20Me%20a%20Coffee-unterst%C3%BCtzen-FFDD00?logo=buymeacoffee&logoColor=black" alt="Buy Me a Coffee"></a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/uebersicht-dunkel.webp">
  <img src="docs/uebersicht.webp" alt="Übersicht mit freigeräumtem Platz, Betriebsart und drei Vorschlägen, je Titel ein Messschieber von der jetzigen auf die neue Größe">
</picture>

<sub>Alle Bilder zeigen eine Demo mit erfundenen Titeln.</sub>

Projektseite: [Caliparr auf powerscripting.de](https://powerscripting.de/projekte/caliparr.html)

Radarr, Sonarr und der Download-Client machen die Arbeit, Caliparr entscheidet nur, was sich lohnt. Je Titel zeigt ein Messschieber die jetzige Größe, die Ersatzgröße und die Sperrzone unter der Mindestbitrate.

- **Kleiner bei gleicher Qualitätsstufe:** Auflösung und Quelle bleiben, eine Mindestbitrate je Codec verhindert kaputtgesparte Releases
- **Deutsche Tonspur als Regel:** nach dem Import an den Tonspuren der neuen Datei kontrolliert, umschaltbar auf andere Sprachregeln
- **Vier Betriebsarten:** Automatik, Nachtlauf, Testlauf und Manuell. Beim ersten Start läuft der Testlauf, er lädt nichts
- **Rückweg eingebaut:** Ohne Papierkorb in Radarr und Sonarr wird nichts ersetzt
- **Optional:** niedrige Auflösungen aufwerten, fehlendes Deutsch nachziehen, AV1 ersetzen
- **Ein Container** mit SQLite, ohne Konto und ohne externe Dienste

> Caliparr bringt keine Indexer und keine Inhalte mit. Es nutzt nur, was in deinem Radarr und Sonarr eingerichtet ist. Welche Inhalte du laden darfst, richtet sich nach dem Recht an deinem Wohnort.

## Schnellstart

Voraussetzung: Docker mit Compose-Plugin, Radarr oder Sonarr mit API v3 und eingerichtetem Papierkorb.

```bash
git clone https://github.com/Qu3ntyn83/Caliparr.git caliparr && cd caliparr
sudo bash deploy/setup.sh
```

Das Skript legt `/opt/caliparr` an, baut das Image, startet den Container und wartet, bis er antwortet. Danach in `http://<host>:8586`:

1. Unter **Einstellungen** Radarr und Sonarr eintragen und **Testen**.
2. **Nur einlesen** drücken. Caliparr zeigt, wie viele Titel infrage kommen.
3. Im **Testlauf** ein paar Vorschläge ansehen und einzelne von Hand laden.
4. Erst wenn die Ergebnisse passen, auf **Nachtlauf** oder **Automatik** stellen.

Von Hand statt per Skript:

```bash
cp .env.example .env
docker compose up -d --build
```

Ohne eigenen Build mit dem fertigen Image (amd64 und arm64):

```yaml
services:
  caliparr:
    image: ghcr.io/qu3ntyn83/caliparr:latest
    container_name: caliparr
    restart: unless-stopped
    user: "1000:1000"          # braucht Schreibrecht auf ./data
    ports: ["8586:8586"]
    environment:
      TZ: Europe/Berlin
      WEB_USER: ""             # beide setzen, dann verlangt die Oberfläche eine Anmeldung
      WEB_PASS: ""
    volumes: ["./data:/data"]
```

## Bilder

| Ersetzt | Einstellungen |
| --- | --- |
| ![Liste der ersetzten Titel mit alter und neuer Größe](docs/ersetzt.webp) | ![Einstellungen mit Grenzen, Sprache und Mindestbitrate](docs/einstellungen.webp) |

<p align="center"><img src="docs/handy.webp" alt="Übersicht auf dem Handy" width="260"></p>

## So arbeitet Caliparr

1. **Einlesen:** Filme aus Radarr, Staffeln aus Sonarr, jeweils mit Größe, Laufzeit, Qualitätsstufe.
2. **Aussortieren:** Was unter der Mindestgröße liegt, das Ausschluss-Tag trägt, unvollständig ist oder schon nah an der Mindestbitrate liegt, wird nie gesucht.
3. **Suchen:** Für die Titel mit dem größten Abstand zur Mindestbitrate fragt es über Radarr/Sonarr die Indexer ab (begrenzt je Lauf).
4. **Auswählen:** kleinstes Release, das alle Regeln erfüllt (siehe unten).
5. **Laden:** Übergabe an Radarr/Sonarr, die wie gewohnt herunterladen und importieren. Die alte Datei wandert in deren Papierkorb.
6. **Prüfen:** Nach dem Import kontrolliert Caliparr Größe, Mindestbitrate und Tonspur. Abweichungen stehen unter „Ersetzt“ mit dem Vermerk „prüfen“.

Beim Verkleinern werden Serien **staffelweise** über Staffelpakete ersetzt. Einzelne Folgen sucht nur „Deutsch nachziehen“. Specials (Staffel 0) und unvollständige Staffeln bleiben unberührt.

## Regeln für ein Ersatz-Release

| Regel | Standard |
| --- | --- |
| Qualität | gleiche Auflösung; Quelle BluRay oder WEB-DL, nie schlechter als die Vorlage (Remux → BluRay-Encode ist erlaubt, BluRay → HDTV nicht). Umschaltbar auf „exakt gleiche Stufe“ |
| Sprache | deutsche Tonspur (Sprache laut Radarr/Sonarr oder `German`/`Deutsch` im Titel); `Subbed`/`OmU` fällt raus |
| Mindestersparnis | 25 % und 500 MB |
| Höchstersparnis | 90 % (darunter gilt ein Release als verdächtig klein) |
| Mindestbitrate | je Auflösung und Codec, Tabelle in den Einstellungen (1080p: H.264 4500, H.265 2500, AV1 2000 kbit/s) |
| Wiedergabe | kein AV1 (abschaltbar), kein HDR/Dolby Vision für SDR-Vorlagen, kein Ton aus Mitschnitten (MD/LD) |
| Torrents | mindestens 3 Seeder |
| Ablehnungen von Radarr/Sonarr | übergangen wird nur „ist kein Upgrade“; Blocklist, Warteschlange, Indexer-Regeln usw. gelten weiter |

Die Mindestbitrate ist der eigentliche Qualitätsregler. „Gleiche Qualitätsstufe“ sagt nur etwas über Quelle und Auflösung, nicht über die Bildqualität. Wer vorsichtiger sein will, hebt die Werte an.

## Sicherheitsnetze

- **Betriebsart** auf der Startseite: **Automatik** sucht laufend und lädt Treffer sofort, **Nachtlauf** sucht einmal täglich zur eingestellten Startzeit und lädt Treffer, **Testlauf** sucht laufend und sammelt nur Vorschläge, **Manuell** sucht nur auf Knopfdruck und sammelt Vorschläge. Beim ersten Start ist Testlauf aktiv.
- **Dauerbetrieb:** In Automatik und Testlauf sucht Caliparr in kleinen Durchgängen, so viele Titel je Stunde wie eingestellt (Standard 12). Ein Durchgang umfasst mindestens 10 Titel; bei 12 je Stunde läuft also etwa alle 50 Minuten einer. Sind alle Download-Plätze belegt, wartet es. Die Bibliothek wird alle 6 Stunden neu eingelesen.
- **Papierkorb-Pflicht:** Ohne eingerichteten Papierkorb in Radarr/Sonarr (Einstellungen → Medienverwaltung) wird nichts geladen.
- **Grenzen:** höchstens 3 offene Downloads gleichzeitig; ein von Hand gestarteter Lauf sucht höchstens 20 Titel und lädt höchstens 5.
- **Abklingzeit:** Nach „kein Treffer“ wird derselbe Titel 30 Tage nicht erneut gesucht. Scheitert ein Download, folgt nach einem Tag ein Versuch mit einem anderen Release, höchstens dreimal je Titel, danach gilt die normale Abklingzeit. Ersetzte Titel werden nach 90 Tagen erneut geprüft (einstellbar, 0 = nie): Gibt es inzwischen etwas Besseres nach den eingestellten Regeln, wird noch einmal ersetzt, sonst bleibt alles, wie es ist.
- **Ausschluss:** Tag `no-shrink` in Radarr/Sonarr oder Knopf „Ausschließen“.
- **Platzreserve:** Ist weniger als 500 GB frei (einstellbar), wartet alles, was die Bibliothek vergrößert; Verkleinern läuft weiter. Gerechnet wird mit der vollen Größe neuer Dateien und laufender Downloads, weil die alten erst im Papierkorb liegen. Maßgeblich ist der vollste Stammordner, in dem Filme bzw. Serien liegen.
- **Blockierter Import:** Verweigert Radarr/Sonarr den Import, weil die neue Datei kein Upgrade ist, setzt Caliparr ihn nach 15 Minuten per manuellem Import durch. Abschaltbar.
- **Überlastetes Netzlaufwerk:** Antwortet die NAS nicht oder nur sehr langsam, etwa bei einer RAID-Bereinigung, sucht, lädt und importiert Caliparr nichts. Läuft sie 15 Minuten stabil, geht es von selbst weiter. Gemessen wird mit einer kleinen Testdatei (`.caliparr-probe`) in den über `RADARR_BIN`, `SONARR_BIN` oder `EXTRA_BIN` eingebundenen Ordnern; ohne sie greift die Pause nicht. Bereits übergebene Downloads laufen im Download-Client weiter. Abschaltbar.

## Zusatzfunktionen

Alle drei sind ab Werk ausgeschaltet.

### Aufwerten

Titel unter der Zielauflösung (Standard 1080p; wahlweise nur Filme, nur Serien oder beides) werden nicht verkleinert, sondern durch das **kleinste Release in Zielauflösung** ersetzt, das im gewählten Größenbereich liegt (Film: 2 bis 10 GB, Serien: 0,5 bis 3 GB je Folge). Gibt es dort nichts, nimmt Caliparr die nächstkleinere Auflösung, solange sie über der vorhandenen liegt (abschaltbar); dafür gilt statt der Mindestgröße nur die Mindestbitrate. Quelle mindestens WEB-DL, Sprache und Mindestbitrate wie beim Verkleinern. Ist Aufwerten an, bekommt es die Hälfte der Suchen je Lauf. Lässt das Qualitätsprofil in Radarr/Sonarr die Zielstufe nicht zu, wird nichts geladen.

### Deutsch nachziehen

Bereinigt gemischt geladene Bibliotheken: Folgen, Staffeln und (abschaltbar) Filme **ohne deutsche Tonspur** werden durch deutsche Releases ersetzt. Maßgeblich sind die echten Tonspuren der Dateien, nicht der Dateiname.

- Fehlt Deutsch in der ganzen Staffel, wird zuerst ein deutsches Staffelpaket gesucht.
- Sonst, und wenn es kein Paket gibt, wird **folgenweise** gesucht; Folgen mit deutscher Tonspur bleiben unangetastet.
- Jede Folge kostet eine Indexer-Suche. Reicht das Kontingent eines Laufs nicht, macht der nächste weiter.
- Gleiche Auflösung (mit eingeschaltetem Aufwerten zuerst die Zielauflösung), Quelle nicht schlechter, kleinstes Release über der Mindestbitrate bis zur Obergrenze (Film 15 GB, Folge 4 GB). Mit „vorhandene Sprachen erhalten“ muss es ein DL-Release sein.
- Doppelfolgen in einer Datei werden nicht automatisch ersetzt.

### AV1 ersetzen

Vorhandene AV1-Dateien werden gegen das **kleinste H.264- oder H.265-Release gleicher Auflösung** getauscht (Film höchstens 12 GB, Serien höchstens 3 GB je Folge; Untergrenze ist die Mindestbitrate). Quelle nicht schlechter als die Vorlage. Bevorzugt das Qualitätsprofil in Radarr/Sonarr AV1 über Custom Formats, holt es AV1 später womöglich zurück; dann AV1 dort abwerten.

## Papierkorb

### Leeren

Ersetzte Dateien liegen im Papierkorb von Radarr/Sonarr, bis er geleert wird; erst dann ist der Platz frei. Für jeden über `RADARR_BIN`, `SONARR_BIN` oder `EXTRA_BIN` eingebundenen Ordner zeigt **Einstellungen → Papierkorb** Anzahl und Größe der Dateien und bietet **Leeren** an. Wahlweise bleibt liegen, was jünger ist als eine Anzahl Tage, damit sich die letzten Ersetzungen noch zurückholen lassen. Leeren löscht endgültig. Die Emby-Marker bleiben stehen.

### Vor Emby verstecken (optional)

Liegt der Papierkorb von Radarr/Sonarr innerhalb der Medienbibliothek, liest Emby ihn mit ein und zeigt ersetzte Fassungen doppelt. Trägt man die Ordner in `.env` ein, legt Caliparr darin `.ignore` (Emby bis 4.8, Jellyfin) und `.embyignore` mit dem Inhalt `*` (Emby ab 4.9) an:

```
RADARR_BIN=/medien/filme/.papierkorb
SONARR_BIN=/medien/serien/.papierkorb
EXTRA_BIN=/medien/serien/.aussortiert
```

Danach `docker compose up -d`. Angegeben wird der Pfad auf dem Docker-Host, nicht der aus Radarr/Sonarr.

- Geprüft wird jede Minute. Radarr/Sonarr löschen im Papierkorb alles, was älter ist als ihre Aufbewahrungsfrist, also auch diese beiden Dateien; Caliparr frischt sie deshalb auf und legt sie nach „Papierkorb leeren“ neu an.
- Nur diese Ordner sind eingebunden, sonst sieht der Container von der Bibliothek weiterhin nichts.
- Ob es geklappt hat, steht im Protokoll. Fehlt das Schreibrecht, steht dort eine Warnung.
- Emby übernimmt die Änderung erst beim nächsten Bibliotheks-Scan (Geplante Aufgaben → Medienbibliothek scannen).

## Betrieb

- Daten: `./data/caliparr.db` (SQLite, enthält die API-Keys). Weitere Daten gibt es nicht, für eine Sicherung reicht das Verzeichnis `data`.
- Anmeldung: optional `WEB_USER`/`WEB_PASS` in `.env` (HTTP Basic). Ohne Anmeldung nur intern betreiben.
- Updates: `git pull`, dann `sudo bash deploy/setup.sh`. Das ersetzt den Code, `data/` und `.env` bleiben erhalten.
- Rückbau: `cd /opt/caliparr && sudo docker compose down && sudo rm -rf /opt/caliparr`
- Umstieg von Shrinkarr (Name bis Version 0.9.6): Das Setup-Skript übernimmt eine vorhandene Installation samt Datenbank und Einstellungen.

## Grenzen

- Die automatischen Tests laufen gegen eine nachgebildete Radarr-/Sonarr-API (`tests/mock_arr.py`). Die ersten Läufe auf der eigenen Bibliothek deshalb im Testlauf beobachten.
- Die Tonspur-Prüfung nach dem Import stützt sich auf die Angaben von Radarr/Sonarr. Fehlen sie, gibt es keine Warnung.
- HDR, Dolby Vision und Tonformate werden nicht verglichen. Ein kleineres Release kann Atmos gegen AC3 tauschen.
- Erlaubt das Qualitätsprofil Upgrades über Custom-Format-Punkte, kann Radarr/Sonarr später wieder ein größeres Release holen.

## Verwandtes

[Slimarr](https://github.com/theantipopau/slimarr) verfolgt dieselbe Idee für Plex und Usenet. Caliparr setzt auf Radarr und Sonarr statt auf Plex, lädt auch über Torrents und verlangt ab Werk eine deutsche Tonspur.

## Mitarbeiten

Tests, Regeln und Hinweise stehen in [CONTRIBUTING.md](CONTRIBUTING.md), Änderungen im [CHANGELOG.md](CHANGELOG.md), Sicherheitshinweise in [SECURITY.md](SECURITY.md).

## Unterstützen

Caliparr ist kostenlos und quelloffen. Wenn es dir Platz spart, freue ich mich über einen Kaffee:
[buymeacoffee.com/quentyn83](https://buymeacoffee.com/quentyn83)

## Lizenz

[MIT](LICENSE), © 2026 Torsten Weise. Radarr, Sonarr, Emby und Jellyfin sind Projekte ihrer jeweiligen Urheber, Caliparr gehört zu keinem davon.
