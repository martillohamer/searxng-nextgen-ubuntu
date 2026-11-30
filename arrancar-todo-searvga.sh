#!/usr/bin/env bash
set -euo pipefail

SEARVGA_DIR="/home/danny/searxng-nextgen-ubuntu"
FREELM_DIR="$(docker inspect freellmapi-main-freellmapi-1 --format '{{ index .Config.Labels "com.docker.compose.project.working_dir" }}' 2>/dev/null || true)"

if [ -z "$FREELM_DIR" ] || [ ! -d "$FREELM_DIR" ]; then
  FREELM_DIR="$(find /home/danny -maxdepth 4 -name "docker-compose.yml" -exec grep -l "freellmapi" {} + 2>/dev/null | head -n 1 | xargs -r dirname)"
fi

echo "=================================================="
echo "   ARRANQUE COMPLETO: SEARVGA + FreeLLMAPI"
echo "=================================================="

echo "[1/4] Levantando SEARVGA y creando red bridge (172.20.0.1)..."
cd "$SEARVGA_DIR"
./arrancar-searvga.sh

echo "[2/4] Levantando FreeLLMAPI..."
if [ -n "$FREELM_DIR" ] && [ -d "$FREELM_DIR" ]; then
  cd "$FREELM_DIR"
  docker compose up -d
else
  docker start freellmapi-main-freellmapi-1
fi

echo "[3/4] Esperando a FreeLLMAPI en http://127.0.0.1:3001/api/ping..."
for i in $(seq 1 20); do
  if curl -fsS http://127.0.0.1:3001/api/ping >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

echo "[4/4] Verificación final de servicios..."
SEARVGA_CODE=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8890/health || echo "000")
FREELM_CODE=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:3001/api/ping || echo "000")

echo "--------------------------------------------------"
echo " SEARVGA UI/API : http://127.0.0.1:8890/  (HTTP $SEARVGA_CODE)"
echo " FreeLLMAPI     : http://127.0.0.1:3001/  (HTTP $FREELM_CODE)"
echo "--------------------------------------------------"

if [ "$SEARVGA_CODE" = "200" ] && [ "$FREELM_CODE" = "200" ]; then
  echo "TODO OPERATIVO E IMPOLUTO."
else
  echo "AVISO: Revisa alguno de los servicios arriba indicados."
  exit 1
fi
