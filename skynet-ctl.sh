#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

case "${1:-status}" in
  start)
    docker compose up -d
    docker compose ps
    ;;
  stop)
    docker compose down
    ;;
  restart)
    docker compose restart
    docker compose ps
    ;;
  status)
    docker compose ps
    echo "--- /health ---"
    curl -fsS --max-time 5 http://127.0.0.1:8890/health || echo "UI/health no responde"
    echo
    ;;
  tor-rotate)
    echo "Reiniciando contenedor searvga_tor para renovar circuito e IP..."
    docker compose restart tor
    for _ in $(seq 1 20); do
      st=$(docker inspect --format '{{.State.Health.Status}}' searvga_tor 2>/dev/null || echo "unknown")
      [ "$st" = "healthy" ] && break
      sleep 2
    done
    echo "Estado de searvga_tor: $(docker inspect --format '{{.State.Health.Status}}' searvga_tor 2>/dev/null || echo "unknown")"
    ;;
  logs)
    docker logs --tail=50 searvga_inspector
    ;;
  *)
    echo "Uso: $0 {start|stop|restart|status|tor-rotate|logs}"
    exit 1
    ;;
esac
