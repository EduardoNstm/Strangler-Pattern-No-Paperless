# Lab 6 — Atividade 4 — API Preliminar (API-first / OpenAPI)

Nesta publicação, consulte o [contrato preliminar da PoC](../../../paperless/poc/lab6-search/openapi.yaml) e o [contrato do serviço Search implementado](../../../search/openapi.json).

Esta página documenta exclusivamente a quarta parte da Atividade #1: a definição API-first do serviço de busca.

## 4.1 Contrato como Fonte de Verdade

O contrato foi definido antes da implementação do transporte HTTP em **OpenAPI 3.1.0** e está versionado no repositório em:

[`poc/lab6-search/openapi.yaml`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/blob/develop/poc/lab6-search/openapi.yaml)

O contrato inclui os endpoints obrigatórios `/search` e `/suggest`, autenticação JWT, exemplos, paginação, filtros, realce, modos textual/semântico/híbrido, schemas de resposta, erros padronizados e indicadores de atualização do índice. O servidor local previsto é `http://localhost:8081/api/v1`.

## 4.2 `GET /search`

Executa a pesquisa apenas sobre documentos autorizados para o usuário do token. O filtro de acesso (`owner_id = usuário` ou usuário presente em `viewer_ids`) deve ser aplicado **antes** do ranking e da paginação, evitando contagens ou metadados de documentos não autorizados.

| Parâmetro | Tipo | Obrigatório | Padrão/limite | Descrição |
| :--- | :--- | :---: | :--- | :--- |
| `q` | string | Sim | 1 a 500 caracteres | Texto ou pergunta em linguagem natural. |
| `mode` | enum | Não | `hybrid` | `text`, `semantic` ou `hybrid`; o híbrido combina rankings por RRF. |
| `page` | inteiro | Não | 1; mínimo 1 | Página solicitada. |
| `page_size` | inteiro | Não | 20; máximo 100 | Quantidade de resultados por página. |
| `document_type` | string | Não | máximo 100 caracteres | Filtro exato pelo tipo documental. |
| `correspondent` | string | Não | máximo 200 caracteres | Filtro exato pelo correspondente. |
| `tags` | array | Não | máximo 20 valores | Tags repetíveis na query string. |
| `created_from` | data ISO 8601 | Não | inclusiva | Início do período de criação. |
| `created_to` | data ISO 8601 | Não | inclusiva | Fim do período; não pode anteceder `created_from`. |
| `highlight` | booleano | Não | `true` | Retorna trechos com termos realçados por `<mark>`. |

Exemplo de chamada:

```http
GET /api/v1/search?q=banco%20de%20dados%20por%20serviço&mode=hybrid&document_type=Relatório%20Técnico&page=1&page_size=20&highlight=true HTTP/1.1
Host: localhost:8081
Authorization: Bearer <token>
Accept: application/json
```

Exemplo resumido de resposta `200 OK`:

```json
{
  "query": "banco de dados por serviço busca semântica",
  "mode": "hybrid",
  "page": 1,
  "page_size": 20,
  "total": 2,
  "total_pages": 1,
  "took_ms": 1.44,
  "index_version": "event-1842",
  "indexed_at": "2026-11-06T19:26:59Z",
  "results": [
    {
      "id": 51,
      "title": "ADR-006: Padrão Database-per-Service",
      "correspondent": "Equipe de Arquitetura Capstone",
      "document_type": "Relatório Técnico",
      "tags": ["arquitetura", "microsservicos", "busca"],
      "created": "2026-06-07",
      "score": 0.032787,
      "highlights": {
        "content": ["...<mark>banco de dados</mark> por serviço..."]
      }
    }
  ]
}
```

## 4.3 `GET /suggest`

Fornece autocompletar por prefixo. As sugestões também devem passar pelo filtro de autorização para impedir que o nome de um documento, correspondente ou tag confidencial seja revelado.

| Parâmetro | Tipo | Obrigatório | Padrão/limite | Descrição |
| :--- | :--- | :---: | :--- | :--- |
| `q` | string | Sim | 2 a 100 caracteres | Prefixo digitado. |
| `field` | enum | Não | `all` | `all`, `title`, `correspondent`, `document_type` ou `tag`. |
| `limit` | inteiro | Não | 10; máximo 20 | Número máximo de sugestões. |
| `document_type` | string | Não | máximo 100 caracteres | Restringe sugestões a um tipo. |

Exemplo:

```http
GET /api/v1/suggest?q=rece&field=all&limit=10 HTTP/1.1
Host: localhost:8081
Authorization: Bearer <token>
Accept: application/json
```

```json
{
  "query": "rece",
  "took_ms": 0.31,
  "suggestions": [
    {
      "text": "Receita Federal do Brasil",
      "field": "correspondent",
      "document_count": 5
    }
  ]
}
```

## 4.4 Paginação, Ranking, Realce e Segurança

- A paginação é baseada em `page` e `page_size` nesta versão preliminar. Para volumes elevados, a implementação poderá evoluir para cursor/search-after sem quebrar os campos de resultado atuais.
- `mode=text` usa `tsvector` com pesos A–D; `mode=semantic` consulta o HNSW por distância de cosseno; `mode=hybrid` une as listas por Reciprocal Rank Fusion (RRF).
- O conteúdo inserido em `highlights` deve ser escapado antes da inclusão das únicas tags permitidas, `<mark>` e `</mark>`, prevenindo XSS no cliente.
- JWT Bearer é obrigatório. O serviço deriva a identidade e as permissões do token; não aceita `owner_id` arbitrário como filtro público.
- `/suggest` aplica as mesmas permissões da busca e não retorna sugestões globais que possam vazar metadados.
- O limite `page_size <= 100`, o tamanho máximo de `q` e rate limiting reduzem consultas abusivas. Respostas `429` incluem `Retry-After`.

## 4.5 Consistência Eventual Visível na API

Como a projeção de busca é atualizada de forma assíncrona, cada resposta de busca inclui:

- `index_version`: identificador do último evento aplicado;
- `indexed_at`: instante da última atualização visível;
- cabeçalho `X-Search-Index-Version`: permite correlação em logs e testes.

Esses campos permitem ao cliente e à observabilidade distinguir “nenhum resultado” de uma possível defasagem recente. Enquanto o índice estiver em reconstrução ou indisponível, a API retorna `503 Search Unavailable` com `Retry-After`, sem consultar diretamente o banco privado do serviço de documentos.

## 4.6 Erros Padronizados

Erros usam `application/problem+json`, seguindo o formato Problem Details (RFC 9457):

| Status | Situação |
| :---: | :--- |
| `400` | Parâmetros contraditórios, como período de datas invertido. |
| `401` | Token ausente, inválido ou expirado. |
| `422` | Campo fora do tipo, formato ou limite documentado. |
| `429` | Limite de requisições excedido. |
| `503` | Banco/índice indisponível ou reconstruindo. |

Cada erro contém `type`, `title`, `status`, `detail` e `request_id`; erros de validação podem incluir um mapa `errors` por campo.

## 4.7 Validação e Visualização do Contrato

O contrato pode ser aberto no Swagger Editor ou servido localmente com Swagger UI:

```bash
cd paperless/poc/lab6-search
docker run --rm -p 8082:8080 \
  -e SWAGGER_JSON=/contract/openapi.yaml \
  -v "$(pwd)/openapi.yaml:/contract/openapi.yaml:ro" \
  swaggerapi/swagger-ui
```

Depois, acessar `http://localhost:8082`.

A suíte automatizada carrega o YAML e verifica versão, endpoints, paginação, modos de busca, schemas e autenticação:

```bash
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -p 'test_poc.py' -k openapi -v
```

## 4.8 Critérios de Aceite da Implementação HTTP Futura

1. O código gerado/implementado deve permanecer compatível com `openapi.yaml` em CI.
2. `/search` deve executar os três modos, filtros, paginação e realce sobre PostgreSQL + pgvector.
3. `/suggest` deve retornar apenas sugestões derivadas de documentos autorizados.
4. Testes de contrato devem cobrir respostas `200`, `400`, `401`, `422`, `429` e `503`.
5. Métricas mínimas: latência por modo, taxa de erro, atraso do consumidor, último evento aplicado e tamanho da DLQ.
