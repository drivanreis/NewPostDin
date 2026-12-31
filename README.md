<div align="center">
  <img src="logo.jpg" alt="NewPostDin" width="120" style="border-radius: 16px;" />
  <h1>NewPostDin</h1>
  <p><strong>Curadoria automatizada de feeds RSS, redação técnica com Gemini, revisão via Telegram e publicação no LinkedIn.</strong></p>
  <p>Painel editorial local em FastAPI com controle de estado, triagem assíncrona e arquitetura focada em segurança.</p>
</div>

---

## Visão Geral

O **NewPostDin** foi projetado para rodar de forma local e previsível, permitindo filtrar notícias técnicas, gerar rascunhos alinhados ao seu tom editorial e decidir o destino de cada publicação sem depender de filas bloqueantes.

> **Fluxo principal:** Coleta e filtro de feeds RSS (`config/filters.yaml`) → Geração com Gemini (`config/editorial_voz.md`) → Revisão com 3 botões no Telegram ou triagem na aba **Decidir Depois** → Publicação no LinkedIn.

---

## Principais Recursos

* **Dois Modos de Execução:**
  * **Simulação / Pesquisa:** lê os feeds habilitados, aplica os filtros e retorna preview em memória sem chamar a API do Gemini, sem gravar arquivos em `output/` e sem alterar o banco SQLite.
  * **Modo Real:** valida integrações, seleciona o próximo artigo elegível, gera o texto com Gemini, executa *preflight*, salva o rascunho em `output/`, registra no SQLite e envia ao Telegram de forma assíncrona.
* **Listener Assíncrono do Telegram (`lifespan`):**
  * Polling contínuo com `offset` persistido no SQLite para evitar reprocessamento de cliques antigos.
  * Reconciliação de mensagens antigas/órfãs e remoção automática do teclado inline após o processamento.
  * Três ações por rascunho: **Aprovar e Publicar**, **Decidir depois** e **Reprovar e Excluir**, com recibos curtos de 1 linha.
* **Painel Web Local (`127.0.0.1:8000`):**
  * Organizado em 5 abas: **Painel**, **Chaves (.env)**, **Fontes e Filtros**, **Decidir Depois** e **Tom Editorial**.
  * Inclui descoberta de novos feeds RSS/Atom com validação de resposta e checagem de segurança.
* **Segurança e Resiliência:**
  * Proteção anti-SSRF na validação de URLs/feeds e prevenção de *path traversal* na manipulação de arquivos de rascunho.
  * Scripts de instalação e execução para Windows (`instalar.bat`, `iniciar.bat`) e Linux (`instalar.sh`, `iniciar.sh`), além de suporte a Docker (`Dockerfile`, `docker-compose.yml`).

---

## Estrutura do Projeto

```text
NewPostDin/
├── config/               # Regras de filtragem (filters.yaml), voz editorial e fontes
├── src/                  # Aplicação FastAPI, pipeline, serviços, banco e integrações
├── tests/                # Suíte de testes automatizados com pytest
├── .env.example          # Modelo sem valores de credenciais (nunca commitar o .env real)
├── instalar.bat / .sh    # Configuração inicial de ambiente e dependências
├── iniciar.bat / .sh     # Inicialização rápida da aplicação
├── Dockerfile            # Build de imagem da aplicação
├── docker-compose.yml    # Orquestração local via container
└── logo.jpg              # Identidade visual do projeto e do painel web

## Execução com Docker

Na raiz do repositório, copie o exemplo para o arquivo local e configure as credenciais nele:

```powershell
Copy-Item .env.example .env
docker compose up --build
```

O Compose inicia um único processo FastAPI em `http://127.0.0.1:8000`; o listener do Telegram é iniciado pelo ciclo de vida da própria aplicação. A porta fica limitada ao loopback e os diretórios `config/`, `data/` e `output/` persistem no host. O arquivo `.env` fica fora da imagem e é lido pelo Compose em runtime. Mantenha uma única réplica para evitar múltiplos listeners de polling do Telegram.

## Testes automatizados

Na raiz do repositório, execute a suíte com `python -m pytest -q`. Os testes usam provedores simulados e não publicam em redes reais.

Para executar com estado isolado, o diretório apontado por `NEWPOSTDIN_STATE_DIR` precisa conter os arquivos de configuração usados pelos testes. Em particular, os testes de geração de rascunho precisam de `config/editorial_voz.md`; um estado novo sem esse arquivo deve produzir `FileNotFoundError` até que a configuração editorial seja instalada. Prepare uma cópia temporária sem alterar o arquivo do repositório:

```bash
STATE_DIR="$(mktemp -d)"
mkdir -p "$STATE_DIR/config"
cp config/editorial_voz.md "$STATE_DIR/config/editorial_voz.md"
NEWPOSTDIN_STATE_DIR="$STATE_DIR" python -m pytest -q
```

Os testes `test_pipeline_dry_run_e_filtros` e `test_modo_simulacao_zero_efeitos_colaterais` leem essa configuração. Com estado temporário sem a cópia, ambos devem falhar pela ausência do arquivo; com a preparação acima, ambos devem passar.
