#!/usr/bin/env bash
# Caliparr auf einem Docker-Host einrichten oder aktualisieren. Aufruf im Projektordner: sudo bash deploy/setup.sh
set -euo pipefail

APP_DIR=/opt/caliparr
OLD_DIR=/opt/shrinkarr          # Name bis Version 0.9.6
SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PORT_DEFAULT=8586

[[ $EUID -eq 0 ]] || { echo "Bitte mit sudo starten."; exit 1; }
command -v docker >/dev/null || { echo "Docker fehlt."; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Docker-Compose-Plugin fehlt."; exit 1; }
[[ -f "$SRC_DIR/Dockerfile" && -d "$SRC_DIR/app" ]] || { echo "Projektdateien nicht gefunden in $SRC_DIR."; exit 1; }

mkdir -p "$APP_DIR/data"
if [[ "$SRC_DIR" != "$APP_DIR" ]]; then
  # Code ersetzen, data/ und .env bleiben unberührt
  rm -rf "$APP_DIR/app"
  cp -r "$SRC_DIR/app" "$SRC_DIR/Dockerfile" "$SRC_DIR/docker-compose.yml" "$SRC_DIR/requirements.txt" \
        "$SRC_DIR/.env.example" "$SRC_DIR/.dockerignore" "$APP_DIR/"
fi
cd "$APP_DIR"
MIGRATE=0
if [[ -f "$OLD_DIR/data/shrinkarr.db" && ! -f data/caliparr.db && ! -f data/shrinkarr.db ]]; then
  MIGRATE=1
  [[ -f .env || ! -f "$OLD_DIR/.env" ]] || cp -a "$OLD_DIR/.env" .env
fi
[[ -f .env ]] || { cp .env.example .env; chmod 600 .env; echo ".env angelegt."; }

PORT="$(sed -n 's/^PORT=//p' .env | tail -1)"; PORT="${PORT:-$PORT_DEFAULT}"
PUID="$(sed -n 's/^PUID=//p' .env | tail -1)"; PGID="$(sed -n 's/^PGID=//p' .env | tail -1)"

if ! docker ps --format '{{.Names}}' | grep -qxE 'caliparr|shrinkarr'; then
  if ss -ltn "( sport = :$PORT )" | grep -q LISTEN; then
    echo "Port $PORT ist belegt. In $APP_DIR/.env einen freien PORT eintragen und erneut starten."; exit 1
  fi
fi

docker compose build
if docker ps -a --format '{{.Names}}' | grep -qx shrinkarr; then
  echo "Alten Container shrinkarr stoppen."
  docker stop -t 30 shrinkarr >/dev/null
fi
if [[ $MIGRATE -eq 1 ]]; then
  echo "Datenbank aus $OLD_DIR übernehmen (das Original bleibt dort liegen)."
  cp -a "$OLD_DIR"/data/shrinkarr.db* data/
fi
if docker ps -a --format '{{.Names}}' | grep -qx shrinkarr; then docker rm shrinkarr >/dev/null; fi
chown -R "${PUID:-1000}:${PGID:-1000}" "$APP_DIR/data"
docker compose up -d

echo -n "Warte auf Caliparr"
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
    echo; echo "Läuft: http://$(hostname -I | awk '{print $1}'):$PORT"; exit 0
  fi
  echo -n "."; sleep 2
done
echo; echo "Keine Antwort auf Port $PORT. Prüfen mit: docker logs --tail 50 caliparr"; exit 1
