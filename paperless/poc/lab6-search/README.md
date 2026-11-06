# PoC Lab 6 — Banco de Dados por Serviço com Busca Semântica

Este diretório contém a Prova de Conceito do Laboratório da Semana 6 (Atividade #1 — Tarefas 1 e 2) para o microsserviço de busca do Paperless-ngx, comparando duas tecnologias de banco de dados em contêineres isolados:

1. **PostgreSQL 16 + pgvector:** Busca textual completa via `tsvector` com dicionário em português e índice GIN, combinada à busca semântica vetorial em vetores de 64 dimensões com índice HNSW e distância de cosseno.
2. **Elasticsearch 8.15:** Busca textual BM25 com analisador em português combinada à busca vetorial em campo `dense_vector` de 64 dimensões com índice HNSW.

---

## Estrutura de Arquivos

```text
poc/lab6-search/
├── docker-compose.yml                # Contêineres pgvector (porta 5433) e elasticsearch (porta 9200)
├── .env.example                      # Variáveis de ambiente configuráveis
├── requirements.txt                  # Dependência do driver PostgreSQL (psycopg)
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

### 3. Executar os testes automatizados

```bash
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -v
```
