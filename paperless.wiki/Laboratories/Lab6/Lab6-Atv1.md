# Atividade #1 - Prova de Conceito Focada em Banco de Dados por Serviço com Busca Semântica

## Contextualização Arquitetural: Do Índice Embarcado Tantivy ao Padrão de Banco de Dados por Serviço

Na arquitetura monolítica original do Paperless-ngx, o subsistema de busca textual funciona como uma biblioteca compilada embarcada no próprio processo Python/Django por meio do motor Tantivy, implementado em `src/documents/search/_backend.py` e `src/documents/search/_schema.py`. Embora o Tantivy entregue baixa latência de leitura local, o diagnóstico realizado nos laboratórios anteriores evidenciou quatro limitações estruturais quando o sistema opera sob carga concorrente ou precisa escalar em contêineres:

1. **Contenção de escrita por travas de arquivo:** Em `src/documents/search/_backend.py:49-53`, toda atualização do índice exige adquirir um lock exclusivo em disco via `filelock`, com timeout de 10 segundos e até 4 tentativas. Quando vários workers Celery concluem o OCR ao mesmo tempo, ocorrem disputas pelo arquivo de trava, serialização forçada e falhas com `SearchIndexLockError`.
2. **Processos presos a estado local:** O índice fica gravado em um diretório local do sistema de arquivos definido por `settings.INDEX_DIR`, o que impede escalar réplicas da API Web e dos workers em nós separados sem depender de armazenamento de rede compartilhado.
3. **Acoplamento de esquema e reconstrução bloqueante:** Qualquer mudança na lista de campos de `PUBLIC_FIELDS` em `src/documents/search/_fields.py`, na versão do esquema ou no idioma configurado invalida o hash de verificação e exige apagar e reconstruir todo o índice na inicialização.
4. **Ausência de busca semântica:** O mecanismo atual faz apenas correspondência léxica por radicais com `src/documents/search/_tokenizer.py`. Se o usuário pesquisar por despesas com conta de luz e eletricidade residencial, documentos cujo texto traz apenas fatura de fornecimento em kWh da Enel deixam de ser encontrados quando as palavras exatas não coincidem.

Para resolver esses problemas na arquitetura modernizada, adotamos o padrão de banco de dados por serviço. O microsserviço de busca, exposto na porta 8081, passa a ser o único dono do seu banco especializado de índices e vetores, isolado do PostgreSQL transacional do monólito e atualizado de forma assíncrona pela fila `search_index_events`.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 280, "nodeSpacing": 35, "rankSpacing": 50}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
    subgraph MONO["Monólito Paperless-ngx"]
        direction TB
        WEB["Web / API Django<br/>Autenticação IAM e RBAC"]
        CONS["ConsumerPlugin<br/>Orquestrador de Ingestão"]
        PG_CORE[("PostgreSQL Core<br/>Banco do Monólito")]
        CONS -->|Persiste metadados| PG_CORE
        WEB -->|Consulta permissões| PG_CORE
    end

    subgraph BROKER["Mensageria Assíncrona"]
        QUEUE[["Valkey / Redis<br/>Fila search_index_events"]]
    end

    subgraph SEARCH_SVC["Microsserviço de Busca - Porta 8081"]
        direction TB
        WRITER["Indexador Single-Writer<br/>Consome eventos e gera vetores"]
        READER["API de Busca Multi-Reader<br/>Endpoints /search e /suggest"]
        SEARCH_DB[("Banco de Busca Dedicado<br/>Índice Léxico e Vetorial HNSW")]
        WRITER -->|Upsert idempotente| SEARCH_DB
        READER -->|Consulta híbrida| SEARCH_DB
    end

    CONS -.->|Publica evento de indexação| QUEUE
    QUEUE -.->|Consumo assíncrono| WRITER
    WEB -->|GET /v1/search e /v1/suggest| READER

    classDef core fill:#1168bd,stroke:#0b4884,color:#fff
    classDef broker fill:#5c6b73,stroke:#2b2d42,color:#fff
    classDef search fill:#107c41,stroke:#0b5a2f,color:#fff
    classDef db fill:#2b2d42,stroke:#1a1b26,color:#fff

    class WEB,CONS core
    class QUEUE broker
    class WRITER,READER search
    class PG_CORE,SEARCH_DB db
```

---

## Tarefa 1 — Avaliação Mínima de Tecnologia

### 1.1 Tecnologias Selecionadas para a Busca

Selecionamos duas tecnologias de banco de dados capazes de atender na mesma estrutura a busca textual completa, filtros por metadados e busca semântica vetorial:

1. **PostgreSQL 16 com pgvector e Full-Text Search nativo:** Instância dedicada do PostgreSQL 16 separada do banco do monólito, utilizando a extensão `pgvector` para armazenar vetores densos e indexá-los com grafo HNSW, em conjunto com o motor nativo de busca textual `tsvector` com dicionário em português, pesos por campo, ranking `ts_rank_cd` e índice invertido GIN.
2. **Elasticsearch 8.15:** Motor de busca distribuído construído sobre o Apache Lucene. Utiliza índices invertidos divididos em segmentos imutáveis com algoritmo de relevância BM25, analisador de texto para o português e campos `dense_vector` indexados via HNSW para busca vetorial por similaridade de cosseno.

---

### 1.2 Análise segundo o Teorema CAP

O teorema CAP estabelece que, diante de uma partição de rede em um sistema distribuído, o banco de dados precisa escolher entre consistência imediata das leituras ou disponibilidade contínua para responder com os dados locais disponíveis.

| Critério | PostgreSQL 16 + pgvector | Elasticsearch 8.15 |
| :--- | :--- | :--- |
| **Posicionamento no teorema CAP** | Opera como um sistema CP no nó primário, priorizando consistência e tolerância a partições. Leituras podem ser escaladas em réplicas assíncronas caso necessário. | Opera como um sistema AP por padrão, priorizando disponibilidade de leitura e recepção contínua de documentos sobre consistência imediata. |
| **Visibilidade após a escrita** | Consistência imediata. Assim que a transação de gravação confirma o commit, tanto o índice textual GIN quanto o índice vetorial HNSW já refletem o documento para qualquer consulta seguinte. | Consistência eventual interna. O documento gravado passa primeiro pelo buffer em memória e só entra nas estruturas de busca após o ciclo de refresh do segmento Lucene, que ocorre a cada 1 segundo por padrão. |
| **Comportamento em partição de rede** | O isolamento do nó primário interrompe escritas em nós isolados para evitar divergência de estado e corrupção dos índices. | Nós que perdem contato com o mestre rejeitam escritas, mas réplicas acessíveis podem continuar respondendo buscas com dados defasados. |
| **Atomicidade entre texto, filtros e vetor** | A atualização do texto, das tags, das permissões de acesso, do `tsvector` e do vetor ocorre na mesma linha e na mesma transação ACID. Não há risco de o filtro ver um estado diferente do índice vetorial. | Garante atomicidade apenas por documento individual. Lotes enviados via API `_bulk` podem falhar parcialmente em alguns registros, exigindo tratamento manual de reenvio na aplicação. |

---

### 1.3 Vantagens e Desvantagens para o Projeto Paperless-ngx

Confrontamos as duas opções com as necessidades práticas do projeto: busca textual em português com destaque de trechos, busca semântica por vetores, filtros por metadados e permissões de acesso, baixo consumo de memória em contêineres Docker e eliminação definitiva das travas de arquivo do Tantivy.

#### PostgreSQL 16 + pgvector

**Vantagens:**
* **Baixo consumo de memória:** O contêiner dedicado consome cerca de 39 MiB de RAM com os índices GIN e HNSW ativos, rodando com folga junto aos demais serviços do Docker Compose.
* **Consulta híbrida em uma única instrução SQL:** Combina em uma só consulta o ranking textual `ts_rank_cd`, a distância de cosseno `<=>` no grafo HNSW e filtros por arrays de tags e permissões, respondendo em menos de 1,5 ms.
* **Idempotência simples e visibilidade imediata:** O comando `INSERT ... ON CONFLICT (id) DO UPDATE` permite reprocessar eventos da fila sem duplicar registros e sem esperar refresh de índice.
* **Menor custo operacional:** Mantém a mesma tecnologia de banco que a equipe já opera no projeto, respeitando o isolamento de um banco exclusivo para o serviço de busca sem precisar manter uma máquina virtual Java.

**Desvantagens:**
* **Tolerância a erros de digitação:** A busca textual nativa por `tsvector` foca em radicais de palavras; buscas aproximadas por erro de digitação exigem combinar a extensão adicional `pg_trgm`.
* **Escala horizontal de escrita:** Atende com folga o crescimento vertical até milhões de documentos, mas não faz particionamento distribuído automático entre vários servidores de escrita como o Elasticsearch.

#### Elasticsearch 8.15

**Vantagens:**
* **Relevância textual e recursos prontos de busca:** O algoritmo BM25, a tolerância a erros de digitação e os mecanismos nativos de autocompletar já vêm prontos para uso direto na API.
* **Particionamento e escala distribuída:** Facilita distribuir grandes volumes de dados em múltiplos shards e réplicas quando o sistema atinge dezenas de milhões de registros.
* **Busca vetorial integrada ao Lucene:** Suporta busca aproximada por HNSW com aplicação de filtros diretamente dentro da cláusula `knn`.

**Desvantagens:**
* **Alto consumo de memória RAM:** Mesmo limitado ao modo de nó único com heap reduzido para 512 MB, o contêiner ocupa cerca de 1,08 GiB de RAM, cerca de 28 vezes mais que o PostgreSQL com pgvector.
* **Maior latência em volumes pequenos e médios:** O custo de serialização HTTP/JSON e da camada Java resultou em latência média de 12,6 ms por consulta nos testes locais, contra 0,75 ms no PostgreSQL.
* **Sobrecarga operacional:** Exige ajuste de parâmetros de memória virtual no host, controle de heap da JVM e atenção ao intervalo de refresh para que documentos recém-indexados apareçam nas buscas.

---

## Tarefa 2 — Prova de Conceito Básica com os Dois Bancos de Dados

Implementamos a Prova de Conceito dentro do repositório `paperless`, no diretório `poc/lab6-search/`, subindo ambos os bancos em contêineres Docker isolados e executando a mesma carga de dados e consultas nos dois ambientes.

### 2.1 Estrutura da Prova de Conceito e Conjunto de Dados

O diretório `paperless/poc/lab6-search/` está organizado da seguinte forma:

```text
paperless/poc/lab6-search/
├── docker-compose.yml                # Contêineres pgvector (porta 5433) e elasticsearch (porta 9200)
├── .env.example                      # Variáveis de ambiente e portas de conexão
├── requirements.txt                  # Dependência do driver psycopg
├── dataset/
│   ├── generate_dataset.py           # Gerador determinístico de 75 documentos e vetores de 64 dimensões
│   └── documents_75.json             # Conjunto de dados com 75 registros do domínio do Paperless-ngx
├── sql/
│   └── init_pgvector.sql             # Criação da tabela e dos índices GIN, B-Tree e HNSW no PostgreSQL
├── mappings/
│   └── elasticsearch_mapping.json    # Analisador em português e mapeamento HNSW no Elasticsearch
├── poc_pgvector.py                   # Script de indexação e consultas no PostgreSQL + pgvector
├── poc_elasticsearch.py              # Script de indexação e consultas no Elasticsearch
├── run_poc.py                        # Script comparativo que executa ambos os motores e coleta métricas
├── results/
│   └── poc_benchmark_results.json    # Resultados reais gravados pela execução da PoC
└── tests/
    └── test_poc.py                   # Testes automatizados validando a indexação e as buscas
```

O conjunto de dados em `dataset/documents_75.json` possui 75 documentos baseados nos campos reais definidos em `src/documents/search/_fields.py`: `id`, `title`, `content`, `correspondent`, `document_type`, `storage_path`, `original_filename`, `tags`, `checksum`, `asn`, `page_count`, `created`, `modified`, `added`, `owner_id`, `viewer_ids`, `notes_text` e o vetor `embedding` de 64 dimensões. Os 75 registros estão divididos em 15 temas com 5 documentos cada:

| IDs | Categoria | Correspondente | Tipo de Documento | Tags | Exemplo de Documento |
| :---: | :--- | :--- | :--- | :--- | :--- |
| 1 a 5 | `energia_eletrica` | Enel Distribuição SP | Fatura | `energia`, `utilidades`, `mensal` | Fatura de Fornecimento Elétrico — Unidade Matriz Janeiro/2026 |
| 6 a 10 | `saneamento_agua` | Sabesp Saneamento Básico | Fatura | `agua`, `saneamento`, `utilidades` | Conta de Abastecimento Hídrico e Coleta de Esgoto — Janeiro/2026 |
| 11 a 15 | `tributario_fiscal` | Receita Federal do Brasil | Certidão | `impostos`, `fiscal`, `tributos` | Guia DARF de Recolhimento de Tributos Federais — Competência 01/2026 |
| 16 a 20 | `faturamento_comercial` | TechCorp Cloud Ltda | Nota Fiscal | `nfe`, `fornecedor`, `cloud` | DANFE NF-e 0004821 — Licenciamento e Hospedagem em Nuvem Janeiro/2026 |
| 21 a 25 | `saude_diagnostico` | Hospital Sírio-Libanês | Laudo Médico | `saude`, `exame`, `ocupacional` | Laudo de Exame Laboratorial — Hemograma Completo e Perfil Lipídico |
| 26 a 30 | `farmacia_terapia` | Laboratório Fleury & Drogaria SP | Laudo Médico | `farmacia`, `medicamento`, `saude` | Prescrição Médica e Receituário de Controle Especial — Tratamento Clínico |
| 31 a 35 | `juridico_contratos` | Advocacia Mendes & Associados | Contrato | `contrato`, `juridico`, `compliance` | Contrato de Prestação de Serviços Tecnológicos e Cláusulas de SLA |
| 36 a 40 | `trabalhista_rh` | Diretoria de Recursos Humanos | Recibo Trabalhista | `rh`, `trabalhista`, `folha` | Termo de Rescisão do Contrato de Trabalho e Aviso Prévio Indenizado |
| 41 a 45 | `imobiliario_condominio` | Imobiliária Prime & Condomínio Berrini | Contrato | `imobiliario`, `condominio`, `aluguel` | Contrato de Locação Comercial de Conjunto Corporativo — Edifício Berrini |
| 46 a 50 | `bancario_pagamentos` | Banco Itaú Unibanco S.A. | Comprovante Bancário | `banco`, `pix`, `comprovante` | Comprovante de Transferência Instantânea PIX — Liquidação de Fornecedor |
| 51 a 55 | `engenharia_software_busca` | Equipe de Arquitetura Capstone | Relatório Técnico | `arquitetura`, `microsservicos`, `busca` | ADR-006: Padrão Database-per-Service e Extração do Motor de Busca |
| 56 a 60 | `seguranca_lgpd_iam` | Comitê de Segurança e Privacidade | Relatório Técnico | `seguranca`, `lgpd`, `rbac` | Relatório de Impacto à Proteção de Dados Pessoais — Gestão Documental |
| 61 a 65 | `seguros_apolices` | Porto Seguro Cia de Seguros Gerais | Contrato | `seguro`, `apolice`, `patrimonial` | Apólice de Seguro Empresarial e Patrimonial — Cobertura contra Incêndio |
| 66 a 70 | `educacao_academico` | Jala University | Certidão | `educacao`, `certificacao`, `academico` | Certificado de Conclusão — Especialização em Sistemas Distribuídos |
| 71 a 75 | `logistica_transporte` | Expresso Logística & Engenharia S.A. | Nota Fiscal | `logistica`, `manutencao`, `operacoes` | Conhecimento de Transporte Eletrônico — Frete de Equipamentos |

---

### 2.2 Esquemas e Índices Configurados na PoC

#### PostgreSQL 16 + pgvector (`sql/init_pgvector.sql`)

No PostgreSQL, habilitamos as extensões `vector` e `unaccent`, criamos a coluna gerada `search_tsv` atribuindo pesos maiores ao título e aos metadados principais, e criamos os índices GIN para texto e arrays, B-Tree para filtros escalares e HNSW para busca vetorial por distância de cosseno:

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS unaccent;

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
    embedding         vector(64) NOT NULL,
    search_tsv        tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('portuguese', coalesce(title, '')), 'A') ||
        setweight(to_tsvector('portuguese', coalesce(correspondent, '') || ' ' || coalesce(document_type, '')), 'B') ||
        setweight(to_tsvector('portuguese', coalesce(content, '')), 'C') ||
        setweight(to_tsvector('portuguese', coalesce(notes_text, '')), 'D')
    ) STORED
);

CREATE INDEX idx_search_documents_tsv     ON search_documents USING GIN (search_tsv);
CREATE INDEX idx_search_documents_tags    ON search_documents USING GIN (tags);
CREATE INDEX idx_search_documents_viewers ON search_documents USING GIN (viewer_ids);

CREATE INDEX idx_search_documents_embedding_hnsw
    ON search_documents USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 100);
```

#### Elasticsearch 8.15 (`mappings/elasticsearch_mapping.json`)

No Elasticsearch, criamos o índice `paperless_documents_v1` com um analisador para o português que aplica conversão para minúsculas, remoção de acentos, filtro de stopwords e radicalização, além do campo `dense_vector` de 64 dimensões indexado com HNSW:

```json
{
  "settings": {
    "number_of_shards": 1,
    "number_of_replicas": 0,
    "analysis": {
      "filter": {
        "pt_stemmer": { "type": "stemmer", "language": "brazilian" },
        "pt_stop": { "type": "stop", "stopwords": "_brazilian_" }
      },
      "analyzer": {
        "paperless_pt_analyzer": {
          "tokenizer": "standard",
          "filter": ["lowercase", "asciifolding", "pt_stop", "pt_stemmer"]
        }
      }
    }
  },
  "mappings": {
    "dynamic": "strict",
    "properties": {
      "id": { "type": "integer" },
      "title": { "type": "text", "analyzer": "paperless_pt_analyzer" },
      "content": { "type": "text", "analyzer": "paperless_pt_analyzer" },
      "correspondent": {
        "type": "keyword",
        "fields": { "text": { "type": "text", "analyzer": "paperless_pt_analyzer" } }
      },
      "document_type": {
        "type": "keyword",
        "fields": { "text": { "type": "text", "analyzer": "paperless_pt_analyzer" } }
      },
      "tags": { "type": "keyword" },
      "created": { "type": "date", "format": "yyyy-MM-dd" },
      "owner_id": { "type": "integer" },
      "viewer_ids": { "type": "integer" },
      "embedding": {
        "type": "dense_vector",
        "dims": 64,
        "index": true,
        "similarity": "cosine",
        "index_options": { "type": "hnsw", "m": 16, "ef_construction": 100 }
      }
    }
  }
}
```

---

### 2.3 Resultados dos Testes de Indexação e Consulta

O script `run_poc.py` indexou os 75 documentos nos dois bancos e executou 11 consultas divididas em quatro categorias: texto completo, filtros básicos e combinados, busca semântica vetorial e busca híbrida combinando texto e vetor.

#### Métricas Gerais de Desempenho e Consumo de Recursos

| Métrica | PostgreSQL 16 + pgvector | Elasticsearch 8.15 | Comparativo |
| :--- | :---: | :---: | :--- |
| **Documentos indexados** | 75 | 75 | Mesma base carregada nos dois bancos |
| **Tempo de criação do esquema** | 27,89 ms | 220,43 ms | DDL SQL mais rápido que a alocação inicial de shard |
| **Tempo total de indexação** | 59,42 ms | 76,76 ms | 0,79 ms por documento no PG contra 1,02 ms no ES |
| **Latência média de consulta** | 0,75 ms | 12,61 ms | Consultas locais via protocolo binário responderam mais rápido |
| **Latência máxima de consulta** | 1,44 ms | 21,51 ms | Medida nas consultas híbridas com fusão de rankings |
| **Espaço ocupado em disco** | 408 kB | 120,9 kB | A compressão de segmentos do Lucene ocupou menos disco |
| **Uso de memória RAM do contêiner** | 39,11 MiB | 1,08 GiB | O contêiner do PostgreSQL consumiu cerca de 28x menos RAM |

#### 1. Consultas de Texto Completo

| ID | Consulta | Top 3 IDs no pgvector | Tempo PG | Top 3 IDs no Elasticsearch | Tempo ES | Trecho destacado retornado |
| :---: | :--- | :---: | :---: | :---: | :---: | :--- |
| **FTS-01** | `DARF Receita Federal tributos` | `[11, 13, 12]` | 1,12 ms | `[11, 15, 12]` | 15,04 ms | `...regulamentação da <mark>Receita</mark> <mark>Federal</mark>.` |
| **FTS-02** | `Tantivy file locks microsserviço busca` | `[51, 53, 57]` | 0,73 ms | `[53, 51, 57]` | 14,76 ms | `...contenção de <mark>file</mark> <mark>locks</mark> em disco por um <mark>microsserviço</mark> de <mark>busca</mark>...` |
| **FTS-03** | `hemograma cardiologia Hospital Sírio-Libanês` | `[21, 23, 22]` | 0,66 ms | `[21, 22, 23]` | 13,59 ms | `...laboratório clínico do <mark>Hospital</mark> <mark>Sírio</mark>-<mark>Libanês</mark>.` |

#### 2. Consultas com Filtros Básicos e Combinados

| ID | Consulta e Filtros | Top 3 IDs no pgvector | Tempo PG | Top 3 IDs no Elasticsearch | Tempo ES | Concordância |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: |
| **FLT-01** | Texto `consumo tarifa` com `document_type=Fatura`, `created >= 2026-01-01` e `owner_id=1` | `[1, 10, 4]` | 0,77 ms | `[1, 4, 10]` | 9,71 ms | 3 de 3 |
| **FLT-02** | Texto `obrigações cláusulas multa` com `document_type=Contrato` e `tag=juridico` | `[31, 35, 34]` | 0,57 ms | `[35, 31, 34]` | 8,80 ms | 3 de 3 |
| **FLT-03** | Texto `transferência quitação` com `correspondent=Banco Itaú Unibanco S.A.` e `document_type=Comprovante Bancário` | `[49, 46, 47]` | 0,54 ms | `[46, 49, 47]` | 8,79 ms | 3 de 3 |

#### 3. Consultas de Busca Semântica Vetorial

Nas três consultas abaixo, uma busca textual estrita exigindo todas as palavras da pergunta retorna zero resultados nos dois bancos, porque os documentos usam termos técnicos diferentes da pergunta do usuário. A busca vetorial pelo índice HNSW recuperou os documentos corretos com 100% de acerto nas três primeiras posições em ambos os motores:

| ID | Consulta em linguagem natural | Resultados na busca léxica estrita | Top 3 IDs na busca semântica (PG e ES) | Similaridade de cosseno do 1º colocado | Tempo PG vs. ES |
| :---: | :--- | :---: | :--- | :---: | :---: |
| **SEM-01** | `despesas com conta de luz e eletricidade residencial` | 0 | `[3, 1, 4]` — Faturas e avisos de consumo em kWh da Enel | 0,9672 | 0,77 ms vs. 9,22 ms |
| **SEM-02** | `demissão de empregado, acerto trabalhista e saída da empresa` | 0 | `[38, 36, 40]` — Recibo de férias, termo de rescisão CLT e extrato de FGTS | 0,9723 | 0,41 ms vs. 10,21 ms |
| **SEM-03** | `proteção de dados pessoais, privacidade LGPD e bloqueio de acesso não autorizado` | 0 | `[56, 60, 57]` — Relatório de impacto LGPD, resposta a incidentes e matriz RBAC | 0,9743 | 0,44 ms vs. 7,99 ms |

#### 4. Consultas Híbridas Combinando Texto, Vetor e Filtro

| ID | Consulta e Filtro | Top 3 IDs no pgvector | Top 3 IDs no Elasticsearch | Score RRF do 1º colocado | Tempo PG vs. ES |
| :---: | :--- | :---: | :---: | :---: | :---: |
| **HYB-01** | `banco de dados por serviço busca semântica vetorial consistência eventual CAP` com filtro `document_type=Relatório Técnico` | `[51, 53, 55]` | `[51, 55, 53]` | 0,032787 (PG) / 0,032522 (ES) | 1,44 ms vs. 21,51 ms |
| **HYB-02** | `indenização de sinistro franquia e cobertura patrimonial da seguradora` com filtro `document_type=Contrato` | `[61, 63, 64]` | `[61, 63, 64]` | 0,032522 (PG e ES) | 0,77 ms vs. 19,12 ms |

---

### 2.4 Como Reproduzir os Testes

A suíte automatizada em `poc/lab6-search/tests/test_poc.py` valida a geração dos 75 registros, a normalização dos vetores e os resultados das consultas nos dois contêineres:

```bash
cd paperless/poc/lab6-search
docker compose up -d
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python run_poc.py
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -v
```
