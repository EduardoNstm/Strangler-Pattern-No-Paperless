# C4 Nível 3: Componentes dos contêineres principais, Fase 1 (OCR)

Este documento desce um nível em relação ao [C2 modernizado](C4-Nivel2-Modernizado.md) e mostra, para cada contêiner onde o grupo toma decisões de código ou de esquema, os componentes internos, os padrões arquitetônicos aplicados e a estrutura de pastas correspondente. O escopo é a Fase 1 do Capstone, a extração do OCR. Casos de uso específicos ficam de fora de propósito: o objetivo é registrar os padrões e as decisões que valem para o contêiner inteiro.

Fonte: branch `develop` do repositório `paperless` (merge da PoC em 18/10/2026) e branches `feature/lab3-ocr-acl-poc` e `feature/service-scaffolding` do repositório `ocr`.

---

## 1. Contêineres incluídos e excluídos

| Contêiner | Incluído? | Motivo |
| :--- | :--- | :--- |
| **Worker de ingestão** (Backend, Celery) | Sim | É onde o pipeline de consumo, a seleção de parser e o ponto de corte da ACL vivem. Única mudança de código feita no monólito. |
| **Anti-Corruption Layer** (pacote Python) | Sim | Código novo do grupo. Decisões de adaptação de contrato, erro e configuração. |
| **Serviço OCR** (contêiner independente) | Sim | Código novo do grupo. Decisões de contrato, idempotência, autenticação de serviço e forma do contêiner. Simulado nesta fase, com template para os próximos serviços. O motor real entrou depois, atrás do mesmo contrato. |
| **Web / API** (Backend, Django + DRF) | Sim | Não foi alterado, mas suas decisões de esquema e permissão condicionam a ACL e o futuro serviço de busca: o IAM continua aqui. |
| **Frontend** (SPA Angular) | Não | O repositório do grupo não versiona o `src-ui`; a interface vem compilada na imagem oficial. Não há decisão de código do grupo nesse contêiner na Fase 1. |
| Broker, PostgreSQL, Storage, Índice | Não | Serviços de apoio sem código próprio. Aparecem só como destino das setas. |

---

## 2. Worker de ingestão: pipeline, registry e ponto de corte da ACL

### 2.1 Diagrama de componentes

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 300, "nodeSpacing": 35, "rankSpacing": 50}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart TB
    broker[("<b>Broker</b><br/>[Valkey/Redis]<br/>task consume_file")]

    subgraph WK["Worker de ingestão  [Contêiner: Celery]"]
        direction TB
        task["<b>consume_file</b><br/>[Celery task · documents/tasks.py]<br/>Monta e executa a cadeia de plugins"]

        subgraph CHAIN["Pipeline de plugins  [padrão: Chain / Pipeline · ConsumeTaskPlugin]"]
            direction LR
            p1["Preflight"] --> p2["AsnCheck"] --> p3["Collate"] --> p4["Barcode"] --> p5["WorkflowTrigger"] --> p6["<b>ConsumerPlugin</b>"]
        end

        registry["<b>ParserRegistry</b><br/>[paperless/parsers/registry.py]<br/>padrão: Registry + Strategy<br/>built-ins + entrypoints paperless_ngx.parsers<br/>escolhe por MIME, score e allow_remote"]
        proto["<b>ParserProtocol</b><br/>[paperless/parsers/__init__.py]<br/>padrão: Protocol (tipagem estrutural)<br/>parse · get_text · get_archive_path · context manager"]
        route["<b>route_to_acl_if_eligible</b><br/>[paperless_ocr_acl]<br/>padrão: Feature Toggle<br/>flag ON + allow_remote + vencedor Tesseract"]
        acl["<b>ACLDocumentParser</b><br/>[pacote paperless-ocr-acl]<br/>padrão: Anti-Corruption Layer + Adapter<br/>implementa ParserProtocol sobre HTTP v1"]
        tess["<b>RasterisedDocumentParser</b><br/>[paperless/parsers/tesseract.py]<br/>OCRmyPDF + Tesseract<br/>rota padrão e rollback"]
        others["Tika · Text · Mail · Remote (Azure)<br/>[parsers built-in]<br/>não afetados pela ACL"]
        store["<b>Persistência</b><br/>[ConsumerPlugin._store]<br/>padrão: Unit of Work<br/>transaction.atomic · Document.objects.create · checksum · cópia de arquivos"]
        signals["<b>Signals</b><br/>[documents/signals]<br/>padrão: Observer<br/>document_consumption_finished"]
        receivers["set_correspondent · set_tags · set_storage_path<br/>run_workflows_added · add_to_index"]
        tantivy["<b>TantivyBackend</b><br/>[documents/search/_backend.py]<br/>WriteBatch · lock de índice"]
    end

    ocr["<b>Serviço OCR</b><br/>[contêiner independente]"]
    db[("PostgreSQL")]
    files[("Storage")]
    idx[("Índice Tantivy")]

    broker --> task --> CHAIN
    p6 --> registry
    registry -. "retorna classe que satisfaz" .-> proto
    registry --> route
    route -- "elegível" --> acl
    route -. "não elegível" .-> tess
    registry -.-> others
    acl == "HTTP contrato v1" ==> ocr
    acl --> store
    tess --> store
    store --> db
    store --> files
    store --> signals --> receivers --> tantivy --> idx

    classDef comp fill:#85bbf0,stroke:#5d82a8,color:#000
    classDef acl fill:#f5a623,stroke:#b57a12,color:#000
    classDef ext fill:#5c6b73,stroke:#2b2d42,color:#fff
    classDef modern fill:#107c41,stroke:#0b5a2f,color:#fff
    class task,p1,p2,p3,p4,p5,p6,registry,proto,tess,others,store,signals,receivers,tantivy comp
    class route,acl acl
    class broker,db,files,idx ext
    class ocr modern
    style WK fill:#eef5fc,stroke:#1168bd,stroke-dasharray: 4 3,color:#000
    style CHAIN fill:#ffffff,stroke:#5d82a8,stroke-dasharray: 3 3,color:#000
```

### 2.2 Padrões e decisões

| Padrão | Onde está | Decisão arquitetônica |
| :--- | :--- | :--- |
| **Pipeline de plugins** (`ConsumeTaskPlugin`) | `documents/plugins/base.py`, `documents/tasks.py` | A task `consume_file` executa uma cadeia fixa: Preflight, AsnCheck, Collate, Barcode, WorkflowTrigger e ConsumerPlugin. Cada plugin tem `able_to_run`, `setup`, `run` e `cleanup`. A ACL **não** é um plugin novo: ela entra dentro do ConsumerPlugin, no passo de seleção do parser. |
| **Registry + Strategy** (`ParserRegistry`) | `paperless/parsers/registry.py` | Parsers built-in e externos (entrypoint `paperless_ngx.parsers`) competem por MIME e `score`. `allow_remote=False` exclui qualquer parser remoto. O grupo decidiu **não** registrar a ACL como parser, para não disputar score com o Azure. |
| **Protocol** (tipagem estrutural) | `paperless/parsers/__init__.py` | `ParserProtocol` é a interface que a ACL implementa sem herdar de nada do Paperless. É o contrato que a torna substituível pelo Tesseract e vice-versa. |
| **Feature Toggle** | `documents/consumer.py` (13 linhas) + `route_to_acl_if_eligible` | Depois do registry escolher, a ACL só substitui o vencedor se `PAPERLESS_OCR_ACL_ENABLED` está ligada, `allow_remote` permite e o vencedor é exatamente o Tesseract. Desligar a flag é o rollback. |
| **Unit of Work** | `ConsumerPlugin._store` | Uma transação cria o `Document`, calcula checksum e copia original, archive e thumbnail. A ACL devolve caminhos locais temporários justamente para esse passo não mudar. |
| **Observer** (Django signals) | `documents/signals`, `documents/apps.py` | `document_consumption_finished` dispara correspondente, tags, storage path, workflows e `add_to_index`. É por aqui que o índice Tantivy recebe o texto, o que define onde o futuro Search Adapter deve se encaixar. |
| **Context manager** | `ParserProtocol.__enter__/__exit__` | Todo parser limpa seu diretório temporário no `__exit__`. A ACL segue a mesma regra, inclusive em falha. |

### 2.3 Estrutura de pastas relevante (repositório `paperless`)

```text
src/
├── documents/
│   ├── tasks.py              # consume_file: monta a cadeia de plugins
│   ├── consumer.py           # ConsumerPlugin: seleção do parser + ponto de corte da ACL + _store
│   ├── plugins/base.py       # ConsumeTaskPlugin e mixins
│   ├── parsers.py            # ParseError, utilitários de thumbnail
│   ├── signals/              # document_consumption_finished e receivers
│   ├── search/_backend.py    # TantivyBackend (escrita via add_to_index, leitura via API)
│   ├── permissions.py        # object-level RBAC (django-guardian)
│   ├── models.py             # Document, PaperlessTask, ModelWithOwner
│   └── views.py              # ViewSets DRF
├── paperless/
│   ├── parsers/
│   │   ├── __init__.py       # ParserProtocol, ParserContext
│   │   ├── registry.py       # ParserRegistry (built-ins + entrypoints)
│   │   ├── tesseract.py      # RasterisedDocumentParser (OCR legado)
│   │   └── remote.py         # RemoteDocumentParser (Azure)
│   └── config.py             # OcrConfig
docker/compose/
└── docker-compose.ocr-poc-integration.yml   # ambiente isolado da PoC
poc/Dockerfile.paperless-ocr-poc             # instala o pacote ACL na imagem
tests/integration/test_ocr_acl_e2e.py        # ponta a ponta
```

---

## 3. Anti-Corruption Layer: diagrama de classes

### 3.1 Diagrama

```mermaid
%%{init: {"themeVariables": {"fontSize": "14px"}}}%%
classDiagram
    direction LR
    class ParserProtocol {
        <<Protocol · paperless/parsers>>
        +name: str
        +version: str
        +uses_remote_service: bool
        +supported_mime_types() dict
        +score(mime, filename, path) int|None
        +configure(context: ParserContext)
        +parse(path, mime, produce_archive)
        +get_text() str
        +get_date() datetime|None
        +get_archive_path() Path|None
        +get_thumbnail(path, mime) Path
        +get_page_count(path, mime) int|None
        +__enter__() / __exit__()
    }
    class ACLDocumentParser {
        <<Adapter · ACL>>
        +name = "Paperless OCR ACL PoC"
        +uses_remote_service = true
        -tempdir: Path
        -text: str
        -archive_path: Path|None
        +score() 30 se MIME suportado
        +parse(path, mime, produce_archive)
        -_accept_result(client, result, ...)
        -_raise_for_response(response, code)
        -_expiry_is_future(value) bool
    }
    class OCRACLConfig {
        <<Config · 12-Factor>>
        +endpoint: str  PAPERLESS_OCR_ACL_ENDPOINT
        +api_token: str  PAPERLESS_OCR_ACL_API_TOKEN
        +timeout_seconds: float
        +max_document_bytes: int
    }
    class OCRACLParseError {
        <<Erro classificado>>
        +code: str
        +message: str
    }
    class ParseError {
        <<documents.parsers>>
    }
    class RasterisedDocumentParser {
        <<built-in · Tesseract>>
        +score() 10
    }
    class route_to_acl_if_eligible {
        <<função · Feature Toggle>>
        +(parser_class, mime, allow_remote, enabled) type
    }
    class httpx_Client {
        <<httpx.Client>>
        +post /v1/ocr-jobs multipart
        +get /v1/ocr-jobs/id
        +get artifacts/id
    }
    class ConsumerPlugin {
        <<documents/consumer.py>>
        +run()
    }

    ParserProtocol <|.. ACLDocumentParser : satisfaz
    ParserProtocol <|.. RasterisedDocumentParser : satisfaz
    ParseError <|-- OCRACLParseError
    ACLDocumentParser ..> OCRACLConfig : lê do ambiente
    ACLDocumentParser ..> OCRACLParseError : lança
    ACLDocumentParser --> httpx_Client : usa
    ConsumerPlugin --> route_to_acl_if_eligible : chama após o registry
    route_to_acl_if_eligible ..> ACLDocumentParser : devolve se elegível
    route_to_acl_if_eligible ..> RasterisedDocumentParser : preserva se não elegível
```

### 3.2 Padrões e decisões

| Padrão | Decisão arquitetônica |
| :--- | :--- |
| **Anti-Corruption Layer + Adapter** | `ACLDocumentParser` traduz a interface local (`Path`, MIME, `produce_archive`) para o contrato HTTP v1 e traz o resultado de volta como arquivos locais. Nenhum tipo do Paperless atravessa a rede; nenhum tipo do serviço entra no monólito. |
| **Configuração 12-Factor** | `OCRACLConfig` lê endpoint, token, timeout e limite de `PAPERLESS_OCR_ACL_*`. Nada foi adicionado a `paperless/settings`. |
| **Erro classificado** | `OCRACLParseError` estende `ParseError` com um `code` estável (`timeout`, `unauthorized`, `document_too_large`, ...). Não há fallback automático para o Tesseract: a falha é explícita. |
| **Idempotência e correlação** | O `task_id` do Celery vira `Idempotency-Key` e `X-Correlation-ID`. Retry da mesma task reaproveita o mesmo job remoto. |
| **Validação antes da rede** | MIME, tamanho, modo, idioma, nome de arquivo e token são checados antes de qualquer chamada HTTP. |
| **Integridade do artefato** | O PDF recebido só é gravado se tamanho, SHA-256, header `Digest` e assinatura `%PDF-` conferirem. |
| **Empacotamento separado** | O pacote `paperless-ocr-acl` tem `pyproject.toml` próprio e é instalado na imagem de integração por contexto de build nomeado. O Paperless só o importa atrás da flag. |

### 3.3 Estrutura de pastas (repositório `ocr`, pacote)

```text
packages/paperless-ocr-acl/
├── pyproject.toml                       # name, deps: Django, celery, httpx
├── src/paperless_ocr_acl/
│   ├── __init__.py
│   └── parser.py                        # OCRACLConfig, OCRACLParseError, ACLDocumentParser, route_to_acl_if_eligible
└── tests/test_acl_parser.py             # 7 casos: protocolo, roteamento, ida e volta, retry, erro, tamanho, timeout
```

---

## 4. Serviço OCR: componentes e forma do contêiner

### 4.1 Diagrama de componentes

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 300, "nodeSpacing": 35, "rankSpacing": 50}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart TB
    acl["<b>ACL</b><br/>[no worker Paperless]"]

    subgraph SVC["Serviço OCR  [Contêiner: python:3.12-slim · read-only · sem root · rede interna]"]
        direction TB
        cfg["<b>Configuração</b><br/>[variáveis de ambiente]<br/>OCR_MOCK_DEV_TOKEN · MAX_DOCUMENT_BYTES · RETENTION_SECONDS · PORT<br/>padrão: 12-Factor config"]
        http["<b>Servidor HTTP</b><br/>[ThreadingHTTPServer · stdlib]<br/>sem framework; forma replicada em services/_template"]
        router["<b>Handler / Roteador</b><br/>[OCRMockHandler · do_GET / do_POST]<br/>/health · /openapi.json · /v1/ocr-jobs · /{id} · /{id}/artifacts/{id}"]
        authz["<b>Autorização de serviço</b><br/>[_authorized · hmac.compare_digest]<br/>Bearer obrigatório, exceto /health e /openapi.json"]
        val["<b>Validação do contrato</b><br/>[_parse_multipart · _validate_request]<br/>contract_version · MIME · tamanho · modo · idioma · filename"]
        idem["<b>Idempotência</b><br/>[IDEMPOTENCY: chave → fingerprint]<br/>mesma chave + mesmo conteúdo = mesmo job<br/>conteúdo diferente = 409"]
        jobs["<b>JobStore</b><br/>[JOBS em memória · LOCK · TTL]<br/>padrão: async job (202 + status) · limpeza de expirados"]
        engine["<b>Engine OCR</b><br/>[hoje: mock determinístico]<br/>[alvo Fase 1: OCRmyPDF + Tesseract]<br/>padrão: Strategy substituível"]
        art["<b>Artefato</b><br/>[PDF + sha256 + Digest + expires_at]<br/>padrão: resultado por referência, não inline"]
        spec["<b>Contrato</b><br/>[openapi.json v1]<br/>OcrRequest · AcceptedJob · OcrResult · Artifact"]
    end

    acl == "HTTP v1" ==> http --> router --> authz --> val --> idem --> jobs --> engine --> art
    cfg -.-> http
    cfg -.-> authz
    cfg -.-> jobs
    spec -. "publica" .-> router

    classDef comp fill:#c8e6c9,stroke:#0b5a2f,color:#000
    classDef acl fill:#f5a623,stroke:#b57a12,color:#000
    class cfg,http,router,authz,val,idem,jobs,engine,art,spec comp
    class acl acl
    style SVC fill:#eafaf1,stroke:#107c41,stroke-width:2px,color:#0b5a2f
```

### 4.2 Padrões e decisões

| Padrão | Decisão arquitetônica |
| :--- | :--- |
| **Contrato versionado primeiro** | `openapi.json` define `OcrRequest`, `AcceptedJob`, `OcrResult` e `Artifact` com `contract_version: "1"`. Mock e ACL são escritos contra ele. |
| **Async job** (202 + status + artefato por referência) | `POST /v1/ocr-jobs` devolve 202 e um `operation_id`; o resultado vem por `GET` e o PDF por endpoint próprio com `Digest`. Permite OCR demorado sem conexão aberta. |
| **Idempotência** | Mapa chave → fingerprint (SHA-256 do documento + opções). Mesma chave e mesmo conteúdo devolvem o mesmo job; conteúdo diferente responde 409. |
| **Autenticação de serviço** | Bearer comparado com `hmac.compare_digest`. `/health` e `/openapi.json` ficam abertos para healthcheck e descoberta. |
| **Configuração 12-Factor** | Token, limite de bytes, retenção e porta vêm só do ambiente. |
| **Engine como Strategy** | Hoje o engine é um mock determinístico. O C2 modernizado prevê OCRmyPDF + Tesseract no lugar, sem mudar handler, validação ou contrato. |
| **Contêiner mínimo** | `python:3.12-slim`, só stdlib, usuário sem root, `read_only`, `cap_drop: ALL`, `no-new-privileges`, rede interna e healthcheck. |
| **Template replicável** | `services/_template` copia essa forma (handler, token, `/health`, 4 testes) para o próximo serviço, o de busca. |

### 4.3 Estrutura de pastas (repositório `ocr`)

```text
ocr/
├── services/
│   ├── ocr-mock/
│   │   ├── server.py            # OCRMockHandler, JOBS, IDEMPOTENCY, engine mock
│   │   ├── openapi.json         # contrato v1
│   │   ├── Dockerfile           # python:3.12-slim, uid 10001
│   │   └── tests/test_server.py # 5 casos de contrato
│   └── _template/               # esqueleto para novos serviços (branch feature/service-scaffolding)
│       ├── server.py · Dockerfile · tests/test_server.py · README.md
├── packages/paperless-ocr-acl/  # ACL (seção 3)
├── docker/compose/
│   └── docker-compose.mock.yml  # mock isolado, rede interna, read-only
├── scripts/
│   ├── test-ocr-acl.sh          # suíte integrada (13 casos)
│   ├── demo-ocr-contract.py     # demonstração do contrato sem Docker
│   └── dev-up.sh · dev-down.sh
└── docs/
    ├── 00-sdd.md
    ├── specs/ocr-extraction/    # baseline, research, integrations, spec, boundaries, design, ADR-001, migration-plan, tasks, traceability
    └── architecture/ · implementation/ · testing/ · evidence/ · wiki/
```

---

## 5. Web / API: decisões de esquema e permissão que a extração precisa respeitar

### 5.1 Diagrama de componentes

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 300, "nodeSpacing": 35, "rankSpacing": 50}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart TB
    user(["Usuário / SPA Angular"])

    subgraph WEB["Web / API  [Contêiner: Django + DRF]"]
        direction TB
        auth["<b>Autenticação</b><br/>[django-allauth · DRF TokenAuth · sessão]<br/>padrão: middleware + backends plugáveis"]
        views["<b>Views e ViewSets</b><br/>[documents/views.py · DRF]<br/>DocumentViewSet · PostDocumentView · UnifiedSearchViewSet<br/>padrão: Resource / Controller"]
        perms["<b>Permissões</b><br/>[documents/permissions.py + django-guardian]<br/>PaperlessObjectPermissions · restrict_queryset_to_visible<br/>padrão: object-level RBAC, owner-aware"]
        ser["<b>Serializers</b><br/>[documents/serialisers.py]<br/>padrão: DTO / validação de borda"]
        models["<b>Modelos</b><br/>[documents/models.py · ORM]<br/>ModelWithOwner → MatchingModel → Document<br/>PaperlessTask · SoftDeleteModel<br/>padrão: Active Record + herança de mixins"]
        publish["<b>Publicação de task</b><br/>[consume_file.delay]<br/>padrão: Command assíncrono · task_id como correlação"]
        search["<b>Leitura do índice</b><br/>[documents/search/_backend.py]<br/>TantivyBackend.search + build_permission_filter<br/>padrão: read model separado da escrita"]
    end

    db[("PostgreSQL")]
    broker[("Broker")]
    idx[("Índice Tantivy")]

    user --> auth --> views
    views --> perms
    views --> ser --> models --> db
    perms --> models
    views -- "upload" --> publish --> broker
    views -- "busca" --> search --> idx
    search -. "ids permitidos" .-> perms

    classDef comp fill:#85bbf0,stroke:#5d82a8,color:#000
    classDef ext fill:#5c6b73,stroke:#2b2d42,color:#fff
    class auth,views,perms,ser,models,publish,search comp
    class db,broker,idx ext
    style WEB fill:#eef5fc,stroke:#1168bd,stroke-dasharray: 4 3,color:#000
```

### 5.2 Padrões e decisões

| Padrão | Onde está | Por que importa para a Fase 1 |
| :--- | :--- | :--- |
| **Layered: View → Serializer → Model** | `documents/views.py`, `serialisers.py`, `models.py` | A API continua a única porta de entrada. O upload (`PostDocumentView`) só publica a task; nenhum endpoint fala com o serviço OCR. |
| **Object-level RBAC, owner-aware** | `documents/permissions.py` + `django-guardian` | `ModelWithOwner` dá dono a cada documento; `restrict_queryset_to_visible` filtra consultas. O serviço OCR nunca recebe essa informação, por isso o IAM não foi redesenhado. |
| **Herança de mixins no esquema** | `ModelWithOwner → MatchingModel → Document`, `SoftDeleteModel` | Decisão de esquema do legado que o grupo preserva: a ACL só preenche `content` e `archive`, não cria campos. |
| **Command assíncrono** | `consume_file.delay` | O `task_id` retornado ao usuário é o mesmo que chega à ACL e ao serviço. É a chave de correlação de ponta a ponta. |
| **Read model separado** | `TantivyBackend.search` + `build_permission_filter` | A busca lê o índice e aplica permissões por ids. É o ponto que o futuro serviço de busca precisa reproduzir, já que o índice sairá do monólito. |
| **Autenticação plugável** | `django-allauth`, sessão, token DRF | Fronteira externa. Não se confunde com o Bearer de serviço entre ACL e OCR. |

---

## 6. Matriz de padrões por contêiner

| Padrão | Worker | ACL | Serviço OCR | Web / API |
| :--- | :---: | :---: | :---: | :---: |
| Pipeline / Chain de plugins | ✔ | | | |
| Registry + Strategy | ✔ | | ✔ (engine) | |
| Protocol / Adapter | ✔ | ✔ | | |
| Anti-Corruption Layer | | ✔ | | |
| Feature Toggle | ✔ | ✔ | | |
| Configuração 12-Factor | | ✔ | ✔ | |
| Async job + artefato por referência | | ✔ (cliente) | ✔ (servidor) | |
| Idempotência por `task_id` | | ✔ | ✔ | ✔ (origem) |
| Erro classificado, sem fallback silencioso | | ✔ | ✔ | |
| Unit of Work (transação + arquivos) | ✔ | | | |
| Observer (signals) | ✔ | | | |
| Object-level RBAC | | | | ✔ |
| Read model separado (índice) | ✔ (escrita) | | | ✔ (leitura) |
| Contêiner mínimo, read-only, sem root | | | ✔ | |

---

## 7. Referências

* [C4 Nível 1 (Contexto)](C4-Nivel1-Contexto.md)
* [C4 Nível 2 modernizado](C4-Nivel2-Modernizado.md)
* [C4 Nível 2 da PoC da ACL (Lab 3)](C4-Nivel2-OCR-ACL.md)
* [Lab 3, Atividade 2: PoC da ACL](../../Laboratories/Lab3/Lab3-Atv2.md)
* Repositório `ocr`: `docs/specs/ocr-extraction/04-design.md` e `adr-001-acl.md`
