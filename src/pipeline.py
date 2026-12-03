"""Orquestrador de 5 passos do NewPostDin.

Passos:
1. Ingestão de feeds RSS (`config/feeds.yaml`) e deduplicação no SQLite;
2. Extração segura do artigo escolhido (anti-SSRF);
3. Geração de rascunho via LLM com prompts XML e skill `skills/editorial_voz.md`;
4. Validação dupla: filtro anti-genérico (`estilo.py`) + travas de publicação (`preflight.py`);
5. Persistência no SQLite e exportação do post final para `output/`.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar
from urllib.parse import urlparse

import yaml
from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from src.agent.healthcheck import (
    HealthcheckError,
    gerar_com_fallback,
    run_gemini_healthcheck,
    translate_api_error,
)
from src.agent.prompts import (
    RascunhoIA,
    RefinoIA,
    build_draft_prompt,
    build_refine_prompt,
    build_system_prompt,
)
from src.db.database import Database
from src.ingest.rss_fetcher import ExtractedArticle, FetchError, extract_url, fetch_feed_with_cache
from src.validators.estilo import alertas_para_pedido, detectar_generico
from src.validators.preflight import (
    LIMITE_POST,
    PostPreflightInput,
    PreflightResult,
    preflight_post,
    texto_do_post,
)

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parents[1]
FEEDS_PATH = ROOT_DIR / "config" / "feeds.yaml"
OUTPUT_DIR = ROOT_DIR / "output"


def load_feeds(feeds_path: Path = FEEDS_PATH) -> list[dict[str, str]]:
    """Carrega feeds habilitados de `config/feeds.yaml`."""
    data = yaml.safe_load(feeds_path.read_text(encoding="utf-8")) or {}
    return [f for f in data.get("feeds", []) if f.get("enabled", True)]


def step_1_ingest(db: Database, feeds_path: Path = FEEDS_PATH) -> int:
    """Passo 1: ingere feeds RSS habilitados e salva URLs inéditas no SQLite."""
    novos = 0
    for feed in load_feeds(feeds_path):
        try:
            result = fetch_feed_with_cache(feed["url"], source_name=feed.get("name", ""))
        except FetchError as exc:
            logger.warning("Falha ao buscar feed %s: %s", feed["url"], exc)
            continue
        for item in result.items:
            if db.upsert_article(
                url=item.url,
                title=item.title,
                source=item.source,
                summary=item.summary,
                published_at=item.published_at,
            ):
                novos += 1
    return novos


RSS_FALLBACK_MIN_CHARS = 200

_RELEVANCE_KEYWORDS = (
    # Segurança / Defesa cibernética
    r"seguran[çc]a(?:\s+da\s+informa[çc][ãa]o|\s+cibern[ée]tica)?",
    r"defesa\s+cibern[ée]tica",
    r"ciberseguran[çc]a",
    r"cyber\s*security",
    r"infosec",
    r"cyber\s*defense",
    r"blue\s+team",
    r"red\s+team",
    r"soc",
    r"siem",
    r"edr",
    r"xdr",
    r"zero\s+trust",
    r"iam",
    r"mfa",
    r"2fa",
    r"firewall",
    r"waf",
    r"pentest",
    r"threat",
    r"amea[çc]a",
    r"incidente",
    r"breach",
    r"vazamento",
    r"phishing",
    r"engenharia\s+social",
    r"social\s+engineering",
    r"criptografia",
    r"encryption",
    r"tls",
    r"ssl",
    r"ssh",
    r"cve-\d{4}-\d+",
    r"cve",
    r"exploit",
    r"rce",
    r"xss",
    r"sqli",
    r"ssrf",
    r"csrf",
    r"supply\s+chain",
    r"backdoor",
    r"botnet",
    r"ddos",
    # Vulnerabilidades e malware
    r"vulnerabilit(?:y|ies)",
    r"vulnerabilidade",
    r"patch(?:ing|es)?",
    r"hotfix",
    r"advisory",
    r"malware",
    r"ransomware",
    r"trojan",
    r"spyware",
    r"rootkit",
    r"wiper",
    r"apt",
    # Infraestrutura de TI, redes e cloud
    r"infraestrutura",
    r"infrastructure",
    r"network(?:ing)?",
    r"redes?",
    r"dns",
    r"bgp",
    r"vpn",
    r"proxy",
    r"servidor(?:es)?",
    r"server",
    r"linux",
    r"windows",
    r"active\s+directory",
    r"docker",
    r"kubernetes",
    r"container",
    r"devops",
    r"devsecops",
    r"cloud",
    r"nuvem",
    r"aws",
    r"azure",
    r"gcp",
    r"backup",
    # Privacidade e engenharia de software
    r"privacidade",
    r"privacy",
    r"lgpd",
    r"gdpr",
    r"prote[çc][ãa]o\s+de\s+dados",
    r"data\s+protection",
    r"engenharia\s+de\s+software",
    r"software\s+engineering",
    r"api",
    r"autentica[çc][ãa]o",
    r"authentication",
    r"autoriza[çc][ãa]o",
    r"authorization",
    r"ci/cd",
    r"open\s+source",
)

_RELEVANCE_RE = re.compile(
    r"\b(?:" + "|".join(_RELEVANCE_KEYWORDS) + r")\b",
    re.IGNORECASE,
)


def is_article_relevant(titulo: str, texto: str) -> bool:
    """Filtro local (zero tokens) de relevância editorial pelo título e texto extraído."""
    conteudo = f"{titulo}\n{texto}"
    return bool(_RELEVANCE_RE.search(conteudo))


def step_2_extract(
    article_url: str,
    rss_title: str = "",
    rss_summary: str = "",
) -> ExtractedArticle:
    """Passo 2: extrai texto limpo da URL com anti-SSRF e fallback para resumo do RSS."""
    try:
        return extract_url(article_url)
    except FetchError as exc:
        summary_clean = rss_summary.strip()
        if len(summary_clean) >= RSS_FALLBACK_MIN_CHARS:
            logger.warning(
                "Falha ao baixar %s (%s). Usando texto do RSS como fallback (%d caracteres).",
                article_url,
                exc,
                len(summary_clean),
            )
            dominio = (urlparse(article_url).hostname or "").removeprefix("www.")
            return ExtractedArticle(
                url=article_url,
                final_url=article_url,
                dominio=dominio,
                titulo=rss_title.strip(),
                descricao=summary_clean[:300],
                texto=summary_clean,
            )
        raise


_SchemaT = TypeVar("_SchemaT", bound=BaseModel)


def _get_gemini_client() -> genai.Client:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY não configurada. Verifique o .env.")
    return genai.Client(api_key=api_key)


def _generate_structured(
    system_prompt: str,
    user_prompt: str,
    schema: type[_SchemaT],
) -> _SchemaT:
    client = _get_gemini_client()
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        response_mime_type="application/json",
        response_schema=schema,
    )
    try:
        response = gerar_com_fallback(client, user_prompt, config=config)
    except errors.APIError as exc:
        raise RuntimeError(
            f"Todos os modelos Gemini falharam: {translate_api_error(exc)}"
        ) from exc

    parsed = getattr(response, "parsed", None)
    if parsed is not None:
        return schema.model_validate(parsed)

    raw_text = (getattr(response, "text", None) or "").strip()
    if not raw_text:
        raise RuntimeError("A API Gemini retornou resposta vazia.")
    return schema.model_validate_json(raw_text)


def step_3_generate(article: ExtractedArticle, dry_run: bool = False) -> RascunhoIA:
    """Passo 3: gera rascunho estruturado usando a skill de voz e proteção XML."""
    if dry_run:
        resumo = article.descricao or article.texto[:400]
        return RascunhoIA(
            titulo=article.titulo[:120] or "Rascunho de curadoria",
            gancho=f"Leitura técnica de {article.dominio}: {article.titulo[:120]}.",
            corpo=(
                f"{resumo}\n\n"
                "[CONFIRMAR: adicione sua visão prática ou impacto observado no seu ambiente]"
            ),
            hashtags=["SegurancaDaInformacao", "Infraestrutura"],
            por_que_funciona="Conecta uma notícia recente a uma reflexão prática de infraestrutura.",
            dados_para_confirmar=["[CONFIRMAR: adicione sua visão prática ou impacto observado no seu ambiente]"],
        )

    return _generate_structured(
        build_system_prompt(),
        build_draft_prompt(article.titulo, article.final_url, article.texto),
        RascunhoIA,
    )


def _montar_corpo_final(
    gancho: str,
    corpo: str,
    hashtags: list[str],
    article_url: str = "",
) -> str:
    """Insere `Fonte: <url>` antes das hashtags respeitando o teto de 3.000 caracteres."""
    corpo_limpo = re.sub(r"(?:\n+Fonte:\s*\S+\s*)+$", "", corpo.strip(), flags=re.IGNORECASE).strip()
    rodape_partes: list[str] = []
    if article_url.strip():
        rodape_partes.append(f"Fonte: {article_url.strip()}")
    hashtags_line = " ".join(f"#{tag.lstrip('#')}" for tag in hashtags if tag.strip())
    if hashtags_line:
        rodape_partes.append(hashtags_line)

    if not rodape_partes:
        return corpo_limpo

    rodape = "\n\n".join(rodape_partes)
    max_corpo = LIMITE_POST - len(gancho.strip()) - 2 - len(rodape) - 2
    if max_corpo > 1 and len(corpo_limpo) > max_corpo:
        corte = corpo_limpo[: max_corpo - 1].rsplit(" ", 1)[0].rstrip(".,;: ")
        corpo_limpo = f"{corte}…" if corte else corpo_limpo[:max_corpo]

    return f"{corpo_limpo}\n\n{rodape}" if corpo_limpo else rodape


def step_4_validate(
    rascunho: RascunhoIA,
    dry_run: bool = False,
    article_url: str = "",
) -> tuple[RascunhoIA, list[str], PreflightResult]:
    """Passo 4: aplica filtro anti-genérico (com refino opcional) e preflight."""
    texto_inicial = texto_do_post(rascunho.gancho, rascunho.corpo)
    alertas = detectar_generico(texto_inicial)
    estilo_ajustado: list[str] = []

    if alertas and not dry_run:
        refine_prompt = build_refine_prompt(
            rascunho.gancho,
            rascunho.corpo,
            alertas_para_pedido(alertas),
        )
        refined = _generate_structured(build_system_prompt(), refine_prompt, RefinoIA)
        rascunho = rascunho.model_copy(
            update={"gancho": refined.gancho, "corpo": refined.corpo}
        )
        estilo_ajustado = [a.rotulo for a in alertas]
    elif alertas:
        estilo_ajustado = [f"aviso:{a.rotulo}" for a in alertas]

    corpo_final = _montar_corpo_final(
        rascunho.gancho,
        rascunho.corpo,
        rascunho.hashtags,
        article_url=article_url,
    )
    rascunho = rascunho.model_copy(update={"corpo": corpo_final})

    preflight = preflight_post(
        PostPreflightInput(gancho=rascunho.gancho, corpo=rascunho.corpo),
        dominios_extras=[
            d.strip() for d in os.getenv("LINKEDIN_DOMINIOS_BLOQUEADOS", "").split(",") if d.strip()
        ],
    )
    return rascunho, estilo_ajustado, preflight


def step_5_export(
    db: Database,
    article_id: int,
    rascunho: RascunhoIA,
    estilo_avisos: list[str],
    preflight: PreflightResult,
    output_dir: Path = OUTPUT_DIR,
) -> Path:
    """Passo 5: grava o post final em `output/` e persiste o histórico no SQLite."""
    output_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", rascunho.titulo.lower()).strip("-")[:50] or "post"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out_file = output_dir / f"{stamp}-{slug}.md"

    post_text = texto_do_post(rascunho.gancho, rascunho.corpo)

    conteudo = (
        f"# {rascunho.titulo}\n\n"
        f"- **Preflight:** {'LIBERADO' if preflight.liberado else 'BLOQUEADO'}\n"
        f"- **Bloqueios:** {', '.join(preflight.bloqueios) if preflight.bloqueios else 'nenhum'}\n"
        f"- **Estilo:** {', '.join(estilo_avisos) if estilo_avisos else 'ok'}\n"
        f"- **Dados para confirmar:** {', '.join(rascunho.dados_para_confirmar) if rascunho.dados_para_confirmar else 'nenhum'}\n\n"
        "---\n\n"
        f"{post_text}\n"
    )
    out_file.write_text(conteudo, encoding="utf-8")

    status = "ready" if preflight.liberado else "needs_review"
    db.save_post(
        article_id=article_id,
        titulo=rascunho.titulo,
        gancho=rascunho.gancho,
        corpo=rascunho.corpo,
        status=status,
        preflight_ok=preflight.liberado,
        output_path=str(out_file),
    )
    db.mark_article_status(article_id, "processed")
    return out_file


def run_pipeline(dry_run: bool = False) -> Path | None:
    """Executa o pipeline completo de 5 passos (com diagnóstico prévio em modo real)."""
    if not dry_run:
        run_gemini_healthcheck()
    db = Database()
    step_1_ingest(db)

    article: ExtractedArticle | None = None
    selected_id: int | None = None
    while pending := db.get_next_pending_article():
        try:
            candidate = step_2_extract(
                pending["url"],
                rss_title=pending.get("title", ""),
                rss_summary=pending.get("summary", ""),
            )
        except FetchError as exc:
            logger.warning(
                "Artigo %s ignorado (erro no download e resumo RSS < %d chars): %s",
                pending["url"],
                RSS_FALLBACK_MIN_CHARS,
                exc,
            )
            db.mark_article_status(pending["id"], "error")
            continue

        if not is_article_relevant(candidate.titulo, candidate.texto):
            logger.info(
                "Artigo ignorado por estar fora de escopo: %s (%s)",
                candidate.titulo or pending["url"],
                pending["url"],
            )
            db.mark_article_status(pending["id"], "skipped")
            continue

        article = candidate
        selected_id = pending["id"]
        break

    if article is None or selected_id is None:
        return None

    rascunho = step_3_generate(article, dry_run=dry_run)
    rascunho, avisos, preflight = step_4_validate(
        rascunho,
        dry_run=dry_run,
        article_url=article.final_url,
    )
    return step_5_export(db, selected_id, rascunho, avisos, preflight)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    parser = argparse.ArgumentParser(description="Pipeline editorial NewPostDin (5 passos)")
    parser.add_argument("--dry-run", action="store_true", help="Executa sem chamar API da LLM")
    parser.add_argument(
        "--check-api",
        action="store_true",
        help="Executa apenas o diagnóstico da API Gemini (.env, chave e conexão)",
    )
    args = parser.parse_args()

    try:
        if args.check_api:
            masked = run_gemini_healthcheck()
            print(f"Diagnóstico da API Gemini concluído com sucesso ({masked}).")
            return
        out = run_pipeline(dry_run=args.dry_run)
    except HealthcheckError as exc:
        logger.error("Falha no diagnóstico da API Gemini (etapa %d): %s", exc.etapa, exc)
        sys.exit(1)
    except Exception as exc:
        logger.error("Erro fatal durante execução do pipeline: %s", exc)
        sys.exit(1)

    if out:
        print(f"Post salvo em: {out}")
    else:
        print("Nenhum artigo pendente encontrado.")


if __name__ == "__main__":
    main()
