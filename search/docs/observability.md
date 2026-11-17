# SEARCH-08 — Observabilidade

Implementação limitada ao Search Service. Não altera ranking, filtros, paginação,
contratos de documentos, autorização, versionamento, idempotência ou tombstones.
As alterações locais das tarefas anteriores foram preservadas.

## Arquivos

Criados nesta tarefa:

- `src/search_service/telemetry.py`: configuração OpenTelemetry, spans seguros,
  instrumentação dos ports, isolamento de falhas e encerramento.
- `src/search_service/metrics.py`: registry Prometheus por aplicação.
- `src/search_service/infrastructure/opensearch/transport.py`: instrumentação e
  propagação no transporte assíncrono oficial do cliente existente.
- `tests/test_observability.py`: testes sem dependências externas.
- `tests/test_observability_integration.py`: testes HTTP, OTLP Protobuf e OpenSearch.
- `docs/observability.md`: configuração, métricas, validação e limitações.

Modificados nesta tarefa:

- `.env.example`, `pyproject.toml`, `uv.lock`.
- `src/search_service/{app,config,logging,__main__}.py`.
- `src/search_service/http/{middleware,exception_handlers,security}.py`.
- `src/search_service/infrastructure/opensearch/client.py`.
- `tests/{conftest,test_entrypoint,test_search}.py`.

Outros arquivos já apareciam modificados ou não rastreados antes desta execução;
essas alterações não pertencem à SEARCH-08.

## Bibliotecas e arquitetura

O logging padrão do Python continua sendo o único sistema de logs. O SDK
[OpenTelemetry](https://opentelemetry.io/docs/languages/python/instrumentation/)
e seu exportador oficial OTLP/HTTP instrumentam traces. O
[prometheus-client](https://prometheus.github.io/client_python/instrumenting/)
fornece contadores, gauges, histogramas e serialização de métricas.
As versões efetivas estão fixadas em `uv.lock`.

O middleware existente de request ID também mede HTTP e cria um único span de
servidor. Não há instrumentação automática paralela. Decoradores na composição
da aplicação envolvem os ports existentes, sem acoplar os casos de uso às
bibliotecas de telemetria. O transporte OpenSearch mede cada chamada lógica,
incluindo as retentativas já definidas pelo cliente; não executa chamadas extras.

Cada aplicação tem seu próprio provider e registry. Não há provider global
mutável, servidor Prometheus, Collector, dashboard ou polling novo.

## Logging e privacidade

Padrão: uma linha JSON por evento em stdout. Campos: `timestamp` UTC, `level`,
`service`, `environment`, `logger`, `message`, `operation`, e, quando disponíveis,
`request_id`, `trace_id`, `span_id`, `status`, `duration_ms`, `error_code`,
`http_method`, `http_route`, `http_status`. Valores ausentes são omitidos.
`SEARCH_LOG_FORMAT=text` mantém os mesmos campos em texto com valores escapados.

INFO registra ciclo de vida, configuração ativa e resumos de operações.
WARNING registra rejeições HTTP e falhas de instrumentação/exportação, estas
limitadas a um aviso por componente por minuto. ERROR registra falhas inesperadas,
contratos inválidos e falha de inicialização do índice. Probes e scrapes saudáveis
ficam em DEBUG. O nível é controlado por `SEARCH_LOG_LEVEL`.

Não são serializados corpos, queries, DSL, OCR, snippets, highlights, allowlists,
IDs de documentos/usuários, Authorization ou exceções completas. O formatter
aceita apenas os campos definidos, ignora extras arbitrários e não imprime
`exc_info`. Logs brutos dos clientes OpenSearch, HTTP e exportadores são
suprimidos pela configuração central, inclusive em DEBUG. Falhas de exportação
continuam diagnosticáveis por aviso seguro e contador. Mensagens de aplicação
devem continuar usando textos e categorias seguros: o formatter não interpreta
nem remove segredos inseridos manualmente em uma mensagem futura.

Use o entrypoint `search-service` ou `python -m search_service` para aplicar essa
configuração de logging; um launcher ASGI alternativo deve chamar
`configure_logging` com os settings antes de servir a aplicação.

## Contexto e spans

O `X-Request-ID` existente aceita um único valor ASCII de 1–128 caracteres,
iniciado por alfanumérico, seguido de alfanuméricos, ponto, hífen ou underscore.
Valores ausentes, repetidos ou inválidos geram UUIDv4. O mesmo ID aparece no
contexto, logs, respostas e erros. Um request ID recebido não prova identidade.

O propagador oficial W3C extrai `traceparent`/`tracestate`, cria contexto quando
necessário e injeta o contexto do span cliente nas chamadas ao OpenSearch,
junto ao request ID. Baggage, Authorization e identidade do chamador não são
encaminhados. ContextVars isolam requisições concorrentes. A autenticação e as
permissões continuam sendo verificadas exclusivamente pela SEARCH-07.

Spans adicionados:

- HTTP: `MÉTODO /rota/{parametro}`, com método, template e status HTTP;
  rotas desconhecidas usam `unmatched` e métodos desconhecidos usam `OTHER`.
- `search.documents`: indicador de filtros, total autorizado retornado e resultado.
- `search.index.document`: upsert de revisão completa, incluindo atualizações.
- `search.delete.document`: exclusão pelo caso de uso existente.
- `opensearch.search`, `opensearch.get`, `opensearch.index`, `opensearch.update`,
  `opensearch.metadata`, `opensearch.schema`, `opensearch.alias`,
  `opensearch.health`, `opensearch.state`, conforme a chamada executada.

Criação e atualização permanecem um único upsert; não é inventada uma distinção
no caso de uso. O delete continua escrevendo tombstone e seu span de backend
é de indexação. IDs, nomes concretos dos índices e payloads não são atributos.
Falhas usam `error.type`, status ERROR e evento seguro `operation.failed`;
mensagens/stack traces de exceções não são exportados. HTTP 4xx esperado não é
classificado como falha interna do servidor.

## Métricas

Todos os histogramas de duração usam **segundos**; logs usam **milissegundos**.
Os histogramas também exportam `_bucket`, `_sum`, `_count`, e o cliente pode
incluir `_created`. As dimensões são categorias limitadas, sem IDs ou texto livre.

| Métrica | Tipo/unidade | Dimensões |
| --- | --- | --- |
| `search_http_requests_total` | contador/requisições | method, route, status_class |
| `search_http_request_duration_seconds` | histograma/segundos | method, route, status_class |
| `search_http_requests_in_progress` | gauge/requisições | nenhuma |
| `search_queries_total` | contador/buscas | outcome, has_filters |
| `search_query_duration_seconds` | histograma/segundos | outcome, has_filters |
| `search_query_errors_total` | contador/falhas | category |
| `search_query_results` | histograma/resultados autorizados | nenhuma |
| `search_index_operations_total` | contador/upserts | operation=upsert, outcome |
| `search_index_duration_seconds` | histograma/segundos | operation=upsert, outcome |
| `search_index_errors_total` | contador/falhas | category |
| `search_delete_operations_total` | contador/exclusões | outcome |
| `search_delete_duration_seconds` | histograma/segundos | outcome |
| `search_delete_errors_total` | contador/falhas | category |
| `search_backend_operations_total` | contador/chamadas lógicas | operation, outcome |
| `search_backend_duration_seconds` | histograma/segundos | operation, outcome |
| `search_backend_errors_total` | contador/falhas | operation, category |
| `search_backend_available` | gauge/0 ou 1 | nenhuma |
| `search_telemetry_errors_total` | contador/falhas | component |

Contadores de operações incluem sucesso e falha após entrada no caso de uso.
401, 403 e validações HTTP não contam como operação executada. As categorias
do backend distinguem timeout, conexão, conflito, ausência, sobrecarga e falha.
Um 404 de leitura do backend pode ser esperado pelo upsert: o span cliente ainda
registra esse resultado, enquanto o caso de uso pode terminar com sucesso.
Disponibilidade começa em NaN e recebe somente o resultado do readiness
existente, sem adicionar consultas ou confundir erro de documento com queda do backend.

`GET /metrics` exige Bearer válido do registro existente de serviços, também em
desenvolvimento. Não exige nem concede permissões de documento. A infraestrutura
deve manter a rota na rede operacional/interna e fornecer TLS como para a API.
Não é publicada no OpenAPI de negócio. Desabilitar métricas remove a rota.

## Configuração por ambiente

Settings lê ambiente e `.env`; nenhum coletor é obrigatório por padrão.

| Variável | Padrão / efeito |
| --- | --- |
| `SEARCH_LOG_LEVEL` | INFO |
| `SEARCH_LOG_FORMAT` | json; aceita text |
| `SEARCH_METRICS_ENABLED` | true |
| `OTEL_SDK_DISABLED` | false; true desliga tracing |
| `OTEL_SERVICE_NAME` | usa SEARCH_SERVICE_NAME se ausente |
| `SEARCH_VERSION`, `SEARCH_ENVIRONMENT` | resource service.version e deployment.environment.name |
| `OTEL_TRACES_EXPORTER` | none; otlp habilita exportação em batch |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | http/protobuf |
| `OTEL_EXPORTER_OTLP_TRACES_PROTOCOL` | override por sinal; apenas http/protobuf |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | http://127.0.0.1:4318; acrescenta /v1/traces |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | override completo, usado literalmente |
| `OTEL_EXPORTER_OTLP_TIMEOUT` | 2 segundos, entre 0 exclusivo e 30 |
| `OTEL_EXPORTER_OTLP_TRACES_TIMEOUT` | override por sinal, em segundos |
| `OTEL_EXPORTER_OTLP_HEADERS`, `OTEL_EXPORTER_OTLP_TRACES_HEADERS` | opcionais, SecretStr, nunca logados |
| `OTEL_TRACES_SAMPLER` | parentbased_traceidratio |
| `OTEL_TRACES_SAMPLER_ARG` | 1.0, razão de amostragem entre 0 e 1 |

Samplers aceitos: always_on, always_off, traceidratio, parentbased_always_on,
parentbased_always_off e parentbased_traceidratio. O SDK também usa os controles
oficiais `OTEL_BSP_*` quando definidos no ambiente do processo. O provider não
captura automaticamente atributos de processo/linha de comando. Credenciais
de coletor devem vir do secret store, não da URL nem do código.

`OTEL_TRACES_EXPORTER=none` mantém IDs e spans locais, sem enviar dados.
Para desabilitar a instrumentação opcional: `OTEL_SDK_DISABLED=true` e
`SEARCH_METRICS_ENABLED=false`. Logging e request ID continuam funcionando.

## Falhas e encerramento

O BatchSpanProcessor oficial exporta fora da requisição, com fila limitada e
retentativas/timeout do exportador oficial. Erros de setup, spans, métricas ou
exportação produzem diagnóstico seguro, sem interromper o negócio. Liveness e
readiness não dependem do coletor. No encerramento há flush e shutdown com
orçamento de `min(5, SEARCH_SHUTDOWN_TIMEOUT_SECONDS)` segundos. Um worker daemon
impede um exportador defeituoso de bloquear indefinidamente o desligamento;
spans pendentes podem ser perdidos ao exceder esse prazo.

## Validação e dependências futuras

Resultado em 17/11/2026: **722 testes passaram**, sem falhas ou skips
(699 unitários/HTTP e 23 de integração), em 144,27 segundos. Inclui o reinício
real do OpenSearch e a persistência de documentos/tombstones. Ruff, mypy
(54 arquivos), consistência do lockfile e `git diff --check` passaram.
Build de wheel e sdist passou; os novos módulos foram importados diretamente
do wheel e a documentação foi verificada dentro do sdist. O contêiner usado
na validação é descartável e foi encerrado após os testes.

Os 41 avisos da suíte são de depreciação: integração TestClient/httpx do
Starlette e `enable_cleanup_closed` do aiohttp sob Python 3.14. Não houve
necessidade de alterar essas dependências ou a infraestrutura do projeto.

Comandos: `uv run pytest -m 'not integration'`, `uv run pytest -m integration`,
`uv run ruff check src tests`, `uv run mypy src tests`, `uv build`.
Testes OpenSearch usam somente um cluster descartável explicitamente informado
por `OPENSEARCH_TEST_URL`. O teste de reinício também exige
`OPENSEARCH_TEST_CONTAINER`, com prefixo de segurança `search03-opensearch-`.
Os demais testes de telemetria usam exporters em memória e peers HTTP locais.

Foram validados logs correlacionados, spans HTTP/aplicação/backend, concorrência,
W3C recebido/ausente/inválido/não amostrado, formato Protobuf OTLP, autenticação
do scrape, labels limitadas, ausência dos marcadores sensíveis em logs/traces,
observabilidade desligada, exportador falhando/bloqueado, prazo de shutdown,
inicialização de um servidor Uvicorn real e operações num OpenSearch 3.2.0 local.

Verificação leve local com 2.000 operações vazias em memória, sem exportação:
12,5 µs/operação com tracing e métricas desabilitados; 39,6 µs/operação com ambos
habilitados. É uma amostra do custo dos wrappers nesta máquina, sem representar
latência de produção ou benchmark do mecanismo de busca. Não há consultas extras
para telemetria, serialização dos payloads nem envio síncrono na requisição.

Limitações: transporte de traces somente OTLP/HTTP Protobuf; métricas por processo
(um worker por instância, como no runtime existente), sem agregação multiprocess;
nenhuma infraestrutura de coleta externa incluída. Para integração futura, o
ecossistema precisa fornecer Collector compatível, política de amostragem,
scraping interno autenticado e propagação W3C pelo monólito/chamadores. Nenhum
outro repositório foi modificado.
