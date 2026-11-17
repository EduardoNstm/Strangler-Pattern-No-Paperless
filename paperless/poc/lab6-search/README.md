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

O teste `test_openapi_contract_defines_search_and_suggest` valida a sintaxe YAML, a versão OpenAPI, os dois endpoints, paginação, modos de busca, schemas e autenticação. Os testes de integração com os bancos exigem os contêineres ativos.

---

## Decisão Tecnológica (Tarefa 3)

**Tecnologia adotada: PostgreSQL 16 + pgvector.** A decisão considera os resultados desta PoC, o porte atual do projeto e o custo operacional. Com 75 documentos, a solução teve latência média de 0,75 ms e consumiu 39,11 MiB, enquanto o Elasticsearch teve 12,61 ms e 1,08 GiB. Os dois motores acertaram as consultas semânticas e atenderam texto completo, filtros e realce.

O Elasticsearch continua sendo uma opção de evolução quando o volume e a taxa de consulta justificarem sharding horizontal nativo, réplicas distribuídas e recursos especializados do ecossistema Elastic. Os números desta PoC são locais e não devem ser extrapolados como benchmark de produção.

| Critério | Peso | pgvector (1–5) | ES (1–5) | Evidência/razão principal |
| :--- | :---: | :---: | :---: | :--- |
| Relevância textual e híbrida | 20% | 4 | 5 | Ambos corretos; ES tem recursos textuais mais maduros |
| Desempenho medido na PoC | 20% | 5 | 3 | 0,75 ms contra 12,61 ms de média |
| Memória e custo | 15% | 5 | 2 | 39,11 MiB contra 1,08 GiB |
| Semântica e filtros | 15% | 5 | 5 | HNSW/cosseno e filtros disponíveis nos dois motores |
| Operação e domínio da equipe | 10% | 5 | 3 | Um único ecossistema SQL reduz especialização operacional |
| Escalabilidade horizontal e HA | 10% | 3 | 5 | Elasticsearch possui sharding e réplicas nativos |
| Consistência e reconciliação | 5% | 5 | 4 | Transações e UPSERT simplificam idempotência no PG |
| Integração e migração | 5% | 5 | 4 | Menor mudança tecnológica para o projeto atual |
| **Total ponderado** | **100%** | **4,60** | **3,85** | **pgvector oferece o melhor ajuste atual** |

---

## API-first (Tarefa 4)

O contrato `openapi.yaml` é a fonte de verdade inicial da API e define:

- `GET /search`: busca textual, semântica ou híbrida, paginação (`page`, `page_size`), filtros de tipo, correspondente, tags e período, além de realce opcional;
- `GET /suggest`: autocompletar por título, correspondente, tipo documental ou tag, com limite e filtro de tipo;
- JWT obrigatório, filtragem por `owner_id`/`viewer_ids` antes da paginação e sugestões protegidas contra vazamento de metadados;
- respostas no formato RFC 9457 (`application/problem+json`) e cabeçalhos de correlação e versão do índice;
- `index_version` e `indexed_at` na resposta para tornar visível a possível defasagem causada pela consistência eventual.

Exemplo:

```bash
curl -G 'http://localhost:8081/api/v1/search' \
  -H 'Authorization: Bearer <token>' \
  --data-urlencode 'q=banco de dados por serviço busca semântica' \
  --data-urlencode 'mode=hybrid' \
  --data-urlencode 'document_type=Relatório Técnico' \
  --data-urlencode 'page=1' \
  --data-urlencode 'page_size=20' \
  --data-urlencode 'highlight=true'
```
