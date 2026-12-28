<p align="center">
  <img src="docs/assets/searvga-banner.svg" alt="SEARVGA // T-800" width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Docker%20Compose-v2-2496ED?logo=docker" alt="Docker Compose" />
  <img src="https://img.shields.io/badge/Tor-SOCKS5-7D4698?logo=torproject" alt="Tor SOCKS5" />
  <img src="https://img.shields.io/badge/FastAPI-Inspector-009688?logo=fastapi" alt="FastAPI" />
  <img src="https://img.shields.io/badge/pytest-60%20tests-0A9EDC?logo=pytest" alt="60 tests pytest" />
  <img src="https://img.shields.io/badge/license-AGPL--3.0-blue" alt="AGPL-3.0" />
</p>

# SEARVGA // T-800

Buscador local construido sobre **SearXNG**, con todo el tráfico saliente por **Tor SOCKS5**, un inspector forense que trabaja solo en RAM y una **Célula de Inteligencia** conectada al gateway LLM local. El stack se ejecuta con Docker Compose y publica sus puertos únicamente en `127.0.0.1`.

La red `searxng-nextgen-ubuntu_default` (`172.20.0.0/16`) se comparte con el gateway `manteka-freellmapi-extended` (Repositorio B, `127.0.0.1:3005`). El inspector alcanza su API OpenAI-compatible por el alias Docker `http://manteka-freellmapi-extended:3005/v1` (configurable con `LLM_BASE_URL`), sin pasar por Tor ni abrir puertos adicionales. El script `./arrancar-todo-searvga.sh` levanta y verifica ambos stacks.

## Arquitectura

```mermaid
flowchart LR
  USER["Navegador / curl"] -->|"127.0.0.1:8890"| UI["searvga_ui"]
  UI -->|"/health · estático"| USER
  UI -->|"/api/"| CORE["searvga_core"]
  UI -->|"/inspect · /analyze"| INSP["searvga_inspector"]
  CORE -->|"127.0.0.1:8889"| USER
  CORE -->|"socks5h://searvga_tor:9150"| TOR["searvga_tor"]
  INSP -->|"TOR_PROXY :9150"| TOR
  TOR -->|"salida anónima"| NET["red Tor"]
  INSP -->|"LLM_BASE_URL :3005/v1"| LLM["manteka-freellmapi-extended:3005"]
  UI --- NETWORK["searxng-nextgen-ubuntu_default · 172.20.0.0/16"]
  CORE --- NETWORK
  INSP --- NETWORK
  TOR --- NETWORK
  LLM --- NETWORK
```

`searvga_inspector` escucha `:8081` solo dentro de la red; `searvga_tor` expone `:9150` solo al stack. El gateway LLM no se recrea al arrancar SEARVGA si ya está en ejecución.

## Servicios, puertos y límites

| Servicio | Contenedor | Puerto / acceso | `mem_limit` | Función |
| --- | --- | --- | --- | --- |
| `ui` | `searvga_ui` | `127.0.0.1:8890` | `128m` | Nginx: interfaz táctica T-800, `/health` estático, proxy de `/api/`, `/inspect` y `/analyze`. |
| `core` | `searvga_core` | `127.0.0.1:8889` | `384m` | SearXNG: metabúsqueda general y categoría `onions`; configuración en `./searx`. |
| `inspector` | `searvga_inspector` | interno `:8081` | `256m` | FastAPI en RAM: descarga por Tor, SHA-256, metadatos y Célula LLM. |
| `tor` | `searvga_tor` | interno `:9150` | `192m` | Proxy SOCKS5 `socks5h://searvga_tor:9150`, healthcheck `nc -z`, `MAX_CIRCUIT_DIRTINESS=180`. |

Techo teórico del stack: **960 MiB**; consumo habitual ~260 MiB. Pensado para despliegue ligero en **MX Linux con 4 GB RAM** (el stack de monitoreo de Repositorio B es opcional).

--- Perfil MX Linux 4 GB (opcional) ---
Para despliegues con restricciones de memoria más estrictas o en hardware de 4 GB donde no se necesita el stack de observabilidad completo, se incluye un perfil opt-in:

  * Archivo: `docker-compose.mx4gb.yml` (solo se levanta al pasar `--env-file .env.mx4gb`).
  * Script: `scripts/deploy-mx4gb.sh` (modos `--check` y `--up`).
  * Variables: `.env.mx4gb.example` (documenta `SEARXNG_SECRET` y `LLM_BASE_URL`).
  * Límites de memoria: `core 512m`, `tor 256m`, `ui 192m`, `inspector 256m` (total ~1.15 GiB).
  * Sin Prometheus/Grafana/Loki/Promtail por defecto.
  * Para activar: copiar `.env.mx4gb.example` a `.env.mx4gb`, editar los valores y ejecutar `scripts/deploy-mx4gb.sh --check` y luego `scripts/deploy-mx4gb.sh --up`.

Estos valores no afectan al stack T-800 en ejecucion; la red `searxng-nextgen-ubuntu_default` se reutiliza y los contenedores T-800 mantienen sus limites actuales (`384m/192m/128m/256m`).

## Endpoints

| Endpoint | Método | Descripción |
| --- | --- | --- |
| `/health` | `GET` | `200` con `{"status":"ok","tor_proxy":true,"memory_limit_mb":256}` (servido por Nginx; no confundir con `8889/healthz` de SearXNG). |
| `/api/search` | `GET` | Proxy a SearXNG (`q`, `format=json`, `categories=general` u `onions`). |
| `/inspect` | `GET` | `url=...`: descarga vía Tor, SHA-256 y metadatos de html/texto/pdf/imagen/binario. `400` SSRF, `413` > `MAX_FILE_SIZE_MB=8`. |
| `/analyze` | `POST` | Célula LLM (`{"mode":"briefing|guion|angulos","query":"..."}`): `ok`, `mode`, `text`, `next_queries` (máx. 3), `model`, `timestamp`. `400`/`502`/`503` controlados. Con `LLM_PIPELINE_MODE=pipeline` delega en `POST {LLM_BASE_URL}/pipelines/run` (`search-and-synthesize`); por defecto `chat` (OpenAI-compatible). |

## Seguridad y límites

| Medida | Implementación |
| --- | --- |
| Secreto de sesión | `SEARXNG_SECRET` obligatorio en `.env`; `docker-compose.yml` usa `${SEARXNG_SECRET:?...}` (**fail-fast**, sin clave versionada). Generar con `openssl rand -hex 32`. |
| Aislamiento de contenedores | `read_only: true`, `cap_drop: ALL`, `no-new-privileges:true`, `tmpfs` con `noexec,nosuid,nodev`, `logging.driver: none` en los cuatro servicios. |
| Superficie de red | Solo `8889` y `8890` publicados en `127.0.0.1`; Tor e inspector solo internos; Nginx añade CSP, `Referrer-Policy: no-referrer` y `X-Frame-Options: DENY`. |
| SSRF y redirecciones | `searvga_inspector.py` valida con `ipaddress.ip_address` (privado, loopback, link-local, multicast, reservado, unspecified, IPv4-mapped y CGNAT) y **revalida cada redirect manualmente** (`follow_redirects=False`, tope 5 saltos). |
| Límite de memoria y tamaño | `mem_limit` por servicio (arriba) y `MAX_FILE_SIZE_MB=8` con control de `Content-Length` y corte en streaming (`413`). |
| Secretos del LLM | `LLM_API_KEY` se lee de `.env` (gitignored), se envía como `Authorization: Bearer` y se redacta en cualquier detalle de error; nunca aparece en `/health` ni en logs. |
| Propagación HTTP | Los códigos remotos `401`, `403`, `404` y `429` se propagan; otros fallos HTTP o de red vía Tor se devuelven como `502`. |

## Interfaz táctica (`ui/index.html`)

Toda la lógica vive en un único archivo, sin librerías ni CDN, con la CSP intacta. El grafo es SVG inline y el dossier usa Web Crypto (`crypto.subtle`; requiere `http://127.0.0.1:8890` o HTTPS).

| Fase | Control | Qué hace |
| --- | --- | --- |
| 1 — Horizonte de Sucesos | `[RAYOS X]` / `RECON` | Inspección bajo demanda vía `/inspect`: HTTP, Content-Type, tamaño/tope 8 MiB, SHA-256 y alertas EXIF/GPS/PDF. Badge `[N MOTORES]`. |
| 2 — Grafo Táctico | `GRAFO: OFF/ON` o `G` | Grafo radial SVG puro de dominios y conceptos; clic para filtrar o refinar. |
| 3 — Dossier Zero-Knowledge | `DOSSIER` o `D` | PBKDF2-SHA-256 (120.000 iteraciones) + AES-GCM-256 en RAM, sin `localStorage`. Exportación `.md`/`.json` y `PURGAR RAM`. |
| 4 — Inteligencia Célula | `CÉLULA` o `I` | Briefing, guion 9:16 o ángulos vía `POST /analyze`; descarta `<think>/<thinking>/<reasoning>` y ofrece `next_queries`. |

Atajos del HUD: `/` (buscar), `H` (HUD), `G` (grafo), `D` (dossier), `I` (célula), `?` (ayuda) y `Esc` (cerrar). La rotación de Tor se ejecuta en el host con `./rotar-ip-tor.sh`.

## Arranque rápido

Requisitos: Docker con Compose, `curl` y (para tests) `pytest` con `fastapi`, `httpx`, `pypdf`, `Pillow`, `exifread`.

```bash
# 1. Secreto obligatorio de SearXNG (solo la primera vez; .env está gitignored)
test -f .env || touch .env
grep -q '^SEARXNG_SECRET=' .env || printf 'SEARXNG_SECRET=%s\n' "$(openssl rand -hex 32)" >> .env
chmod 600 .env

# 2. Configurar la Célula (alias del gateway en la red compartida; LLM_API_KEY del gateway)
#    LLM_BASE_URL=http://manteka-freellmapi-extended:3005/v1
#    LLM_API_KEY=<clave habilitada en el gateway>
#    LLM_PIPELINE_MODE=chat|pipeline   # pipeline usa search-and-synthesize con fallback a chat
#    LLM_PIPELINE_ID=search-and-synthesize
#    LLM_PIPELINE_FALLBACK=1

# 3. Levantar y validar el stack
./arrancar-searvga.sh

# 4. (Opcional) levantar/verificar también el gateway LLM
./arrancar-todo-searvga.sh
```

Comprobaciones rápidas:

```bash
curl -s http://127.0.0.1:8890/health
curl -s 'http://127.0.0.1:8890/api/search?q=Java&format=json&categories=general'
curl -s 'http://127.0.0.1:8890/inspect?url=https://example.com'
curl -s -X POST -H 'Content-Type: application/json' \
  -d '{"mode":"briefing","query":"privacidad"}' http://127.0.0.1:8890/analyze
```

Tests unitarios del inspector (mocks de `httpx`, sin red ni Tor):

```bash
pytest -q tests/unit/test_inspector.py    # 70 passed
```

## Notas de configuración

- `searx/settings.yml`: `outgoing.using_tor_proxy: true` y `outgoing.proxies.all://: socks5h://searvga_tor:9150`; `request_timeout: 45`, `max_request_timeout: 120`, `ahmia` 60 s, `torch: inactive: true`. El secreto **no** está en este fichero: se inyecta por `SEARXNG_SECRET`.
- Tras modificar `searvga_inspector.py`, recrear solo ese servicio: `docker compose up -d --force-recreate inspector`. Un cambio en `searx/settings.yml` requiere recrear `core`; en `ui/nginx.conf` o `ui/index.html`, recrear `ui`.
- Detener el stack: `docker compose down`. Los respaldos en `.searvga-backups/` están excluidos en `.gitignore`.
- Evolución documentada en `HANDOFF.md`; arquitectura y specs históricas en `docs/superpowers/`.

## Observabilidad (Ecosistema martillohamer)

- **Métricas Prometheus:** `http://127.0.0.1:8890/metrics` (`searvga_inspect_total`, `searvga_analyze_total`).
- **Logs en Loki:** `searvga_inspector` y `searvga_ui` usan `json-file` rotado (`10m` x `3`) hacia Loki (`http://127.0.0.1:3100`). `searvga_core` y `searvga_tor` permanecen en `driver: none` por privacidad.
- **Dashboards y alertas:** Grafana en `http://127.0.0.1:3006` (`SearvgaSsrfBlockedSpike`, `SearvgaAnalyzeErrorSpike`).
- **Arranque Nginx:** `ui/nginx.conf` usa `resolver 127.0.0.11 valid=10s ipv6=off;` y variables en `proxy_pass` para evitar condiciones de carrera al recrear contenedores.
