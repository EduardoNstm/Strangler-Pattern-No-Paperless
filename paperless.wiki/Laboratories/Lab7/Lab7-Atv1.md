# Lab 7 — Atividade 1 — Testes de Integração

Divisão combinada no grupo: Marcus, Rafael e André fazem, cada um, 5 testes Frontend ↔ Backend e 5 testes Backend Moderno ↔ ACL. Esta página começa pela parte do André. As seções do Marcus e do Rafael entram abaixo, no mesmo formato.

## Parte do André

### Objetivo

Verificar automaticamente os dois contratos que sustentam a Fase 1: o que a SPA recebe da API do Paperless e o que a ACL troca com o serviço de OCR. Em ambos, cada corpo de resposta é validado com **JSON Schema**, não só o código HTTP.

### Critérios de aceitação

- Códigos positivos (200, 201, 204) e negativos (400, 401, 404, 500) cobertos na API.
- Todo corpo JSON validado por schema de forma automática.
- Mapeamento de carga útil entre legado (`ParserProtocol`) e moderno (contrato OCR v1) conferido nas duas direções com dados reais da execução.
- Falhas induzidas viram erro classificado, sem resultado parcial e sem reenvio.
- Nenhum teste depende de Docker.

### 1. Frontend ↔ Backend

Código: [`src/documents/tests/test_api_frontend_contract.py`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/blob/feature/lab7-integration-tests/src/documents/tests/test_api_frontend_contract.py), branch `feature/lab7-integration-tests` do repositório `paperless`.

Os testes chamam as views reais do Django REST Framework, com banco de teste, nos endpoints de documentos e etiquetas que a SPA Angular usa. Os schemas listam só os campos que o cliente lê, para que um campo novo no backend não quebre o contrato.

| # | Teste | Endpoint | Código | Schema validado |
| :-- | :--- | :--- | :---: | :--- |
| F1 | `test_200_document_list_matches_page_schema` | `GET /api/documents/` | 200 | Página (`count`, `next`, `previous`, `results[]` de Documento) |
| F2 | `test_201_create_tag_returns_created_resource` | `POST /api/tags/` | 201 | Etiqueta (`id`, `slug`, `name`, cores em hexadecimal, `is_inbox_tag`) |
| F3 | `test_204_delete_tag_has_no_body` | `DELETE /api/tags/{id}/` | 204 | Corpo vazio |
| F4 | `test_400_401_404_return_error_schemas` | 6 chamadas em `/api/tags/` e `/api/documents/` | 400, 401, 404 | Erro por campo (`{campo: [mensagens]}`) e erro geral (`{detail}`) |
| F5 | `test_500_unexpected_failure_does_not_leak_internals` | `GET /api/tags/` com falha induzida | 500 | Resposta sem segredo nem caminho interno |

Exemplo de schema e de uso:

```python
DETAIL_ERROR = {
    "type": "object",
    "required": ["detail"],
    "properties": {"detail": {"type": "string", "minLength": 1}},
}

response = self.client.get("/api/documents/999999/")
self.assertEqual(response.status_code, 404)
Draft202012Validator(DETAIL_ERROR).validate(response.json())
```

Descoberta: na primeira execução o validador reprovou o schema da página porque ele exigia o campo `all`, que esta versão da API não devolve. O schema foi corrigido para o que o backend realmente entrega. É o tipo de divergência que um teste só de código HTTP não pega.

### 2. Backend Moderno ↔ ACL

Código: [`packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/ocr/-/blob/feature/lab7-acl-schema-tests/packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py), branch `feature/lab7-acl-schema-tests` do repositório `ocr`.

A abordagem de integração é HTTP. A ACL real conversa com o serviço OCR real (motor `mock`) num servidor HTTP de verdade. Um fixture grava, no lado do serviço, tudo o que chegou e tudo o que foi respondido. Cada corpo é validado contra os schemas do `openapi.json` do serviço e comparado com o lado legado.

| # | Teste | Direção | Schema do `openapi.json` | Mapeamento conferido |
| :-- | :--- | :--- | :--- | :--- |
| A1 | `test_outbound_request_matches_ocr_request_schema` | Legado → moderno | `OcrRequest` | MIME, nome do arquivo, `produce_archive`, modo `auto` → `AUTO`, idioma do `OcrConfig` |
| A2 | `test_outbound_request_carries_service_identity_and_no_legacy_data` | Legado → moderno | cabeçalhos | `task_id` = `Idempotency-Key`, `correlation_id` = `X-Correlation-ID`, Bearer de serviço, nenhum caminho local no corpo |
| A3 | `test_inbound_responses_match_schema_and_map_to_parser_protocol` | Moderno → legado | `AcceptedJob`, `OcrResult`, `Artifact` | `text` → `get_text()`, `page_count` → `get_page_count()`, `sha256` e tamanho do artefato = PDF de `get_archive_path()` |
| A4 | `test_induced_engine_failure_maps_job_error_to_legacy_parse_error` | Falha induzida | `OcrResult`, `JobError` | Motor indisponível → job `failed` → `ParseError` com código `engine_unavailable`, sem reenvio e sem resultado |
| A5 | `test_induced_auth_failure_maps_error_schema_without_creating_job` | Falha induzida | `Error` | Token rejeitado → 401 → código `unauthorized`, nenhum job criado |

Exemplo de carga útil real capturada no teste A1 e validada como `OcrRequest`:

```json
{
  "contract_version": "1",
  "mime_type": "application/pdf",
  "filename": "fatura-2026.pdf",
  "produce_archive": true,
  "ocr_mode": "AUTO",
  "language": "eng",
  "correlation_id": "<task id>",
  "task_id": "<task id>"
}
```

Sobre Testcontainers ou broker real: a integração ACL ↔ OCR é HTTP síncrono, sem broker no caminho. O equivalente aqui é o servidor HTTP real do serviço, e não um dublê do cliente HTTP. Os testes ponta a ponta com contêineres já existem em `paperless/tests/integration/`.

### Matriz de execução

Executado em 15/11/2026 no WSL (Ubuntu 24.04, Python 3.12.3, pytest 9.1.1, Django 5.2.17), sem Docker.

| Suíte | Testes | Resultado | Tempo |
| :--- | :---: | :---: | :---: |
| Frontend ↔ Backend (novos) | 5, com 6 subcasos | 5 aprovados | 9,64 s |
| Backend Moderno ↔ ACL (novos) | 5 | 5 aprovados | 3,36 s |
| Regressão da ACL (suíte existente + novos) | 288 | 288 aprovados | 15,38 s |

### Evidências

```text
platform linux -- Python 3.12.3, pytest-9.1.1, pluggy-1.6.0
django: version: 5.2.17, settings: paperless.settings (from ini)
collected 5 items

documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_200_document_list_matches_page_schema PASSED [ 20%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_201_create_tag_returns_created_resource PASSED [ 40%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_204_delete_tag_has_no_body PASSED [ 60%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_400_401_404_return_error_schemas PASSED [ 80%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_500_unexpected_failure_does_not_leak_internals PASSED [100%]

===================== 5 passed, 6 subtests passed in 9.64s =====================
```

```text
collected 5 items

packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_outbound_request_matches_ocr_request_schema PASSED [ 20%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_outbound_request_carries_service_identity_and_no_legacy_data PASSED [ 40%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_inbound_responses_match_schema_and_map_to_parser_protocol PASSED [ 60%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_induced_engine_failure_maps_job_error_to_legacy_parse_error PASSED [ 80%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_induced_auth_failure_maps_error_schema_without_creating_job PASSED [100%]

============================== 5 passed in 3.36s ===============================
```

### Como reproduzir

Em Linux ou WSL, com `uv` instalado e os dois repositórios lado a lado:

```bash
cd paperless && uv sync --group testing
export PAPERLESS_SECRET_KEY=qualquer-valor-de-teste

# Frontend <-> Backend
cd src && uv run pytest -o addopts="" -v documents/tests/test_api_frontend_contract.py

# Backend Moderno <-> ACL
OCR=../../ocr
PYTHONPATH=$OCR/packages/paperless-ocr-acl/src:$OCR/scripts:. \
  uv run pytest -c $OCR/scripts/ocr-pytest.ini --rootdir $OCR -v \
  $OCR/packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py
```

### Para Marcus e Rafael não repetirem

Já cobertos: `GET /api/documents/`, `POST` e `DELETE` em `/api/tags/`, e na ACL o mapeamento de `OcrRequest`, `AcceptedJob`, `OcrResult`, `JobError` e `Error` com falha de motor e de token. Livres, entre outros: upload (`POST /api/documents/post_document/`), busca (`GET /api/documents/?query=`), `PATCH` de documento, correspondentes e tipos de documento, tarefas (`GET /api/tasks/`); na ACL, 409 de idempotência, 413 de tamanho, 415 de MIME, timeout, artefato corrompido e o roteamento por flag.
