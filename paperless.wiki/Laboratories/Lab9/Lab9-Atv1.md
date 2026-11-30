# Lab 9 — Atividade 1 — CI/CD com Containers

### Objetivo

Configurar pipelines de CI/CD containerizados para o projeto capstone, automatizando build, validação, testes (unitários, integração, contrato e E2E), publicação de imagens Docker e deploy automatizado com verificação de saúde na VM da Azure.

---

### Estrutura Implementada

Código consolidado na branch `develop` dos três repositórios do projeto:

- **`paperless`** (merges [`88d8a61`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/commit/88d8a61) e [`20e46ee`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/commit/20e46ee), commit [`2d5f0fe`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/commit/2d5f0fe)): [`prototype/ci-cd/`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/tree/develop/prototype/ci-cd) e [`.gitlab-ci.yml`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/blob/develop/.gitlab-ci.yml)
- **`ocr`** (merge [`1d8da50`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/ocr/-/commit/1d8da50), commit [`4036898`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/ocr/-/commit/4036898)): [`.gitlab-ci.yml`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/ocr/-/blob/develop/.gitlab-ci.yml)
- **`search`** (merge [`05ae0d4`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/search/-/commit/05ae0d4), commit [`6a7fdf9`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/search/-/commit/6a7fdf9)): [`.gitlab-ci.yml`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/search/-/blob/develop/.gitlab-ci.yml)

```text
prototype/ci-cd/
├── .gitlab-ci.yml                  # Pipeline consolidado (validate -> build -> test -> push -> deploy)
├── docker-compose.override.yml     # Override de deploy automatizado na VM da Azure com healthchecks
├── .env.example                    # Template de variáveis da VM (sem segredos reais)
├── .gitignore                      # Ignora .env gerado na VM e relatórios JUnit
├── cloud-init-azure-runner.yaml    # Provisionamento IaC (cloud-init) da VM Azure + GitLab Runner
├── README.md                       # Documentação operacional do protótipo de CI/CD
└── scripts/
    ├── deploy-azure.sh             # Sobe a stack integrada na VM, gera .env seguro e valida saúde
    ├── healthcheck.sh              # Verifica containers Docker e endpoints HTTP (OCR, Search, Paperless)
    ├── run-tests.sh                # Executa suíte de contrato/E2E com exportação JUnit XML
    └── stop-stack.sh               # Encerra a stack implantada (com opção -v/--volumes)
```

---

### 1. Provisionamento e Infraestrutura do Runner (Azure VM)

Os pipelines dos três repositórios (`paperless`, `ocr`, `search`) e o deploy da stack executam em um GitLab Runner dedicado hospedado em uma VM Ubuntu 24.04 na Azure (`ds6-vm`, tag `paperless-runner`):

- **Provisionamento reproduzível (IaC):** definido em `prototype/ci-cd/cloud-init-azure-runner.yaml`, instalando Docker Engine, Docker Compose v2, GitLab Runner e configurando permissões do usuário `gitlab-runner` no grupo `docker` com diretório compartilhado `/builds`.
- **Executor Docker sem DinD privilegiado:** o runner monta `/var/run/docker.sock` e `/builds:/builds`, permitindo que os jobs orquestrem builds e containers diretamente no daemon Docker da VM.
- **Dimensionamento da VM:** configurada com 4 vCPUs, 16 GB de RAM, 64 GB de disco e `concurrent = 1` no `/etc/gitlab-runner/config.toml` para suportar simultaneamente builds de containers, OpenSearch, Tesseract e deploy sem contenção ou OOM.

---

### 2. Arquitetura do Pipeline CI/CD

O `.gitlab-ci.yml` da raiz inclui `prototype/ci-cd/.gitlab-ci.yml`, que organiza a entrega em 5 estágios sequenciais com dependências explícitas (`needs:`):

```mermaid
flowchart LR
    V["1. validate<br/>validate-compose-and-scripts"] --> B1["2. build<br/>build-paperless-image"]
    V --> B2["2. build<br/>build-ocr-image"]
    V --> B3["2. build<br/>build-search-image"]

    V --> T1["3. test<br/>paperless-ocr-focused"]
    V --> T4["3. test<br/>paperless-search-integration"]
    B1 --> T2["3. test<br/>paperless-ocr-e2e-mock"]
    B1 --> T3["3. test<br/>paperless-ocr-e2e-tesseract"]
    B1 & B2 & B3 --> T5["3. test<br/>test-contract-and-e2e-suite"]

    T1 & T2 & T3 & T4 & T5 --> P["4. push<br/>push-docker-images<br/>(develop / main / tag)"]
    P --> D["5. deploy<br/>deploy-azure-vm<br/>+ healthcheck"]
```

| Estágio | Jobs | Responsabilidade |
|---|---|---|
| **1. `validate`** | `validate-compose-and-scripts` | Valida sintaxe (`bash -n`) dos 4 scripts de automação em `prototype/ci-cd/scripts/` e a configuração do Docker Compose (`scripts/ocr_integration_ci.py compose`). |
| **2. `build`** | `build-paperless-image`, `build-ocr-image`, `build-search-image` | Constrói as imagens Docker versionadas por `$CI_COMMIT_SHORT_SHA` para o Paperless-ngx (com ACL de OCR/Search), microsserviço de OCR (`OCR_ENGINE=tesseract`) e microsserviço de Search. |
| **3. `test`** | `paperless-ocr-focused`, `paperless-ocr-e2e-mock`, `paperless-ocr-e2e-tesseract`, `paperless-search-integration`, `test-contract-and-e2e-suite` | Executa testes focados de OCR, E2E integrados (mock e Tesseract real), testes de integração do Search com PostgreSQL 16 e suíte de contrato/E2E (`prototype/tests/`), exportando relatórios JUnit XML. |
| **4. `push`** | `push-docker-images` | Autentica no GitLab Container Registry (`$CI_REGISTRY`) e publica as imagens com tags `$CI_COMMIT_SHORT_SHA` e `latest` (com logout automático em `after_script`). |
| **5. `deploy`** | `deploy-azure-vm` | Implanta a stack integrada no ambiente `azure-staging` via `deploy-azure.sh --no-build` e valida os endpoints com `healthcheck.sh --timeout 120`. |

---

### 3. Pipelines Ativos nos Três Repositórios (`develop`)

Além do workflow integrado definido em `prototype/ci-cd/.gitlab-ci.yml`, os pipelines reais dos três repositórios foram unificados na branch `develop` para rodar no mesmo runner da Azure (`tags: [paperless-runner]`):

| Repositório | Branch / Merge | Estágios e Jobs Ativos | Ajustes realizados para o Runner Azure |
|---|---|---|---|
| **`paperless`** | `develop` (`88d8a61`, `20e46ee`) | `validate`: `paperless-ocr-compose`<br>`test`: `paperless-ocr-focused`, `paperless-ocr-e2e-mock`, `paperless-ocr-e2e-tesseract`, `paperless-search-integration`, `paperless-search-ui` (manual/schedule) | Unificação das tags (`ocr-docker`/`ocr-linux` → `paperless-runner`), correção dos testes de infraestrutura/integração de OCR e Search e adição de `prototype/ci-cd/`. |
| **`ocr`** | `develop` (`1d8da50`) | `test`: `ocr-contract` (matrix `mock`, `tesseract`) e `ocr-acl` (matrix `mock`, `tesseract`) | Unificação das tags para `paperless-runner` e alinhamento de `scripts/tests/test_ci_docker_executor.py`. |
| **`search`** | `develop` (`05ae0d4`) | `validate`: `quality`<br>`test`: `components` (unit + contract), `opensearch` (integração)<br>`build`: `package` (wheel/sdist), `container-image` (BuildKit rootless OCI tar) | Remoção do serviço `docker:dind` no job `opensearch` (usando o daemon Docker da própria VM via gateway `docker` em `/etc/hosts`), tag `paperless-runner` e `GIT_CLONE_PATH` compartilhado. |

---

### 4. Build, Deploy e Healthchecks

#### 4.1 Override de Deploy (`prototype/ci-cd/docker-compose.override.yml`)

O arquivo sobrescreve os compose files base (`docker-compose.ocr-poc-integration.yml`, `docker-compose.search-integration.yml` e `docker-compose.search-build.yml`) para operação automatizada na VM:

- **Política de reinício:** `restart: unless-stopped` em `paperless`, `ocr-mock` e `search-service`.
- **Feature flags de integração:** `PAPERLESS_OCR_ACL_ENABLED=true`, `PAPERLESS_SEARCH_MODE=legacy`, `PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED=true`, `PAPERLESS_SEARCH_LEGACY_INDEX_WRITES_ENABLED=true`.
- **Bind seguro configurável:** portas publicadas em `${DEPLOY_BIND_HOST:-127.0.0.1}` (`18000` Paperless, `18080` OCR, `18081` Search), evitando exposição pública acidental fora de túnel SSH ou reverse proxy.
- **Healthchecks nativos nos containers:**

| Serviço | Porta (Host → Container) | Endpoint de Healthcheck | Parâmetros |
|---|---|---|---|
| `paperless` | `18000 → 8000` | `http://127.0.0.1:8000/` | `interval: 10s`, `timeout: 10s`, `start_period: 120s`, `retries: 20` |
| `ocr-mock` | `18080 → 8080` | `http://127.0.0.1:8080/health` | `interval: 10s`, `timeout: 15s`, `start_period: 60s`, `retries: 15` |
| `search-service` | `18081 → 8000` | `http://127.0.0.1:8000/health/ready` | `interval: 10s`, `timeout: 10s`, `start_period: 45s`, `retries: 15` |

#### 4.2 Scripts de Automação (`prototype/ci-cd/scripts/`)

| Script | Função | Opções principais |
|---|---|---|
| `deploy-azure.sh` | Gera `prototype/ci-cd/.env` com credenciais aleatórias (`chmod 600`) a partir de `.env.example` caso não exista, executa `docker compose up -d --wait` com os 4 compose files e dispara `healthcheck.sh`. | `--no-build`, `--engine <mock\|tesseract>`, `--env-file <path>`, `--timeout <seg>`, `--skip-healthcheck` |
| `healthcheck.sh` | Lista o status dos containers via `docker compose ps` e realiza polling HTTP até o timeout em `ocr-service` (`200`), `search-service` (`200`) e `paperless-api` (`200\|401\|403`), retornando exit code `1` em qualquer falha. | `--timeout <seg>`, `--env-file <path>` |
| `run-tests.sh` | Executa `pytest -v` sobre `prototype/tests/` (detectando `.venv`, `uv` ou `pytest`) e grava o relatório JUnit XML em `prototype/ci-cd/reports/junit-<suite>.xml`. | `--suite <contract\|e2e\|all>`, `--reports-dir <path>` |
| `stop-stack.sh` | Encerra e remove containers órfãos da stack implantada (`docker compose down --remove-orphans`). | `-v` / `--volumes`, `--env-file <path>` |

---

### 5. Automação de Testes e Regras de Falha (Quality Gates)

As regras de bloqueio do pipeline garantem que nenhum código com teste quebrado avance para publicação ou deploy:

1. **Bloqueio obrigatório em caso de falha:** todos os jobs dos estágios `validate`, `build` e `test` herdam `.strict-gate` com `allow_failure: false`.
2. **Cadeia estrita de dependências (`needs:`):** `push-docker-images` depende explicitamente de todos os 5 jobs do estágio `test` (`paperless-ocr-focused`, `paperless-ocr-e2e-mock`, `paperless-ocr-e2e-tesseract`, `paperless-search-integration`, `test-contract-and-e2e-suite`), e `deploy-azure-vm` depende de `push-docker-images`. Se qualquer teste falhar, o GitLab CI cancela automaticamente `push` e `deploy`.
3. **Publicação restrita a branches de entrega:** `push-docker-images` e `deploy-azure-vm` herdam `.release-only`, executando apenas em `develop`, `main` ou tags (nunca em branches de feature ou Merge Requests abertos).
4. **Rastreabilidade de resultados:** todos os jobs de teste publicam `artifacts:reports:junit` com `when: always` (retenção de 14 dias), exibindo falhas diretamente na aba *Tests* dos Merge Requests.
5. **Prevenção de pipelines duplicados:** a regra `workflow:rules` cancela pipelines redundantes de `push` quando já existe um Merge Request aberto para a branch.

---

### 6. Segurança

- **Sem segredos no repositório:** `prototype/ci-cd/.env.example` contém apenas placeholders (`CHANGE_ME_AZURE_*`) e `prototype/ci-cd/.gitignore` bloqueia o commit de `.env` e `reports/`.
- **Credenciais geradas em runtime:** `deploy-azure.sh` gera tokens e senhas aleatórias com `secrets.token_hex` (Python) e aplica permissão `600` no `.env` criado na VM, além de suportar injeção via *GitLab CI/CD Variables*.
- **Isolamento de rede:** PostgreSQL, Valkey e OpenSearch permanecem apenas na rede interna do Docker Compose (`ocr-poc-integration`), sem exposição de portas no host.

---

### 7. Evidências

#### Pipeline integrado em develop

O pipeline GitLab **#3129787440** está aprovado no commit de merge
`6a5b45b3`. A aba de testes registra **1.662 testes**. A captura mostra
validação, build das três imagens, testes, push e o job `deploy-azure-vm`
aprovados. Os jobs de integração e E2E bloqueiam a publicação se falharem.

![Pipeline integrado com cinco estágios em develop](evidencias/Atv1/pipeline-develop-5stages.png)

![Job de deploy aprovado no runner Azure](evidencias/Atv1/deploy-azure-vm-passed.jpg)

#### Execuções anteriores dos repositórios

- [Paperless](evidencias/Atv1/pipeline-paperless.png)
- [OCR](evidencias/Atv1/pipeline-ocr.png)
- [Search](evidencias/Atv1/pipeline-search.png)
- [Relatório dos cinco testes de contrato na VM](evidencias/Atv1/relatorio-testes.png)
- [Healthcheck da execução anterior](evidencias/Atv1/deploy-healthcheck.png)

### 8. Como Rodar

Na raiz do repositório `paperless`:

1. **Subir a stack integrada e validar os healthchecks:**
```bash
bash prototype/ci-cd/scripts/deploy-azure.sh
```

2. **Executar apenas o healthcheck dos endpoints:**
```bash
bash prototype/ci-cd/scripts/healthcheck.sh --timeout 120
```

3. **Executar a suíte de testes de contrato e/ou E2E com saída XML:**
```bash
bash prototype/ci-cd/scripts/run-tests.sh --suite contract
bash prototype/ci-cd/scripts/run-tests.sh --suite e2e
bash prototype/ci-cd/scripts/run-tests.sh --suite all
```

4. **Encerrar a stack:**
```bash
bash prototype/ci-cd/scripts/stop-stack.sh
# Ou removendo também volumes de dados:
bash prototype/ci-cd/scripts/stop-stack.sh --volumes
```
