# Lab 9 — Atividade 3 — Deploy Funcional

Os comandos de implantação e checagem estão no [guia de deploy](../../../paperless/docs/deployment.md). Para diagnosticar falhas do staging, consulte o [guia de troubleshooting do Laboratório 9](../../../paperless/docs/troubleshooting-lab9.md).

### Objetivo

Demonstrar que Paperless, OCR e Search funcionam juntos na VM Azure. A validação cobre a versão implantada, os endpoints e o fluxo de upload, extração OCR e busca usando um documento sintético.

### Acesso para o Professor e os Colegas

A demonstração está no ambiente **Azure staging**, na VM **`ds6-vm`**. O endereço usado na execução registrada foi **`158.158.1.226`**. Se a VM receber outro IP público, use o endereço que aparece na página da `ds6-vm` no Azure. O Grupo 2 fornece separadamente o acesso SSH e as contas de demonstração do Paperless e do Grafana.

**1. Abrir a sessão SSH e os túneis**

No terminal do **seu computador** (PowerShell, Linux ou macOS), execute o comando abaixo. Caso o grupo tenha fornecido uma conta SSH individual, substitua `group2` pelo nome dela.

```bash
ssh -o ExitOnForwardFailure=yes -L 18000:127.0.0.1:18000 -L 13000:127.0.0.1:13000 group2@158.158.1.226
```

Ao autenticar, o terminal abre uma sessão na VM e encaminha as duas portas para o seu computador. Para conferir a sessão, execute `hostname`. O nome esperado é `ds6-vm`. Mantenha o terminal aberto enquanto usa a aplicação e o painel.

**2. Abrir o Paperless no navegador**

No navegador do **seu computador**, abra [http://127.0.0.1:18000](http://127.0.0.1:18000) e entre com a conta da demonstração do Paperless. O serviço atende no loopback da VM, e o túnel encaminha a porta local até ele. A API em `/api/documents/` exige autenticação e pode retornar HTTP 401 quando aberta sem uma sessão.

**3. Abrir o Grafana**

No mesmo navegador, abra [http://127.0.0.1:13000](http://127.0.0.1:13000) com a conta do Grafana. Em **Dashboards**, procure **Ingestion, OCR, indexing and query**. Na [Atividade 2](Lab9-Atv2.md), estão as consultas para localizar as métricas, os logs e o trace da demonstração.

Se o navegador não conectar, confira se o terminal SSH continua aberto e se o comando iniciou sem erro de porta ocupada. Quem tem acesso à VM pode verificar diretamente `curl -I http://127.0.0.1:18000/` e `curl -I http://127.0.0.1:13000/`. A resposta da tela de login ou o redirecionamento indica que o serviço está atendendo.

### Estrutura Implementada

| Arquivo ou componente | Finalidade |
|---|---|
| `docs/deployment.md` | Guia de CI/CD, deploy, healthchecks e acesso ao Grafana. |
| `docs/troubleshooting-lab9.md` | Registro técnico da parada e recuperação do Search. O diagnóstico e as capturas também estão na [Atividade 2](Lab9-Atv2.md). |
| `prototype/ci-cd/` e `prototype/observability/` | Workflow, scripts de deploy e configuração da composição e da telemetria. |
| Azure staging | Paperless, OCR com Tesseract, Search, OpenSearch, PostgreSQL e Valkey, com os componentes de observabilidade. |

### 1. Deploy e Acesso aos Serviços

O [pipeline #3129787440](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/pipelines/3129787440), do commit `6a5b45b3`, publicou as imagens de Paperless, OCR e Search e executou `deploy-azure-vm` no staging Azure. A inspeção posterior confirmou que os três contêineres usavam a tag `6a5b45b3`.

![Job deploy-azure-vm aprovado](evidencias/Atv1/deploy-azure-vm-passed.jpg)

O Paperless concentra o acesso ao fluxo de documentos. O OCR e o Search operam na rede do Compose, com sondas locais para diagnóstico. O Grafana permanece em `127.0.0.1:13000` na VM, com acesso por túnel SSH. O arquivo privado de configuração da observabilidade fica fora do Git e tem permissão `600`.

```mermaid
flowchart LR
  U["Navegador do avaliador"] -->|"localhost:18000 via SSH"| P["Paperless na VM"]
  P -->|"Upload e processamento pela ACL"| O["OCR / Tesseract"]
  P -->|"Indexação externa"| S["Search / OpenSearch"]
  U -->|"localhost:13000 via SSH"| G["Grafana na VM"]
```

| Serviço | Rota conferida na VM | Resultado após a recuperação |
|---|---|---|
| Paperless | `:18000/api/documents/` | HTTP 401 sem credencial, esperado para a rota protegida. |
| OCR | `:18080/health` | HTTP 200. |
| Search | `:18081/health/ready` | HTTP 200. |
| Grafana | `:13000/api/health` | HTTP 200. |

Os volumes existentes foram preservados. A [análise do incidente](Lab9-Atv2.md#3-troubleshooting-do-search) explica o diagnóstico e a recuperação. O [registro da recuperação](evidencias/Atv3/recuperacao.jsonl) contém os resultados das sondas.

### 2. Fluxo Funcional em Staging

Em **29/11/2026**, no horário de Recife, enviamos um PNG sintético pela API autenticada do Paperless. O OCR devolveu o texto esperado em cerca de quatro segundos. Em seguida, encontramos o mesmo documento na busca do Paperless e na consulta autenticada ao Search.

| Etapa | Resultado observado |
|---|---|
| Upload no Paperless | HTTP 200 na API de envio de documentos. |
| Processamento OCR | Tarefa em `SUCCESS` e texto esperado disponível na API em cerca de quatro segundos. |
| Busca no Paperless | HTTP 200 com o documento no resultado. |
| Busca no microsserviço | HTTP 200 na consulta autenticada ao Search, com o mesmo documento no resultado. |
| Limpeza do teste | HTTP 204 ao excluir o documento sintético pela API. |

A rota pública de busca do monólito estava em modo `legacy`, e a consulta direta ao Search confirmou a indexação externa. A troca da rota pública segue o [runbook de cutover](../../Operations/Cutover-da-Busca-Externa.md).

[Registro do fluxo funcional](evidencias/Atv3/fluxo-funcional.jsonl) · [Correlação com logs e spans](evidencias/Atv2/correlacao-trace.jsonl)

### 3. Métricas e Logs no Ambiente Integrado

![Disponibilidade, indexação e OCR no Grafana](evidencias/Atv2/grafana-dashboard-top.png)

![Logs centralizados no Explore do Grafana](evidencias/Atv2/grafana-loki-explore.png)

[Dashboard completo](evidencias/Atv2/grafana-dashboard-full.png) · [Dashboard, consultas e trace na Atividade 2](Lab9-Atv2.md)

### Como Reproduzir

**Demonstração pelo navegador**

1. No Paperless, envie um PNG sintético com uma frase legível, como **Laboratório Monitoramento**, e aguarde o fim do processamento.
2. Abra os detalhes do documento. Confira se o texto extraído contém a frase da imagem.
3. Pesquise por **Monitoramento** na busca do Paperless e confira se o documento aparece. A consulta autenticada ao microsserviço Search faz parte da validação técnica e está no [registro do teste](evidencias/Atv3/fluxo-funcional.jsonl).
4. Abra o dashboard no Grafana. Atualize o intervalo para os últimos 15 minutos e confira os alvos ativos. No Explore, consulte os eventos de OCR e Search do mesmo período.

**Verificação técnica na VM**

Execute dentro da sessão SSH. As sondas de leitura abaixo podem ser repetidas sem executar outro deploy.

```bash
docker ps --filter label=com.docker.compose.project=capstone-azure-staging \
  --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'

curl -sS -o /dev/null -w 'Paperless: %{http_code}\n' http://127.0.0.1:18000/api/documents/
curl -sS -o /dev/null -w 'OCR: %{http_code}\n' http://127.0.0.1:18080/health
curl -sS -o /dev/null -w 'Search: %{http_code}\n' http://127.0.0.1:18081/health/ready
curl -sS -o /dev/null -w 'Grafana: %{http_code}\n' http://127.0.0.1:13000/api/health
```

**Procedimento de implantação**

O operador executa a validação, o build, os testes e a publicação pelo pipeline da [Atividade 1](Lab9-Atv1.md). O job final aplica a revisão no staging com `deploy-azure.sh --no-build` e executa `healthcheck.sh`. Para manutenção manual, os mesmos scripts são chamados na raiz do checkout do Paperless na VM. A operação usa as variáveis de imagem da revisão aprovada e os arquivos privados do ambiente existente.

```bash
bash prototype/ci-cd/scripts/deploy-azure.sh \
  --no-build --env-file /caminho/do/env-de-staging \
  --observability-env-file /opt/paperless-observability/private/observability.env \
  --timeout 300
```

O caminho do primeiro arquivo deve ser substituído pelo arquivo privado de staging fornecido pelo operador. O procedimento por completo está em [`docs/deployment.md`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/blob/6a5b45b3/docs/deployment.md).

[Atividade 1 — CI/CD](Lab9-Atv1.md) · [Atividade 2 — Observabilidade](Lab9-Atv2.md)
