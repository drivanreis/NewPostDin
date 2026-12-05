"""Módulo de prompts estruturados, diagnóstico da API e schemas Pydantic."""

from .healthcheck import (
    HealthcheckError,
    gerar_com_fallback,
    get_fallback_models,
    mask_api_key,
    run_all_healthchecks,
    run_gemini_healthcheck,
    run_linkedin_healthcheck,
    run_telegram_healthcheck,
    translate_api_error,
)
from .prompts import RascunhoIA, RefinoIA, build_draft_prompt, build_refine_prompt, build_system_prompt, load_editorial_skill

__all__ = [
    "HealthcheckError",
    "gerar_com_fallback",
    "get_fallback_models",
    "mask_api_key",
    "run_all_healthchecks",
    "run_gemini_healthcheck",
    "run_linkedin_healthcheck",
    "run_telegram_healthcheck",
    "translate_api_error",
    "RascunhoIA",
    "RefinoIA",
    "build_draft_prompt",
    "build_refine_prompt",
    "build_system_prompt",
    "load_editorial_skill",
]
