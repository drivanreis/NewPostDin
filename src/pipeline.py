"""Orquestrador de 5 passos do NewPostDin.

Passos:
1. Ingestão de feeds RSS (`config/feeds.yaml`) e deduplicação no SQLite;
2. Extração segura do artigo escolhido (anti-SSRF);
3. Geração de rascunho via LLM com prompts XML e guia `config/editorial_voz.md`;
4. Validação dupla: filtro anti-genérico (`estilo.py`) + travas de publicação (`preflight.py`);
5. Persistência no SQLite e exportação do post final para `output/`.
"""

from __future__ import annotations

import argparse
import json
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
    install_secret_log_filter,
    run_all_healthchecks,
    translate_api_error,
)
from src.agent.prompts import (
    RascunhoIA,
    RefinoIA,
    build_draft_prompt,
    build_refine_prompt,
    build_system_prompt,
    load_editorial_skill,
)
from src.db.database import Database
from src.ingest.filters import evaluate_article_filter
from src.ingest.hacker_news import fetch_hn_stories, match_hn_story
from src.ingest.rss_fetcher import ExtractedArticle, FetchError, extract_url, fetch_feed_with_cache
from src.ingest.viral_ranking import calculate_viral_score
from src.review.telegram_bot import review_post_file, send_post_for_async_review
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
STATE_DIR = Path(os.getenv("NEWPOSTDIN_STATE_DIR") or ROOT_DIR)
FEEDS_PATH = STATE_DIR / "config" / "feeds.yaml"
OUTPUT_DIR = STATE_DIR / "output"


def load_feeds(feeds_path: Path = FEEDS_PATH) -> list[dict[str, str]]:
    """Carrega feeds habilitados de `config/feeds.yaml`."""
    data = yaml.safe_load(feeds_path.read_text(encoding="utf-8")) or {}
    return [f for f in data.get("feeds", []) if f.get("enabled", True)]


def step_1_ingest(
    db: Database,
    feeds_path: Path = FEEDS_PATH,
    *,
    engagement_fetcher=fetch_hn_stories,
) -> int:
    """Passo 1: ingere feeds RSS habilitados e salva URLs inéditas no SQLite."""
    feeds = load_feeds(feeds_path)
    logger.info("Passo 1: carregado(s) %d feed(s) habilitado(s) de %s.", len(feeds), feeds_path)
    novos = 0
    total_itens = 0
    for feed in feeds:
        try:
            result = fetch_feed_with_cache(feed["url"], source_name=feed.get("name", ""))
        except FetchError as exc:
            logger.warning("Falha ao buscar feed %s: %s", feed["url"], exc)
            continue
        total_itens += len(result.items)
        for item in result.items:
            if db.upsert_article(
                url=item.url,
                title=item.title,
                source=item.source,
                summary=item.summary,
                published_at=item.published_at,
            ):
                novos += 1
    articles = db.list_pending_articles_for_scoring()
    if articles:
        try:
            hn_stories = engagement_fetcher()
        except Exception as exc:
            logger.warning("Falha ao buscar sinais públicos do Hacker News: %s", exc)
            hn_stories = []
        for article in articles:
            story = match_hn_story(article, hn_stories)
            try:
                prior_signals = json.loads(article.get("viral_signals_json") or "{}")
            except (TypeError, ValueError):
                prior_signals = {}
            if not isinstance(prior_signals, dict):
                prior_signals = {}
            signals = {**prior_signals, "provider": "hacker_news"}
            if story is not None:
                try:
                    hn_score = max(0, int(story.get("score", 0) or 0))
                except (TypeError, ValueError, OverflowError):
                    hn_score = 0
                try:
                    hn_comments = max(0, int(story.get("descendants", 0) or 0))
                except (TypeError, ValueError, OverflowError):
                    hn_comments = 0
                signals.update(
                    hn_item_id=story.get("id"),
                    hn_score=hn_score,
                    hn_comments=hn_comments,
                )
            score = calculate_viral_score({**article, **signals})
            db.set_article_viral_score(int(article["id"]), score, signals)
    logger.info("Passo 1 concluído: %d item(ns) lido(s), %d artigo(s) inédito(s) gravado(s) no SQLite.", total_itens, novos)
    return novos


RSS_FALLBACK_MIN_CHARS = 200


def is_article_relevant(titulo: str, texto: str) -> bool:
    """Filtro local (zero tokens) de relevância editorial via config/filters.yaml."""
    return evaluate_article_filter(titulo, texto).approved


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
    voz_markdown = load_editorial_skill()
    if dry_run:
        logger.info("Passo 3 (dry-run): gerando rascunho local sem chamar API Gemini.")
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

    logger.info("Passo 3: gerando rascunho via API Gemini...")
    return _generate_structured(
        build_system_prompt(voz_markdown=voz_markdown),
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
    slug = re.sub(r"[^a-z0-9]+", "-", rascunho.titulo.lower()).strip("-")[:36] or "post"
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
    post_id = db.save_post(
        article_id=article_id,
        titulo=rascunho.titulo,
        gancho=rascunho.gancho,
        corpo=rascunho.corpo,
        status=status,
        preflight_ok=preflight.liberado,
        output_path=str(out_file),
        short_social=rascunho.short_social,
    )
    db.mark_article_status(article_id, "processed")
    logger.info(
        "Passo 5 concluído: post_id=%d salvo no SQLite (status=%s, preflight=%s) e exportado em %s.",
        post_id,
        status,
        "LIBERADO" if preflight.liberado else "BLOQUEADO",
        out_file,
    )
    return out_file


def run_simulation_preview(feeds_path: Path = FEEDS_PATH) -> dict[str, Any]:
    """Modo 1 (Simulação/Pesquisa): lê RSS + filters.yaml e gera preview em memória sem gravar disco/SQLite."""
    feeds = load_feeds(feeds_path)
    logger.info("Simulação: lendo %d feed(s) habilitado(s) de %s (sem escrita em disco/SQLite).", len(feeds), feeds_path)

    scanned_items = 0
    matched_items = 0
    selected_candidate: ExtractedArticle | None = None
    selected_source = ""
    selected_filter: dict[str, Any] | None = None

    for feed in feeds:
        try:
            result = fetch_feed_with_cache(feed["url"], source_name=feed.get("name", ""))
        except FetchError as exc:
            logger.warning("Simulação: falha ao buscar feed %s: %s", feed["url"], exc)
            continue

        for item in result.items:
            scanned_items += 1
            filtro = evaluate_article_filter(item.title, item.summary)
            if not filtro.approved:
                continue
            matched_items += 1
            if selected_candidate is None:
                dominio = (urlparse(item.url).hostname or "").removeprefix("www.")
                selected_candidate = ExtractedArticle(
                    url=item.url,
                    final_url=item.url,
                    dominio=dominio,
                    titulo=item.title.strip(),
                    descricao=item.summary.strip()[:300],
                    texto=item.summary.strip() or item.title.strip(),
                )
                selected_source = item.source or feed.get("name", "")
                selected_filter = filtro.model_dump()

    if selected_candidate is None:
        logger.info(
            "Simulação concluída: %d feed(s), %d item(ns) lido(s), nenhum aprovado por filters.yaml.",
            len(feeds),
            scanned_items,
        )
        return {
            "ok": True,
            "mode": "simulation",
            "scanned_feeds": len(feeds),
            "scanned_items": scanned_items,
            "matched_items": 0,
            "selected_article": None,
            "filter": None,
            "draft": None,
            "message": "Nenhum item recente dos feeds passou pelos filtros atuais de Whitelist/Blacklist.",
        }

    rascunho = step_3_generate(selected_candidate, dry_run=True)
    rascunho, avisos, preflight = step_4_validate(
        rascunho,
        dry_run=True,
        article_url=selected_candidate.final_url,
    )
    post_text = texto_do_post(rascunho.gancho, rascunho.corpo)
    logger.info(
        "Simulação concluída sem gravação em disco/SQLite: %d/%d item(ns) aprovado(s); preview gerado para '%s'.",
        matched_items,
        scanned_items,
        selected_candidate.titulo,
    )
    return {
        "ok": True,
        "mode": "simulation",
        "scanned_feeds": len(feeds),
        "scanned_items": scanned_items,
        "matched_items": matched_items,
        "selected_article": {
            "title": selected_candidate.titulo,
            "url": selected_candidate.final_url,
            "source": selected_source,
            "dominio": selected_candidate.dominio,
        },
        "filter": selected_filter,
        "draft": {
            "titulo": rascunho.titulo,
            "gancho": rascunho.gancho,
            "corpo": rascunho.corpo,
            "hashtags": rascunho.hashtags,
            "short_social": rascunho.short_social,
            "article_summary": rascunho.article_summary,
            "estilo_avisos": avisos,
            "preflight_liberado": preflight.liberado,
            "preflight_bloqueios": preflight.bloqueios,
            "post_text": post_text,
        },
        "message": f"Preview gerado em memória ({matched_items} de {scanned_items} artigos passaram no filtro).",
    }


def run_pipeline(
    dry_run: bool = False,
    wait_review: bool = False,
    send_telegram: bool = True,
    top_n: int | None = None,
) -> list[Path] | None:
    """Processa e envia até Top N artigos pendentes em ordem de relevância."""
    if dry_run:
        run_simulation_preview()
        return None

    run_all_healthchecks()
    db = Database()
    step_1_ingest(db)

    raw_top_n = top_n if top_n is not None else os.getenv("TOP_N_PER_CYCLE", "3")
    try:
        configured_top_n = int(raw_top_n)
    except (TypeError, ValueError, OverflowError):
        logger.warning("TOP_N_PER_CYCLE=%r inválido; usando padrão 3.", raw_top_n)
        configured_top_n = 3
    cycle_limit = max(1, min(20, int(configured_top_n)))
    if cycle_limit != int(configured_top_n):
        logger.warning("TOP_N_PER_CYCLE=%s foi limitado para %d.", configured_top_n, cycle_limit)
    out_files: list[Path] = []
    for _ in range(cycle_limit):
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
                    pending["url"], RSS_FALLBACK_MIN_CHARS, exc,
                )
                db.mark_article_status(pending["id"], "error")
                continue

            filtro = evaluate_article_filter(candidate.titulo, candidate.texto)
            if not filtro.approved:
                logger.info("Passo 2: artigo ignorado por filters.yaml (%s): %s", filtro.reason, candidate.titulo or pending["url"])
                db.mark_article_status(pending["id"], "skipped")
                continue

            article, selected_id = candidate, pending["id"]
            break

        if article is None or selected_id is None:
            break

        rascunho = step_3_generate(article, dry_run=False)
        rascunho, avisos, preflight = step_4_validate(
            rascunho, dry_run=False, article_url=article.final_url
        )
        out_file = step_5_export(db, selected_id, rascunho, avisos, preflight)
        out_files.append(out_file)
        if wait_review:
            review_post_file(out_file, db=db)
        elif send_telegram:
            msg_id, _ = send_post_for_async_review(out_file, db=db)
            logger.info("Passo 6 concluído: rascunho enviado ao Telegram (msg_id=%d).", msg_id)
    logger.info("Ciclo concluído: %d de até %d posts gerados.", len(out_files), cycle_limit)
    return out_files


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    install_secret_log_filter()
    parser = argparse.ArgumentParser(description="Pipeline editorial NewPostDin (5 passos)")
    parser.add_argument("--dry-run", action="store_true", help="Executa sem chamar API da LLM")
    parser.add_argument(
        "--check-api",
        action="store_true",
        help="Executa apenas o diagnóstico das APIs (Gemini, Telegram e LinkedIn)",
    )
    parser.add_argument(
        "--wait-review",
        action="store_true",
        help="Envia o post para revisão no Telegram e aguarda aprovação/rejeição",
    )
    args = parser.parse_args()

    try:
        if args.check_api:
            res = run_all_healthchecks()
            print(
                "Diagnóstico das APIs concluído com sucesso "
                f"(Gemini={res['gemini_key']}, Telegram=@{res['telegram_bot']}, LinkedIn={res['linkedin_name']})."
            )
            return
        if args.dry_run:
            preview = run_simulation_preview()
            print(preview["message"])
            if preview["draft"]:
                print(f"\n--- PREVIEW ({preview['draft']['titulo']}) ---\n{preview['draft']['post_text']}")
            return
        out = run_pipeline(dry_run=False, wait_review=args.wait_review)
    except HealthcheckError as exc:
        logger.error("Falha no diagnóstico inicial das APIs (etapa %d): %s", exc.etapa, exc)
        sys.exit(1)
    except Exception as exc:
        logger.error("Erro fatal durante execução do pipeline: %s", exc)
        sys.exit(1)

    if out:
        existing = [path for path in out if path.exists()]
        if existing:
            print(f"{len(existing)} post(s) gerado(s):")
            for path in existing:
                print(f"- {path}")
        else:
            print(f"{len(out)} post(s) revisado(s) e enviado(s) via Telegram.")
    else:
        print("Nenhum artigo pendente encontrado.")


if __name__ == "__main__":
    main()
