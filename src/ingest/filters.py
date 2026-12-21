"""Motor compartilhado de filtros editoriais (Whitelist e Blacklist) em config/filters.yaml."""

from __future__ import annotations

import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

ROOT_DIR = Path(__file__).resolve().parents[2]
STATE_DIR = Path(os.getenv("NEWPOSTDIN_STATE_DIR") or ROOT_DIR)
FILTERS_PATH = STATE_DIR / "config" / "filters.yaml"

DEFAULT_WHITELIST: list[str] = [
    "seguranca da informacao",
    "seguranca cibernetica",
    "defesa cibernetica",
    "ciberseguranca",
    "cybersecurity",
    "cyber security",
    "infosec",
    "cyber defense",
    "blue team",
    "red team",
    "soc",
    "siem",
    "edr",
    "xdr",
    "zero trust",
    "iam",
    "mfa",
    "2fa",
    "firewall",
    "waf",
    "pentest",
    "threat",
    "ameaca",
    "incidente",
    "breach",
    "vazamento",
    "phishing",
    "engenharia social",
    "social engineering",
    "criptografia",
    "encryption",
    "tls",
    "ssl",
    "ssh",
    "cve",
    "exploit",
    "rce",
    "xss",
    "sqli",
    "ssrf",
    "csrf",
    "supply chain",
    "backdoor",
    "botnet",
    "ddos",
    "vulnerability",
    "vulnerabilities",
    "vulnerabilidade",
    "patch",
    "patching",
    "hotfix",
    "advisory",
    "malware",
    "ransomware",
    "trojan",
    "spyware",
    "rootkit",
    "wiper",
    "apt",
    "infraestrutura",
    "infrastructure",
    "network",
    "networking",
    "rede",
    "redes",
    "dns",
    "bgp",
    "vpn",
    "proxy",
    "servidor",
    "servidores",
    "server",
    "linux",
    "windows",
    "active directory",
    "docker",
    "kubernetes",
    "container",
    "devops",
    "devsecops",
    "cloud",
    "nuvem",
    "aws",
    "azure",
    "gcp",
    "backup",
    "privacidade",
    "privacy",
    "lgpd",
    "gdpr",
    "protecao de dados",
    "data protection",
    "engenharia de software",
    "software engineering",
    "api",
    "autenticacao",
    "authentication",
    "autorizacao",
    "authorization",
    "ci/cd",
    "open source",
]

DEFAULT_BLACKLIST: list[str] = []


class FilterConfig(BaseModel):
    """Configuração persistida de Whitelist e Blacklist."""

    whitelist: list[str] = Field(default_factory=list)
    blacklist: list[str] = Field(default_factory=list)


class FilterSimulationResult(BaseModel):
    """Resultado detalhado da avaliação de filtro para um artigo."""

    approved: bool
    reason: str
    matched_whitelist: list[str] = Field(default_factory=list)
    matched_blacklist: list[str] = Field(default_factory=list)


def _fold_text(text: str) -> str:
    """Normaliza texto para busca case-insensitive e sem acentos."""
    nfkd = unicodedata.normalize("NFKD", text)
    without_accents = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", without_accents).strip().lower()


def _clean_terms(terms: list[str] | None) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in terms or []:
        term = re.sub(r"\s+", " ", str(raw)).strip()
        if not term:
            continue
        key = _fold_text(term)
        if key and key not in seen:
            seen.add(key)
            cleaned.append(term)
    return cleaned


def _term_matches(folded_content: str, term: str) -> bool:
    folded_term = _fold_text(term)
    if not folded_term:
        return False
    escaped = re.escape(folded_term).replace(r"\ ", r"\s+")
    left = r"(?<![a-z0-9])" if folded_term[0].isalnum() else ""
    right = r"(?![a-z0-9])" if folded_term[-1].isalnum() else ""
    return bool(re.search(f"{left}{escaped}{right}", folded_content))


def atomic_write_text(path: Path, content: str) -> None:
    """Grava arquivo de forma atômica via arquivo temporário no mesmo diretório."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_filters(filters_path: Path = FILTERS_PATH) -> FilterConfig:
    """Carrega Whitelist e Blacklist de `config/filters.yaml` (ou defaults)."""
    if not filters_path.is_file():
        return FilterConfig(whitelist=list(DEFAULT_WHITELIST), blacklist=list(DEFAULT_BLACKLIST))
    data: dict[str, Any] = yaml.safe_load(filters_path.read_text(encoding="utf-8")) or {}
    whitelist = _clean_terms(data.get("whitelist"))
    blacklist = _clean_terms(data.get("blacklist"))
    return FilterConfig(whitelist=whitelist, blacklist=blacklist)


def save_filters(
    whitelist: list[str],
    blacklist: list[str],
    filters_path: Path = FILTERS_PATH,
) -> FilterConfig:
    """Valida e grava `config/filters.yaml` atomicamente."""
    cfg = FilterConfig(
        whitelist=_clean_terms(whitelist),
        blacklist=_clean_terms(blacklist),
    )
    payload = yaml.safe_dump(
        {"whitelist": cfg.whitelist, "blacklist": cfg.blacklist},
        allow_unicode=True,
        sort_keys=False,
    )
    atomic_write_text(filters_path, payload)
    return cfg


def reset_default_filters(filters_path: Path = FILTERS_PATH) -> FilterConfig:
    """Restaura `config/filters.yaml` para os termos padrão."""
    return save_filters(DEFAULT_WHITELIST, DEFAULT_BLACKLIST, filters_path=filters_path)


def evaluate_article_filter(
    titulo: str,
    texto: str,
    whitelist: list[str] | None = None,
    blacklist: list[str] | None = None,
    filters_path: Path = FILTERS_PATH,
) -> FilterSimulationResult:
    """Avalia título e texto contra Blacklist e Whitelist."""
    if whitelist is None or blacklist is None:
        cfg = load_filters(filters_path)
        wl = cfg.whitelist if whitelist is None else _clean_terms(whitelist)
        bl = cfg.blacklist if blacklist is None else _clean_terms(blacklist)
    else:
        wl = _clean_terms(whitelist)
        bl = _clean_terms(blacklist)

    folded = _fold_text(f"{titulo}\n{texto}")
    matched_bl = [term for term in bl if _term_matches(folded, term)]
    matched_wl = [term for term in wl if _term_matches(folded, term)]

    if matched_bl:
        return FilterSimulationResult(
            approved=False,
            reason=f"Bloqueado pela Blacklist ({', '.join(matched_bl[:5])}).",
            matched_whitelist=matched_wl,
            matched_blacklist=matched_bl,
        )

    if wl and not matched_wl:
        return FilterSimulationResult(
            approved=False,
            reason="Nenhum termo da Whitelist foi encontrado no título ou conteúdo.",
            matched_whitelist=[],
            matched_blacklist=[],
        )

    if wl:
        return FilterSimulationResult(
            approved=True,
            reason=f"Aprovado pela Whitelist ({', '.join(matched_wl[:5])}).",
            matched_whitelist=matched_wl,
            matched_blacklist=[],
        )

    return FilterSimulationResult(
        approved=True,
        reason="Aprovado (Whitelist vazia e sem bloqueios na Blacklist).",
        matched_whitelist=[],
        matched_blacklist=[],
    )
