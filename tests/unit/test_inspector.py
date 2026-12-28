"""Tests unitarios del microservicio forense searvga_inspector.py.

Sin red real ni Tor: todas las respuestas HTTP se simulan con httpx.MockTransport.
Cubre SSRF (IPv4/IPv6/redirects), límite de tamaño (413), limpieza de etiquetas
de razonamiento y el contrato de POST /analyze con un LLM simulado.
"""

import asyncio
import importlib.util
import json
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient


INSPECTOR_PATH = Path(__file__).resolve().parents[2] / "searvga_inspector.py"
spec = importlib.util.spec_from_file_location("searvga_inspector", INSPECTOR_PATH)
inspector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inspector)


@pytest.fixture
def mock_async_client(monkeypatch):
    """Sustituye httpx.AsyncClient por un cliente con MockTransport (sin proxy)."""
    real_client = httpx.AsyncClient

    def install(handler):
        transport = httpx.MockTransport(handler)

        def factory(*args, **kwargs):
            kwargs.pop("proxy", None)
            return real_client(*args, transport=transport, **kwargs)

        monkeypatch.setattr(inspector.httpx, "AsyncClient", factory)
        return transport

    return install


# --------------------------------------------------------------------------- #
# SSRF: _is_blocked_url
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8081/x",
    "http://127.5.5.5/x",
    "http://10.1.2.3/x",
    "http://172.16.0.1/x",
    "http://172.20.0.6/x",
    "http://172.31.255.254/x",
    "http://192.168.1.1/x",
    "http://169.254.169.254/latest/meta-data/",
    "http://0.0.0.0/x",
    "http://224.0.0.1/x",
    "http://240.0.0.1/x",
    "http://100.64.0.1/x",
    "http://[::1]/x",
    "http://[fd00::1]/x",
    "http://[fe80::1]/x",
    "http://[ff02::1]/x",
    "http://[::]/x",
    "http://[::ffff:127.0.0.1]/x",
    "http://[::ffff:10.0.0.1]/x",
    "http://[2001:db8::1]/x",
    "http://localhost/x",
    "http://sub.localhost/x",
    "http://localhost.localdomain/x",
    "ftp://example.com/x",
    "file:///etc/passwd",
    "http:///sin-host",
    "no-es-una-url",
])
def test_blocked_urls_fail_closed(url):
    assert inspector._is_blocked_url(url) is True


@pytest.mark.parametrize("url", [
    "http://8.8.8.8/x",
    "http://1.1.1.1/x",
    "http://172.15.0.1/x",
    "http://172.32.0.1/x",
    "http://93.184.216.34/x",
    "https://example.org/x",
    "http://[2606:4700:4700::1111]/x",
    "http://[2001:4860:4860::8888]/x",
])
def test_public_urls_allowed(url):
    assert inspector._is_blocked_url(url) is False


# --------------------------------------------------------------------------- #
# SSRF: revalidación de cada redirección en descargar_con_tor
# --------------------------------------------------------------------------- #

def test_redirect_to_private_ipv4_is_blocked_before_following(mock_async_client):
    async def _run():
        seen = []

        def handler(request: httpx.Request):
            seen.append(str(request.url))
            if len(seen) == 1:
                return httpx.Response(302, headers={"Location": "http://127.0.0.1:8081/secret"})
            return httpx.Response(200, content=b"SECRETO LOCAL")

        mock_async_client(handler)
        with pytest.raises(HTTPException) as exc:
            await inspector.descargar_con_tor("https://example.org/file.bin", max_size=1024)

        assert exc.value.status_code == 400
        assert "URL bloqueada" in exc.value.detail
        assert len(seen) == 1, "No se debe solicitar la URL privada de redirección"
    return asyncio.run(_run())

@pytest.mark.parametrize("target", [
    "http://[::1]/secret",
    "http://169.254.169.254/latest/meta-data/",
    "http://172.20.0.6:3005/v1/models",
    "file:///etc/passwd",
])
def test_redirect_to_blocked_targets(mock_async_client, target):
    async def _run():
        seen = []

        def handler(request: httpx.Request):
            seen.append(str(request.url))
            return httpx.Response(301, headers={"Location": target})

        mock_async_client(handler)
        with pytest.raises(HTTPException) as exc:
            await inspector.descargar_con_tor("https://example.org/file.bin", max_size=1024)

        assert exc.value.status_code == 400
        assert len(seen) == 1

    return asyncio.run(_run())

def test_initial_blocked_url_makes_no_request(mock_async_client):
    async def _run():
        seen = []

        def handler(request: httpx.Request):
            seen.append(str(request.url))
            return httpx.Response(200, content=b"x")

        mock_async_client(handler)
        with pytest.raises(HTTPException) as exc:
            await inspector.descargar_con_tor("http://172.16.5.4/x", max_size=1024)

        assert exc.value.status_code == 400
        assert seen == []

    return asyncio.run(_run())

def test_relative_redirect_on_public_host_is_allowed(mock_async_client):
    async def _run():
        def handler(request: httpx.Request):
            if request.url.path == "/start":
                return httpx.Response(302, headers={"Location": "/final"})
            return httpx.Response(200, content=b"OK", headers={"content-type": "text/plain"})

        mock_async_client(handler)
        content, content_type = await inspector.descargar_con_tor(
            "https://example.org/start", max_size=1024
        )

        assert content == b"OK"
        assert content_type == "text/plain"

    return asyncio.run(_run())

def test_too_many_redirects_returns_502(mock_async_client):
    async def _run():
        def handler(request: httpx.Request):
            return httpx.Response(302, headers={"Location": f"/hop?n={request.url.params.get('n', '0')}"})

        mock_async_client(handler)
        with pytest.raises(HTTPException) as exc:
            await inspector.descargar_con_tor("https://example.org/hop", max_size=1024)

        assert exc.value.status_code == 502
        assert "Demasiadas redirecciones" in exc.value.detail

    return asyncio.run(_run())

# --------------------------------------------------------------------------- #
# Límite de tamaño (413)
# --------------------------------------------------------------------------- #

def test_content_length_over_limit_returns_413(mock_async_client):
    async def _run():
        def handler(request: httpx.Request):
            return httpx.Response(200, content=b"x" * 100, headers={"content-length": "9999"})

        mock_async_client(handler)
        with pytest.raises(HTTPException) as exc:
            await inspector.descargar_con_tor("https://example.org/big.bin", max_size=64)

        assert exc.value.status_code == 413
        assert "Content-Length" in exc.value.detail

    return asyncio.run(_run())

def test_streamed_body_over_limit_returns_413(mock_async_client):
    async def _run():
        def handler(request: httpx.Request):
            return httpx.Response(200, content=b"x" * 200)

        mock_async_client(handler)
        with pytest.raises(HTTPException) as exc:
            await inspector.descargar_con_tor("https://example.org/big.bin", max_size=64)

        assert exc.value.status_code == 413

    return asyncio.run(_run())

def test_exact_limit_is_accepted(mock_async_client):
    async def _run():
        def handler(request: httpx.Request):
            return httpx.Response(200, content=b"x" * 64)

        mock_async_client(handler)
        content, _ = await inspector.descargar_con_tor("https://example.org/ok.bin", max_size=64)
        assert content == b"x" * 64

    return asyncio.run(_run())

def test_inspect_endpoint_blocks_private_url_without_network(mock_async_client):
    seen = []

    def handler(request: httpx.Request):
        seen.append(str(request.url))
        return httpx.Response(200, content=b"x")

    mock_async_client(handler)
    response = TestClient(inspector.app, raise_server_exceptions=False).get(
        "/inspect", params={"url": "http://127.0.0.1:1/x"}
    )
    assert response.status_code == 400
    assert "URL bloqueada" in response.json()["detail"]
    assert seen == []


# --------------------------------------------------------------------------- #
# Limpieza de etiquetas de razonamiento
# --------------------------------------------------------------------------- #

def test_parse_llm_response_strips_think_and_parses_json():
    raw = '<think>razonamiento interno</think>\n```json\n{"text": "Resumen", "next_queries": ["Q1", "Q2"]}\n```'
    text, next_queries = inspector._parse_llm_response(raw)
    assert text == "Resumen"
    assert next_queries == ["Q1", "Q2"]


@pytest.mark.parametrize("tag", ["think", "thinking", "reasoning"])
def test_parse_llm_response_strips_reasoning_variants(tag):
    raw = f'<{tag}>secreto</{tag}> Texto visible'
    text, next_queries = inspector._parse_llm_response(raw)
    assert text == "Texto visible"
    assert next_queries == []


def test_parse_llm_response_discards_unclosed_reasoning_tail():
    raw = '{"text": "Valido", "next_queries": ["Q1"]}<reasoning>sin cerrar'
    text, next_queries = inspector._parse_llm_response(raw)
    assert text == "Valido"
    assert next_queries == ["Q1"]


def test_parse_llm_response_plain_text():
    text, next_queries = inspector._parse_llm_response("Texto plano sin JSON")
    assert text == "Texto plano sin JSON"
    assert next_queries == []


# --------------------------------------------------------------------------- #
# Contrato POST /analyze con LLM simulado
# --------------------------------------------------------------------------- #

@pytest.fixture
def analyze_env(monkeypatch, mock_async_client):
    monkeypatch.setattr(inspector, "LLM_BASE_URL", "http://llm.local/v1")
    monkeypatch.setattr(inspector, "LLM_MODEL", "auto")
    monkeypatch.setattr(inspector, "LLM_TIMEOUT_S", 5.0)
    monkeypatch.setattr(inspector, "LLM_API_KEY", "clave-de-prueba-no-filtrar")
    return TestClient(inspector.app, raise_server_exceptions=False)


def test_analyze_success_contract_and_reasoning_stripping(analyze_env, mock_async_client):
    calls = []

    def handler(request: httpx.Request):
        calls.append((request.method, str(request.url)))
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "modelo-simulado"}]})
        if request.url.path == "/v1/chat/completions":
            body = json.loads(request.content)
            assert body["model"] == "modelo-simulado"
            assert body["messages"][0]["role"] == "system"
            assert "privacidad" in body["messages"][1]["content"]
            assert request.headers.get("authorization") == "Bearer clave-de-prueba-no-filtrar"
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '<think>no mostrar</think>{"text": "Briefing de privacidad", "next_queries": ["Q1", "Q2", "Q3"]}'
            }}]})
        return httpx.Response(404)

    mock_async_client(handler)
    response = analyze_env.post("/analyze", json={"mode": "briefing", "query": "privacidad"})

    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["mode"] == "briefing"
    assert data["text"] == "Briefing de privacidad"
    assert data["next_queries"] == ["Q1", "Q2", "Q3"]
    assert data["model"] == "modelo-simulado"
    assert "timestamp" in data
    assert "no mostrar" not in json.dumps(data)
    assert [m for m, _ in calls] == ["GET", "POST"]


@pytest.mark.parametrize("payload", [
    {"mode": "invalido", "query": "privacidad"},
    {"mode": "briefing", "query": "   "},
    {"mode": "briefing"},
])
def test_analyze_validation_errors_do_not_call_llm(analyze_env, mock_async_client, payload):
    seen = []

    def handler(request: httpx.Request):
        seen.append(str(request.url))
        return httpx.Response(200, json={})

    mock_async_client(handler)
    response = analyze_env.post("/analyze", json=payload)
    assert response.status_code == 400
    assert response.json()["ok"] is False
    assert seen == []


def test_analyze_llm_error_redacts_api_key(analyze_env, mock_async_client):
    def handler(request: httpx.Request):
        return httpx.Response(401, text="Invalid token clave-de-prueba-no-filtrar")

    mock_async_client(handler)
    response = analyze_env.post("/analyze", json={"mode": "guion", "query": "privacidad"})

    assert response.status_code == 502
    data = response.json()
    assert data["ok"] is False
    assert data["mode"] == "guion"
    assert "clave-de-prueba-no-filtrar" not in json.dumps(data)


def test_safe_error_redacts_api_key(monkeypatch):
    monkeypatch.setattr(inspector, "LLM_API_KEY", "clave-de-prueba-no-filtrar")
    detail = inspector._safe_error(RuntimeError("fallo con clave-de-prueba-no-filtrar en la URL"))
    assert "clave-de-prueba-no-filtrar" not in detail
    assert "***" in detail


def test_analyze_reasoning_only_returns_503(analyze_env, mock_async_client):
    def handler(request: httpx.Request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "modelo-simulado"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "<think>sin respuesta</think>"}}]})

    mock_async_client(handler)
    response = analyze_env.post("/analyze", json={"mode": "angulos", "query": "privacidad"})
    assert response.status_code == 503
    assert response.json()["ok"] is False


# --------------------------------------------------------------------------- #
# Contrato POST /analyze en modo pipeline (search-and-synthesize)
# --------------------------------------------------------------------------- #

@pytest.fixture
def analyze_pipeline_env(analyze_env, monkeypatch):
    monkeypatch.setattr(inspector, "LLM_PIPELINE_MODE", "pipeline")
    monkeypatch.setattr(inspector, "LLM_PIPELINE_ID", "search-and-synthesize")
    monkeypatch.setattr(inspector, "LLM_PIPELINE_FALLBACK", False)
    return analyze_env


@pytest.mark.parametrize("base_url,expected", [
    ("http://llm.local/v1", "http://llm.local/v1/pipelines/run"),
    ("http://llm.local", "http://llm.local/v1/pipelines/run"),
    ("http://llm.local/v1/", "http://llm.local/v1/pipelines/run"),
    ("http://llm.local/v1/pipelines/run", "http://llm.local/v1/pipelines/run"),
])
def test_pipeline_url_avoids_duplicate_v1(monkeypatch, base_url, expected):
    monkeypatch.setattr(inspector, "LLM_BASE_URL", base_url)
    assert inspector._pipeline_url() == expected


def test_analyze_pipeline_success_strips_think_and_uses_auth(analyze_pipeline_env, mock_async_client):
    calls = []

    def handler(request: httpx.Request):
        calls.append((request.method, str(request.url)))
        assert request.url.path == "/v1/pipelines/run"
        assert request.headers.get("authorization") == "Bearer clave-de-prueba-no-filtrar"
        body = json.loads(request.content)
        assert body["pipelineId"] == "search-and-synthesize"
        assert body["input"]["query"] == "privacidad"
        assert body["input"]["mode"] == "briefing"
        assert body["continueOnError"] is True
        return httpx.Response(200, json={
            "pipelineId": "search-and-synthesize",
            "status": "ok",
            "results": [
                {"step": "search", "status": "ok"},
                {"step": "llm", "status": "ok", "model": "modelo-pipeline"},
            ],
            "finalOutput": {
                "query": "privacidad",
                "searchResults": {"text": "Fuentes sobre privacidad"},
                "answer": {"choices": [{"message": {"content":
                    '<think>no mostrar</think>{"text": "Briefing pipeline", "next_queries": ["Q1", "Q2"]}'
                }}]},
            },
        })

    mock_async_client(handler)
    response = analyze_pipeline_env.post("/analyze", json={"mode": "briefing", "query": "privacidad"})

    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["mode"] == "briefing"
    assert data["text"] == "Briefing pipeline"
    assert data["next_queries"] == ["Q1", "Q2"]
    assert data["model"] == "modelo-pipeline"
    assert "timestamp" in data
    assert "no mostrar" not in json.dumps(data)
    assert [m for m, _ in calls] == ["POST"]


def test_analyze_pipeline_partial_error_with_valid_answer(analyze_pipeline_env, mock_async_client):
    def handler(request: httpx.Request):
        return httpx.Response(200, json={
            "pipelineId": "search-and-synthesize",
            "status": "partial_error",
            "results": [
                {"step": "search", "status": "error", "error": "SearXNG timeout"},
                {"step": "llm", "status": "ok", "model": "modelo-rescate"},
            ],
            "finalOutput": {
                "query": "privacidad",
                "searchResults": None,
                "answer": {"text": "Sintesis parcial disponible"},
            },
        })

    mock_async_client(handler)
    response = analyze_pipeline_env.post("/analyze", json={"mode": "angulos", "query": "privacidad"})
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["text"] == "Sintesis parcial disponible"
    assert data["next_queries"] == []
    assert data["model"] == "modelo-rescate"


def test_analyze_pipeline_timeout_returns_502_without_fallback(analyze_pipeline_env, mock_async_client):
    def handler(request: httpx.Request):
        raise httpx.ReadTimeout("timeout clave-de-prueba-no-filtrar")

    mock_async_client(handler)
    response = analyze_pipeline_env.post("/analyze", json={"mode": "briefing", "query": "privacidad"})
    assert response.status_code == 502
    data = response.json()
    assert data["ok"] is False
    assert data["error"] == "El motor LLM local no respondio a tiempo"
    assert "clave-de-prueba-no-filtrar" not in json.dumps(data)


def test_analyze_pipeline_error_redacts_api_key(analyze_pipeline_env, mock_async_client):
    def handler(request: httpx.Request):
        return httpx.Response(401, text="Invalid token clave-de-prueba-no-filtrar")

    mock_async_client(handler)
    response = analyze_pipeline_env.post("/analyze", json={"mode": "guion", "query": "privacidad"})
    assert response.status_code == 502
    data = response.json()
    assert data["ok"] is False
    assert data["mode"] == "guion"
    assert "clave-de-prueba-no-filtrar" not in json.dumps(data)
    assert "401" in data["detalle"]


def test_analyze_pipeline_falls_back_to_chat_when_enabled(analyze_env, mock_async_client, monkeypatch):
    monkeypatch.setattr(inspector, "LLM_PIPELINE_MODE", "pipeline")
    monkeypatch.setattr(inspector, "LLM_PIPELINE_FALLBACK", True)
    seen = []

    def handler(request: httpx.Request):
        seen.append(request.url.path)
        if request.url.path == "/v1/pipelines/run":
            return httpx.Response(503, text="pipeline no disponible")
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "modelo-chat"}]})
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '{"text": "Respuesta fallback", "next_queries": ["Q1"]}'
            }}]})
        return httpx.Response(404)

    mock_async_client(handler)
    response = analyze_env.post("/analyze", json={"mode": "briefing", "query": "privacidad"})
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["text"] == "Respuesta fallback"
    assert data["model"] == "modelo-chat"
    assert seen == ["/v1/pipelines/run", "/v1/models", "/v1/chat/completions"]


def test_analyze_pipeline_double_failure_redacts_api_key(analyze_env, mock_async_client, monkeypatch):
    monkeypatch.setattr(inspector, "LLM_PIPELINE_MODE", "pipeline")
    monkeypatch.setattr(inspector, "LLM_PIPELINE_FALLBACK", True)

    def handler(request: httpx.Request):
        return httpx.Response(401, text="Invalid token clave-de-prueba-no-filtrar")

    mock_async_client(handler)
    response = analyze_env.post("/analyze", json={"mode": "briefing", "query": "privacidad"})
    assert response.status_code == 502
    data = response.json()
    assert data["ok"] is False
    assert "clave-de-prueba-no-filtrar" not in json.dumps(data)
    assert data.get("pipeline_detalle")
    assert "clave-de-prueba-no-filtrar" not in data["pipeline_detalle"]
