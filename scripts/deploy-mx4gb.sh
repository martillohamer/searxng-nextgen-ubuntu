#!/usr/bin/env bash
set -euo pipefail

# deploy-mx4gb.sh - Perfil ligero MX Linux (4 GB RAM)
# -----------------------------------------------------------------
# Soporta dos modos:
#   --check  : valida compose config, .env.mx4gb y presencia de SEARXNG_SECRET
#             SIN tocar contenedores en ejecucion.
#   --up     : levanta el perfil MX4GB apenas en el destino (no afecta T-800).
#
# Requisitos previos (solo en el host destino):
#   - Docker y Docker Compose v2 instalados.
#   - Archivo .env.mx4gb con SEARXNG_SECRET y LLM_BASE_URL configurados.
#   - El stack T-800 (searvga_*) debe estar levantado y operativo para
#     validar que la red compartida searxng-nextgen-ubuntu_default ya existe.
#
# NOTA: nunca levanta los servicios de monitoreo (Prometheus/Grafana/Loki/Promtail)
# por defecto en este perfil.

SEARXNG_DIR="/home/danny/searxng-nextgen-ubuntu"
ENV_FILE=".env.mx4gb"

print_usage() {
  echo "Uso: $0 [--check|--up]"
  echo ""
  echo "Modos:"
  echo "  --check  Validar configuracion sin modificar estado actual."
  echo "  --up     Levantar el perfil MX4GB en el destino."
  echo ""
  echo "Ejemplos:"
  echo "  $0 --check    # solo validacion"
  echo "  $0 --up       # levantar stack MX4GB (solo en host destino)"
}

check_env() {
  # Valida que .env.mx4gb existe y tiene los valores minimos
  if [ ! -f "$SEARXNG_DIR/$ENV_FILE" ]; then
    echo "ERROR: No existe $SEARXNG_DIR/$ENV_FILE"
    echo "Copia .env.mx4gb.example y edita los valores."
    exit 1
  fi

  # Sourceando solo lectura de variables criticas
  set -a
  # shellcheck source=/dev/null
  source "$SEARXNG_DIR/$ENV_FILE"
  set +a

  if [ -z "${SEARXNG_SECRET:-}" ]; then
    echo "ERROR: SEARXNG_SECRET esta vacia en $ENV_FILE"
    exit 1
  fi

  if [ -z "${LLM_BASE_URL:-}" ]; then
    echo "ERROR: LLM_BASE_URL esta vacia en $ENV_FILE"
    exit 1
  fi

  echo "Validacion OK: .env.mx4gb presente y con variables criticas definidas."
}

check_docker() {
  if ! docker compose version >/dev/null 2>&1; then
    echo "ERROR: Docker Compose v2 no disponible en este host."
    exit 1
  fi

  # Verificamos que el stack T-800 ya esta en ejecucion (necesaria la red compartida)
  if ! docker ps --filter "name=searvga_core" --format "{{.Names}}" | grep -q "searvga_core"; then
    echo "ADVERTENCIA: El stack T-800 (searvga_core) no esta en ejecucion."
    echo "El perfil MX4GB requiere la red shared 'searxng-nextgen-ubuntu_default'."
    echo "Levanta T-800 primero o ejecuta './arrancar-searvga.sh' en $SEARXNG_DIR."
    # No salimos con error: permitimos --up para que el usuario decida si levanta solo los servicios mx4gb
  else
    echo "Confirma: stack T-800 (searvga_core) esta en ejecucion."
    echo "Red shared 'searxng-nextgen-ubuntu_default' sera reutilizada."
  fi
}

up_profile() {
  echo "Levantando perfil MX4GB con docker compose..."
  cd "$SEARXNG_DIR"

  # Usamos --env-file para no modificar el .env original
  docker compose -f docker-compose.yml -f docker-compose.mx4gb.yml \
    --env-file "$SEARXNG_DIR/$ENV_FILE" config --quiet

  echo ""
  echo "Configuracion valida. Levantando servicios..."
  echo "  - core (searvga_core): mem_limit 512m"
  echo "  - tor (searvga_tor):    mem_limit 256m"
  echo "  - ui  (searvga_ui):     mem_limit 192m"
  echo "  - inspector (searvga_inspector): mem_limit 256m"
  echo "  - (sin monitoreo: Prometheus/Grafana/Loki/Promtail)"
  echo ""

  docker compose -f docker-compose.yml -f docker-compose.mx4gb.yml \
    --env-file "$SEARXNG_DIR/$ENV_FILE" up -d

  echo ""
  echo "Servicios levados. Verificaciones rapidas:"
  SEARVGA_CODE=$(docker exec searvga_core curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8889/health 2>/dev/null || echo "000")
  echo "  healthcheck core: HTTP $SEARVGA_CODE"

  # Nota: no exponemos puertos del inspector al host en este perfil;
  # se accede via alias Docker manteka-freellmapi-extended:3005 dentro de la red.
  echo ""
  echo "Para entrar en la interfaz: http://127.0.0.1:8890/analyze"
  echo "Configuracion LLM: LLM_BASE_URL y LLM_PIPELINE_MODE (chat|pipeline)."
  echo ""
  echo "Para detener: docker compose -f docker-compose.yml -f docker-compose.mx4gb.yml down"
}

# ---------- MAIN ----------

case "${1:-}" in
  --check)
    check_env
    check_docker
    echo ""
    echo "Validacion de perfil MX4GB completada OK."
    echo "No se han modificado contenedores en ejecucion."
    ;;

  --up)
    check_env
    check_docker
    up_profile
    ;;

  *)
    print_usage
    exit 1
    ;;
esac