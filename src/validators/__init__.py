"""Validadores de estilo e preflight para posts do LinkedIn."""

from .estilo import AlertaEstilo, alertas_para_pedido, detectar_generico
from .preflight import (
    LIMITE_POST,
    ItemPreflight,
    PostPreflightInput,
    PreflightResult,
    preflight_post,
    texto_do_post,
)

__all__ = [
    "AlertaEstilo",
    "alertas_para_pedido",
    "detectar_generico",
    "LIMITE_POST",
    "ItemPreflight",
    "PostPreflightInput",
    "PreflightResult",
    "preflight_post",
    "texto_do_post",
]
