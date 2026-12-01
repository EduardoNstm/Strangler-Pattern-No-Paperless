# PoC Lab 6 — Banco de Dados por Serviço com Busca Semântica

Este diretório contém a Prova de Conceito do Laboratório da Semana 6 (Atividade #1 — Tarefas 1 a 4) para o microsserviço de busca do Paperless-ngx, comparando duas tecnologias de banco de dados em contêineres isolados:

1. **PostgreSQL 16 + pgvector:** Busca textual completa via `tsvector` com dicionário em português e índice GIN, combinada à busca semântica vetorial em vetores de 64 dimensões com índice HNSW e distância de cosseno.
2. **Elasticsearch 8.15:** Busca textual BM25 com analisador em português combinada à busca vetorial em campo `dense_vector` de 64 dimensões com índice HNSW.

---

## Estrutura de Arquivos

```text
poc/lab6-search/
├── docker-compose.yml                # Contêineres pgvector (porta 5433) e elasticsearch (porta 9200)
├── .env.example                      # Variáveis de ambiente configuráveis
├── requirements.txt                  # Dependências de PostgreSQL e validação YAML
├── openapi.yaml                      # Contrato API-first OpenAPI 3.1 (/search e /suggest)
├── dataset/
│   ├── generate_dataset.py           # Gerador determinístico de 75 documentos e embeddings de 64 dimensões
│   └── documents_75.json             # Base de 75 documentos do domínio do Paperless-ngx
├── sql/
│   └── init_pgvector.sql             # Criação de extensões, tabela e índices GIN, B-Tree e HNSW
├── mappings/
│   └── elasticsearch_mapping.json    # Analisador em português e mapeamento do índice no Elasticsearch
├── poc_pgvector.py                   # Execução da PoC no PostgreSQL 16 + pgvector
├── poc_elasticsearch.py              # Execução da PoC no Elasticsearch 8.15
├── run_poc.py                        # Benchmark comparativo e coleta de uso de memória via docker stats
├── results/
│   └── poc_benchmark_results.json    # Resultados gerados pela execução real nos contêineres
└── tests/
    └── test_poc.py                   # Testes automatizados com unittest
```

---

## Como Executar

### 1. Subir os contêineres

```bash
cd poc/lab6-search
docker compose up -d
docker compose ps
```

### 2. Instalar dependências e rodar o comparativo

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

.venv/bin/python run_poc.py
```

### 3. Validar e visualizar o contrato OpenAPI

O arquivo `openapi.yaml` pode ser aberto diretamente no [Swagger Editor](https://editor.swagger.io/). Ele especifica autenticação JWT, os modos de busca `text`, `semantic` e `hybrid`, filtros, paginação, realce, sugestões, respostas de erro e exemplos.

Para servi-lo localmente com Swagger UI:

```bash
docker run --rm -p 8082:8080 \
  -e SWAGGER_JSON=/contract/openapi.yaml \
  -v "$(pwd)/openapi.yaml:/contract/openapi.yaml:ro" \
  swaggerapi/swagger-ui
```

Acesse `http://localhost:8082`. O servidor da PoC descrito no contrato é `http://localhost:8081/api/v1`.

### 4. Executar os testes automatizados

```bash
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -v
```

---

## Semana 7 — Atividade 2: backfill idempotente de demonstração

`migrate_activity2.py` demonstra a fase **Migrate** do EMC com os 75 documentos
de teste existentes. A origem JSON permanece intacta; o destino fica isolado no
schema PostgreSQL `lab7_activity2`, sem recriar nem remover as tabelas da PoC.
O script valida a origem, trabalha em lotes, grava checkpoints por lote, retoma
após interrupção e usa `UPSERT` com proteção contra atualizações antigas.

O ensaio inclui um dry-run, interrupção induzida e retomada, replay completo
para conferir idempotência, conciliação por ID/checksum/metadados e troca da rota
do laboratório entre a origem legada e o destino novo. Essa rota é apenas um
harness local; não representa um roteador integrado ao Paperless nem uma
migração de produção.

O resultado medido está em `results/activity2_migration_evidence.json` e a
documentação da atividade está em `paperless.wiki/Laboratories/Lab7/Lab7-Atv2.md`
na raiz do workspace.

### Executar a demonstração

```bash
cd poc/lab6-search
docker compose -p ds6-lab7-activity2 -f docker-compose.activity2.yml up -d
uv pip install --python ../../.venv/bin/python -r requirements.txt

PGVECTOR_PORT=55432 ../../.venv/bin/python migrate_activity2.py migrate --dry-run
PGVECTOR_PORT=55432 ../../.venv/bin/python migrate_activity2.py exercise
PYTHONPATH=. ../../.venv/bin/python -m unittest tests/test_activity2_migration.py -v
```

Para conferir manualmente e alternar a rota do harness:

```bash
PGVECTOR_PORT=55432 ../../.venv/bin/python migrate_activity2.py verify
PGVECTOR_PORT=55432 ../../.venv/bin/python migrate_activity2.py route --to activity2
PGVECTOR_PORT=55432 ../../.venv/bin/python migrate_activity2.py search --query Enel
PGVECTOR_PORT=55432 ../../.venv/bin/python migrate_activity2.py route --to legacy
PGVECTOR_PORT=55432 ../../.venv/bin/python migrate_activity2.py search --query Enel
```

O banco da atividade usa um volume próprio. Para encerrar o serviço sem apagar
o volume de evidências:

```bash
docker compose -p ds6-lab7-activity2 -f docker-compose.activity2.yml stop
```
