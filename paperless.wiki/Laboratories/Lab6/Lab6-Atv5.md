# Lab 6 — Atividade 5 — Modelagem Preliminar, Pipeline e Estratégia de Indexação

Esta página documenta a quinta parte da Atividade #1 (correspondente ao Item 4 dos Entregáveis): a definição conceitual e técnica da modelagem de dados denormalizada, o pipeline assíncrono de indexação e o tratamento arquitetural da consistência eventual para o microsserviço de busca do Paperless-ngx.

---

## 5.1 Princípios de Modelagem em Bancos de Busca Especializados

Na arquitetura transacional original do Paperless-ngx, os dados residem no PostgreSQL do monólito sob um modelo altamente normalizado (Terceira Forma Normal - 3NF). Metadados como correspondentes, tipos de documento, etiquetas (*tags*), notas e permissões de usuários ficam dispersos em tabelas distintas (`documents_document`, `documents_correspondent`, `documents_documenttype`, `documents_tag`, `auth_user`, entre outras), exigindo múltiplos comandos `JOIN` e resolução de chaves estrangeiras em tempo de consulta.

Para o banco de dados dedicado do microsserviço de busca, adotamos o princípio da **denormalização total orientada à consulta**:

1. **Eliminação de JOINs em Tempo de Consulta:** Um motor de busca precisa responder em poucos milissegundos (na PoC, a média do PostgreSQL + pgvector foi de **0,75 ms**). Cada documento de busca deve ser uma entidade autocontida, contendo em um único registro todas as informações léxicas, semânticas, temporais e de autorização necessárias para avaliar relevância e aplicar filtros.
2. **Separação entre Armazenamento Transacional e Projeção de Leitura:** O banco de busca não é a fonte primária de verdade (*Source of Truth*); ele atua como uma projeção especializada de leitura atualizada assincronamente a partir dos eventos de domínio emitidos pelo monólito.
3. **Imutabilidade e Idempotência:** Toda modificação em um documento gera uma atualização completa da sua projeção no índice de busca, garantindo que o estado reflita fielmente o dado mais recente sem dependências relacionais parciais.

```mermaid
flowchart LR
    subgraph REL["Banco Transacional (Monólito) - Normalizado"]
        direction TB
        DOC["documents_document"]
        CORR["documents_correspondent"]
        DT["documents_documenttype"]
        TAGS["documents_tag"]
        USERS["auth_user"]
        DOC --> CORR
        DOC --> DT
        DOC --> TAGS
        DOC --> USERS
    end

    subgraph PROJ["Transformação e Projeção Denormalizada"]
        WORKER["Worker de Ingestão e Vetorização"]
    end

    subgraph SEARCH["Banco de Busca (pgvector) - Denormalizado"]
        DOC_SEARCH[("search_documents<br/>• id, title, content (OCR)<br/>• correspondent, document_type<br/>• tags[], created, owner_id<br/>• viewer_ids[] (RBAC)<br/>• embedding (vector 64d)<br/>• search_tsv (tsvector ponderado)")]
    end

    REL -.->|Evento com dados completos| WORKER
    WORKER -->|Upsert autocontido| SEARCH

    classDef rel fill:#1168bd,stroke:#0b4884,color:#fff
    classDef worker fill:#107c41,stroke:#0b5a2f,color:#fff
    classDef search fill:#2b2d42,stroke:#1a1b26,color:#fff
    class REL rel
    class WORKER worker
    class SEARCH search
```

---

## 5.2 Mapeamento de Campos e Estratégia de Indexação

Com base nos 75 documentos do domínio analisados na PoC e no contrato OpenAPI, definimos a função técnica de cada atributo no subsistema de busca:

| Campo | Tipo de Dado | Função no Subsistema | Estrutura de Índice | Justificativa Arquitetural |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | Chave Primária e Identificador Único | B-Tree (PK) | Chave natural sincronizada com a ID do documento no monólito; viabiliza idempotência com `ON CONFLICT (id)`. |
| `title` | `TEXT` | Busca Léxica e Exibição | Integrado no `search_tsv` (Peso A) e B-Tree | Título tem a maior relevância na busca textual por palavras-chave. |
| `content` | `TEXT` | Busca Léxica Exhaustiva | Integrado no `search_tsv` (Peso C) | Texto integral extraído pelo worker de OCR. Indexado apenas no índice invertido GIN para não onerar queries comuns. |
| `correspondent` | `TEXT` | Filtro Exato, Autocomplete e Busca | B-Tree + Integrado no `search_tsv` (Peso B) | Permite filtragem facetada exata (`correspondent = 'Enel'`) e autocompletar na API `/suggest`. |
| `document_type` | `TEXT` | Filtro Exato, Autocomplete e Busca | B-Tree + Integrado no `search_tsv` (Peso B) | Permite refinamento de categorias documentais (Fatura, Contrato, Laudo). |
| `tags` | `TEXT[]` | Filtro Multivalorado (Array) | Invertido GIN | Suporta operadores de inclusão e sobreposição de arrays (`tags @> '{energia, utilidades}'`). |
| `created` | `DATE` | Filtro de Intervalo e Ordenação | B-Tree | Permite queries temporais (`created_from` e `created_to`) e ordenação decrescente por recência. |
| `owner_id` | `INTEGER` | Controle de Acesso (RBAC) | B-Tree | Identificador do proprietário; aplicado antes do ranking para impedir vazamento de dados confidenciais. |
| `viewer_ids` | `INTEGER[]` | Controle de Acesso (RBAC) | Invertido GIN | Lista de identificadores de usuários com permissão de visualização (`viewer_ids @> ARRAY[current_user_id]`). |
| `notes_text` | `TEXT` | Busca Léxica Complementar | Integrado no `search_tsv` (Peso D) | Anotações colaborativas dos usuários; possuem menor peso de relevância textual que o título e OCR. |
| `search_tsv` | `tsvector` | Full-Text Search (Léxico) | Invertido GIN (`idx_search_documents_tsv`) | Coluna gerada automaticamente com dicionário `portuguese`, radicalização e pesos diferenciados. |
| `embedding` | `vector(64)` | Busca Semântica Vetorial | HNSW Cosine (`idx_search_documents_embedding_hnsw`) | Vetor denso que captura a intenção conceitual do documento, permitindo encontrar faturas por perguntas como "gastos com energia". |

### 5.2.1 Respostas às Questões-Chave de Modelagem (Slide 12 da Semana 6)

* **O que o usuário vai buscar?**
  * Palavras-chave exatas (ex.: `"DARF"`, `"NF-e 0004821"`, `"Enel Distribuição"`).
  * Perguntas conceituais em linguagem natural (ex.: *"quanto gastei de luz no verão"*, *"exames de sangue do ano passado"*).
  * Filtros combinados por data, correspondente, tags e tipo de documento.
* **O que precisa aparecer no resultado da busca?**
  * Metadados diretos para navegação rápida: `id`, `title`, `correspondent`, `document_type`, `tags`, `created`, `score` de relevância e os fragmentos destacados (`highlights`) do texto correspondente.
* **O que deve ser ignorado/omitido no índice de busca?**
  * O arquivo binário bruto do documento (PDF/TIFF) e o histórico de auditoria administrativa detalhada. Manter binários ou dados forenses no índice de busca desperdiçaria memória RAM e buffers de cache do PostgreSQL, degradando a performance das consultas.

---

## 5.3 Esquema SQL e Estruturas de Dados no PostgreSQL + pgvector

Abaixo está o DDL consolidado implementado no serviço de busca (`poc/lab6-search/sql/init_pgvector.sql`), aplicando as extensões `vector` e `unaccent`, a coluna gerada `tsvector` com ponderação A-D e os índices especializados:

```sql
-- Habilitação das extensões necessárias
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS unaccent;

-- Tabela denormalizada para o microsserviço de busca
CREATE TABLE search_documents (
    id                INTEGER PRIMARY KEY,
    title             TEXT NOT NULL,
    content           TEXT NOT NULL,
    correspondent     TEXT NOT NULL,
    document_type     TEXT NOT NULL,
    storage_path      TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    tags              TEXT[] NOT NULL DEFAULT '{}',
    checksum          VARCHAR(64) NOT NULL,
    asn               INTEGER,
    page_count        INTEGER NOT NULL DEFAULT 1,
    created           DATE NOT NULL,
    modified          TIMESTAMPTZ NOT NULL,
    added             TIMESTAMPTZ NOT NULL,
    owner_id          INTEGER NOT NULL,
    viewer_ids        INTEGER[] NOT NULL DEFAULT '{}',
    notes_text        TEXT NOT NULL DEFAULT '',
    semantic_category TEXT NOT NULL,
    
    -- Vetor denso de 64 dimensões para Busca Semântica
    embedding         vector(64) NOT NULL,
    
    -- Coluna gerada com pesos léxicos: Título (A), Metadados (B), OCR (C), Notas (D)
    search_tsv        tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('portuguese', coalesce(title, '')), 'A') ||
        setweight(to_tsvector('portuguese', coalesce(correspondent, '') || ' ' || coalesce(document_type, '')), 'B') ||
        setweight(to_tsvector('portuguese', coalesce(content, '')), 'C') ||
        setweight(to_tsvector('portuguese', coalesce(notes_text, '')), 'D')
    ) STORED
);

-- 1. Índice Invertido GIN para Full-Text Search
CREATE INDEX idx_search_documents_tsv ON search_documents USING GIN (search_tsv);

-- 2. Índices Invertidos GIN para arrays estruturados (tags e RBAC)
CREATE INDEX idx_search_documents_tags    ON search_documents USING GIN (tags);
CREATE INDEX idx_search_documents_viewers ON search_documents USING GIN (viewer_ids);

-- 3. Índices B-Tree para filtros escalares exatos e ordenação
CREATE INDEX idx_search_documents_doctype       ON search_documents (document_type);
CREATE INDEX idx_search_documents_correspondent ON search_documents (correspondent);
CREATE INDEX idx_search_documents_created       ON search_documents (created);
CREATE INDEX idx_search_documents_owner         ON search_documents (owner_id);

-- 4. Índice Vetorial HNSW para Busca Semântica com Distância de Cosseno
CREATE INDEX idx_search_documents_embedding_hnsw
    ON search_documents USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 100);
```

---

## 5.4 Pipeline de Indexação Assíncrono

O pipeline de indexação desacopla a ingestão transacional de documentos da atualização das estruturas de busca, garantindo que lentidões na inferência de Machine Learning ou no banco de busca não causem travamento ou contenção no monólito.

```mermaid
sequenceDiagram
    autonumber
    actor User as Usuário / Scanner
    participant Mono as Monólito Paperless-ngx
    participant PG_Core as PostgreSQL Core (3NF)
    participant Outbox as Tabela Outbox (Core)
    participant Broker as Fila (Redis search_index_events)
    participant Worker as Search Ingestion Worker
    participant ML as Modelo de Embeddings
    participant SearchDB as Banco de Busca (pgvector)

    User->>Mono: Upload do Documento (PDF/TIFF)
    Mono->>Mono: Executa OCR e extração de texto
    rect rgb(240, 248, 255)
        Note over Mono,Outbox: Transação Atômica ACID no Monólito
        Mono->>PG_Core: Persiste documento, correspondente, tags
        Mono->>Outbox: Grava evento DocumentCreatedEvent
    end
    Mono-->>User: Retorna 201 Created (Upload Concluído)
    
    Outbox->>Broker: Relay assíncrono despacha evento para a fila
    Broker->>Worker: Consome mensagem search_index_events
    Worker->>ML: Envia texto (título + OCR) para vetorização
    ML-->>Worker: Retorna vetor denso de 64 dimensões (normalizado)
    Worker->>SearchDB: Executa UPSERT idempotente em search_documents
    SearchDB->>SearchDB: Calcula tsvector gerado e atualiza GIN + HNSW
    Worker->>Broker: Confirma ACK da mensagem
```

### 5.4.1 Etapas Detalhadas do Pipeline

1. **Persistência Transacional e Outbox (Monólito):**
   * Ao processar o upload e concluir o OCR, o monólito grava os dados do documento nas tabelas relacionais do PostgreSQL Core e, dentro da mesma transação SQL, insere um registro na tabela `outbox_events`.
   * Essa estratégia elimina o risco de salvar o documento mas falhar no disparo da mensageria (falha de rede com o broker).
2. **Despacho Assíncrono via Mensageria:**
   * Um processo leve de relay lê a tabela `outbox` e publica o evento na fila `search_index_events` (hospedada no Redis/Valkey).
   * O contrato do evento carrega os dados já denormalizados:
     ```json
     {
       "event_id": "evt-77329104",
       "event_type": "DOCUMENT_INDEX_UPSERT",
       "timestamp": "2026-11-08T19:30:00Z",
       "payload": {
         "id": 76,
         "title": "Fatura Copel Distribuição Março/2026",
         "content": "Companhia Paranaense de Energia... Consumo Ativo 450 kWh...",
         "correspondent": "Copel Distribuição",
         "document_type": "Fatura",
         "storage_path": "2026/03/fatura_copel.pdf",
         "original_filename": "fatura_copel.pdf",
         "tags": ["energia", "utilidades"],
         "checksum": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
         "created": "2026-03-01",
         "modified": "2026-03-02T10:15:00Z",
         "owner_id": 1,
         "viewer_ids": [1, 2]
       }
     }
     ```
3. **Inferência Semântica no Worker de Busca:**
   * O *Search Ingestion Worker* consome o evento e envia o texto concatenado (`title + " " + content`) para o modelo de linguagem (na PoC, simulado pelo gerador determinístico de 64 dimensões; em produção, um modelo leve como *paraphrase-multilingual-MiniLM-L12-v2*).
   * O vetor resultante de ponto flutuante é normalizado para cálculo direto de similaridade de cosseno.
4. **Carga Idempotente (UPSERT) no pgvector:**
   * O worker grava o documento usando a instrução:
     ```sql
     INSERT INTO search_documents (
         id, title, content, correspondent, document_type, storage_path,
         original_filename, tags, checksum, page_count, created, modified,
         added, owner_id, viewer_ids, notes_text, semantic_category, embedding
     ) VALUES (
         %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
     )
     ON CONFLICT (id) DO UPDATE SET
         title = EXCLUDED.title,
         content = EXCLUDED.content,
         correspondent = EXCLUDED.correspondent,
         document_type = EXCLUDED.document_type,
         tags = EXCLUDED.tags,
         checksum = EXCLUDED.checksum,
         modified = EXCLUDED.modified,
         viewer_ids = EXCLUDED.viewer_ids,
         notes_text = EXCLUDED.notes_text,
         embedding = EXCLUDED.embedding
     WHERE search_documents.modified <= EXCLUDED.modified;
     ```
   * A cláusula `WHERE search_documents.modified <= EXCLUDED.modified` impede anomalias de reordenação (mensagens antigas sobrescreverem dados recentes).

---

## 5.5 Tratamento Conceitual da Consistência Eventual

Conforme enfatizado nos fundamentos teóricos da disciplina (Slide 13 e 14), a separação em banco de dados por serviço introduz **Consistência Eventual**. O documento passa a existir no sistema no momento em que é gravado no monólito, mas só fica visível para pesquisas na API de busca após a conclusão do pipeline assíncrono.

### 5.5.1 Onde Ocorre o Atraso (*Lag*)?
O atraso temporal total ($T_{\text{lag}} = T_{\text{fila}} + T_{\text{ml}} + T_{\text{index}}$) decorre de três etapas:
1. **Latência de Fila ($T_{\text{fila}}$):** Intervalo entre a postagem pelo relay do outbox e a retirada pelo worker no Redis (tipicamente entre 5 ms e 150 ms em condições normais, podendo aumentar durante picos de ingestão em lote).
2. **Inferência de Vetorização ($T_{\text{ml}}$):** Tempo de processamento computacional de CPU/GPU para gerar o embedding vetorial a partir do texto extraído (cerca de 30 ms a 120 ms por documento).
3. **Atualização do Grafo HNSW e GIN ($T_{\text{index}}$):** Tempo de inserção no PostgreSQL e alocação nos nós do grafo vetorial (na PoC, medido em **0,79 ms** por documento).

Em regime estável, o atraso total médio é inferior a **500 ms**, atingindo de **2 a 5 segundos** sob rajadas intensas de ingestão.

### 5.5.2 Por que Esse Atraso É Perfeitamente Aceitável?
1. **Natureza do Caso de Uso:** Nenhum usuário digita uma busca global imediatamente no milissegundo seguinte após submeter um PDF para upload. O usuário tipicamente aguarda o retorno da interface ou submete outros arquivos.
2. **Eliminação de Bloqueios Sistêmicos:** No modelo monolítico original com Tantivy, a tentativa de indexar de forma síncrona gerava falhas frequentes de `SearchIndexLockError`, travando workers e tornando a API indisponível para todos os usuários. A consistência eventual troca a sincronização estrita em disco por alta disponibilidade concorrente.
3. **Escala Independente:** Picos repentinos de importação de arquivos enfileiram tarefas na mensageria sem degradar a latência das buscas feitas pelos usuários nos endpoints `/search` e `/suggest`.

### 5.5.3 Como o Sistema Lida com a Defasagem na Prática?
* **Acesso Direto por Chave Primária:** Se o usuário clicar imediatamente no link do documento recém-enviado, a página detalhada do documento consulta o PostgreSQL Core do monólito por ID (`GET /api/documents/{id}/`), onde o dado já possui consistência imediata.
* **Transparência Contratual na API:** Conforme definido no contrato OpenAPI da Tarefa 4, a API de busca retorna em todas as respostas os metadados `index_version` (versão sequencial do índice) e `indexed_at` (timestamp da última atualização refletida no banco de busca), permitindo ao cliente saber exatamente o nível de sincronismo do motor.
* **Feedback Visual na Interface:** A UI do Paperless-ngx pode exibir o indicador sutil *"Processando indexação..."* caso o documento recém-enviado ainda esteja na fila de vetorização.

