"""Filtro anti-genérico e anti-markdown quebrado para posts de LinkedIn.

Portado de `packages/shared/src/linkedinEstilo.ts`. Heurístico e local (sem LLM):
detecta padrões típicos de texto gerado por IA e formatação incompatível com o LinkedIn.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pydantic import BaseModel, Field

_LETRA = r"A-Za-zÀ-ÖØ-öø-ÿ"
_NOT_LETRA_BEFORE = f"(?<![{_LETRA}])"
_NOT_LETRA_AFTER = f"(?![{_LETRA}])"

_EMOJI_RE = re.compile(
    r"[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF]"
)
_LINHA_EMOJI_RE = re.compile(
    r"^\s*[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF]"
)


class AlertaEstilo(BaseModel):
    """Alerta emitido pelo filtro heurístico de estilo."""

    id: str
    rotulo: str
    dica: str
    trechos: list[str] = Field(default_factory=list, max_length=3)


FRASES_CLICHE: tuple[str, ...] = (
    "no mundo de hoje",
    "no mundo atual",
    "nos dias de hoje",
    "nos dias atuais",
    "no cenário atual",
    "cenário cada vez mais",
    "em um mundo cada vez mais",
    "é fundamental",
    "é essencial",
    "é crucial",
    "é importante destacar",
    "é importante ressaltar",
    "vale ressaltar",
    "vale destacar",
    "não podemos esquecer",
    "sem sombra de dúvida",
    "divisor de águas",
    "game changer",
    "game-changer",
    "mergulhar",
    "mergulhe",
    "desbloquear",
    "desbloqueie",
    "alavancar",
    "alavanque",
    "potencializar",
    "potencialize",
    "agregar valor",
    "sinergia",
    "holístico",
    "holística",
    "robusto",
    "robusta",
    "panorama",
    "navegar pelo",
    "navegando pelo",
    "fica a dica",
    "sem mais delongas",
    "deixo aqui",
    "você sabia que",
    "já parou para pensar",
    "o segredo é",
    "a verdade é que",
    "a realidade é que",
    "em suma",
    "em resumo",
    "neste post",
    "neste artigo",
    "ao final deste",
)

ABERTURA_GENERICA = re.compile(
    r"^(?:"
    r"hoje\s+(?:eu\s+)?(?:quero|vou|venho)"
    r"|estou\s+(?:muito\s+)?(?:feliz|animad[oa]|empolgad[oa]|honrad[oa])"
    r"|tenho\s+o\s+prazer"
    r"|[ée]\s+com\s+(?:grande\s+)?(?:satisfa[çc][ãa]o|orgulho|alegria)"
    r"|voc[êe]\s+j[áa]\s+(?:parou|pensou)"
    r"|ser[áa]\s+que\b"
    r"|vamos\s+falar"
    r")",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _RegraExpressao:
    id: str
    rotulo: str
    dica: str
    padrao: re.Pattern[str]


EXPRESSOES: tuple[_RegraExpressao, ...] = (
    _RegraExpressao(
        id="nao-e-x-e-y",
        rotulo='Contraste "não é X, é Y"',
        dica="Diga direto o que é. O contraste armado vira muleta de texto gerado.",
        padrao=re.compile(
            rf"{_NOT_LETRA_BEFORE}n[ãa]o\s+(?:é|foi|são|era|se\s+trata\s+de|se\s+resume\s+a)\s+"
            r"(?:apenas\s+|só\s+|somente\s+|sobre\s+)?[^.!?\n]{2,80}?[,;:—–-]\s*(?:é|foi|são|era|mas|e\s+sim)\s",
            re.IGNORECASE,
        ),
    ),
    _RegraExpressao(
        id="pergunta-retorica",
        rotulo="Pergunta retórica com resposta na sequência",
        dica='Troque "O resultado? ..." por uma frase afirmativa.',
        padrao=re.compile(
            rf"(?:^|[\n.!]\s*)(?:o|a|os|as)\s+"
            rf"(?:resultado|problema|segredo|verdade|motivo|erro|truque|detalhe|ponto|pior|melhor|impacto)[{_LETRA}]*\?",
            re.IGNORECASE,
        ),
    ),
    _RegraExpressao(
        id="revelacao",
        rotulo="Revelação encenada",
        dica="Vá ao ponto sem anunciar que ele vai chegar.",
        padrao=re.compile(
            r"(?:aqui\s+est[áa]|e\s+aqui\s+vem|agora\s+vem|e\s+[ée]\s+aqui\s+que)\s+"
            r"(?:o|a)\s+(?:ponto|parte|truque|segredo|melhor|detalhe|mais)"
            rf"|pulo\s+do\s+gato|{_NOT_LETRA_BEFORE}spoiler",
            re.IGNORECASE,
        ),
    ),
    _RegraExpressao(
        id="cta-artificial",
        rotulo="Pedido artificial de interação",
        dica="Faça uma pergunta específica ou termine na ideia. Evite pedir curtida, comentário ou compartilhamento.",
        padrao=re.compile(
            r"(?:curta|compartilhe|comente|marque|siga)\b[^.\n]{0,40}?"
            r"(?:se\s+(?:você\s+)?concorda|se\s+gostou|para\s+mais|esse\s+post|este\s+post|abaixo)"
            r"|deixe\s+(?:o\s+)?seu\s+coment[áa]rio|👇",
            re.IGNORECASE,
        ),
    ),
    _RegraExpressao(
        id="markdown",
        rotulo="Marcação que o LinkedIn não renderiza",
        dica="O LinkedIn mostra os asteriscos e o # literalmente. Escreva texto simples.",
        padrao=re.compile(r"\*\*[^*\n]{1,80}\*\*|^#{1,4}\s+\S", re.MULTILINE),
    ),
)


def _trecho(texto: str, inicio: int, tamanho: int) -> str:
    de = max(0, inicio - 15)
    ate = min(len(texto), inicio + tamanho + 25)
    prefixo = "…" if de > 0 else ""
    sufixo = "…" if ate < len(texto) else ""
    miolo = re.sub(r"\s+", " ", texto[de:ate]).strip()
    return f"{prefixo}{miolo}{sufixo}"


def _sequencias_curtas(texto: str) -> list[str]:
    """Detecta >= 3 frases seguidas com até 4 palavras."""
    achados: list[str] = []
    for bloco in re.split(r"\n+", texto):
        frases = [f.strip() for f in re.split(r"(?<=[.!?])\s+", bloco) if f.strip()]
        corrida: list[str] = []

        def fechar() -> None:
            if len(corrida) >= 3:
                achados.append(" ".join(corrida))
            corrida.clear()

        for frase in frases:
            if len(frase.split()) <= 4:
                corrida.append(frase)
            else:
                fechar()
        fechar()
    return achados


def detectar_generico(texto: str) -> list[AlertaEstilo]:
    """Lista padrões de texto genérico/IA ou Markdown incompatível com LinkedIn."""
    t = texto.strip()
    if len(t) < 40:
        return []

    alertas: list[AlertaEstilo] = []

    cliches: list[str] = []
    for frase in FRASES_CLICHE:
        padrao = re.compile(
            rf"{_NOT_LETRA_BEFORE}{re.escape(frase)}{_NOT_LETRA_AFTER}",
            re.IGNORECASE,
        )
        for match in padrao.finditer(t):
            cliches.append(_trecho(t, match.start(), len(match.group(0))))
    if cliches:
        alertas.append(
            AlertaEstilo(
                id="cliche",
                rotulo="Clichês e palavras de enchimento",
                dica="Troque pelo que foi feito, observado ou decidido, sem termos genéricos.",
                trechos=cliches[:3],
            )
        )

    primeira = next((linha.strip() for linha in t.splitlines() if linha.strip()), "")
    if primeira and ABERTURA_GENERICA.search(primeira):
        alertas.append(
            AlertaEstilo(
                id="abertura",
                rotulo="Abertura genérica",
                dica="Comece pela ideia, pelo número ou pelo detalhe concreto, não anunciando que vai falar.",
                trechos=[primeira[:90]],
            )
        )

    for regra in EXPRESSOES:
        trechos = [_trecho(t, m.start(), len(m.group(0))) for m in regra.padrao.finditer(t)]
        if trechos:
            alertas.append(
                AlertaEstilo(
                    id=regra.id,
                    rotulo=regra.rotulo,
                    dica=regra.dica,
                    trechos=trechos[:3],
                )
            )

    travessoes = list(re.finditer(r"—", t))
    if len(travessoes) >= 2:
        alertas.append(
            AlertaEstilo(
                id="travessoes",
                rotulo=f"Travessões em excesso ({len(travessoes)})",
                dica="Use ponto ou vírgula. Travessões em cadeia são marca de texto gerado.",
                trechos=[_trecho(t, m.start(), 1) for m in travessoes[:3]],
            )
        )

    emojis = list(_EMOJI_RE.finditer(t))
    linhas_com_emoji = sum(1 for linha in t.splitlines() if _LINHA_EMOJI_RE.search(linha))
    if len(emojis) > 3 or linhas_com_emoji >= 3:
        alertas.append(
            AlertaEstilo(
                id="emojis",
                rotulo=f"Emojis demais ({len(emojis)})",
                dica="Use no máximo 1 ou 2 quando ajudarem; evitar emoji como marcador de linha.",
                trechos=[_trecho(t, m.start(), len(m.group(0))) for m in emojis[:3]],
            )
        )

    curtas = _sequencias_curtas(t)
    if curtas:
        alertas.append(
            AlertaEstilo(
                id="staccato",
                rotulo="Frases curtíssimas em sequência",
                dica="Junte as ideias em uma frase com verbo; golpes seguidos soam como slogan.",
                trechos=[c[:90] for c in curtas[:3]],
            )
        )

    return alertas


def alertas_para_pedido(alertas: list[AlertaEstilo]) -> str:
    """Formata alertas para o prompt de reescrita/refino."""
    linhas: list[str] = []
    for alerta in alertas:
        exemplos = (
            f" Exemplos no texto: {'; '.join(f'\"{x}\"' for x in alerta.trechos)}"
            if alerta.trechos
            else ""
        )
        linhas.append(f"- {alerta.rotulo}: {alerta.dica}{exemplos}")
    return "\n".join(linhas)
