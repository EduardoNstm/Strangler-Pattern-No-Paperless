# Fluxos de Interação e Sequência: Upload e Processamento de Documentos (Legado vs. Modernizado)

## 1. Visão Geral

Este documento compõe a **documentação arquitetural oficial** do projeto Capstone de modernização do **Paperless-ngx** (Grupo 2), detalhando visualmente e analiticamente como o fluxo de upload e ingestão de documentos opera em dois contextos:
1. **Sistema Legado (`As-Is`):** Arquitetura monolítica fortemente acoplada, coordenada por orquestração linear em processo (`ConsumerPlugin`) e subprocessos locais nativos (`Tesseract` / `OCRmyPDF`), complementada por coreografia interna em memória (`Django Signals`).
2. **Sistema Modernizado (`To-Be`):** Arquitetura distribuída orientada aos princípios do *Twelve-Factor App* e ao padrão *Strangler Fig*, combinando **Orquestração** (no controle transacional do `ConsumerPlugin` e na mediação síncrona/polling da `Anti-Corruption Layer - ACL`) com **Coreografia Orientada a Eventos** (no desacoplamento do upload via fila `default_tasks` e na indexação textual assíncrona via `search_index_events` consumida pelo Microsserviço de Busca).

> **Estado de implementação.** A ACL e o microsserviço de OCR já existem em código e são exercitados por testes de contrato. O Microsserviço de Busca, a fila `search_index_events` e o armazenamento de objetos são destino arquitetural e ainda não foram implementados. O microsserviço de OCR **não** consome fila: ele é alcançado apenas pelo contrato HTTP da ACL e executa o reconhecimento em thread interna.

---

## 2. Síntese Comparativa: Orquestração vs. Coreografia no Capstone

| Subsistema / Fluxo | Padrão Dominante | Mecanismo de Comunicação | Justificativa Arquitetural |
| :--- | :--- | :--- | :--- |
| **Recepção de Upload (`PostDocumentView` / Consumidores de Pasta e E-mail)** | **Coreografia** | Mensageria assíncrona (`Valkey/Redis` — fila `default_tasks`) | Desacopla a borda HTTP do processamento pesado de imagem/CPU. O servidor web grava o arquivo em área temporária (`SCRATCH_DIR`), publica o evento da tarefa e responde imediatamente `200 OK` com o UUID da task. |
| **Pipeline de Ingestão Documental (`ConsumerPlugin`)** | **Orquestração** | Coordenação sequencial in-process + Transação ACID (`transaction.atomic`) | A criação de um documento exige consistência atômica entre validação de duplicidade (MD5), execução do parser, gravação de metadados/IAM no PostgreSQL e persistência física no armazenamento. Caso ocorra falha, o orquestrador executa rollback completo e limpeza do sandbox. |
| **Camada Anticorrupção (`paperless-ocr-acl` ↔ Serviço de OCR)** | **Orquestração** | HTTP REST v1 (`POST /v1/ocr-jobs`, Polling `GET` com backoff exponencial, `GET` artefato com validação SHA-256) | O worker de ingestão necessita do texto extraído e do PDF pesquisável antes de concluir a transação relacional do documento. A ACL orquestra o envio multipart com `Idempotency-Key` e gerencia retries em falhas transitórias (`502/503/504`). A escolha entre rota remota e parser legado é anterior à ACL: quem decide é `route_to_acl_if_eligible`, que devolve uma classe de parser ou outra. Depois de selecionada, a ACL não cai para o Tesseract local. |
| **Indexação de Busca Legada (`document_consumption_finished`)** | **Coreografia (In-Process)** | Eventos em memória (`Django Signals` — padrão *Observer*) | Permite que pós-processamentos (atualização do índice Tantivy local, regras de workflow e notificações) reajam ao término do consumo sem acoplar o código do indexador ao núcleo do `ConsumerPlugin`. |
| **Indexação de Busca Modernizada (`search_index_events`)** | **Coreografia (Event-Driven)** | Mensageria assíncrona (`Valkey/Redis` — canal de eventos `search_index_events`) | Elimina a contenção de travas de arquivo (*file locks*) do Tantivy no monólito. O monólito apenas publica o evento de documento persistido, e o Microsserviço de Busca, sobre PostgreSQL 16 com pgvector, consome a fila autonomamente sob o padrão *Single-Writer*. |
| **Consultas de Busca do Usuário (`SPA` → `Web/API` → `Search Service`)** | **Orquestração** | Chamada direta síncrona (`HTTP GET` na porta `8081`) | Consultas interativas de usuários exigem resposta imediata (*Multi-Reader*) combinada com validação de permissões de acesso em nível de objeto (`django-guardian` / IAM) no banco PostgreSQL. |

---

## 3. Diagramas do Sistema Legado (`As-Is`)

### 3.1 Diagrama de Interação de Serviços (Inspirado no Padrão Saga) — Sistema Legado

No modelo legado, o envio de um documento dispara uma mensagem inicial no broker, mas todo o ciclo de processamento subsequente concentra-se de maneira monolítica sob o comando direto do `ConsumerPlugin`:

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 250, "nodeSpacing": 35, "rankSpacing": 45}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart TB
    actor(["<b>Usuário / Cliente</b><br/>(SPA Angular / REST Client)"])

    subgraph LEGACY_MONOLITH["<b>Monólito Paperless-ngx (Ambiente Único / Acoplado)</b>"]
        direction TB
        api["<b>Web / API (Django)</b><br/>PostDocumentView"]
        ch_celery[("<b>Canal Celery (Valkey/Redis)</b><br/>Fila única de tarefas")]
        orchestrator["<b>ConsumerPlugin (Worker Celery)</b><br/>&lt;&lt;Saga Orchestrator Local&gt;&gt;<br/>Coordena ciclo de vida e rollback"]
        registry["<b>ParserRegistry</b><br/>Seleção por MIME e Score"]
        tesseract["<b>RasterisedDocumentParser</b><br/>Subprocessos nativos locais:<br/>Tesseract + OCRmyPDF + Ghostscript"]
        sig_bus(("<b>Django Signals</b><br/>document_consumption_finished"))
        tantivy_local["<b>Módulo de Busca Embutido</b><br/>Tantivy Local (File Locks)"]
    end

    subgraph INFRA_LEGACY["<b>Persistência Local e Relacional</b>"]
        direction LR
        pg[("<b>PostgreSQL</b><br/>Metadados + IAM")]
        fs[("<b>Filesystem Local</b><br/>SCRATCH_DIR / originals / archive")]
    end

    actor -- "① POST /api/documents/post_document/<br/>(Multipart Upload)" --> api
    api -- "② Grava temporário em SCRATCH_DIR" --> fs
    api -- "③ Publica task consume_file(path)" --> ch_celery
    ch_celery -. "④ Consome task assíncrona" .-> orchestrator
    orchestrator -- "⑤ Consulta parser elegível" --> registry
    orchestrator -- "⑥ Invoca subprocesso bloqueante de CPU" --> tesseract
    tesseract -- "⑦ Lê/escreve PDF no sandbox local" --> fs
    orchestrator -- "⑧ Abre transaction.atomic e grava Document" --> pg
    orchestrator -- "⑨ Move PDF/original para archive/originals" --> fs
    orchestrator -. "⑩ Emite evento em memória (Signal)" .-> sig_bus
    sig_bus -. "⑪ Reage ao evento e atualiza índice em disco" .-> tantivy_local
    tantivy_local -- "⑫ Disputa lock de escrita no volume local" --> fs

    classDef actorStyle fill:#08427b,stroke:#052e56,color:#fff
    classDef monolithStyle fill:#1168bd,stroke:#0b4884,color:#fff
    classDef orcStyle fill:#d9534f,stroke:#a94442,color:#fff
    classDef channelStyle fill:#5c6b73,stroke:#2b2d42,color:#fff
    classDef storageStyle fill:#34495e,stroke:#2c3e50,color:#fff

    class actor actorStyle
    class api,registry,tesseract,tantivy_local monolithStyle
    class orchestrator orcStyle
    class ch_celery,sig_bus channelStyle
    class pg,fs storageStyle
```

### 3.2 Diagrama de Sequência Completo — Upload de Documento no Sistema Legado (`As-Is`)

```mermaid
%%{init: {"sequence": {"mirrorActors": false, "messageSpacing": 35}, "themeVariables": {"fontSize": "14px"}}}%%
sequenceDiagram
    autonumber
    actor User as Usuário / SPA
    participant Web as Web / API (PostDocumentView)
    participant FS as Filesystem Local (Scratch / Media)
    participant Broker as Broker Valkey/Redis (Fila Celery)
    participant Worker as Worker Celery (ConsumerPlugin)
    participant Registry as ParserRegistry
    participant Tess as Tesseract / OCRmyPDF (Subprocesso Local)
    participant DB as PostgreSQL (ORM Django)
    participant Signal as Django Signals + Tantivy Local

    Note over User,Broker: 1. Coreografia na Borda de Entrada (Recepção Assíncrona)
    User->>Web: POST /api/documents/post_document/ (Multipart file)
    activate Web
    Web->>Web: Valida sessão/token IAM e metadados básicos
    Web->>FS: Grava binário temporário em SCRATCH_DIR
    Web->>Broker: Enfileira task consume_file(ConsumableDocument,Metadata)
    Web-->>User: 200 OK {"task_id": "<uuid>"}
    deactivate Web

    Note over Broker,FS: 2. Orquestração Monolítica Centralizada (ConsumerPlugin)
    Broker--)Worker: Entrega mensagem consume_file ao worker disponível
    activate Worker
    Worker->>Worker: Executa Preflight (valida MIME, calcula MD5 contra duplicatas)
    Worker->>FS: Cria diretório sandbox temporário isolado
    Worker->>Registry: get_parser_class_for_mime_type(mime_type)
    Registry-->>Worker: Retorna RasterisedDocumentParser (maior score)

    Worker->>Tess: parser.parse(document_path, mime_type) via subprocess.run
    activate Tess
    Note over Tess: Acoplamento severo: consome CPU/RAM do mesmo container do monólito
    Tess->>FS: Gera PDF/A pesquisável e extrai texto no sandbox
    Tess-->>Worker: Retorna texto extraído, archive_path e thumbnail
    deactivate Tess

    alt Falha no Subprocesso de OCR ou Arquivo Corrompido
        Worker->>FS: Remove diretório sandbox temporário (Cleanup)
        Worker->>DB: Registra PaperlessTask com status FAILURE
    else Sucesso no Reconhecimento Óptico
        Worker->>DB: Inicia bloco transaction.atomic()
        activate DB
        Worker->>DB: Cria registro Document, aplica tags, correspondente e permissões IAM
        DB-->>Worker: Commit relacional concluído
        deactivate DB

        Worker->>FS: Move original e archive PDF para diretórios definitivos + valida SHA-256

        Note over Worker,Signal: 3. Coreografia Interna em Memória (Django Signals)
        Worker-)Signal: Emite sinal document_consumption_finished.send(document)
        activate Signal
        Signal->>FS: Adquire file lock e atualiza índice invertido Tantivy no disco local
        Signal->>DB: Executa regras automáticas de Workflows e notificações
        deactivate Signal

        Worker->>FS: Limpa diretório sandbox temporário
        Worker->>DB: Atualiza PaperlessTask para status SUCCESS
    end
    deactivate Worker
```

---

## 4. Diagramas do Sistema Modernizado (`To-Be`)

### 4.1 Diagrama de Interação de Serviços (Inspirado no Padrão Saga) — Sistema Modernizado

Na arquitetura modernizada, o fluxo combina **Orquestração** (no controle transacional do `ConsumerPlugin` e na comunicação da `ACL` com o Microsserviço de OCR) com **Coreografia Orientada a Eventos** (nas filas segregadas `default_tasks` e `search_index_events`):

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 250, "nodeSpacing": 40, "rankSpacing": 45}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart TB
    actor(["<b>Usuário / Cliente</b><br/>(SPA Angular / REST Client)"])

    subgraph MONOLITH_MOD["<b>Monólito Modular Paperless-ngx (Legado Protegido)</b>"]
        direction TB
        web["<b>Web / API (Django)</b><br/>Autenticação IAM e Endpoints REST"]
        consumer["<b>ConsumerPlugin (Worker)</b><br/>&lt;&lt;Orquestrador de Negócio&gt;&gt;<br/>Transação ACID e Governança"]
        acl["<b>Anti-Corruption Layer (ACL)</b><br/>&lt;&lt;Orquestrador de Rede&gt;&gt;<br/>paperless-ocr-acl (Idempotência, Backoff, Digest)"]
        fallback["<b>Parser Legado (Fallback)</b><br/>Contingência Local Controlada"]
    end

    subgraph BROKER_CHANNELS["<b>Canais de Eventos e Filas (Valkey / Redis)</b>"]
        direction LR
        ch_default[("<b>Canal: default_tasks</b><br/>Eventos de Ingestão")]
        ch_search[("<b>Canal: search_index_events</b><br/>Eventos de Domínio p/ Indexação")]
    end

    subgraph MODERN_SERVICES["<b>Microsserviços Extraídos (12-Factor App)</b>"]
        direction TB
        ocr_svc["<b>Microsserviço de OCR (Porta 8080)</b><br/>Container Isolado Read-Only<br/>Engine Pluggable: OCRmyPDF + Tesseract / Mock<br/>Job assíncrono em thread interna, sem broker"]
        search_svc["<b>Microsserviço de Busca (Porta 8081)</b><br/>PostgreSQL 16 + pgvector<br/>Single-Writer (Eventos) / Multi-Reader (REST)"]
    end

    subgraph BACKING_MOD["<b>Backing Services Isolados</b>"]
        direction LR
        pg_mod[("<b>PostgreSQL</b><br/>Metadados e IAM")]
        s3_mod[("<b>Object Storage (S3 / MinIO)</b><br/>Originais e PDFs Pesquisáveis")]
    end

    actor -- "① POST /api/documents/post_document/" --> web
    web -- "② Publica evento de ingestão" --> ch_default
    ch_default -. "③ Despacha task para worker" .-> consumer
    consumer -- "④ route_to_acl_if_eligible seleciona a ACL<br/>e delega parsing via ParserProtocol" --> acl
    consumer -. "④b Rota legada quando a flag está OFF<br/>ou allow_remote=False" .-> fallback
    acl == "⑤ Orquestra contrato REST OpenAPI 3.1<br/>POST /v1/ocr-jobs · GET /v1/ocr-jobs/{id}<br/>GET /v1/ocr-jobs/{id}/artifacts/{id}" ==> ocr_svc
    consumer -- "⑥ Persiste metadados (transaction.atomic)" --> pg_mod
    consumer -- "⑦ Armazena PDF validado por SHA-256" --> s3_mod
    consumer -- "⑧ Publica evento DocumentIndexed/Updated" --> ch_search
    ch_search -. "⑨ Coreografia: consome evento (Single-Writer)" .-> search_svc
    actor -- "⑩ Pesquisa textual GET /api/documents/?query=..." --> web
    web == "⑪ Orquestra consulta síncrona HTTP GET :8081" ==> search_svc

    classDef actorStyle fill:#08427b,stroke:#052e56,color:#fff
    classDef monoStyle fill:#1168bd,stroke:#0b4884,color:#fff
    classDef aclStyle fill:#f5a623,stroke:#b57a12,color:#000
    classDef channelStyle fill:#5c6b73,stroke:#2b2d42,color:#fff
    classDef modernStyle fill:#107c41,stroke:#0b5a2f,color:#fff
    classDef backingStyle fill:#34495e,stroke:#2c3e50,color:#fff

    class actor actorStyle
    class web,consumer,fallback monoStyle
    class acl aclStyle
    class ch_default,ch_search channelStyle
    class ocr_svc,search_svc modernStyle
    class pg_mod,s3_mod backingStyle
```

### 4.2 Diagrama de Sequência Completo — Upload e Integração no Sistema Modernizado (`To-Be`)

O diagrama de sequência abaixo representa de ponta a ponta o que ocorre quando um usuário envia um documento no sistema modernizado, evidenciando a interação entre os componentes legados (`Web/API`, `ConsumerPlugin`, `PostgreSQL`) e os serviços modernizados (`paperless-ocr-acl`, `Microsserviço de OCR`, canais de eventos no `Valkey/Redis`, `Object Storage` e `Microsserviço de Busca`):

```mermaid
%%{init: {"sequence": {"mirrorActors": false, "messageSpacing": 32}, "themeVariables": {"fontSize": "14px"}}}%%
sequenceDiagram
    autonumber
    actor User as Usuário / Frontend SPA
    participant Web as Web / API Legada (Django)
    participant QDef as Broker Valkey (default_tasks)
    participant Worker as Worker Legado (ConsumerPlugin)
    participant ACL as Camada ACL (paperless-ocr-acl)
    participant OCR as Microsserviço de OCR (Porta 8080)
    participant DB as PostgreSQL (Metadados & IAM)
    participant S3 as Object Storage (S3 / MinIO)
    participant QSearch as Broker Valkey (search_index_events)
    participant Search as Microsserviço de Busca (Porta 8081)

    Note over User,QDef: 1. Coreografia de Entrada (Upload Não-Bloqueante)
    User->>Web: POST /api/documents/post_document/ (Multipart PDF/PNG/JPG)
    activate Web
    Web->>Web: Autentica usuário (IAM Django) e gera task_id (UUID)
    Web->>Web: Grava o arquivo bruto no staging local (SCRATCH_DIR)
    Web->>QDef: Publica comando assíncrono consume_file(task_id, doc_ref)
    Web-->>User: 200 OK {"task_id": "<uuid>"}
    deactivate Web

    Note over QDef,OCR: 2. Orquestração do Pipeline e Mediação via ACL (Strangler Fig)
    QDef--)Worker: Entrega task consume_file ao Worker de Ingestão
    activate Worker
    Worker->>Worker: Preflight (MIME type, MD5 deduplication) e leitura de feature flags
    Worker->>Worker: route_to_acl_if_eligible() seleciona ACLDocumentParser
    Worker->>ACL: parse(document_path, mime_type, task_id)
    activate ACL
    ACL->>ACL: Valida tamanho (<= 10 MiB), MIME e monta headers (Bearer, Idempotency-Key, X-Correlation-ID)

    ACL->>OCR: POST /v1/ocr-jobs (Multipart file + options JSON)
    activate OCR
    OCR->>OCR: Valida token HMAC, verifica cache de idempotência por fingerprint SHA-256
    OCR->>OCR: Inicia processamento assíncrono em background (OCRmyPDF + Tesseract / Achata canal alfa)
    OCR-->>ACL: 202 Accepted {"operation_id": "op_...", "status": "running"}

    loop Polling com Backoff Exponencial (100ms -> 2s, respeita Retry-After)
        ACL->>OCR: GET /v1/ocr-jobs/{operation_id}
        OCR-->>ACL: 200 OK {"status": "running" | "completed", "result": {...}}
    end

    ACL->>OCR: GET /v1/ocr-jobs/{operation_id}/artifacts/searchable_pdf
    OCR-->>ACL: 200 OK (Stream application/pdf + Header Digest: sha-256=...)
    deactivate OCR

    ACL->>ACL: Verifica integridade (%PDF- header, byte_length e SHA-256 Digest)
    ACL-->>Worker: Retorna texto extraído validado e caminho do PDF pesquisável
    deactivate ACL

    Note over Worker,S3: 3. Orquestração Transacional de Persistência (Unit of Work)
    Worker->>DB: Abre transaction.atomic() e grava Document + Tags + Permissões IAM
    activate DB
    DB-->>Worker: Confirma commit relacional
    deactivate DB
    Worker->>S3: Persiste documento original e PDF pesquisável definitivos

    Note over Worker,Search: 4. Coreografia Orientada a Eventos para Indexação de Busca
    Worker-)QSearch: Publica evento DocumentConsumptionFinished(doc_id, text, metadata, acl_perms)
    Worker->>DB: Marca PaperlessTask como SUCCESS e encerra sandbox
    deactivate Worker

    QSearch--)Search: Consome evento assíncrono (Padrão Single-Writer, sem disputa de lock)
    activate Search
    Search->>Search: Atualiza o índice textual e vetorial dedicado (PostgreSQL 16 + pgvector)
    deactivate Search

    Note over User,Search: 5. Orquestração Síncrona na Consulta do Usuário
    User->>Web: GET /api/documents/?query=contrato
    activate Web
    Web->>DB: Valida escopo de permissões RBAC do usuário (django-guardian)
    Web->>Search: GET /v1/search?q=contrato&allowed_ids=... (Porta 8081 - Multi-Reader)
    activate Search
    Search-->>Web: 200 OK (Lista ranqueada de IDs, scores e highlights)
    deactivate Search
    Web->>DB: Enriquece metadados relacionais dos documentos retornados
    Web-->>User: 200 OK (JSON paginado para exibição na SPA)
    deactivate Web
```

---

## 5. Reflexão Arquitetural: Qual Padrão de Comunicação (REST, Eventos ou Híbrido) é Mais Adequado para OCR e Search?

Para responder ao requisito de reflexão arquitetural do **Laboratório 5** e do **Capstone Mid Term**, o grupo consolidou a seguinte justificativa técnica fundamentada nas evidências práticas obtidas entre as Semanas 01 e 05:

1. **Por que o padrão puramente REST síncrono não é suficiente sozinho?**
   - No **OCR**, o reconhecimento óptico via `OCRmyPDF` + `Tesseract` é uma operação intensiva em CPU que leva vários segundos por página. Uma chamada HTTP puramente síncrona e bloqueante desde o upload do usuário causaria exaustão do pool de conexões do servidor web e timeouts frequentes (`504 Gateway Timeout`). Mesmo entre a ACL e o Microsserviço de OCR, adotamos o padrão **REST Assíncrono (`202 Accepted` + Polling com Backoff Exponencial e `Idempotency-Key`)**, garantindo que o POST inicial não fique preso durante o processamento pesado e permitindo retentativas seguras em falhas transitórias de rede (`502/503/504`).
   - Na **Busca (Escrita)**, atualizar o índice invertido Tantivy de forma síncrona dentro de múltiplas requisições concorrentes gera contenção severa de travas de arquivo (*file locks*), degradando a latência de ingestão.

2. **Por que o padrão puramente orientado a eventos (Coreografia pura) não atende a todos os fluxos?**
   - Na **Ingestão (`ConsumerPlugin`)**, o Paperless-ngx exige que o documento só seja dado como concluído no PostgreSQL após a validação do texto extraído e do arquivo PDF/A gerado. Transformar a extração de OCR em uma coreografia totalmente desacoplada obrigaria a expor estados parciais de documentos na interface legada e remodelar o IAM e o ORM do monólito, violando a diretriz de preservação do legado (*Strangler Fig*).
   - Na **Busca (Leitura)**, quando o usuário digita um termo na barra de pesquisa da SPA Angular, ele espera uma resposta imediata em milissegundos (`Request/Response`). Eventos assíncronos são inadequados para consultas interativas de leitura.

3. **Conclusão — O Padrão Híbrido é a Escolha Ideal para o Capstone:**
   - **Para o Microsserviço de OCR:** Combina **Coreografia na entrada** (upload do usuário vai para a fila Celery sem bloquear a UI) com **Orquestração REST Assíncrona na ACL** (`POST /v1/ocr-jobs` retornando `202 Accepted`, polling com backoff exponencial de `100ms` até `2s`, validação de integridade `SHA-256 Digest` e `Idempotency-Key`). Isso protege o monólito, isola os binários nativos em um contêiner dedicado e preserva a transação ACID do `ConsumerPlugin`.
   - **Para o Microsserviço de Busca (Search):** Adota **Coreografia Orientada a Eventos na escrita** (o monólito publica eventos na fila `search_index_events` e o serviço de busca, sobre PostgreSQL 16 com pgvector, atualiza o índice como *Single-Writer*, erradicando *file locks*) combinada com **Orquestração REST Síncrona na leitura** (`GET` na porta `8081` operando como *Multi-Reader*, enquanto o monólito aplica o filtro de permissões RBAC do usuário).

