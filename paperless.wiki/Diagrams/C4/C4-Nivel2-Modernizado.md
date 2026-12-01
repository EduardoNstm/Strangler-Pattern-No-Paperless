# C4 Nível 2: Arquitetura Modernizada 12-Factor App

Este diagrama documenta a arquitetura de contêineres do sistema, desenhada na atividade #2 do laboratório 4 a partir dos princípios do 12 Factor App e atualizada ao fim do Laboratório 9 para refletir o que está implementado.

O diagrama cobre a extração do microsserviço de OCR, a extração do microsserviço de Busca, a segregação de filas e os recursos de apoio.

> **Estado de implementação.** O microsserviço de OCR, a ACL, o microsserviço de Busca e a segregação de filas estão implementados e em execução. A Busca usa OpenSearch como backend, e não PostgreSQL com pgvector: a decisão do Laboratório 6 foi revista durante a implementação. O índice Tantivy interno continua no monólito como caminho de rollback, selecionado pela flag `PAPERLESS_SEARCH_MODE`. O armazenamento de objetos em S3 ou MinIO é o único item que segue como destino arquitetural (`To-Be`): hoje os arquivos ficam em volumes do Docker.

---

## Diagrama de Contêineres

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 320, "nodeSpacing": 40, "rankSpacing": 55}, "themeVariables": {"fontSize": "15px"}}}%%
flowchart TB
    user(["<b>Usuário</b><br/>[Pessoa]<br/>Acessa a interface web e gerencia documentos"])

    subgraph PL["Paperless-ngx — Monólito Modular  [Contêiner único, processos gerenciados pelo s6]"]
        direction TB
        web["<b>Web / API</b><br/>[Processo: Django + DRF + SPA Angular]<br/>Autentica usuários, valida permissões IAM, recebe uploads e responde a consultas de busca"]

        subgraph WK["Worker de Ingestão  [Processo s6: svc-worker / svc-consumer · fila celery]"]
            direction LR
            consumer["<b>ConsumerPlugin</b><br/>[Componente: Python]<br/>Orquestra pipeline documental e seleciona o parser"]
            acl["<b>Anti-Corruption Layer (ACL)</b><br/>[Componente: pacote paperless-ocr-acl]<br/>Traduz chamadas para o contrato HTTP do microsserviço OCR"]
            legacy_tess["<b>OCR Legado Local</b><br/>[Componente: Tesseract/OCRmyPDF]<br/>Mecanismo de fallback / rollback emergencial"]
            outbox["<b>Outbox de Indexação</b><br/>[Componente: SearchSyncState]<br/>Grava a intenção de indexar na mesma transação do documento, antes de publicar na fila"]
        end

        subgraph SW["Worker de Indexação  [Processo s6: svc-search-worker · fila search_index_events]"]
            direction LR
            sync_task["<b>sync_document_to_search</b><br/>[Celery task: documents/tasks.py]<br/>Consome a fila de indexação e empurra o documento para o serviço de Busca"]
            search_client["<b>SearchClient</b><br/>[Componente: documents/search/remote]<br/>Cliente HTTP do contrato interno da Busca"]
        end

        tantivy[("<b>Índice Legado</b><br/>[Tantivy em disco]<br/>Caminho de rollback quando search_mode = legacy")]
    end

    subgraph BACKING["Serviços de Apoio"]
        direction LR
        broker[("<b>Message Broker & Filas</b><br/>[Contêiner: Valkey / Redis]<br/>Filas segregadas:<br/>• celery<br/>• search_index_events")]
        db[("<b>Banco de Dados Relacional</b><br/>[Contêiner: PostgreSQL]<br/>Metadados, usuários, permissões, tarefas<br/>e estado de sincronização da busca")]
        storage[("<b>Armazenamento de Arquivos</b><br/>[Volumes do Docker · To-Be: S3 / MinIO]<br/>Originais, PDFs de arquivo e miniaturas")]
    end

    subgraph OCR_SYS["Microsserviço de OCR  [Contêiner Independente]"]
        ocr_service["<b>Serviço de OCR</b><br/>[Contêiner: Python stdlib HTTP + OCRmyPDF / Tesseract]<br/>Porta HTTP 8080 · POST /v1/ocr-jobs · GET status · GET artifact<br/>Job assíncrono em thread interna · imagem isolada"]
        ocr_store[("<b>Estado do Serviço de OCR</b><br/>[SQLite jobs.sqlite3 + arquivos]<br/>Jobs, entradas e artefatos gerados")]
    end

    subgraph SEARCH_SYS["Microsserviço de Busca  [Contêineres Independentes]"]
        search_service["<b>Serviço de Busca (search-service)</b><br/>[Contêiner: Python + FastAPI]<br/>Porta HTTP 8000 · POST /internal/v1/search<br/>PUT /internal/v1/index/documents/{id} · /health/live · /health/ready"]
        opensearch[("<b>search-backend</b><br/>[Contêiner: OpenSearch 3.2.0]<br/>Porta 9200 · índice textual e vetorial por geração")]
    end

    user -- "HTTPS · Sessão ou Token Bearer<br/>IAM Paperless" --> web

    web -- "Publica task consume_file na fila celery" --> broker
    broker -- "Entrega task de consumo" --> consumer
    web -- "ORM · Autenticação e Permissões" --> db
    consumer -- "ORM · Transação de persistência de metadados" --> db
    consumer -- "Grava originais, archive e miniaturas" --> storage

    consumer -- "Flag ON + allow_remote<br/>Parser selecionado" --> acl
    consumer -. "Flag OFF / Rollback emergencial<br/>Caminho legado" .-> legacy_tess
    acl == "HTTP REST · Porta 8080 · Bearer de Serviço<br/>Idempotency-Key = task_id<br/>POST /v1/ocr-jobs · GET /v1/ocr-jobs/{id}<br/>GET /v1/ocr-jobs/{id}/artifacts/{id}" ==> ocr_service
    ocr_service -- "Persiste job e artefatos localmente" --> ocr_store

    consumer -- "Documento persistido com sucesso" --> outbox
    outbox -- "Grava SearchSyncState na mesma transação" --> db
    outbox -- "Publica evento na fila search_index_events" --> broker
    broker -- "Entrega evento de indexação" --> sync_task
    sync_task -- "Relê o documento do banco" --> db
    sync_task --> search_client
    search_client == "HTTP REST · Porta 8000 · Bearer de Serviço<br/>PUT /internal/v1/index/documents/{id}" ==> search_service

    web == "search_mode = external<br/>POST /internal/v1/search" ==> search_service
    web -. "search_mode = legacy<br/>Consulta o índice interno" .-> tantivy
    search_service -- "Indexa e consulta<br/>[HTTP 9200]" --> opensearch

    classDef person fill:#08427b,stroke:#052e56,color:#fff
    classDef container fill:#1168bd,stroke:#0b4884,color:#fff
    classDef comp fill:#85bbf0,stroke:#5d82a8,color:#000
    classDef acl fill:#f5a623,stroke:#b57a12,color:#000
    classDef modern fill:#107c41,stroke:#0b5a2f,color:#fff
    classDef backing fill:#5c6b73,stroke:#2b2d42,color:#fff

    class user person
    class web container
    class consumer,legacy_tess,outbox,sync_task,search_client comp
    class acl acl
    class broker,db,storage,tantivy,ocr_store backing
    class ocr_service,search_service,opensearch modern

    style PL fill:#ffffff,stroke:#1168bd,stroke-width:2px,stroke-dasharray: 6 4,color:#0b4884
    style WK fill:#eef5fc,stroke:#1168bd,stroke-dasharray: 4 3,color:#000
    style SW fill:#eef5fc,stroke:#1168bd,stroke-dasharray: 4 3,color:#000
    style BACKING fill:#f8f9fa,stroke:#6c757d,stroke-dasharray: 4 3,color:#000
    style OCR_SYS fill:#eafaf1,stroke:#107c41,stroke-width:2px,color:#0b5a2f
    style SEARCH_SYS fill:#eafaf1,stroke:#107c41,stroke-width:2px,color:#0b5a2f
```

---

## Como a indexação atravessa a fronteira

Esse é o ponto que mais confunde quem lê o diagrama rápido, então vale escrever.

Nem o serviço de OCR nem o serviço de Busca escutam o broker. Os dois só são alcançados por HTTP, e quem fala com eles é sempre código do monólito. A fila `search_index_events` existe, mas quem a consome é o processo `svc-search-worker`, que roda dentro do contêiner do Paperless. É esse worker que faz o `PUT /internal/v1/index/documents/{id}`.

A sequência completa de uma indexação:

1. O `ConsumerPlugin` persiste o documento e, na mesma transação, grava uma linha em `SearchSyncState`. Essa linha é o outbox: ela registra a intenção de indexar antes de qualquer chamada de rede.
2. Depois do commit, o monólito publica `sync_document_to_search` na fila `search_index_events`.
3. O `svc-search-worker` consome o evento, relê o documento e chama o serviço de Busca por HTTP.
4. O serviço de Busca escreve no OpenSearch.

Se o broker estiver fora do ar no passo 2, a linha já commitada é a fonte de recuperação, como está no comentário em `src/documents/search/remote/sync.py`: *"The committed row is the recovery source even if the broker is down."* A reconciliação roda por `manage.py search_index_sync`.

---

## Descrição dos Contêineres e Responsabilidades

| Contêiner / Componente | Tecnologia | Responsabilidade | Fatores Atendidos |
| :--- | :--- | :--- | :--- |
| **Web / API** | Python / Django / Angular SPA | Ponto de entrada HTTP do usuário, autenticação, controle de acesso RBAC, upload de documentos e atendimento de consultas de busca. | **Fator 6**: execução stateless.<br/>**Fator 7**: exporta portas HTTP standard. |
| **Worker de Ingestão** | Celery, fila `celery` | Executa o pipeline de ingestão de arquivos, coordena validações, chama a ACL e persiste metadados no banco. | **Fator 8**: dimensionamento horizontal por nós de trabalho. |
| **Worker de Indexação** | Celery, fila `search_index_events` | Processo s6 separado que consome apenas os eventos de indexação e os entrega ao serviço de Busca por HTTP. Entrega e descoberta não ocupam slots da ingestão. | **Fator 8**: segregação de carga por tipo de trabalho. |
| **Anti-Corruption Layer** | Pacote Python `paperless-ocr-acl` | Componente embutido no worker que implementa o `ParserProtocol`, encapsulando a chamada de rede HTTP para o microsserviço de OCR e protegendo o domínio do monólito. | **Fator 1**: contrato versionado e desacoplamento.<br/>**Fator 9**: idempotência e tolerância a falhas. |
| **Outbox de Indexação** | Tabela `SearchSyncState` | Registra a intenção de indexar dentro da transação do documento. É a fonte de recuperação quando a publicação na fila falha. | **Fator 9**: descartabilidade sem perda de evento. |
| **Microsserviço de OCR** | Contêiner independente com servidor HTTP da biblioteca padrão do Python, OCRmyPDF e Tesseract | Processa imagens e PDFs para extração textual e geração de PDF pesquisável. Aceita o job, responde `202` e executa o reconhecimento em thread interna, sem fila externa. Guarda o estado dos jobs em SQLite próprio. | **Fator 1**: repositório próprio.<br/>**Fator 2**: imagem enxuta.<br/>**Fator 7**: porta 8080. |
| **Microsserviço de Busca** | Contêiner independente com Python e FastAPI | Atende consultas síncronas e escritas de índice pelo contrato `/internal/v1`. Não acessa o banco do monólito nem o broker. | **Fator 4**: índice como recurso gerenciado.<br/>**Fator 7**: porta 8000. |
| **search-backend** | OpenSearch 3.2.0 | Motor de índice do serviço de Busca, em contêiner próprio na porta 9200. Guarda o índice por geração, o que permite reconstruir e ativar uma geração nova sem derrubar a consulta. | **Fator 4**: recurso de apoio anexável. |
| **Broker de Mensagens** | Valkey / Redis | Fila de mensagens assíncronas segregada em canais exclusivos para evitar interferência mútua entre a ingestão e os eventos de indexação. Nenhum dos dois microsserviços participa do broker: os dois são alcançados apenas por HTTP, a partir do monólito. | **Fator 8**: segregação de filas por tipo de carga computacional. |
| **Banco de Dados** | PostgreSQL | Repositório relacional central de metadados de documentos, contas de usuários, permissões, status das tarefas de ingestão e estado de sincronização da busca. | **Fator 4**: recurso de apoio anexável. |
| **Índice Legado** | Tantivy em disco | Índice interno do monólito, mantido como caminho de rollback. Responde às consultas quando `PAPERLESS_SEARCH_MODE` está em `legacy`. | **Fator 9**: rollback sem redeploy. |
| **Armazenamento de Arquivos** | Volumes do Docker · `To-Be`: S3 / MinIO | Armazenamento de arquivos originais, arquivos gerados por OCR e miniaturas. A abstração para object storage segue como destino arquitetural. | **Fator 4** e **Fator 6**: dados persistentes fora dos nós efêmeros. |

---

## Seleção de caminho da busca

A consulta não tem um caminho fixo. A flag `PAPERLESS_SEARCH_MODE` decide quem responde, e ela é avaliada em tempo de execução, sem reiniciar o processo.

| Modo | Quem responde a consulta | Uso |
| :--- | :--- | :--- |
| `legacy` | Índice Tantivy interno | Padrão e destino do rollback |
| `shadow` | Os dois em paralelo, com comparação | Medição antes de confiar no serviço |
| `external` | Microsserviço de Busca | Operação modernizada |

O override gravado no banco pelo `manage.py search_cutover` tem precedência sobre a variável de ambiente, então o rollback vale sem redeploy. O procedimento completo está em [Cutover da Busca Externa](../../Operations/Cutover-da-Busca-Externa.md).

---

## Matriz de Mudanças: C2 Lab 3 vs. C2 atual

| Dimensão Arquitetural | Estado Anterior (Lab 3 — PoC ACL) | Estado Atual | Justificativa e Fatores 12FA |
| :--- | :--- | :--- | :--- |
| **Serviço de OCR** | OCR Mock simulado para validação de contrato e pipeline HTTP. | Microsserviço de OCR real com imagem Docker dedicada, OCRmyPDF e Tesseract isolados, estado em SQLite próprio e porta HTTP 8080. | **Fatores 1, 2, 6 e 7**: Código autônomo, dependências isoladas, processo stateless e porta própria. |
| **Mecanismo de Busca** | Biblioteca Tantivy incorporada ao monólito com índice mantido em volume de disco compartilhado local. | Microsserviço de Busca dedicado na porta 8000 sobre OpenSearch 3.2.0, com consulta síncrona por HTTP e indexação assíncrona por fila interna do monólito. O Tantivy permanece como rollback. | **Fatores 4, 6, 7 e 8**: Elimina a contenção de file locking no disco do monólito e permite escalar leitura e escrita independentemente. |
| **Broker e Filas** | Fila genérica Celery única no Valkey para todas as tarefas assíncronas. | Segregação estrita entre `celery` e `search_index_events`, com processo s6 dedicado para cada uma. | **Fator 8**: Impede que a indexação concorra com a fila de ingestão. Os microsserviços saem do broker e passam a ser chamados por contrato HTTP. |
| **Armazenamento** | Diretórios locais mapeados via volume do Docker host. | Volumes nomeados do Docker, com a abstração para Object Storage S3-compatible ainda como destino. | **Fator 4** e **Fator 6**: Habilita destruição e recriação de contêineres sem acoplamento a caminhos locais de disco. |
| **Configuração** | Configurações mescladas entre banco de dados e arquivos de configuração legados. | Variáveis de ambiente validadas na inicialização, com override de runtime no banco para as flags de busca. | **Fator 3**: Paridade total entre ambientes e independência de build. |
