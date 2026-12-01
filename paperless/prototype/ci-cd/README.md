# Protótipo de CI/CD com Containers na Azure (Semana 9 — Atividade #1)

Este diretório consolida a infraestrutura de **Integração Contínua (CI)**, **Entrega Contínua (CD)** e **deploy automatizado na VM da Azure** do projeto Capstone (**Paperless-ngx + Microsserviço de OCR + Microsserviço de Busca**), conforme especificado na **Atividade #1 do Laboratório da Semana 9**.

---

## 1. Estrutura do Diretório

```text
prototype/ci-cd/
├── .gitlab-ci.yml                  # Pipeline consolidado (validate -> build -> test -> push -> deploy)
├── docker-compose.override.yml     # Override para deploy automatizado na VM da Azure com healthchecks
├── .env.example                    # Template de variáveis de ambiente da VM (sem segredos reais)
├── .gitignore                      # Ignora .env gerado na VM e relatórios JUnit
├── cloud-init-azure-runner.yaml    # Provisionamento IaC (cloud-init) da VM Azure + GitLab Runner
├── README.md                       # Esta documentação
└── scripts/
    ├── deploy-azure.sh             # Implanta a stack integrada na VM da Azure e valida saúde
    ├── healthcheck.sh              # Valida containers Docker e endpoints HTTP (OCR, Search, Paperless)
    ├── run-tests.sh                # Executa testes de contrato/E2E com saída JUnit XML
    └── stop-stack.sh               # Encerra a stack implantada na VM (com opção --volumes)
```

---

## 2. Arquitetura do Pipeline CI/CD

O pipeline definido em `prototype/ci-cd/.gitlab-ci.yml` é incluído pelo `.gitlab-ci.yml` da raiz e executa no **GitLab Runner dedicado na VM da Azure** (`ds6-vm`, `tag: paperless-runner`) utilizando executor Docker com acesso ao Docker Engine da própria VM. Todos os estágios seguem uma cadeia estrita de dependência (`needs:`), garantindo que nenhuma imagem seja publicada ou implantada caso qualquer build ou teste falhe.

```mermaid
flowchart LR
    V["1. validate<br/>validate-compose-and-scripts"] --> B1["2. build<br/>build-paperless-image"]
    V --> B2["2. build<br/>build-ocr-image"]
    V --> B3["2. build<br/>build-search-image"]

    V --> T1["3. test<br/>test-ocr-focused"]
    V --> T4["3. test<br/>test-search-integration"]
    B1 --> T2["3. test<br/>test-ocr-e2e-mock"]
    B1 --> T3["3. test<br/>test-ocr-e2e-tesseract"]
    B1 & B2 & B3 --> T5["3. test<br/>test-contract-and-e2e-suite"]

    T1 & T2 & T3 & T4 & T5 --> P["4. push<br/>push-docker-images<br/>(develop / main / tag)"]
    P --> D["5. deploy<br/>deploy-azure-vm<br/>+ healthcheck"]
```

### Estágios do Pipeline

| Estágio | Jobs | Objetivo |
| --- | --- | --- |
| **1. `validate`** | `validate-compose-and-scripts` | Valida sintaxe (`bash -n`) dos scripts de automação e configuração do Docker Compose (`scripts/ocr_integration_ci.py compose`). |
| **2. `build`** | `build-paperless-image`, `build-ocr-image`, `build-search-image` | Constrói as imagens versionadas pelo SHA do commit usando os contextos declarados nos Compose files, incluindo o contexto adicional da ACL. |
| **3. `test`** | `test-ocr-focused`, `test-ocr-e2e-mock`, `test-ocr-e2e-tesseract`, `test-search-integration`, `test-contract-and-e2e-suite` | Executa testes focados, E2E OCR com mock e Tesseract, integração Search com PostgreSQL e a suíte de contrato/E2E (`prototype/tests/`), exportando relatórios JUnit XML. |
| **4. `push`** | `push-docker-images` | Autentica no GitLab Container Registry e publica as imagens versionadas (`$CI_COMMIT_SHORT_SHA` e `latest`). Executa apenas em `develop`, `main` ou tags. |
| **5. `deploy`** | `deploy-azure-vm` | Implanta a stack integrada diretamente na **VM da Azure** via `deploy-azure.sh --no-build` e valida os endpoints com `healthcheck.sh --timeout 120`. |

---

## 3. Regras de Falha e Gate de Qualidade

Para impedir regressões e deploys quebrados na VM da Azure, o pipeline aplica regras explícitas:

- **Falha bloqueante obrigatória**: todos os jobs de `validate`, `build` e `test` herdam o template `.strict-gate` com `allow_failure: false`.
- **Gate explícito via `needs:`**: o job `push-docker-images` lista todos os 5 jobs do estágio `test` em `needs:`. Se **qualquer** teste unitário, de integração, de contrato ou E2E falhar, o GitLab CI cancela automaticamente o `push` e o `deploy-azure-vm`.
- **Relatórios JUnit**: todos os jobs de teste publicam `artifacts:reports:junit` com `when: always`, permitindo inspecionar falhas diretamente na aba *Tests* do Merge Request.
- **Restrição de publicação/deploy**: `push` e `deploy` herdam `.release-only`, executando somente em `develop`, `main` ou tags de release (nunca em branches de feature ou MRs abertos).

---

## 4. Provisionamento da VM na Azure

Os pipelines dos três repositórios (`paperless`, `ocr`, `search`) e o deploy da stack rodam na **VM Ubuntu na Azure** (`ds6-vm`, runner `paperless-runner`), provisionada com:

- **Docker Engine** + **Docker Compose v2**;
- **GitLab Runner** com executor `docker`, montando `/var/run/docker.sock` e `/builds:/builds` para orquestrar builds e o deploy dos containers diretamente no daemon Docker da VM.

O arquivo `prototype/ci-cd/cloud-init-azure-runner.yaml` documenta o provisionamento reproduzível (IaC) da VM:

O job integrado faz checkout dos repositórios privados OCR e Search em revisões completas fixadas em `.gitlab-ci.yml`, usando `CI_JOB_TOKEN`. Antes de habilitar o include em um GitLab novo, permita o projeto Paperless na **job-token allowlist** dos projetos OCR e Search. O token não é incluído nas URLs nem salvo no workspace após o job.

```bash
az vm create \
  --resource-group rg-capstone-ci \
  --name ds6-vm \
  --image Ubuntu2404 \
  --size Standard_B2s \
  --admin-username group2 \
  --generate-ssh-keys \
  --custom-data prototype/ci-cd/cloud-init-azure-runner.yaml
```

Após o boot, registre o runner na VM com o token do grupo/projeto no GitLab (tag `paperless-runner`):

```bash
sudo gitlab-runner register \
  --non-interactive \
  --url "https://gitlab.com" \
  --token "<GITLAB_RUNNER_AUTHENTICATION_TOKEN>" \
  --executor "docker" \
  --docker-image "docker:27-cli" \
  --docker-privileged \
  --docker-volumes "/var/run/docker.sock:/var/run/docker.sock" \
  --docker-volumes "/builds:/builds"
```

---

## 5. Deploy Automatizado e Operação na VM da Azure

O deploy é disparado automaticamente pelo job `deploy-azure-vm` no GitLab CI (em `develop`, `main` ou tags). Caso seja necessário operar a stack manualmente via SSH na VM da Azure:

### 5.1 Implantar ou atualizar a stack + healthcheck

```bash
bash prototype/ci-cd/scripts/deploy-azure.sh
```

O script:
1. Gera `prototype/ci-cd/.env` a partir de `.env.example` com credenciais aleatórias (`chmod 600`), caso ainda não exista;
2. Executa `docker compose` combinando os arquivos base de integração (`docker/compose/docker-compose.ocr-poc-integration.yml`, `docker-compose.search-integration.yml`, `docker-compose.search-build.yml`) com `prototype/ci-cd/docker-compose.override.yml`;
3. Aguarda os healthchecks nativos do Docker (`--wait`) e executa `healthcheck.sh` ao final.

### 5.2 Verificar saúde dos serviços na VM

```bash
bash prototype/ci-cd/scripts/healthcheck.sh --timeout 120
```

Endpoints validados na VM da Azure:
- **OCR Service**: `http://127.0.0.1:18080/health` (espera `HTTP 200`)
- **Search Service**: `http://127.0.0.1:18081/health/ready` (espera `HTTP 200`)
- **Paperless API**: `http://127.0.0.1:18000/api/documents/` (espera `HTTP 200`, `401` ou `403`)

### 5.3 Executar suíte de testes de contrato/E2E

```bash
bash prototype/ci-cd/scripts/run-tests.sh --suite contract
bash prototype/ci-cd/scripts/run-tests.sh --suite e2e
bash prototype/ci-cd/scripts/run-tests.sh --suite all
```

Os relatórios JUnit XML são gravados em `prototype/ci-cd/reports/junit-<suite>.xml` (ignorado pelo Git).

### 5.4 Encerrar a stack na VM

```bash
bash prototype/ci-cd/scripts/stop-stack.sh
# Ou removendo também os volumes de dados:
bash prototype/ci-cd/scripts/stop-stack.sh --volumes
```

---

## 6. Segurança

- Nenhum segredo real é versionado: `.env.example` contém apenas placeholders e `.gitignore` impede o commit de `.env` e `reports/`.
- As portas do `docker-compose.override.yml` usam `DEPLOY_BIND_HOST` (padrão `127.0.0.1`), evitando exposição pública acidental na VM da Azure caso o acesso seja feito via túnel SSH ou reverse proxy.
