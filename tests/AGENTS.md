# Orientação para testes

Os testes deste repositório ficam em `tests/` e cobrem os módulos correspondentes em `src/`. Para localizar um módulo ou símbolo, comece com `rg --files src tests` e use `rg -n "<símbolo>" src tests`; evite presumir caminhos antigos sob `app/`.

Alguns arquivos de teste existentes neste checkout:
- `tests/test_aws_real_pipeline.py`: healthchecks, enfileiramento e worker do pipeline AWS simulado.
- `tests/test_job_resilience.py`: persistência e recuperação de jobs.
- `tests/test_lambda_handler.py`: handler Lambda, estado e sincronização.
- `tests/test_feed_quality.py`: normalização, deduplicação e endpoints de feeds.
- `tests/test_security_and_product.py`: segurança e comportamento do painel.
- `tests/test_solicitar_news.py`: fluxo de solicitação de notícias.

Execute um teste focado pelo node ID a partir da raiz do repositório: `pytest -q tests/<arquivo>.py::test_<nome>`. Para um arquivo inteiro, use `pytest -q tests/<arquivo>.py`. Confirme os nomes com `pytest --collect-only -q tests/<arquivo>.py` quando necessário; não rode a suíte completa para validar uma alteração pequena.

## Coordenação de alterações
Use uma branch e um PR por issue. Antes de iniciar, verifique PRs abertos que alterem os mesmos arquivos de teste ou de implementação. Evite PRs concorrentes sobre arquivos centrais compartilhados; combine as mudanças na branch da issue correspondente.
