# HANDOFF — SKYNET (`skynet/setup`)

Fecha: 2026-12-29
Equipo: SKYNET (Ubuntu WSL2 + Docker)
Rama: `skynet/setup` (aislada de `main` y de T-800)

## Estado del stack SEARVGA
- `searvga_core` (`127.0.0.1:8889`): SearXNG operativo, devolviendo JSON en `/api/search`.
- `searvga_ui` (`127.0.0.1:8890`): Nginx operativo enrutando `/api/search`, `/inspect`, `/analyze` y `/health`. UI probada con HUD, Grafo Táctico, Recon de PDF y exportación `.md`.
- `searvga_inspector`: FastAPI/Uvicorn en `8081` (red interna).
  - `/health`: OK
  - `/inspect?url=...`: OK (probado en HTML y PDF con metadatos ocultos y SHA-256)
  - `/analyze`: `briefing` OK, `angulos` OK, `guion` dio timeout puntual (subir `LLM_TIMEOUT_S` o usar modelo más rápido).
- `searvga_tor`: `healthy` en `9150/tcp`.
- `.env`: fuera de Git (`chmod 600`), contiene `SEARXNG_SECRET` y `LLM_API_KEY`.

## Integración con MyLLM (`manteka-freellmapi-extended`)
- Dashboard host: `http://127.0.0.1:3005`
- Endpoint interno Docker: `http://manteka-freellmapi-extended:3005/v1`
- Red compartida: `searxng-nextgen-ubuntu_default`.
- Router activo con **10 proveedores configurados (9/10 sanos)** y **132 modelos listos**.

## Control rápido
- `./skynet-ctl.sh {start|stop|restart|status|tor-rotate|logs}`

## Pendientes opcionales
- Revisar en MyLLM (`Provider Keys`) cuál es el 1 proveedor pendiente de los 10 para dejar 10/10 sanos.
- Pulsar `Refresh` en `Model Status` dentro de MyLLM.
- Subir `LLM_TIMEOUT_S` en `.env` si `mode: "guion"` vuelve a agotar el tiempo.
