"""Validação de preflight antes de aprovar ou exportar um post para LinkedIn.

Portado de `packages/shared/src/linkedinPipeline.ts`: garante tamanho <= 3.000 caracteres,
ausência de placeholders não preenchidos (`[CONFIRMAR: ...]`) e bloqueio contra vazamento
de IPs, redes privadas ou domínios internos.
"""

from __future__ import annotations

import re
from typing import Literal
from pydantic import BaseModel, Field

LIMITE_POST = 3_000

_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
# Prefixo de rede privada com >= 3 octetos (evita falso positivo como "versão 10.5")
_REDE_PRIVADA_RE = re.compile(
    r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\b"
)
_DOMINIO_INTERNO_RE = re.compile(
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:local|internal|corp|lan|intranet|home\.arpa)\b",
    re.IGNORECASE,
)
_TERMO_SENSIVEL_RE = re.compile(
    r"\b(?:senha|password|token|secret|credencial|vulner[aá]vel|exposto|exploit)\b",
    re.IGNORECASE,
)
_COLCHETE_RE = re.compile(r"\[[^\]\n]{1,200}\]")


class PostPreflightInput(BaseModel):
    """Entrada para validação de preflight."""

    gancho: str
    corpo: str


class ItemPreflight(BaseModel):
    """Resultado individual de uma regra de preflight."""

    id: Literal["texto", "tamanho", "pendencias", "exposicao", "ativos", "sensivel"]
    ok: bool
    bloqueia: bool
    label: str
    dica: str


class PreflightResult(BaseModel):
    """Resultado consolidado do preflight."""

    itens: list[ItemPreflight] = Field(default_factory=list)
    liberado: bool
    bloqueios: list[str] = Field(default_factory=list)


def texto_do_post(gancho: str, corpo: str) -> str:
    """Combina gancho e corpo no formato final do LinkedIn."""
    return f"{gancho.strip()}\n\n{corpo.strip()}".strip()


def exposicao_no_texto(texto: str, dominios_extras: list[str] | None = None) -> list[str]:
    """Detecta IPs, prefixos de rede privada e domínios internos no texto."""
    achados: list[str] = []
    if _IPV4_RE.search(texto) or _REDE_PRIVADA_RE.search(texto):
        achados.append("endereço IP ou de rede")
    lower = texto.lower()
    extras = [d.strip().lower() for d in (dominios_extras or []) if len(d.strip()) > 3]
    if _DOMINIO_INTERNO_RE.search(texto) or any(d in lower for d in extras):
        achados.append("domínio do ambiente")
    return achados


def termos_sensiveis_no_texto(texto: str) -> bool:
    """Detecta termos sensíveis que pedem revisão manual (não bloqueia)."""
    return bool(_TERMO_SENSIVEL_RE.search(texto))


def pendencias_no_texto(texto: str) -> list[str]:
    """Lista placeholders entre colchetes ainda não preenchidos (ex.: [CONFIRMAR: ...])."""
    return list(dict.fromkeys(_COLCHETE_RE.findall(texto)))


def preflight_post(
    post: PostPreflightInput,
    dominios_extras: list[str] | None = None,
    riscos_extras: list[str] | None = None,
) -> PreflightResult:
    """Executa todas as travas de segurança e qualidade antes da liberação do post."""
    texto = texto_do_post(post.gancho, post.corpo)
    pendencias = pendencias_no_texto(texto)
    exposicao = exposicao_no_texto(texto, dominios_extras)
    extras = riscos_extras or []

    itens = [
        ItemPreflight(
            id="texto",
            bloqueia=True,
            ok=len(post.gancho.strip()) >= 10 and len(post.corpo.strip()) >= 40,
            label="Tem gancho e corpo",
            dica="Escreva a primeira linha e desenvolva a ideia antes de aprovar.",
        ),
        ItemPreflight(
            id="tamanho",
            bloqueia=True,
            ok=len(texto) <= LIMITE_POST,
            label=f"Cabe no limite ({len(texto)}/{LIMITE_POST})",
            dica="O LinkedIn corta acima de 3.000 caracteres. Encurte ou divida em dois posts.",
        ),
        ItemPreflight(
            id="pendencias",
            bloqueia=True,
            ok=len(pendencias) == 0,
            label=f"Campos para preencher ({len(pendencias)})"
            if pendencias
            else "Nenhum campo para preencher",
            dica=f"Substitua pelo dado real ou remova: {' '.join(pendencias[:4])}",
        ),
        ItemPreflight(
            id="exposicao",
            bloqueia=True,
            ok=len(exposicao) == 0,
            label=f"Expõe {' e '.join(exposicao)}"
            if exposicao
            else "Sem endereço nem domínio do ambiente",
            dica="Conte a lição, não o mapa do ambiente: remova IPs, redes e domínios internos.",
        ),
        ItemPreflight(
            id="ativos",
            bloqueia=True,
            ok=len(extras) == 0,
            label=f"Cita {', '.join(extras)}"
            if extras
            else "Não cita ativos protegidos",
            dica="Troque o nome do equipamento por uma descrição genérica.",
        ),
        ItemPreflight(
            id="sensivel",
            bloqueia=False,
            ok=not termos_sensiveis_no_texto(texto),
            label="Sem termos de segredo ou fragilidade",
            dica='Há palavras como "senha", "token" ou "exposto". Revise para não vazar fraquezas reais.',
        ),
    ]

    bloqueios = [item.label for item in itens if not item.ok and item.bloqueia]
    return PreflightResult(
        itens=itens,
        liberado=len(bloqueios) == 0,
        bloqueios=bloqueios,
    )
