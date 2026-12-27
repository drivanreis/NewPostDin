"""Ingestão resiliente de feeds RSS e extração de URLs com proteção anti-SSRF.

Portado de `apps/api/src/extract.ts` e `apps/api/src/kev.ts`:
- Valida protocolo (`http`/`https` apenas);
- Bloqueia hosts privados, loopback, link-local e metadados de nuvem antes e após cada redirect;
- Limita tamanho de resposta (2 MB) e timeout;
- Mantém cache em memória com TTL e fallback para o último resultado válido em caso de falha.
"""

from __future__ import annotations

import html
import ipaddress
import re
import socket
import time
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
import unicodedata
import hashlib

import feedparser
import httpx
from pydantic import BaseModel, Field

MAX_BYTES = 2 * 1024 * 1024  # 2 MB
DEFAULT_TIMEOUT_S = 12.0
FEED_TIMEOUT_S = 20.0
MAX_REDIRECTS = 5
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_BLOCKED_SUFFIXES = (".local", ".internal", ".corp", ".lan", ".intranet", ".home.arpa")
_TRACKING_QUERY_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "gbraid",
        "wbraid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "yclid",
        "msclkid",
        "mkt_tok",
        "oly_anon_id",
        "oly_enc_id",
        "_hsenc",
        "_hsmi",
        "hsctatracking",
        "ref",
        "ref_src",
        "ref_url",
        "source",
        "spm",
        "si",
    }
)
_CATEGORY_ALIASES: dict[str, str] = {
    "seginfo": "seginfo",
    "seg-info": "seginfo",
    "seguranca": "seginfo",
    "seguranca da informacao": "seginfo",
    "seguranca cibernetica": "seginfo",
    "defesa cibernetica": "seginfo",
    "ciberseguranca": "seginfo",
    "cybersecurity": "seginfo",
    "cyber security": "seginfo",
    "infosec": "seginfo",
    "tecnologia": "tecnologia",
    "technology": "tecnologia",
    "tech": "tecnologia",
}


def _strip_accents_lower(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    without_accents = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", without_accents).strip().lower()


def normalize_feed_category(category: str | None) -> str:
    """Padroniza categorias de feeds (unificando `seginfo` e `Cybersecurity`)."""
    raw = (category or "").strip()
    if not raw:
        return "geral"
    folded = _strip_accents_lower(raw)
    return _CATEGORY_ALIASES.get(folded, folded)


def _canonicalize_url(raw_url: str) -> str:
    """Normaliza URL: lowercase scheme/host, remove `www.`, barra final e tracking."""
    clean = (raw_url or "").strip()
    if not clean:
        return ""
    parsed = urlparse(clean)
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower().removeprefix("www.")
    if not scheme or not hostname:
        return clean.lower().rstrip("/")

    port = parsed.port
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    host_display = f"[{hostname}]" if ":" in hostname else hostname
    netloc = host_display if (port is None or default_port) else f"{host_display}:{port}"

    path = re.sub(r"/{2,}", "/", parsed.path or "").rstrip("/")

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_QUERY_PARAMS
    ]
    filtered_query.sort(key=lambda item: (item[0].lower(), item[1]))
    query = urlencode(filtered_query, doseq=True)

    return urlunparse((scheme, netloc, path, "", query, ""))


def normalize_feed_url(url: str) -> str:
    """Padroniza URLs de feeds RSS/Atom antes de salvar/validar."""
    return _canonicalize_url(url)


def normalize_article_url(url: str) -> str:
    """Retorna URL canônica de artigo (sem `utm_*`, tracking, `www.` ou barra final)."""
    return _canonicalize_url(url)


def normalize_article_title(title: str) -> str:
    """Normaliza título para deduplicação entre portais distintos."""
    folded = _strip_accents_lower(title or "")
    return re.sub(r"[^a-z0-9]+", " ", folded).strip()


def hash_normalized_title(title: str) -> str:
    """Gera hash SHA-256 do título normalizado (ou vazio se título sem conteúdo)."""
    normalized = normalize_article_title(title)
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class FetchError(Exception):
    """Erro controlado de busca/extração HTTP."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class FeedItem(BaseModel):
    """Item normalizado de um feed RSS/Atom."""

    title: str
    url: str
    summary: str = ""
    published_at: str = ""
    source: str = ""


class FeedResult(BaseModel):
    """Resultado de leitura de feed com estado de cache."""

    feed_url: str
    items: list[FeedItem] = Field(default_factory=list)
    desatualizado: bool = False


class ExtractedArticle(BaseModel):
    """Conteúdo limpo extraído de uma página HTML."""

    url: str
    final_url: str
    dominio: str
    titulo: str
    descricao: str
    texto: str


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or str(ip_obj) == "169.254.169.254"
    )


def is_blocked_host(hostname: str, resolve_dns: bool = True) -> bool:
    """Bloqueia localhost, domínios internos, metadados de nuvem e IPs não-públicos."""
    h = hostname.strip().rstrip(".").lower()
    if not h:
        return True
    if h == "localhost" or h == "169.254.169.254" or h.endswith(_BLOCKED_SUFFIXES):
        return True

    try:
        ip_obj = ipaddress.ip_address(h)
        return _is_blocked_ip(ip_obj)
    except ValueError:
        pass

    if not resolve_dns:
        return False

    try:
        infos = socket.getaddrinfo(h, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        # Se o DNS não resolver, deixa o cliente HTTP falhar com erro de rede (502)
        return False

    for info in infos:
        addr = info[4][0].split("%")[0]
        try:
            if _is_blocked_ip(ipaddress.ip_address(addr)):
                return True
        except ValueError:
            return True
    return False


def _validate_url(raw_url: str) -> str:
    parsed = urlparse(raw_url)
    if parsed.scheme not in ("http", "https"):
        raise FetchError(400, "Apenas URLs http/https são permitidas.")
    hostname = parsed.hostname
    if not hostname:
        raise FetchError(400, "URL inválida: hostname ausente.")
    if is_blocked_host(hostname):
        raise FetchError(403, "Host bloqueado (privado/interno/metadados).")
    return raw_url


def _safe_get_bytes(
    raw_url: str,
    accept: str,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_bytes: int = MAX_BYTES,
) -> tuple[str, str, bytes]:
    """Busca bytes via HTTP validando cada hop de redirect contra SSRF e limite de tamanho."""
    current_url = _validate_url(raw_url)
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    }

    with httpx.Client(timeout=timeout_s, follow_redirects=False, headers=headers) as client:
        for _ in range(MAX_REDIRECTS + 1):
            _validate_url(current_url)
            try:
                with client.stream("GET", current_url) as resp:
                    if resp.is_redirect:
                        location = resp.headers.get("location")
                        if not location:
                            raise FetchError(502, "Redirect sem cabeçalho Location.")
                        current_url = urljoin(current_url, location)
                        continue

                    if resp.status_code >= 400:
                        raise FetchError(502, f"Origem respondeu HTTP {resp.status_code}.")

                    content_length = resp.headers.get("content-length")
                    if content_length and content_length.isdigit() and int(content_length) > max_bytes:
                        raise FetchError(413, "Conteúdo muito grande (>2MB).")

                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise FetchError(413, "Conteúdo muito grande (>2MB).")
                        chunks.append(chunk)

                    content_type = resp.headers.get("content-type", "")
                    return str(resp.url), content_type, b"".join(chunks)
            except FetchError:
                raise
            except httpx.HTTPError as exc:
                raise FetchError(502, f"Falha ao buscar URL: {exc}") from exc

    raise FetchError(502, "Número máximo de redirecionamentos excedido.")


def _pick_meta(raw_html: str, pattern: str) -> str:
    match = re.search(pattern, raw_html, re.IGNORECASE)
    return html.unescape(match.group(1).strip()) if match else ""


def _html_to_text(raw_html: str) -> str:
    """Remove script/style/nav/header/footer e extrai texto limpo."""
    h = raw_html
    for tag in ("script", "style", "nav", "header", "footer"):
        h = re.sub(rf"<{tag}\b[\s\S]*?</{tag}>", " ", h, flags=re.IGNORECASE)
    h = re.sub(r"<!--[\s\S]*?-->", " ", h)
    h = re.sub(r"</(?:p|div|section|article|li|h[1-6]|br)>", "\n", h, flags=re.IGNORECASE)
    h = re.sub(r"<[^>]+>", " ", h)
    h = html.unescape(h)
    h = re.sub(r"[ \t]+", " ", h)
    h = re.sub(r"\n{2,}", "\n", h)
    return h.strip()


def extract_url(raw_url: str) -> ExtractedArticle:
    """Extrai título, descrição e texto limpo de uma URL pública com proteção anti-SSRF."""
    final_url, content_type, payload = _safe_get_bytes(
        raw_url,
        accept="text/html,application/xhtml+xml,text/plain",
        timeout_s=DEFAULT_TIMEOUT_S,
    )
    ct_lower = content_type.lower()
    if ct_lower and not any(t in ct_lower for t in ("text/html", "text/plain", "xml")):
        raise FetchError(415, f"Tipo de conteúdo não suportado: {content_type}.")

    decoded = payload.decode("utf-8", errors="replace")
    titulo = (
        _pick_meta(decoded, r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']')
        or _pick_meta(decoded, r"<title[^>]*>([\s\S]*?)</title>")
    )
    descricao = (
        _pick_meta(decoded, r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']')
        or _pick_meta(decoded, r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']')
    )
    texto = _html_to_text(decoded)[:20_000]

    parsed_final = urlparse(final_url)
    dominio = (parsed_final.hostname or "").removeprefix("www.")
    return ExtractedArticle(
        url=raw_url,
        final_url=final_url,
        dominio=dominio,
        titulo=titulo,
        descricao=descricao,
        texto=texto,
    )


_FEED_CACHE: dict[str, tuple[float, list[FeedItem]]] = {}


def fetch_feed_with_cache(
    feed_url: str,
    source_name: str = "",
    ttl_seconds: int = 3_600,
    limit: int = 10,
) -> FeedResult:
    """Lê um feed RSS/Atom com proteção SSRF, cache por TTL e fallback em caso de falha."""
    now = time.monotonic()
    cached = _FEED_CACHE.get(feed_url)
    if cached and (now - cached[0]) < ttl_seconds:
        return FeedResult(feed_url=feed_url, items=cached[1][:limit], desatualizado=False)

    try:
        _, _, raw_bytes = _safe_get_bytes(
            feed_url,
            accept="application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
            timeout_s=FEED_TIMEOUT_S,
        )
        parsed = feedparser.parse(raw_bytes)
        if getattr(parsed, "bozo", False) and not parsed.entries:
            raise FetchError(502, f"Feed inválido: {parsed.bozo_exception}")

        items: list[FeedItem] = []
        for entry in parsed.entries:
            link = (entry.get("link") or "").strip()
            title = (entry.get("title") or "").strip()
            if not link or not title:
                continue
            if urlparse(link).scheme.lower() not in ("http", "https"):
                continue
            summary = _html_to_text(entry.get("summary") or entry.get("description") or "")[:1_000]
            published = (entry.get("published") or entry.get("updated") or "").strip()
            items.append(
                FeedItem(
                    title=title,
                    url=link,
                    summary=summary,
                    published_at=published,
                    source=source_name or (parsed.feed.get("title") or ""),
                )
            )

        _FEED_CACHE[feed_url] = (now, items)
        return FeedResult(feed_url=feed_url, items=items[:limit], desatualizado=False)
    except Exception:
        if cached:
            return FeedResult(feed_url=feed_url, items=cached[1][:limit], desatualizado=True)
        raise
