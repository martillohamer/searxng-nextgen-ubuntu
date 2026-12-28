"""
searvga_inspector - Microservicio Forense en RAM
FastAPI ultracompacto para inspección de metadatos de archivos/URLs
100% en tmpfs, sin escritura en disco, límite 256M memoria
Usa: pypdf, Pillow, exifread
Todo el tráfico through searvga_tor (socks5h://)
"""

import os
import socket
import ipaddress
import io
import json
import re
import hashlib
import asyncio
import time
from datetime import datetime, timezone
from typing import Optional, Dict, Any
from urllib.parse import urlparse

import httpx
import exifread
from PIL import Image
from pypdf import PdfReader
from fastapi import FastAPI, Query, HTTPException, Body
from fastapi.responses import JSONResponse, PlainTextResponse

# Configuración de memoria y límites
MAX_FILE_SIZE_MB = int(os.getenv("MAX_FILE_SIZE_MB", "8"))
MAX_FILE_SIZE = MAX_FILE_SIZE_MB * 1024 * 1024  # Límite seguro en RAM para 256 MiB
MAX_MEMORY_MB = 256
TOR_PROXY = os.getenv("TOR_PROXY", "socks5h://searvga_tor:9150")  # a través de searvga_tor

# Motor LLM local compatible con OpenAI (host, sin pasar por Tor ni por disco)
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://manteka-freellmapi-extended:3005/v1").rstrip("/")
LLM_MODEL = os.getenv("LLM_MODEL", "auto")
try:
    LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "35"))
except (TypeError, ValueError):
    LLM_TIMEOUT_S = 35.0
# Secreto del proveedor local: solo en memoria, nunca se loguea ni se devuelve
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()

# Modo de la Célula: "chat" (compatibilidad) o "pipeline" (POST /v1/pipelines/run)
LLM_PIPELINE_MODE = os.getenv("LLM_PIPELINE_MODE", "chat").strip().lower()
if LLM_PIPELINE_MODE not in ("chat", "pipeline"):
    LLM_PIPELINE_MODE = "chat"
LLM_PIPELINE_ID = os.getenv("LLM_PIPELINE_ID", "search-and-synthesize").strip() or "search-and-synthesize"
LLM_PIPELINE_FALLBACK = os.getenv("LLM_PIPELINE_FALLBACK", "1").strip().lower() not in ("0", "false", "no", "off")

ANALYZE_MODES = ("briefing", "guion", "angulos")

# --- Métricas Prometheus en memoria (texto plano, sin dependencias externas) ---
INSPECT_TOTAL = {"ok": 0, "ssrf_blocked": 0, "too_large": 0, "error": 0}
ANALYZE_TOTAL = {
    "pipeline": {"ok": 0, "partial_error": 0, "error": 0},
    "chat": {"ok": 0, "partial_error": 0, "error": 0},
}
LATENCIAS_LLM: list[float] = []
INSPECTOR_UP = 1


def _metrics_body() -> str:
    """Cuerpo Prometheus formato text/plain; version=0.0.4."""
    parts: list[str] = []
    for s, v in INSPECT_TOTAL.items():
        parts.append(f'searvga_inspect_total{{status="{s}"}} {v}')
    for md in ("pipeline", "chat"):
        for st, v in ANALYZE_TOTAL[md].items():
            parts.append(f'searvga_analyze_total{{mode="{md}",status="{st}"}} {v}')
    if LATENCIAS_LLM:
        n = len(LATENCIAS_LLM)
        s = sum(LATENCIAS_LLM)
        parts.append(f'searvga_llm_latency_seconds_count {n}')
        parts.append(f'searvga_llm_latency_seconds_sum {s}')
        parts.append(f'searvga_llm_latency_seconds_mean {s / n}')
    parts.append(f'searvga_inspector_up {INSPECTOR_UP}')
    return "\n".join(parts) + "\n"


ANALYZE_SYSTEM_PROMPTS = {
    "briefing": (
        "Eres un analista tactico de SEARVGA. Redacta en espanol un briefing operativo "
        "conciso con hallazgos, riesgos y siguiente paso. Responde unicamente con un objeto JSON "
        "con las claves 'text' (string) y 'next_queries' (array de hasta 3 consultas utiles)."
    ),
    "guion": (
        "Eres un guionista de contenidos verticales 9:16. Convierte la informacion en un guion "
        "tactico por escenas con plano, voz en off y duracion aproximada. Responde unicamente con "
        "un objeto JSON con las claves 'text' (string) y 'next_queries' (array de hasta 3 consultas)."
    ),
    "angulos": (
        "Eres un analista de investigacion. Propone angulos de profundizacion, contradicciones "
        "y preguntas abiertas a partir de la evidencia. Responde unicamente con un objeto JSON con "
        "las claves 'text' (string) y 'next_queries' (array de hasta 3 consultas)."
    ),
}

# Validación SSRF de URLs destino (y de cada redirección)
_BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain"}
_MAX_REDIRECTS = 5
# Rangos no globales que ipaddress no marca como private/reserved en todas las versiones
_EXTRA_BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "100.64.0.0/10",      # CGNAT (RFC 6598)
        "192.0.0.0/24",       # IETF protocol assignments
        "192.0.2.0/24",       # TEST-NET-1
        "198.18.0.0/15",      # benchmarking
        "198.51.100.0/24",    # TEST-NET-2
        "203.0.113.0/24",     # TEST-NET-3
        "2001:db8::/32",      # documentación IPv6
    )
)


def _is_blocked_ip(addr) -> bool:
    """Bloquea rangos privados/no enrutables según ipaddress (IPv4 e IPv6)."""
    return any((
        addr.is_private,
        addr.is_loopback,
        addr.is_link_local,
        addr.is_multicast,
        addr.is_reserved,
        addr.is_unspecified,
        any(addr in net for net in _EXTRA_BLOCKED_NETWORKS),
    ))


def _is_blocked_url(url: str) -> bool:
    """Devuelve True si la URL no es http(s) o apunta a IP/nombre no público.

    Fail-closed: cualquier error de parseo se considera bloqueado. Los nombres
    de dominio no se resuelven en el host (Tor resuelve con socks5h).
    """
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return True
        host = parsed.hostname.strip("[]").lower()
        if host in _BLOCKED_HOSTNAMES or host.endswith(".localhost"):
            return True
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            return False
        candidates = [addr]
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            candidates.append(addr.ipv4_mapped)
        return any(_is_blocked_ip(candidate) for candidate in candidates)
    except Exception:
        return True


# Creación de la app FastAPI
import html
import re


def _extract_html_meta(raw_bytes: bytes) -> Dict[str, Any]:
    """Extrae título y meta descripción básicos de un HTML en memoria."""
    text = raw_bytes[:262144].decode("utf-8", errors="replace")
    title_match = re.search(r"<title[^>]*>(.*?)</title>", text, flags=re.IGNORECASE | re.DOTALL)
    title = html.unescape(re.sub(r"\s+", " ", title_match.group(1))).strip() if title_match else None

    desc = None
    for m in re.finditer(r"<meta\b([^>]*)>", text, flags=re.IGNORECASE):
        attrs = m.group(1)
        if re.search(r"""\bname\s*=\s*["']?description["']?""", attrs, flags=re.IGNORECASE):
            cm = re.search(r"""\bcontent\s*=\s*(?:"([^"]*)"|'([^']*)')""", attrs, flags=re.IGNORECASE)
            if cm:
                val = cm.group(1) if cm.group(1) is not None else cm.group(2)
                desc = html.unescape(re.sub(r"\s+", " ", val)).strip()
                break

    return {
        "titulo": title or None,
        "meta_descripcion": desc or None,
    }


def _detectar_tipo_contenido(url: str, content_type: str, content: bytes) -> str:
    """Detecta tipo de archivo usando Content-Type, firma de bytes y URL."""
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    head = content[:32]
    lower_url = url.lower().split("?", 1)[0]

    if head.startswith(b"%PDF-") or ct == "application/pdf" or lower_url.endswith(".pdf"):
        return "pdf"

    is_img_bytes = (
        head.startswith(b"\xff\xd8\xff")
        or head.startswith(b"\x89PNG\r\n\x1a\n")
        or head.startswith((b"GIF87a", b"GIF89a"))
        or (head.startswith(b"RIFF") and content[8:12] == b"WEBP")
    )
    if ct.startswith("image/") or is_img_bytes or any(
        lower_url.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".tiff", ".bmp")
    ):
        return "imagen"

    sample_low = content[:4096].decode("utf-8", errors="ignore").lstrip().lower()
    if ct == "text/html" or sample_low.startswith(("<!doctype html", "<html", "<head", "<body")) or "<title" in sample_low[:512]:
        return "html"

    if ct.startswith("text/") or lower_url.endswith((".txt", ".md", ".csv", ".json", ".xml", ".log")):
        return "texto"

    if content and b"\x00" not in content[:4096]:
        sample_txt = content[:2048].decode("utf-8", errors="ignore")
        printable = sum(1 for ch in sample_txt if ch.isprintable() or ch in "\r\n\t")
        if sample_txt and (printable / len(sample_txt)) > 0.95:
            return "texto"

    return "binario"


app = FastAPI(
    title="searvga_inspector",
    description="Microservicio forense de inspección de metadatos en sandbox RAM",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc"
)


@app.get("/metrics")
async def metrics_endpoint():
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(_metrics_body(), media_type="text/plain; version=0.0.4; charset=utf-8")


async def descargar_con_tor(url: str, max_size: int = MAX_FILE_SIZE) -> tuple[bytes, str]:
    """
    Descarga un archivo exclusivamente a través de la red Tor, leyendo en streaming
    para no cargar todo en memoria y abortando si se supera max_size.
    Usa socks5h:// a través de searvga_tor. Cada salto de redirección se valida
    contra SSRF antes de solicitarlo (sin follow_redirects a ciegas).
    Lanza excepciones HTTP si excede el tamaño o hay error de red.
    """
    current_url = url
    limits = httpx.Limits(max_connections=5, max_keepalive_connections=2)
    timeout = httpx.Timeout(connect=10.0, read=15.0, write=15.0, pool=15.0)

    try:
        async with httpx.AsyncClient(
            proxy=TOR_PROXY,
            timeout=timeout,
            limits=limits,
            follow_redirects=False,
        ) as client:
            for _ in range(_MAX_REDIRECTS + 1):
                if _is_blocked_url(current_url):
                    INSPECT_TOTAL["ssrf_blocked"] += 1
                    raise HTTPException(
                        status_code=400,
                        detail="URL bloqueada: no se permite acceder a direcciones privadas o loopback a través de Tor"
                    )

                async with client.stream("GET", current_url) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            raise HTTPException(status_code=502, detail="Redirección sin cabecera Location vía Tor")
                        current_url = str(response.url.join(location))
                        continue

                    response.raise_for_status()

                    cl_header = response.headers.get("content-length")
                    if cl_header and cl_header.isdigit() and int(cl_header) > max_size:
                        INSPECT_TOTAL["too_large"] += 1
                        raise HTTPException(
                            status_code=413,
                            detail=f"Archivo demasiado grande según Content-Length: {int(cl_header)} bytes (máx: {max_size})"
                        )

                    # Descarga en streaming con corte inmediato al superar max_size
                    content = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        if len(content) + len(chunk) > max_size:
                            INSPECT_TOTAL["too_large"] += 1
                            raise HTTPException(
                                status_code=413,
                                detail=f"Archivo demasiado grande: supera el límite de {max_size} bytes"
                            )
                        content.extend(chunk)

                    ct = response.headers.get("content-type", "")
                    return bytes(content), ct

            raise HTTPException(status_code=502, detail="Demasiadas redirecciones a través de Tor")
    except HTTPException:
        # Volver a lanzar HTTPException (incluye 400 SSRF y 413 por tamaño)
        raise
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        if code in (401, 403, 404, 429):
            raise HTTPException(
                status_code=code,
                detail=f"Respuesta HTTP {code} del servidor remoto a través de Tor (si es 403/429, prueba ./rotar-ip-tor.sh)"
            )
        INSPECT_TOTAL["error"] += 1
        raise HTTPException(status_code=502, detail=f"Error HTTP {code} del origen vía Tor: {str(e)}")
    except httpx.HTTPError as e:
        INSPECT_TOTAL["error"] += 1
        raise HTTPException(status_code=502, detail=f"Error de red/conexión Tor: {str(e)}")
    except Exception as e:
        INSPECT_TOTAL["error"] += 1
        raise HTTPException(status_code=500, detail=f"Error inesperado: {str(e)}")


def extraer_metadata_pdf(content: bytes) -> Dict[str, Any]:
    """Extrae metadatos de un archivo PDF en memoria."""
    metadata = {
        "tipo": "pdf",
        "sha256": hashlib.sha256(content).hexdigest(),
        "autor": None,
        "creador": None,
        "software": None,
        "fecha_creacion": None,
        "fecha_modificacion": None,
        "gps": None,
        "metadatos_adicionales": {}
    }
    
    try:
        reader = PdfReader(io.BytesIO(content))
        
        if reader.metadata:
            meta = reader.metadata
            metadata["autor"] = meta.get("/Author")
            metadata["creador"] = meta.get("/Creator")
            
            # Fecha de creación
            if "/CreationDate" in meta:
                date_str = str(meta["/CreationDate"])
                metadata["fecha_creacion"] = parse_pdf_date(date_str)
            
            if "/ModDate" in meta:
                date_str = str(meta["/ModDate"])
                metadata["fecha_modificacion"] = parse_pdf_date(date_str)
        
        # Extraer información del objeto XMP si está disponible
        # (información adicional del PDF)
        
    except Exception as e:
        metadata["error"] = f"Error extrayendo PDF: {str(e)}"
    
    return metadata


def parse_pdf_date(date_str: str) -> Optional[str]:
    """Parsea una fecha del formato PDF a string legible."""
    if not date_str:
        return None
    try:
        # Formatos comunes: D:20231015120000+02'00' o D:20231015120000Z
        date_str = date_str.strip()
        if date_str.startswith("D:"):
            date_str = date_str[2:]
        # Extract basic date parts
        if len(date_str) >= 15:
            year = date_str[:4]
            month = date_str[4:6]
            day = date_str[6:8]
            hour = date_str[8:10]
            minute = date_str[10:12]
            second = date_str[12:14]
            return f"{year}-{month}-{day}T{hour}:{minute}:{second}Z"
    except:
        pass
    return None


def extraer_metadata_imagen(content: bytes, filename: Optional[str] = None) -> Dict[str, Any]:
    """Extrae metadatos EXIF de una imagen en memoria."""
    metadata = {
        "tipo": "imagen",
        "sha256": hashlib.sha256(content).hexdigest(),
        "formato": None,
        "autor": None,
        "software": None,
        "fecha": None,
        "gps": None,
        "dimensiones": None
    }
    
    try:
        # Determinar formato
        img = Image.open(io.BytesIO(content))
        metadata["formato"] = img.format
        metadata["dimensiones"] = f"{img.width}x{img.height}"
        
        # EXIF data
        exif_data = img._getexif()
        if exif_data:
            for tag_id, value in exif_data.items():
                tag_name = exif_description.get(tag_id, str(tag_id))
                
                if tag_name == "Artist" or tag_name == "Author":
                    metadata["autor"] = str(value)
                elif tag_name == "Software":
                    metadata["software"] = str(value)
                elif tag_name == "DateTimeOriginal":
                    metadata["fecha"] = str(value)
                elif tag_name == "GPSInfo":
                    gps = extract_gps(value)
                    if gps:
                        metadata["gps"] = gps
        
        # Si no hay filename, intentar obtener del content-type o nombre
        if filename:
            metadata["filename"] = filename
            
    except Exception as e:
        metadata["error"] = f"Error extrayendo imagen: {str(e)}"
    
    return metadata


def extract_gps(gps_info: dict) -> Optional[Dict[str, float]]:
    """Extrae coordenadas GPS de la información EXIF."""
    try:
        gps_lat = gps_info.get(2)  # Latitud
        gps_lon = gps_info.get(4)  # Longitud
        
        if gps_lat and gps_lon:
            # Convertir a formato decimal
            lat = convert_to_degrees(gps_lat)
            lon = convert_to_degrees(gps_lon)
            
            # Determinar hemisferio
            lat_ref = gps_info.get(1)  # 'N' o 'S'
            lon_ref = gps_info.get(3)  # 'E' o 'W'
            
            if lat_ref and lat_ref in ('S',):
                lat = -lat
            if lon_ref and lon_ref in ('W',):
                lon = -lon
            
            return {"latitud": round(lat, 6), "longitud": round(lon, 6)}
    except:
        pass
    return None


def convert_to_degrees(value) -> float:
    """Convierte valores EXIF a grados decimales."""
    try:
        if isinstance(value, tuple):
            d, m, s = value
            if isinstance(d, tuple):
                d = d[0] / d[1] if d[1] else 0
            if isinstance(m, tuple):
                m = m[0] / m[1] if m[1] else 0
            if isinstance(s, tuple):
                s = s[0] / s[1] if s[1] else 0
            return float(d) + float(m) / 60.0 + float(s) / 3600.0
        return float(value)
    except:
        return 0.0


# Diccionario de descripción de etiquetas EXIF
exif_description = {
    256: "ImageWidth",
    257: "ImageLength",
    258: "BitsPerSample",
    259: "Compression",
    262: "XResolution",
    263: "YResolution",
    264: "ResolutionUnit",
    270: "Software",
    271: "DateTime",
    272: "Artist",
    273: "Copyright",
    306: "DateTimeOriginal",
    315: "City",
    334: "Country",
    336: "StateOrProvince",
    340: "GPSInfo",
    368: "ImageDescription",
    400: "MakerNote",
    401: "UserComment",
    405: "FlashpixVersion",
    406: "ColorSpace",
    407: "PixelXDimension",
    408: "PixelYDimension",
    409: "RelatedImageFileFormat",
    410: "RelatedImageWidth",
    411: "RelatedImageHeight",
    412: "RelatedImageHeight",
    700: "XMP",
}


@app.get("/inspect")
async def inspect_url(url: str = Query(..., description="URL del archivo a inspeccionar")):
    """
    Endpoint que inspecciona un archivo URL a través de Tor y extrae metadatos.
    
    Parámetros:
    - url: URL del archivo a inspeccionar (descargado through Tor)
    
    Retorna:
    - JSON con metadatos extraídos en memoria
    - Hash SHA-256
    - Tipo de archivo
    """
    try:
        # Validar URL
        if not url or not isinstance(url, str):
            raise HTTPException(status_code=400, detail="URL inválida")
        
        if not (url.startswith("http://") or url.startswith("https://")):
            raise HTTPException(status_code=400, detail="URL debe comenzar con http:// o https://")
        
        # Descargar archivo through Tor
        content, content_type = await descargar_con_tor(url)

        # Calcular hash SHA-256
        sha256_hash = hashlib.sha256(content).hexdigest()
        tipo_detectado = _detectar_tipo_contenido(url, content_type, content)

        # Determinar tipo y extraer metadatos
        metadata = {
            "sha256": sha256_hash,
            "tamanio_bytes": len(content),
            "tipo_archivo": tipo_detectado,
            "content_type": content_type or None,
            "metadatos": {}
        }

        if tipo_detectado == "pdf":
            metadata["metadatos"] = extraer_metadata_pdf(content)
        elif tipo_detectado == "imagen":
            import posixpath
            filename = posixpath.basename(url.lower().split("?")[0])
            metadata["metadatos"] = extraer_metadata_imagen(content, filename=filename if filename else None)
        elif tipo_detectado == "html":
            html_meta = _extract_html_meta(content)
            metadata["metadatos"] = {
                "sha256": sha256_hash,
                "tamanio_bytes": len(content),
                "content_type": content_type or None,
                **html_meta,
            }
        elif tipo_detectado == "texto":
            decoded = content.decode("utf-8", errors="replace") if content else ""
            metadata["metadatos"] = {
                "sha256": sha256_hash,
                "tamanio_bytes": len(content),
                "content_type": content_type or None,
                "contenido_preview": decoded[:500],
                "lineas": decoded.count("\n") + 1 if content else 0,
            }
        else:
            metadata["metadatos"] = {
                "sha256": sha256_hash,
                "tamanio_bytes": len(content),
                "content_type": content_type or None,
                "nota": "Tipo no identificado específicamente, hash calculado correctamente",
            }

        # Asegurar que el hash siempre esté en el resultado principal
        if "sha256" not in metadata["metadatos"]:
            metadata["metadatos"]["sha256"] = sha256_hash
        
        INSPECT_TOTAL["ok"] += 1
        return JSONResponse(content=metadata)
        
    except HTTPException as he:
        raise he
    except Exception as e:
        INSPECT_TOTAL["error"] += 1
        raise HTTPException(status_code=500, detail=f"Error interno de inspección: {str(e)}")


def _compact(value, max_chars=300):
    """Recorta texto o serializa valores de forma segura para el prompt."""
    text = " ".join(str(value if value is not None else "").split())
    return text[:max_chars] + ("…" if len(text) > max_chars else "")


def _limit_obj(value, depth=0):
    """Copia acotada en RAM para no enviar payloads enormes al LLM local."""
    if isinstance(value, str):
        return _compact(value)
    if isinstance(value, list):
        return [_limit_obj(v, depth + 1) for v in value[:12]]
    if isinstance(value, dict):
        return {str(k)[:60]: _limit_obj(v, depth + 1) for k, v in list(value.items())[:40]}
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _compact(value)


def _build_analysis_context(query, results, inspect_data, dossier_entries):
    context = {"modo": "analisis", "consulta": _compact(query, 500)}
    if isinstance(results, list) and results:
        context["resultados"] = [_limit_obj(r, 1) for r in results[:12] if r]
    if isinstance(inspect_data, dict) and inspect_data:
        context["inspeccion_rayos_x"] = _limit_obj(inspect_data, 1)
    if isinstance(dossier_entries, list) and dossier_entries:
        context["dossier"] = [_limit_obj(e, 1) for e in dossier_entries[-20:]]
    return context


def _llm_headers():
    """Cabeceras opcionales de autenticación para el LLM compatible con OpenAI."""
    return {"Authorization": "Bearer " + LLM_API_KEY} if LLM_API_KEY else {}


def _safe_error(exc):
    """Detalle de error sin exponer jamás la clave, aunque aparezca en la excepción."""
    text = str(exc)
    if LLM_API_KEY:
        text = text.replace(LLM_API_KEY, "***")
    return _compact(text, 200)


async def _resolve_llm_model(client, headers):
    """Con LLM_MODEL=auto toma el primer modelo publicado por el servidor local."""
    if LLM_MODEL and LLM_MODEL.lower() != "auto":
        return LLM_MODEL
    try:
        response = await client.get(
            LLM_BASE_URL + "/models",
            headers=headers,
            timeout=min(5.0, LLM_TIMEOUT_S),
        )
        if response.status_code == 200:
            ids = [
                m.get("id") for m in response.json().get("data", [])
                if isinstance(m, dict) and m.get("id")
            ]
            if ids:
                return str(ids[0])
    except Exception:
        pass
    return "local-model"


def _parse_llm_response(content):
    """Acepta JSON con text/next_queries o texto plano; nunca muestra razonamiento."""
    text = str(content or "").strip()
    # Modelos de razonamiento anteponen <think>/<reasoning>: se descartan siempre.
    text = re.sub(r"<(think|thinking|reasoning)\b[^>]*>[\s\S]*?</\1>", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"<(think|thinking|reasoning)\b[^>]*>[\s\S]*$", "", text, flags=re.IGNORECASE).strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    next_queries = []
    if text:
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                raw_text = (
                    obj.get("text") or obj.get("content") or obj.get("analysis")
                    or obj.get("briefing") or ""
                )
                text = _compact(raw_text, 12000) if raw_text else ""
                raw_queries = obj.get("next_queries") or obj.get("suggestions") or []
                if isinstance(raw_queries, str):
                    raw_queries = [raw_queries]
                if isinstance(raw_queries, list):
                    next_queries = [
                        _compact(q, 160) for q in raw_queries
                        if isinstance(q, (str, int, float)) and str(q).strip()
                    ][:3]
        except (ValueError, TypeError):
            pass
    return text, next_queries


def _pipeline_url() -> str:
    """Construye la ruta de ejecución sin duplicar /v1 cuando LLM_BASE_URL ya lo incluye."""
    base = LLM_BASE_URL.rstrip("/")
    if base.endswith("/pipelines/run"):
        return base
    if base.endswith("/v1"):
        return base + "/pipelines/run"
    return base + "/v1/pipelines/run"


def _extract_llm_content(value):
    """Extrae texto de respuestas OpenAI-like o de salidas de pasos del pipeline."""
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return ""
    choices = value.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            return message["content"]
    for key in ("text", "content", "response", "answer"):
        nested = value.get(key)
        if isinstance(nested, str) and nested.strip():
            return nested
        if isinstance(nested, dict):
            found = _extract_llm_content(nested)
            if found.strip():
                return found
    return ""


def _pipeline_result_content(data):
    """Extrae (contenido, modelo) de la respuesta de POST /v1/pipelines/run."""
    if not isinstance(data, dict):
        return "", None
    final = data.get("finalOutput")
    content = ""
    if isinstance(final, dict):
        content = _extract_llm_content(final.get("answer"))
    model = None
    results = data.get("results")
    if isinstance(results, list):
        for step in results:
            if isinstance(step, dict) and step.get("step") == "llm":
                if not content:
                    content = _extract_llm_content(step.get("output"))
                if isinstance(step.get("model"), str) and step["model"] not in ("", "unknown"):
                    model = step["model"]
                break
    if not content and isinstance(final, dict):
        for key, val in final.items():
            if key in ("query", "searchResults"):
                continue
            content = _extract_llm_content(val)
            if content.strip():
                break
    return content, model


async def _chat_completion(client, headers, messages, timeout_s=None):
    """Llamada OpenAI-compatible clásica; devuelve (contenido, modelo)."""
    effective_timeout = timeout_s if timeout_s is not None else LLM_TIMEOUT_S
    model = await _resolve_llm_model(client, headers)
    response = await client.post(
        LLM_BASE_URL + "/chat/completions",
        headers=headers,
        json={
            "model": model,
            "messages": messages,
            "temperature": 0.3,
            "max_tokens": 1400,
        },
        timeout=effective_timeout,
    )
    response.raise_for_status()
    llm_data = response.json()
    try:
        content = llm_data.get("choices", [{}])[0].get("message", {}).get("content", "")
    except (AttributeError, IndexError, TypeError, KeyError):
        content = ""
    return content, model


async def _pipeline_completion(client, headers, query, mode, timeout_s):
    """Delega en el pipeline builtin search-and-synthesize del gateway local."""
    response = await client.post(
        _pipeline_url(),
        headers=headers,
        json={
            "pipelineId": LLM_PIPELINE_ID,
            "input": {
                "query": query,
                "mode": mode,
                "instrucciones": ANALYZE_SYSTEM_PROMPTS[mode],
            },
            "continueOnError": True,
        },
        timeout=timeout_s,
    )
    response.raise_for_status()
    content, step_model = _pipeline_result_content(response.json())
    default_model = LLM_MODEL if LLM_MODEL and LLM_MODEL.lower() != "auto" else LLM_PIPELINE_ID
    return content, step_model or default_model


@app.post("/analyze")
async def analyze(payload: Dict[str, Any] = Body(...)):
    """
    Célula de inteligencia local: delega en el gateway LLM (chat o pipeline).
    Solo trabaja en RAM; ningún dato ni respuesta se escribe en disco.
    """
    mode = payload.get("mode") if isinstance(payload, dict) else None
    query = payload.get("query") if isinstance(payload, dict) else None
    if mode not in ANALYZE_MODES:
        return JSONResponse(status_code=400, content={
            "ok": False, "error": "mode debe ser briefing, guion o angulos", "mode": mode
        })
    if not isinstance(query, str) or not query.strip():
        return JSONResponse(status_code=400, content={
            "ok": False, "error": "query es obligatoria y no puede estar vacia", "mode": mode
        })

    context = _build_analysis_context(
        query.strip(),
        payload.get("results"),
        payload.get("inspect_data"),
        payload.get("dossier_entries"),
    )
    messages = [
        {"role": "system", "content": ANALYZE_SYSTEM_PROMPTS[mode]},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
    ]
    headers = _llm_headers()
    started = time.monotonic()
    pipeline_timeout = min(LLM_TIMEOUT_S, 25.0) if LLM_PIPELINE_FALLBACK else LLM_TIMEOUT_S
    pipeline_detail = ""
    content = ""
    model = LLM_MODEL if LLM_MODEL and LLM_MODEL.lower() != "auto" else "local-model"
    try:
        timeout = httpx.Timeout(LLM_TIMEOUT_S, connect=min(5.0, LLM_TIMEOUT_S))
        async with httpx.AsyncClient(timeout=timeout) as client:
            if LLM_PIPELINE_MODE == "pipeline":
                try:
                    content, model = await _pipeline_completion(
                        client, headers, query.strip(), mode, pipeline_timeout
                    )
                except Exception as exc:
                    if not LLM_PIPELINE_FALLBACK:
                        raise
                    pipeline_detail = _safe_error(exc)
                if not content.strip() and LLM_PIPELINE_FALLBACK:
                    remaining = max(1.0, min(LLM_TIMEOUT_S, 50.0 - (time.monotonic() - started)))
                    content, model = await _chat_completion(client, headers, messages, remaining)
            else:
                content, model = await _chat_completion(client, headers, messages)
    except httpx.TimeoutException:
        return JSONResponse(status_code=502, content={
            "ok": False, "error": "El motor LLM local no respondio a tiempo", "mode": mode
        })
    except Exception as exc:
        error_body = {
            "ok": False,
            "error": "No se pudo contactar con el motor LLM local",
            "detalle": _safe_error(exc),
            "mode": mode,
        }
        if pipeline_detail:
            error_body["pipeline_detalle"] = pipeline_detail
        _m = "pipeline" if LLM_PIPELINE_MODE == "pipeline" else "chat"
        ANALYZE_TOTAL[_m]["partial_error" if isinstance(error_body, dict) and ("partialOutput" in error_body or "pipelineResults" in error_body) else "error"] += 1
        return JSONResponse(status_code=502, content=error_body)

    text, next_queries = _parse_llm_response(content)
    if not text:
        _m = "pipeline" if LLM_PIPELINE_MODE == "pipeline" else "chat"
        ANALYZE_TOTAL[_m]["error"] += 1
        return JSONResponse(status_code=503, content={
            "ok": False, "error": "El motor LLM local no devolvio contenido valido", "mode": mode
        })

    _m = "pipeline" if LLM_PIPELINE_MODE == "pipeline" else "chat"
    ANALYZE_TOTAL[_m]["ok"] += 1
    return JSONResponse(content={
        "ok": True,
        "mode": mode,
        "text": text,
        "next_queries": next_queries,
        "model": model,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


@app.get("/health")
async def health_check():
    """Endpoint de salud para validar que el servicio está running."""
    return JSONResponse(content={
        "status": "healthy",
        "service": "searvga_inspector",
        "memory_limit_mb": MAX_MEMORY_MB,
        "max_file_size_mb": MAX_FILE_SIZE / (1024 * 1024),
        "tor_proxy": TOR_PROXY,
        "timestamp": datetime.now(timezone.utc).isoformat()
    })


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8081)