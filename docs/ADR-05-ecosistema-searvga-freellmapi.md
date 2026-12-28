# ADR-05: Ecosistema unificado SEARVGA + FreeLLMAPI

- **Estado:** Aceptado (2026-12)
- **Contexto:** Operación conjunta de `searxng-nextgen-ubuntu` (SEARVGA) y `manteka-freellmapi-extended` (LLM Gateway) en T-800 (WSL2) con perfil opt-in de 4 GB para MX Linux.
- **Decisiones:**
  1. Red compartida `searxng-nextgen-ubuntu_default` para conectar `searvga_inspector` con `manteka-freellmapi-extended:3005`.
  2. Síntesis en `POST /analyze` enrutada por defecto al pipeline `search-and-synthesize` con fallback a `chat`.
  3. Seguridad endurecida: `SEARXNG_SECRET` fail-fast, validación SSRF con `ipaddress`, redirects manuales y `mem_limit`.
  4. Observabilidad unificada: `/metrics` en `searvga_inspector` expuesto vía Nginx (`127.0.0.1:8890/metrics`), scrapeado por Prometheus y visualizado en Grafana (`PBFA97CFB590B2093`).
  5. Perfil ligero `docker-compose.mx4gb.yml` + `scripts/deploy-mx4gb.sh` sin alterar el stack de T-800.
- **Consecuencias:** Trazabilidad extremo a extremo, CI automatizado en `tests/unit/test_inspector.py` y releases coordinadas.
