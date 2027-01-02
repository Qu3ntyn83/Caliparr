# Änderungen

## Unveröffentlicht

- README neu gegliedert, mit Screenshots aus einer Demo mit erfundenen Titeln
- GitHub Actions: Tests bei jedem Push, Image für amd64 und arm64
- Hinweise zu Sicherheit und Mitarbeit, Vorlagen für Issues

## 0.15.0 (2.1.2027)

- Ersetzte Titel werden nach einstellbarer Zeit erneut geprüft (Standard 90 Tage, 0 = nie) und aufgewertet oder weiter verkleinert, wenn es inzwischen Passendes gibt
- Wer Aufwerten einschaltet oder ändert: auch schon ersetzte Titel unter der Zielauflösung sind sofort dran
- Behoben: Die Bilanz auf der Startseite ordnete ersetzte Titel nach dem nächsten Einlesen falsch zu (z. B. 0 ersetzte AV1-Dateien)

## 0.14.0 (2.1.2027)

- Neu: Platzreserve (Standard 500 GB). Ist weniger frei, wartet alles, was die Bibliothek vergrößert
- Aufwerten lässt sich auf Filme oder Serien beschränken
- Die Startseite zeigt, wie viel Platz die größeren Vorschläge zusammen bräuchten

## 0.13.0 (2.1.2027)

- Aufwerten: Gibt es in der Zielauflösung nichts, nimmt Caliparr die nächstkleinere über der vorhandenen (abschaltbar)
- Deutsch nachziehen sucht bei eingeschaltetem Aufwerten auch in der Zielauflösung, nicht nur in der vorhandenen
- Behoben: Nach dem Einschalten von Aufwerten warteten schon gesuchte Titel noch die volle Abklingzeit

## 0.12.0 (2.1.2027)

- Gescheiterte Downloads werden nach einem Tag mit einem anderen Release neu versucht, bis zu dreimal je Titel (bisher erst nach der vollen Abklingzeit)
- Die Startseite sagt, wenn alles durchsucht ist und wann die nächsten Titel wieder dran sind

## 0.11.0 (1.1.2027)

- Neu: Pause bei überlastetem Netzlaufwerk (z. B. RAID-Bereinigung). Läuft es wieder 15 Minuten stabil, geht es von selbst weiter; Fristen laufender Downloads verlängern sich um die Pause, ein verpasster Nachtlauf wird nachgeholt

## 0.10.4 (1.1.2027)

- Importe werden bis zu sechsmal mit wachsendem Abstand über gut 31 Stunden versucht, damit ein zeitweise hängendes Netzlaufwerk (etwa bei einer RAID-Bereinigung) sie nicht scheitern lässt
- Gelöscht und gesperrt werden nur Downloads, die inhaltlich nicht importierbar sind, nicht solche mit technischen Fehlern

## 0.10.3 (1.1.2027)

- Behoben: Lud Caliparr für eine Staffel mehrere Folgen einzeln, wurde nur der erste blockierte Import durchgesetzt, die übrigen hingen dauerhaft in Sonarr
- Importe werden jetzt je Download durchgesetzt und bis zu viermal wiederholt, etwa wenn Sonarr gerade neu startet
- Eigene Downloads, die nach Abschluss oder Fehler in der Warteschlange hängen, werden nachgeholt oder entfernt
- Ersetzt werden nur Folgen, die noch die alte Datei haben

## 0.10.2 (30.12.2026)

- Behoben: DVD-Abbilder (DVD-R, `.iso`, `.img`) galten als Remux und konnten normale Videodateien ersetzen

## 0.10.1 (29.12.2026)

- Behoben: Hingen alle Downloads der Warteschlange einzeln fest (etwa mehrere verschlüsselte Archive), hielt Caliparr den Download-Client für pausiert und entfernte sie nie

## 0.10.0 (28.12.2026)

- Umbenannt in Caliparr, vorher Shrinkarr. Das Setup-Skript übernimmt eine vorhandene Installation samt Datenbank

## 0.9.0 bis 0.9.6 (27.12.2026)

- Dauerbetrieb mit einstellbarem Takt (Titel je Stunde)
- Vier Betriebsarten auf der Startseite: Automatik, Nachtlauf, Testlauf, Manuell
- Laufenden Lauf stoppen
- Dauerhaft angehaltene Downloads entfernen und sperren
- Einstellungen auf breiten Bildschirmen mehrspaltig

## 0.8.0 bis 0.8.4 (26. und 27.12.2026)

- Papierkorb leeren, je Ordner und wahlweise nur Älteres
- „Unterwegs“ nennt Usenet oder Torrent, Download-Client und Indexer
- Filme nur ersetzen, wenn Titel oder Erscheinungsjahr passen
- Releases, die Radarr oder Sonarr einem anderen Titel zuordnen, werden nicht gewählt
- Verschwundene Downloads gelten nach einer Stunde als Fehler

## 0.7.0 bis 0.7.4 (25.12.2026)

- Papierkorb-Ordner vor Emby verstecken
- Download-Stand mit Fortschritt und Restzeit
- Usenet bevorzugen, 3D-Fassungen ausschließen

## 0.6.0 bis 0.6.5 (24. und 25.12.2026)

- „Deutsch nachziehen“ für Folgen, Staffeln und Filme ohne deutsche Tonspur
- Samples blockieren den Import nicht mehr

## 0.1.0 bis 0.5.3 (24.12.2026)

- Erste Fassung: kleinere Releases über Radarr und Sonarr suchen und ersetzen
- Qualitätsmodus nach Auflösung und Quelle, Mindestbitrate je Auflösung und Codec
- Aufwerten niedriger Auflösungen, vorhandene AV1-Dateien ersetzen
- Sprachen aus den echten Tonspuren statt aus dem Dateinamen
