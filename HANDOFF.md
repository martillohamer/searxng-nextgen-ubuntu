# HANDOFF — SEARVGA // T-800

Estado: operativo en `main` (`4a11f2526`), sincronizado con `origin/main`. PR #1 (`fix/inspector-llm-gateway-3005`), PR #2 (`feat/searvga-hardening-observability`) y PR #3 (`docs/refresh-readme-and-handoff`) fusionadas; `feat/celula-inteligencia` ya integrada y eliminada. Fase 3 implementada en `feat/cell-uses-pipeline-run` (enlazada abajo). Puntos de respaldo: tags `Ubuntor-Final` y `v3.0-searvga-tactical`.

## Arquitectura real

Cuatro servicios en `docker-compose.yml`:

- `ui` / `searvga_ui`: Nginx en `127.0.0.1:8890` (`mem_limit: 128m`). Sirve la interfaz T-800, responde `/health` de forma estática, envía `/api/` a `core:8080` y `/inspect` (20 s) / `/analyze` (60 s) a `inspector:8081`.
- `core` / `searvga_core`: SearXNG en `127.0.0.1:8889` (`mem_limit: 384m`), con `./searx` montado en `/etc/searxng`.
- `inspector` / `searvga_inspector`: FastAPI construida desde `Dockerfile.inspector`, escucha `:8081` solo en la red interna y tiene `mem_limit: 256m`.
- `tor` / `searvga_tor`: SOCKS5 `socks5h://searvga_tor:9150` (`mem_limit: 192m`) con healthcheck `nc -z`, `MAX_CIRCUIT_DIRTINESS=180` y sin exponer el puerto al host.
- Red compartida: los cuatro servicios de SEARVGA y `manteka-freellmapi-extended` (Gateway LLM, `127.0.0.1:3005`) conviven en `searxng-nextgen-ubuntu_default` (`172.20.0.0/16`). El inspector alcanza al gateway por su alias Docker `manteka-freellmapi-extended:3005`, sin bridge TCP adicional y sin exponer el gateway fuera de `127.0.0.1`.

## Decisiones clave y por qué

- **Salida por Tor para todo SearXNG**: `outgoing.using_tor_proxy: true` junto con `outgoing.proxies.all:// = socks5h://searvga_tor:9150`. La forma anterior (`proxy` como lista) hacía que `check_network_configuration()` fallara con `ProxyError: not using Tor`.
- **Timeouts y estabilidad de `onions`**: `request_timeout: 45`, `max_request_timeout: 120`, `ahmia` con 60 s y `torch` con `inactive: true`. Así la latencia de Tor no genera falsos timeouts y la categoría `onions` responde de forma consistente con resultados de `ahmia`.
- **Endurecimiento de contenedores**: `read_only`, `cap_drop: ALL`, `no-new-privileges` y `tmpfs` en las rutas temporales de los cuatro servicios para reducir superficie de escritura y de privilegios.
- **Inspector en RAM y con límites**: `MAX_FILE_SIZE_MB=8` (8388608 bytes) con comprobación de `Content-Length` y corte en streaming que devuelve `413`; validación SSRF con `ipaddress.ip_address` (privado, loopback, link-local, multicast, reservado, unspecified, IPv4-mapped y CGNAT `100.64.0.0/10`) y **revalidación manual de cada redirección** (`follow_redirects=False`, tope 5 saltos), con `400`/`502` según caso; `401`/`403`/`404`/`429` remotos se propagan y el resto de fallos se traducen a `502`. Detecta html, texto, pdf, imagen y binario, calcula SHA-256 y extrae título/descripción HTML y metadatos de PDF/imagen (incluido GPS cuando está presente). Cubierto por `tests/unit/test_inspector.py` (70 tests con `httpx.MockTransport`).
- **Secreto de SearXNG fuera de Git**: `server.secret_key` eliminado de `searx/settings.yml`; `docker-compose.yml` exige `SEARXNG_SECRET=${SEARXNG_SECRET:?...}` en `.env` (fail-fast, `openssl rand -hex 32`). SearXNG prioriza esa variable sobre el YAML (`searx/settings_defaults.py`).
- **Perfil ligero para MX Linux (4 GB RAM)**: `mem_limit` de `384m` (`core`), `192m` (`tor`), `128m` (`ui`) y `256m` (`inspector`): techo 960 MiB, RSS habitual ~260 MiB. El stack de observabilidad de Repositorio B se mantiene opcional.

--- Perfil MX Linux 4 GB (opt-in, nuevo) ---
Un perfil de despliegue ligero para hardware de 4 GB o con restricciones de memoria, que se activa de forma opt-in y no toca el stack T-800 en ejecucion.

- `docker-compose.mx4gb.yml` — override del compose con `mem_limit` ajustados (`core 512m`, `tor 256m`, `ui 192m`, `inspector 256m`) y **sin** los servicios de monitoreo (Prometheus/Grafana/Loki/Promtail) levantados por defecto.
- `scripts/deploy-mx4gb.sh` — script con `--check` (valida compose config, .env.mx4gb y presencia de `SEARXNG_SECRET` sin tocar contenedores) y `--up` (levanta solo el perfil MX4GB en el destino, reutilizando la red `searxng-nextgen-ubuntu_default` ya creada por T-800).
- `.env.mx4gb.example` — plantilla sin secretos reales; documenta `SEARXNG_SECRET` (generar con `openssl rand -hex 32`) y `LLM_BASE_URL=http://manteka-freellmapi-extended:3005/v1`.
- Para usar: copiar `.env.mx4gb.example` -> `.env.mx4gb`, editar variables, y ejecutar:
  ```
  scripts/deploy-mx4gb.sh --check    # validacion sin mutar estado
  scripts/deploy-mx4gb.sh --up       # levantar perfil MX4GB solo en destino
  ```
- Nota: los limites de memoria del perfil MX4GB son independientes a los del stack T-800; los contenedores T-800 mantienen sus limites actuales (`384m/192m/128m/256m`) y su arranque/operacion no se ve afectado.
- **Arranque único**: `./arrancar-searvga.sh` es el script principal; levanta el stack, espera `/health` y valida `/api/search?...categories=general` con `200` antes de dar por bueno el arranque. El antiguo envoltorio `iniciar-searvga.sh` ya no existe.
- **Incidente resuelto (502 desde el host)**: un contenedor nginx huérfano retenía el enlace de `127.0.0.1:8890` y redirigía a una IP antigua; se eliminaron el huérfano y su `docker-proxy`, y se recreó el stack. Los respaldos locales correspondientes están en `.searvga-backups/`, ignorado por Git.

## Estado de la interfaz (Fases 1 a 3)

- `81321185c` — Fase 1, Horizonte de Sucesos: botón `[RAYOS X]` en tarjetas y miniaturas, panel `RECON` con estado HTTP de `/inspect`, Content-Type, tamaño/tope de 8 MiB, SHA-256 con copiar y alertas de metadatos y redirecciones; badge `[N MOTORES]` a partir de `engines`. Una sola inspección activa para no saturar Tor.
- `cd6b20290` — Fase 2, Grafo Táctico: alternable con `GRAFO: OFF/ON` o tecla `G`. SVG puro (`createElementNS` + `addEventListener`), nodo central con la consulta, dominios por frecuencia/motores y conceptos de títulos/snippets; aristas con grosor/brillo proporcional. Clic en dominio filtra resultados; clic en concepto refina la búsqueda.
- `bf7a1ecb9` — Fase 3, Dossier Zero-Knowledge: panel `DOSSIER // RAM (AES-GCM)` con tecla `D`. Captura de resultados, Rayos X y notas; PBKDF2-SHA-256 (120.000 iteraciones) + AES-GCM-256 con sal de 16 B e IV de 12 B aleatorios por operación; el plaintext se descarta al bloquear. Desbloqueo, `PURGAR RAM` y exportación local a `.md`/`.json`. Clave solo en memoria de la sesión: ni `localStorage` ni peticiones con secretos.
- `7e5450367` — Pulido del grafo: etiqueta central truncada a 18 caracteres con `…` y ajuste mediante `textLength`/fuente compacta; `margin-bottom: 12px` en `.grafo.on`.

No se añadieron dependencias: `ui/index.html` es autocontenido y `ui/nginx.conf` conserva la CSP original (`default-src 'self'`, `connect-src 'self'`, etc.). Web Crypto exige contexto seguro; en local se usa `http://127.0.0.1:8890`.

Arranque y operación: `./arrancar-searvga.sh` levanta el stack y valida `/health` y `/api/search`; la rotación del circuito de Tor se ejecuta en el host con `./rotar-ip-tor.sh` y no se expone desde la UI.

## Cierre de la Fase 4 — Inteligencia Célula

- `793930434` — Célula de Inteligencia: panel `CÉLULA` con tecla `I`, modos briefing / guion 9:16 / ángulos, interruptores para incluir resultados, Rayos X y dossier desbloqueado, chips de `next_queries` y pase al dossier en RAM. `POST /analyze` en el inspector consulta un motor OpenAI-compatible del host y devuelve JSON con `ok`, `mode`, `text`, `next_queries` (máx. 3) y `model`; fallos limpios con `400`/`502`/`503`. CSP intacta, sin librerías ni CDN.
- `63bef7c8d` — `LLM_API_KEY` opcional: se lee del entorno, se envía como `Authorization: Bearer …` a `/models`, `/chat/completions` y `/pipelines/run`, se redacta en detalles de error y nunca aparece en `/health` ni en logs. Se interpola desde `.env` o el entorno del host mediante `${LLM_API_KEY:-}`; `.env` está en `.gitignore`.
- `2027a59e4` — Conexión de la Célula con el gateway LLM por `LLM_BASE_URL` (Variable sobreescribible desde `.env`, sin pasar por Tor). La configuración original `http://172.20.0.1:3001/v1` apuntaba a un puerto sin listener: el gateway publica `127.0.0.1:3005` y escucha `3005/tcp` (`PORT=3005` en su compose). Se corrige a `http://manteka-freellmapi-extended:3005/v1` usando el alias de `searxng-nextgen-ubuntu_default`; el script maestro `./arrancar-todo-searvga.sh` comprueba `127.0.0.1:3005/api/ping` sin recrear el gateway si ya está Up.
- El parseo de respuestas descarta bloques de razonamiento interno (`<think>`, `<thinking>`, `<reasoning>`) antes de interpretar el JSON o mostrar el texto, de modo que la UI nunca expone ese contenido al usuario.

## Fusiones en `main` y enlace con la Fase 3

- PR #1 — https://github.com/martillohamer/searxng-nextgen-ubuntu/pull/1 (`4844c1466`): conexión de la Célula a `manteka-freellmapi-extended:3005` por `searxng-nextgen-ubuntu_default`, alineación del default `LLM_BASE_URL`, script `arrancar-todo-searvga.sh` a `3005` sin recrear el gateway y documentación.
- PR #2 — https://github.com/martillohamer/searxng-nextgen-ubuntu/pull/2 (`57c546aa5`): SSRF con `ipaddress` + revalidación de redirects, `SEARXNG_SECRET` fail-fast, `mem_limit` para MX Linux y `tests/unit/test_inspector.py` (60 tests).
- PR #3 — https://github.com/martillohamer/searxng-nextgen-ubuntu/pull/3 (`4a11f2526`): banner SVG propio, README renovado (Mermaid con etiquetas entre comillas, tablas y arranque rápido) y HANDOFF sincronizado.
- **Fase 3 (salto de arquitectura, implementada en `feat/cell-uses-pipeline-run`)**: `POST /analyze` delega en `POST {LLM_BASE_URL}/pipelines/run` (sin duplicar `/v1`) del pipeline builtin `search-and-synthesize` cuando `LLM_PIPELINE_MODE=pipeline` (por defecto `chat`, retrocompatible). Variables nuevas en `.env` y `docker-compose.yml`: `LLM_PIPELINE_MODE`, `LLM_PIPELINE_ID` (defecto `search-and-synthesize`) y `LLM_PIPELINE_FALLBACK` (defecto `1`: si el pipeline falla o no devuelve contenido, cae a `/chat/completions` con presupuesto de tiempo; con `0` responde `502`/`503` controlado). Se conservan limpieza de `<think>/<thinking>/<reasoning>`, redacción de `LLM_API_KEY` y timeouts < 60 s de Nginx; `partial_error` con `answer` válido se devuelve como éxito. Verificado con 70 tests y humo en vivo (`POST /analyze` → `200`, `ok:true`, `model: command-a-03-2025` y ejecución `search-and-synthesize` en el historial del gateway). Repositorio B: `/home/danny/manteka-freellmapi-extended`. Specs históricas en `docs/superpowers/plans/` y `docs/superpowers/specs/`.

## Notas prácticas

- Si se modifica `searvga_inspector.py`, recrear el servicio porque no corre con `--reload`: `docker compose up -d --force-recreate inspector`.
- Si un sitio remoto responde `403`/`429` (o el inspector devuelve `502`) al acceder por Tor, rotar el circuito con `./rotar-ip-tor.sh`.
- Comprobaciones rápidas: `curl -s http://127.0.0.1:8890/health`, `docker compose ps` y `docker stats --no-stream`.
- Un cambio en `searx/settings.yml` requiere recrear `core`; un cambio en `ui/nginx.conf` o `ui/index.html`, recrear `ui`.
