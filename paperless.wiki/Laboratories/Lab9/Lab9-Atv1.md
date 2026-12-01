# Lab 9 — Atividade 1 — CI/CD com Containers

Esta atividade registra o pipeline executado no GitLab. Consulte o [workflow integrado](../../../paperless/prototype/ci-cd/.gitlab-ci.yml) e a [configuração de provisionamento do runner](../../../paperless/prototype/ci-cd/cloud-init-azure-runner.yaml) nesta publicação. O [README principal](../../../README.md#por-que-o-cicd-não-roda-no-github) explica o estado da automação no GitHub.

### Objetivo

Automatizar a validação, a construção das imagens, os testes e o deploy integrado do Paperless-ngx, OCR e Search. O pipeline usa a mesma revisão de entrega para identificar as três imagens e bloquear a publicação caso um build ou teste obrigatório falhe.

Para assistir à demonstração, siga as [instruções de acesso à VM e ao Paperless](Lab9-Atv3.md#acesso-para-o-professor-e-os-colegas).

## Parte do Rafael Macedo — Preparação e Validação Inicial

### 1. Provisionamento do Runner na Azure

O Rafael preparou o runner dedicado `paperless-runner` na VM Ubuntu 24.04 `ds6-vm` para executar os pipelines de Paperless, OCR e Search. O provisionamento em `prototype/ci-cd/cloud-init-azure-runner.yaml` instala Docker Engine, Docker Compose v2 e GitLab Runner. O executor monta `/var/run/docker.sock` e `/builds:/builds` para que os jobs usem o Docker da VM. A configuração documentada tinha 4 vCPUs, 16 GB de RAM, 64 GB de disco e `concurrent = 1` para acomodar builds, OpenSearch e Tesseract.

A preparação incluiu padronizar a tag do runner nos três projetos e configurar o job de integração do Search para usar o daemon da VM pelo gateway Docker. Os seguintes jobs faziam parte da validação inicial.

| Repositório | Execução inicial em `develop` |
|---|---|
| Paperless | Validação do Compose, testes focados do OCR, E2E com mock e Tesseract e integração do Search com PostgreSQL. A suíte de UI também tinha execução manual agendada. |
| OCR | Jobs `ocr-contract` e `ocr-acl`, cada um com uma matriz para `mock` e `tesseract`. |
| Search | Checagem de qualidade, testes de componentes e de integração com OpenSearch e construção dos pacotes Python e da imagem OCI. |

Os registros da preparação estão nas revisões [Paperless `88d8a61`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/commit/88d8a61), [Paperless `20e46ee`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/commit/20e46ee), [OCR `1d8da50`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/ocr/-/commit/1d8da50) e [Search `05ae0d4`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/search/-/commit/05ae0d4).

### 2. Protótipo de CI/CD, Compose e Healthchecks

O protótipo em `prototype/ci-cd/` definiu a sequência de validação, build, testes, publicação e deploy. O `docker-compose.override.yml` acrescentou a política de reinício, portas locais e healthchecks aos três serviços. Os scripts automatizaram o início e a verificação da composição, com relatórios JUnit para as suítes de teste.

| Serviço | Porta da VM → porta do contêiner | Healthcheck interno |
|---|---|---|
| Paperless | `18000 → 8000` | `/` |
| OCR | `18080 → 8080` | `/health` |
| Search | `18081 → 8000` | `/health/ready` |

O arquivo `.env.example` ficou como modelo, com credenciais geradas em execução e acesso restrito ao arquivo real. PostgreSQL, Valkey e OpenSearch permaneceram na rede interna do Compose. As portas da aplicação e dos serviços ficaram em loopback na VM.

### 3. Evidências da Validação Inicial

As primeiras capturas registram os pipelines dos três projetos, a execução da suíte de contrato e a verificação manual de saúde na Azure.

**Pipeline do Paperless**

![Pipeline inicial do Paperless no GitLab](evidencias/Atv1/pipeline-paperless.png)

**Pipelines de OCR e Search**

![Pipeline do OCR com validação de contrato e ACL](evidencias/Atv1/pipeline-ocr.png)

![Pipeline do Search com validação, testes e build](evidencias/Atv1/pipeline-search.png)

**Relatório de testes e healthcheck na VM**

![Relatório dos cinco testes de contrato executados na VM](evidencias/Atv1/relatorio-testes.png)

![Composição em execução e healthchecks na Azure](evidencias/Atv1/deploy-healthcheck.png)

## Complemento do Eduardo — Pipeline Integrado e Deploy Automatizado

### Estrutura Implementada

O [MR !19](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/merge_requests/19) integrou o workflow a `develop` no commit `6a5b45b3`. O [`.gitlab-ci.yml` da raiz](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/blob/6a5b45b3/.gitlab-ci.yml) inclui `prototype/ci-cd/.gitlab-ci.yml`.

| Arquivo ou diretório | Finalidade |
|---|---|
| `prototype/ci-cd/.gitlab-ci.yml` | Define os jobs de build, testes de contrato e E2E, publicação e deploy, além de suas dependências. |
| `prototype/ci-cd/docker-compose.override.yml` | Configura portas, healthchecks e opções de execução para staging. |
| `prototype/ci-cd/cloud-init-azure-runner.yaml` | Registra o provisionamento do runner Azure. |
| `prototype/ci-cd/scripts/build-images.sh` e `checkout-service.sh` | Obtêm as revisões fixadas de OCR e Search e constroem as imagens com os contextos do Compose. |
| `prototype/ci-cd/scripts/run-ci-e2e.sh` e `run-tests.sh` | Preparam uma composição de teste isolada e executam as suítes do [Lab 8](../Lab8/Lab8-Atv1.md), com relatório JUnit. |
| `prototype/ci-cd/scripts/deploy-azure.sh` e `healthcheck.sh` | Atualizam a composição de staging e verificam os endpoints. |

### 1. Fluxo do Pipeline Integrado

O runner `paperless-runner` usa Docker e Compose na VM Azure. O job obtém os fontes privados de OCR e Search por SHA fixado, com `CI_JOB_TOKEN` autorizado nos dois projetos. A camada de adaptação (ACL) do OCR entra como contexto adicional na construção do Paperless.

```mermaid
flowchart LR
  V["Validate: Compose e scripts"] --> B["Build: Paperless, OCR e Search"]
  B --> T["Test: integração, contrato e E2E"]
  T --> P["Push: GitLab Container Registry"]
  P --> D["Deploy: Azure staging"]
  D --> H["Healthchecks"]
```

| Estágio | O que foi executado |
|---|---|
| `validate` | Validação do Compose integrado, da sintaxe dos scripts e da configuração de observabilidade. |
| `build` | Construção das imagens Paperless, OCR com Tesseract e Search. |
| `test` | Testes focados de OCR, cenários E2E com mock e Tesseract, integração do Search e a suíte de contrato e Playwright. |
| `push` | Publicação das três imagens no GitLab Container Registry, com a tag da revisão de entrega e `latest`. |
| `deploy` | Aplicação das imagens da revisão pelo job `deploy-azure-vm`, seguida das sondas HTTP. |

O job de publicação depende dos builds e dos cinco jobs de teste obrigatórios. O deploy depende da publicação. As regras de entrega limitam push de imagens e deploy a `develop`, `main` e tags. Cada microsserviço também mantém seu pipeline de validação no próprio repositório.

Os testes de contrato verificam, por exemplo, se o OCR aceita e rejeita requisições conforme o contrato, se a ACL escolhe o serviço correto e se o Search respeita o contrato da API. Os testes E2E iniciam uma composição isolada e percorrem cenários de upload, extração de texto, busca e permissões. Se o teste detectar uma quebra na API ou no fluxo do usuário, o job falha e o GitLab interrompe a sequência antes da publicação. Os relatórios JUnit ficam disponíveis na aba **Tests** do pipeline.

### 2. Matriz de Execução e Evidências

| Verificação | Resultado observado |
|---|---|
| [Pipeline #3129787440](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/pipelines/3129787440) | Aprovado em `develop`, no commit `6a5b45b3`, com os cinco estágios e **1.662 testes registrados** na aba *Tests*. |
| [Job de deploy #18471333724](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/jobs/18471333724) | Aprovado na Azure. OCR e Search responderam HTTP 200 e a API protegida do Paperless respondeu HTTP 401 sem autenticação. |
| Imagens no staging | A inspeção da VM confirmou a tag `6a5b45b3` nos três contêineres. |

**Pipeline integrado em develop**

![Pipeline com os cinco estágios aprovados](evidencias/Atv1/pipeline-develop-5stages.png)

**Deploy disparado pelo GitLab Runner**

![Saída do job deploy-azure-vm](evidencias/Atv1/deploy-azure-vm-passed.jpg)

O link para o job de deploy registra a execução pelo runner. A inspeção na VM confirmou as imagens dessa revisão em uso. A [Atividade 3](Lab9-Atv3.md) documenta o acesso por SSH, a abertura do Paperless no navegador e a validação de upload, OCR e busca.

### Como Reproduzir

Para revisar o pipeline sem reimplantar, abra a [execução aprovada](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/pipelines/3129787440). No gráfico, confira os três jobs em `build`, os jobs de teste, `push-docker-images` e `deploy-azure-vm`. Na aba **Tests**, confira o resultado publicado pelo GitLab. A configuração do runner e os pré-requisitos de publicação estão no [README de CI/CD](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/blob/6a5b45b3/prototype/ci-cd/README.md).

Em uma máquina de desenvolvimento com Docker Compose e os checkouts `paperless`, `ocr` e `search` lado a lado, rode os comandos na raiz de `paperless`. O primeiro aplica o override e sobe a composição com os healthchecks. O segundo verifica os endpoints. Use um arquivo privado de ambiente para a máquina de desenvolvimento.

```bash
bash prototype/ci-cd/scripts/deploy-azure.sh --env-file prototype/ci-cd/.env.local --engine tesseract
bash prototype/ci-cd/scripts/healthcheck.sh --env-file prototype/ci-cd/.env.local --timeout 120
```

Se o arquivo de ambiente informado ainda não existir, o script de deploy o cria a partir do modelo. A documentação da [Atividade 3](Lab9-Atv3.md) traz as portas e o procedimento para consultar o ambiente já implantado na Azure.

Para repetir os testes, siga primeiro a preparação do ambiente isolado e das dependências descrita no [Lab 8](../Lab8/Lab8-Atv1.md). Com a composição de teste em execução e os arquivos de ambiente correspondentes configurados, rode:

```bash
bash prototype/ci-cd/scripts/run-tests.sh --suite all
```

[Atividade 2 — Observabilidade](Lab9-Atv2.md) · [Atividade 3 — Deploy funcional](Lab9-Atv3.md)
