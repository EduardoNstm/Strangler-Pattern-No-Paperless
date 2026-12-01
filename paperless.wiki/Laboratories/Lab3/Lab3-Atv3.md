# Laboratório 3 — Atividade 3: Planejamento de Migração Segura e Incremental

## 1. Introdução e Contexto

Esta atividade formaliza o **Planejamento de Migração Segura e Incremental** da funcionalidade de OCR do monólito Paperless-ngx para um microsserviço independente, aplicando o padrão **Strangler Fig** (*Martin Fowler*) suportado por uma **Anti-Corruption Layer (ACL)**.

A estratégia foi desenhada com base nas descobertas e validações das etapas anteriores:
1. **Atividade 1:** Mapeamento de 16 pontos de interação legados (`I-01` a `I-16`), matriz de fronteiras e dependências, e desenho inicial do fluxo ponta a ponta (*upload → Celery → consumer → parser → persistência → Tantivy*).
2. **Atividade 2:** Implementação e validação da Prova de Conceito (PoC) da ACL (`packages/paperless-ocr-acl/`) integrada ao adaptador do monólito (`src/documents/consumer.py`) e ao serviço simulado (`services/ocr-mock/`), comprovada por suíte automatizada de 13 testes aprovados (E2E e contratos).

Com o isolamento arquitetural comprovado na PoC, esta Atividade 3 estabelece:
- A **formalização rigorosa das interfaces e contratos de integração** (OpenAPI 3.1.0, cabeçalhos, validações, ciclo de vida assíncrono e segurança).
- O **roteiro incremental de migração (Roadmap)** em 6 fases com critérios de entrada/saída mensuráveis, metas da Fase 1, marcos de entrega (*milestones*), métricas de observabilidade e protocolos operacionais de reversão (*rollback*).

---

## 2. Formalização das Interfaces e Contratos

A fronteira entre o monólito Paperless-ngx e o microsserviço OCR é governada por contratos explícitos e versionados, assegurando que o monólito não dependa de estruturas internas do serviço externo e vice-versa.

```mermaid
flowchart LR
    subgraph Monolito["Paperless-ngx (Worker Celery)"]
        Consumer["ConsumerPlugin"] -->|"ParserProtocol (Python in-process)"| ACL["Anti-Corruption Layer\n(paperless-ocr-acl)"]
    end

    subgraph Rede["Fronteira de Rede Segura"]
        ACL == "HTTP REST v1\nMultipart + JSON\nBearer de Serviço" ==> OCR["Microsserviço OCR\n(Independente)"]
    end

    subgraph Persistencia["Armazenamento & Domínio (Monólito)"]
        Consumer -->|"ORM / Transação"| DB[("PostgreSQL")]
        Consumer -->|"Filesystem"| Media[("Storage")]
        Consumer -->|"Signals"| Index[("Tantivy")]
    end
```

### 2.1 Contrato Interno no Monólito (`ParserProtocol`)

A ACL reside no mesmo processo do worker de ingestão e implementa rigorosamente a interface legada `ParserProtocol` de `src/paperless/parsers/__init__.py`:

```python
class ParserProtocol(Protocol):
    def get_text(self) -> str | None: ...
    def get_date(self) -> datetime.date | None: ...
    def get_archive_path(self) -> Path | None: ...
    def get_thumbnail(self) -> Path | None: ...
    def get_page_count(self) -> int | None: ...
    def parse(self, document_path: Path, mime_type: str, file_name: str | None = None) -> None: ...
```

**Benefício de Isolamento:** O `ConsumerPlugin` do monólito orquestra workflows, permissões, persistência transacional e indexação Tantivy consumindo a interface que já conhece. Nenhuma chamada HTTP, lógica de rede ou estrutura de dados remota vaza para o código central do Paperless.

---

### 2.2 Contrato Remoto HTTP REST (`Contrato OCR v1`)

O contrato remoto do microsserviço é versionado (`contract_version: "1"`) e formalizado em conformidade com o padrão **OpenAPI 3.1.0** (publicado em `services/ocr-mock/openapi.json`). 

A comunicação é baseada no padrão de **requisição assíncrona baseada em jobs** (*Asynchronous Job Polling*), ideal para cargas computacionalmente intensivas como OCR.

#### Sumário dos Endpoints

| Método | Endpoint | Papel no Ciclo de Vida | Autenticação | Formato Payload / Retorno |
| :--- | :--- | :--- | :--- | :--- |
| `GET` | `/health` | Liveness e readiness check | Nenhuma | JSON `{ "status": "ok" }` |
| `POST` | `/v1/ocr-jobs` | Submissão de job de OCR | Bearer Token de serviço | `multipart/form-data` → `202 Accepted` |
| `GET` | `/v1/ocr-jobs/{operation_id}` | Consulta de status e metadados | Bearer Token de serviço | JSON do status/resultado (`OcrResult`) |
| `GET` | `/v1/ocr-jobs/{operation_id}/artifacts/{id}` | Download do PDF pesquisável | Bearer Token de serviço | Stream binário (`application/pdf`) |
| `DELETE` | `/v1/ocr-jobs/{operation_id}` | Cancelamento emergencial (*To-Be*) | Bearer Token de serviço | `202 Accepted` ou `200 OK` |
| `POST` | `/v1/shadow-comparisons` | Submissão para modo Shadow (*To-Be*) | Bearer Token de serviço | `multipart/form-data` com original e ref local |

---

### 2.3 Detalhamento dos Endpoints e Estruturas de Dados

#### 1. Submissão do Job: `POST /v1/ocr-jobs`
A ACL envia o arquivo e suas opções em uma requisição `multipart/form-data`:
- **Parte `document` (binário):** Stream dos bytes do arquivo original (`application/pdf`, `image/png` ou `image/jpeg`).
- **Parte `options` (`application/json`):** Objeto com opções de OCR:
  ```json
  {
    "contract_version": "1",
    "mime_type": "application/pdf",
    "filename": "fatura-outubro.pdf",
    "produce_archive": true,
    "ocr_mode": "AUTO",
    "language": "por",
    "correlation_id": "54b242ff-c1b9-4663-b10c-89e8de97f050",
    "task_id": "54b242ff-c1b9-4663-b10c-89e8de97f050"
  }
  ```
- **Cabeçalhos Técnicos Mandatórios:**
  - `Authorization: Bearer <service_token>`: Credencial de serviço (lida de variável de ambiente / secret store).
  - `Idempotency-Key: <task_id>`: O ID único da tarefa Celery é propagado como chave de idempotência. Se o Celery reenviar a tarefa por timeout de worker, o microsserviço reconhece a chave e não reprocessa o arquivo.
  - `X-Correlation-ID: <task_id>`: Propagação de rastreamento distribuído ponta a ponta.

**Resposta de Sucesso (`202 Accepted`):**
```json
{
  "contract_version": "1",
  "operation_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "status": "accepted",
  "request_id": "req-8f2c31",
  "expires_at": "2026-10-18T12:30:00Z"
}
```

#### 2. Consulta de Estado: `GET /v1/ocr-jobs/{operation_id}`
A ACL realiza polling controlado com backoff exponencial.

**Ciclo de Estados:**
```mermaid
stateDiagram-v2
    [*] --> accepted: POST /v1/ocr-jobs
    accepted --> queued: Enfileirado no serviço OCR
    queued --> running: Engine inicia OCR
    running --> completed: Sucesso na extração
    running --> failed: Erro irrecuperável / timeout
    running --> cancel_requested: DELETE solicitado
    cancel_requested --> cancelled: Interrupção confirmada
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
```

- **Estados Não-Terminais:** `accepted`, `queued`, `running`, `cancel_requested`.
- **Estados Terminais:** `completed`, `failed`, `cancelled`.

**Resposta de Conclusão (`200 OK`):**
```json
{
  "contract_version": "1",
  "operation_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "status": "completed",
  "expires_at": "2026-10-18T13:00:00Z",
  "text": "Texto completo extraído pelo OCR...",
  "date": "2026-10-15T00:00:00Z",
  "page_count": 3,
  "engine": "tesseract-ocr-service",
  "engine_version": "5.3.0",
  "warnings": [],
  "artifacts": [
    {
      "id": "pdf-archive",
      "media_type": "application/pdf",
      "size_bytes": 1048576,
      "sha256": "4a5e1e...b8f1",
      "expires_at": "2026-10-18T13:00:00Z"
    }
  ]
}
```

#### 3. Obtenção do Artefato: `GET /v1/ocr-jobs/{operation_id}/artifacts/{id}`
- Responde com stream binário `application/pdf`.
- **Cabeçalhos de Verificação:**
  - `Content-Length`: Tamanho exato em bytes.
  - `Digest: sha-256=<base64_ou_hex>`: Checksum para validação antes de gravar no disco.
- **Validações de Integridade pela ACL:**
  1. Leitura dos magic bytes iniciais (`%PDF`).
  2. Validação estrita do SHA-256 recebido contra o declarado.
  3. Checagem de limite máximo de tamanho configurado antes de persistir em arquivo temporário local.

---

### 2.4 Padronização de Erros e Códigos HTTP

A auditoria e a execução da PoC (Atividade 2) registraram a necessidade de alinhar os códigos de erro do serviço ao design canônico. O contrato estabelece:

| HTTP Status | Código Canônico | Descrição | Ação da ACL |
| :--- | :--- | :--- | :--- |
| **400 Bad Request** | `INVALID_OPTIONS` | Payload JSON malformado ou campos obrigatórios ausentes | Erro irrecuperável. Lança `ParseError`. Sem retry. |
| **401 Unauthorized** | `AUTH_FAILED` | Token de serviço inválido ou ausente | Falha de infraestrutura. Notifica operador e interrompe. |
| **409 Conflict** | `IDEMPOTENCY_CONFLICT` | Mesma `Idempotency-Key` reutilizada com payload ou hash de bytes diferente | Rejeição imediata para evitar inconsistência de dados. |
| **413 Content Too Large** | `FILE_TOO_LARGE` | Documento ultrapassa o limite permitido (ex.: > 10 MiB) | Encaminha para processamento local se permitido, ou lança `ParseError`. |
| **415 Unsupported Media Type** | `UNSUPPORTED_MEDIA` | Formato não suportado (ex.: HEIC, TIFF fora de escopo) | Roteia para parser legado local ou gera `reason_code=MIME_UNSUPPORTED`. |
| **422 Unprocessable Content** | `CORRUPT_DOCUMENT` | Arquivo danificado, protegido por senha ou sem páginas legíveis | Lança `ParseError` específico com causa raiz. |
| **429 Too Many Requests** | `RATE_LIMITED` | Capacidade máxima da engine OCR atingida | Backoff respeitando o header `Retry-After`. |
| **500 / 503 Service Error** | `ENGINE_ERROR` | Falha transitória na engine OCR | Retry finito e controlado com a mesma `Idempotency-Key`. |
| **504 Gateway Timeout** | `DEADLINE_EXCEEDED` | Processamento ultrapassou o timeout limite da operação | Fallback para local apenas se política expressa autorizar. |

**Estrutura Padronizada do Corpo de Erro (`application/json`):**
```json
{
  "code": "UNSUPPORTED_MEDIA",
  "message": "Tipo de mídia 'image/heic' não suportado pelo serviço OCR v1",
  "retryable": false,
  "request_id": "req-991204",
  "correlation_id": "54b242ff-c1b9-4663-b10c-89e8de97f050"
}
```

---

### 2.5 Fluxos de Autenticação e Fronteiras de Segurança

```mermaid
sequenceDiagram
    autonumber
    actor User as Usuário / Cliente
    participant Web as Monólito (Web/API)
    participant Worker as Worker (Celery)
    participant ACL as Anti-Corruption Layer
    participant OCR as Microsserviço OCR

    User->>Web: POST /api/documents/post_document/<br/>(Cookie de sessão / Token IAM Paperless)
    Note over Web: Autenticação & Autorização do Usuário.<br/>Permissões de documento validadas.
    Web->>Worker: Enfileira task 'consume_file' (task_id)
    Worker->>ACL: Invoca parse(Path, MIME)
    Note over ACL: Obtém credencial de serviço de ENV/Vault.<br/>Não repassa dados do usuário.
    ACL->>OCR: POST /v1/ocr-jobs<br/>(Authorization: Bearer <service_token>)<br/>(Idempotency-Key: task_id)
    Note over OCR: Valida credencial de serviço.<br/>Nenhum vínculo com permissões de usuário.
    OCR-->>ACL: 202 Accepted (operation_id)
```

**Regras Fundamentais de Segurança e Privacidade:**
1. **Identidade do Usuário Não Atravessa a Rede:** O microsserviço OCR não possui conceito de usuário, papéis (*roles*) ou grupos. Toda autenticação e autorização permanece no monólito Paperless.
2. **Credencial de Serviço (*Workload Identity*):** A comunicação monólito → microsserviço usa Bearer Token de serviço ou certificados mTLS gerenciados via Secret Store, com rotação programada.
3. **Privacidade de Logs:** O microsserviço e a ACL nunca registram o conteúdo do texto extraído ou os bytes do arquivo em logs de execução. Logs contêm apenas `task_id`, `correlation_id`, códigos de retorno, tempos de execução e volumetria.
4. **Isolamento de Persistência:** O microsserviço OCR **não** possui conexão com o banco de dados PostgreSQL, com o broker Redis nem com o volume de armazenamento permanente do Paperless.

---

## 3. Planejamento Incremental (Strangler Fig Roadmap)

A substituição do mecanismo legado pelo microsserviço OCR segue rigorosamente o padrão **Strangler Fig**, garantindo que o sistema continue 100% operacional durante todas as etapas, com risco zero de regressão catastrófica.

```mermaid
gantt
    title Roadmap da Extração do Módulo OCR (Strangler Fig)
    dateFormat  YYYY-MM-DD
    section Fase 1
    Baseline e Contrato Legado              :done, f1, 2026-10-01, 2026-10-08
    section Fase 2
    ACL In-Process (Modo LOCAL)             :done, f2, 2026-10-08, 2026-10-12
    section Fase 3
    Serviço Independente & PoC              :done, f3, 2026-10-12, 2026-10-18
    section Fase 4
    Modo Shadow & Comparador de Qualidade   :active, f4, 2026-10-19, 2026-11-02
    section Fase 5
    Rollout Canary e Expansão Gradual       :f5, 2026-11-03, 2026-11-24
    section Fase 6
    Descomissionamento do Legado            :f6, 2026-11-25, 2026-12-10
```

---

### 3.1 Roteiro Geral das Fases de Migração

| Fase | Escopo e Objetivos | Critérios de Entrada | Critérios de Saída / Gates Mensuráveis | Mecanismo de Reversão / Rollback |
| :--- | :--- | :--- | :--- | :--- |
| **1. Baseline Reproduzível** | Mapeamento exato do runtime legado, tempos de resposta, taxas de erro e criação de corpus anotado de teste. | Acesso ao código e ambiente de homologação. | Baseline de latência p50/p95/p99 documentado; corpus representativo com PDFs e imagens aprovado. | Manutenção estrita do comportamento legado sem alterações. |
| **2. ACL Compatível In-Process** | Desenvolvimento do pacote `paperless-ocr-acl` executando 100% local (`MODO LOCAL`), encapsulando OCRmyPDF/Tesseract sem chamadas de rede. | Fase 1 homologada e arquitetura da ACL aprovada. | Paridade absoluta de resultados; cobertura de testes unitários > 90%; zero impacto em produção. | Desativar feature flag (`PAPERLESS_OCR_ACL_ENABLED=false`). |
| **3. Serviço Independente em Teste (PoC Concluída)** | Construção do serviço OCR mock independente, contrato OpenAPI 3.1, Docker isolado e testes E2E monólito ↔ mock. | Fase 2 homologada e infraestrutura de rede isolada disponível. | **Atendido na Atv. 2:** 13 testes aprovados; correlação de `task_id`; geração e persistência correta de PDF e texto. | Acesso restrito a ambiente de testes isolado (`docker-compose.ocr-poc-integration.yml`). |
| **4. Modo Shadow (Validação Silenciosa)** | Roteamento em segundo plano: o OCR local processa e persiste; a ACL envia cópia assíncrona ao microsserviço real para comparação sem persistência. | Engine OCR real implantada; comparador de texto e PDF funcional. | 10.000 documentos comparados com paridade de texto ≥ 98%; zero gravação duplicada no DB/Storage. | Desligar modo shadow via flag (`OCR_SHADOW_MODE=false`). O fluxo principal nunca é afetado. |
| **5. Canary e Expansão de Coorte** | Roteamento primário para o microsserviço em lotes incrementais (10% → 25% → 50% → 100% do tráfego elegível). | Fase 4 estável; dashboards de observabilidade e alertas on-call operantes. | Taxa de erro < 0,1%; latência compatível com baseline; persistência única confirmada em 100% dos casos. | `remote_admission=OFF` bloqueia novas tarefas; tarefas ativas recebem `execution_override=LOCAL`. |
| **6. Descomissionamento Condicionado** | Remoção dos binários pesados (Tesseract, OCRmyPDF, qpdf) da imagem oficial do Paperless-ngx. | 30 dias contínuos em 100% no microsserviço sem incidentes de indisponibilidade. | Redução drástica do tamanho da imagem Docker do monólito (~400MB); documentação e runbooks de operação aprovados. | Manter imagem de rollback arquivada com suporte a reativação emergencial. |

---

### 3.2 Priorização e Escopo da Fase 1 da Migração

A primeira etapa produtiva do microsserviço foca no caminho crítico mais comum, limitando o raio de explosão (*blast radius*):

#### O que ENTRA no escopo inicial:
1. **Tipos MIME Suportados:**
   - `application/pdf` (documentos nativos e escaneados).
   - `image/png` e `image/jpeg`.
2. **Modo de Operação:** Exclusivamente `OCR_MODE = "AUTO"`.
3. **Limite de Tamanho:** Arquivos com até **10 MiB** (validação local pré-rede pela ACL).
4. **Vencedor do Registry Legado:** Apenas requisições onde o `ParserRegistry` eleger o `RasterisedDocumentParser` (Tesseract) como vencedor.
5. **Autenticação:** Token de serviço com validação por header Bearer.

#### O que FICA FORA (preservado no legado):
1. **Azure Document Intelligence (`RemoteDocumentParser`):** Mantém sua pontuação (score 20) e precedência intacta. Documentos direcionados ao Azure não são interceptados pela ACL nesta fase.
2. **Formatos Especializados:** TIFF multipágina, HEIC, documentos Office (`.docx`, `.odt`), mensagens de e-mail (`.eml`). Permanecem atendidos pelos seus respectivos parsers built-in.
3. **Diretiva `allow_remote=False`:** Respeito absoluto à diretiva de privacidade do Paperless. Se o usuário ou workflow desabilitar OCR remoto, a ACL é estritamente ignorada.

---

### 3.3 Marcos de Entrega (*Milestones*) e Critérios de Sucesso

```mermaid
timeline
    title Marcos Estratégicos de Entrega
    Milestone M1 : Conclusão da PoC da ACL : 13 testes aprovados : Integração E2E funcional
    Milestone M2 : Alinhamento de Contrato & Contêiner Real : Códigos 415/413 : Estados queued e running : Suporte a streaming
    Milestone M3 : Homologação em Modo Shadow : Comparador assíncrono : Validação de paridade > 98%
    Milestone M4 : Entrada em Produção (Canary) : Rollout gradual : Rastreabilidade distribuída : Rollback testado
    Milestone M5 : Encerramento da Migração : Desativação do Tesseract local : Redução da imagem do monólito
```

| Marco | Meta Técnica Principal | Dependências | Critério de Sucesso (Definition of Done) |
| :--- | :--- | :--- | :--- |
| **M1: PoC Concluída** | Provar isolamento da ACL e viabilidade do contrato v1. | Nenhuma | 13 testes aprovados; ponta a ponta correlacionado com `task_id`; texto e PDF persistidos. *(Concluído)* |
| **M2: Alinhamento de Contrato** | Substituir o mock por serviço OCR real (ou mock avançado com estados temporais e streaming). | Conclusão de M1 | Retorno estrito de 415 para MIME inválido; estados `queued` e `running` com atraso; streaming de arquivos > 10 MiB. |
| **M3: Homologação Shadow** | Validar acurácia e integridade do OCR remoto contra produção real sem risco de corrupção. | M2 concluído; infra de storage temporário | Zero escritas duplicadas no monólito; taxa de divergência textual inferior a 2% no corpus de validação. |
| **M4: Rollout Canary** | Migrar tráfego real progressivamente para o microsserviço. | M3 concluído; dashboards e alertas operantes | Tráfego em 10% → 50% → 100% sem degradação de p95; circuit breaker e rollback operacional exercitados em homologação. |
| **M5: Encerramento** | Desacoplamento definitivo e limpeza do monólito. | 30 dias de M4 em 100% de estabilidade | Dependências locais do Tesseract removidas da imagem do worker; pipeline de CI/CD independente consolidado. |

---

### 3.4 Estratégias de Validação e Monitoramento Progressivo

A integridade do sistema é garantida por monitoramento contínuo em dashboards Prometheus/Grafana e OpenTelemetry:

```mermaid
flowchart TD
    subgraph Metricas["Métricas de Observabilidade (SLIs)"]
        M1["Taxa de Erro HTTP / Celery\n(Alvo: < 0,1%)"]
        M2["Latência p95 / p99 por Página\n(Alvo: ≤ Baseline Tesseract)"]
        M3["Integridade de PDF e Checksum\n(Alvo: 100% SHA-256 válido)"]
        M4["Uso de Recursos no Worker\n(Redução de CPU/Memória)"]
    end

    subgraph Acoes["Ações Automáticas"]
        Alert["Alerta Crítico On-Call"]
        Circuit["Circuit Breaker Automático"]
        Fallback["Rollback para OCR Legado"]
    end

    M1 -- "> 1% em 5 min" --> Circuit
    M2 -- "> 2x Baseline" --> Alert
    M3 -- "Checksum Mismatch" --> Fallback
```

1. **SLIs / SLOs de Migração:**
   - **Disponibilidade:** 99,9% de requisições de OCR atendidas sem falha não recuperável.
   - **Latência de Extração:** Latência média por página não pode exceder o tempo do Tesseract local em mais de 15%.
   - **Integridade de Artefato:** 100% dos PDFs pesquisáveis baixados devem bater com o hash SHA-256 e passar no teste de leitura do `pdfminer`/`pypdf`.
2. **Monitoramento de Transações Não-Atômicas:**
   - O monólito executa a persistência em fases (DB ORM → Signals → Tantivy → Cópia de arquivos no filesystem). A telemetria monitorará eventos `ocr_acl_parse` para detectar qualquer falha intermediária e garantir que arquivos temporários (*scratch*) sejam purgados sem gerar órfãos.

---

### 3.5 Estratégia de Reversão e Rollback Operacional

Caso ocorra degradação do serviço OCR, indisponibilidade de rede ou corrupção de artefatos, o procedimento de reversão atua em **três níveis de contenção**:

```mermaid
flowchart TD
    Incidente["Incidente Detectado:\nFalhas na Engine OCR / Timeout"] --> Nivel1["Nível 1: Bloqueio Global de Admissão\nDesativar Feature Flag (PAPERLESS_OCR_ACL_ENABLED=false)"]
    Nivel1 --> NovasTasks["Novas tarefas voltam imediatamente ao Tesseract local"]

    Incidente --> Nivel2["Nível 2: Tarefas Celery em Andamento\nCompare-and-set: execution_override = LOCAL"]
    Nivel2 --> LocalFallback["Executa Tesseract local na mesma tarefa antes da persistência"]

    Incidente --> Nivel3["Nível 3: Jobs Remotos Já Aceitos\nEnvio de DELETE /v1/ocr-jobs/{id}"]
    Nivel3 --> StatusCheck{"Estado terminal\nconfirmado?"}
    StatusCheck -- Sim --> Descarta["Descarta resposta remota e conclui via Tesseract"]
    StatusCheck -- Não / Timeout --> Suspende["Suspende tarefa para reconciliação manual\n(Impede persistência concorrente dupla)"]
```

#### Protocolo de Reversão Operacional Passo a Passo:
1. **Passo 1 — Corte de Admissão Imediato:**
   - Alterar a variável de ambiente ou feature flag central:
     ```bash
     PAPERLESS_OCR_ACL_ENABLED=false
     ```
   - Efeito: 100% das novas requisições de ingestão deixam de invocar a ACL e voltam diretamente ao `RasterisedDocumentParser` local. Tempo de propagação: imediato (ou em segundos via reload do Celery).
2. **Passo 2 — Tratamento de Tarefas em Voo (*In-Flight*):**
   - Para tarefas Celery já enfileiradas mas cuja submissão HTTP ao OCR ainda não ocorreu, o worker detecta a flag desligada, registra `execution_override=LOCAL` e processa localmente sem reexecutar preflight nem reenfileirar.
3. **Passo 3 — Cancelamento de Jobs Remotos Aceitos:**
   - A ACL emite uma chamada `DELETE /v1/ocr-jobs/{operation_id}` para cancelar a execução remota de forma idempotente.
   - **Regra de Ouro da Persistência:** Nunca persistir resultado parcial ou concorrente. Se o cancelamento for confirmado, processa localmente; se o status for incerto, a tarefa é pausada para reconciliação assistida por runbook operacional.
4. **Passo 4 — Integridade do Banco e Storage:**
   - Como a persistência no monólito só ocorre **após** a entrega completa do texto e validação do SHA-256 do PDF, um aborto do OCR remoto antes da entrega deixa o banco de dados e o storage em estado perfeitamente limpo, bastando a exclusão dos arquivos temporários de scratch.

---

## 4. Conclusão da Atividade

A formalização da Atividade 3 consolida um **plano de transição seguro, reversível e incremental** para a extração do módulo de OCR do Paperless-ngx. 

Ao combinar:
1. O desacoplamento estrito garantido pela **Anti-Corruption Layer**;
2. Contratos REST baseados em **OpenAPI 3.1.0** com idempotência e validação criptográfica;
3. O roteamento gradual do **Strangler Fig** sustentado por modos Shadow, Canary e fallback instantâneo por feature flag;

o projeto assegura que a modernização da arquitetura ocorra sem qualquer interrupção do negócio, preservando a autoridade de domínio do monólito e estabelecendo uma base sólida para a independência do serviço de OCR.

---

## 5. Referências e Artefatos Vinculados

- **Diagrama C4 Nível 2 Formal:** [Diagrams/C4/C4-Nivel2-OCR-ACL.md](../../Diagrams/C4/C4-Nivel2-OCR-ACL.md)
- **Documentação da PoC (Atividade 2):** [Laboratories/Lab3/Lab3-Atv2.md](Lab3-Atv2.md)
- **Contrato OpenAPI 3.1.0:** Repositório OCR, `services/ocr-mock/openapi.json`
- **Código da ACL:** Repositório OCR, `packages/paperless-ocr-acl/`
- **Adaptador no Monólito:** Repositório Paperless, `src/documents/consumer.py`
- **Suíte de Testes Automatizados E2E:** Repositório Paperless, `tests/integration/test_ocr_acl_e2e.py`
- **Backlog Rastreável e Tarefas:** Repositório OCR, `docs/specs/ocr-extraction/05-tasks.md`
