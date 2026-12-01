# Lab 7 — Atividade 1 — Testes de Integração

As suítes publicadas podem ser consultadas em [testes da API do Paperless](../../../paperless/src/documents/tests/test_api_frontend_contract.py) e [testes do mapeamento de schema da ACL](../../../ocr/packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py). Os links ao GitLab nas seções abaixo registram as branches de origem.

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

---

## Parte do Rafael

### Objetivo

Expandir a verificação automatizada de contrato em ambas as fronteiras do sistema moderno:

1. **Frontend ↔ Backend**: cobrir os endpoints de correspondentes (`/api/correspondents/`), tipos de documento (`/api/document_types/`) e edição parcial de metadados de documento (`PATCH /api/documents/{id}/`), validando códigos HTTP positivos (`200`, `201`, `204`) e negativos (`400`, `401`, `404`, `500`) com **JSON Schema**.
2. **Backend Moderno ↔ ACL**: validar na integração HTTP real entre `ACLDocumentParser` e o serviço OCR os fluxos sem geração de arquivo PDF (`produce_archive=False` com `image/png`), prontidão do serviço (`GET /health` `200` e `503`), conflito de idempotência (`409 IDEMPOTENCY_CONFLICT`), rejeição de artefato corrompido por divergência de `sha256` (`invalid_artifact`) e recuperação automática em falha transitória de polling (`503 ENGINE_UNAVAILABLE` com `retryable=true`).

### Critérios de aceitação

- Todos os códigos HTTP positivos (`200`, `201`, `204`) e negativos (`400`, `401`, `404`, `500`) exercitados nos fluxos de correspondentes, tipos de documento e atualização de documento (`PATCH`).
- Validação automática de payload via `Draft202012Validator` (`jsonschema`) tanto para entidades (`CORRESPONDENT`, `DOCUMENT_TYPE`, `DOCUMENT_DETAIL`) quanto para erros (`FIELD_ERRORS`, `DETAIL_ERROR`).
- Validação cruzada contra o `openapi.json` do serviço OCR (`OcrRequest`, `AcceptedJob`, `OcrResult`, `Artifact`, `Error` e schemas de `/health`) com verificação de integridade no `ParserProtocol` e limpeza de arquivos temporários (`scratch`).

### 1. Frontend ↔ Backend

Código: [`src/documents/tests/test_api_frontend_contract.py`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/blob/feature/lab7-integration-tests/src/documents/tests/test_api_frontend_contract.py), branch `feature/lab7-integration-tests` do repositório `paperless`.

| # | Teste | Endpoint | Código | Schema validado |
| :-- | :--- | :--- | :---: | :--- |
| F6 | `test_201_create_correspondent_and_document_type_match_schemas` | `POST /api/correspondents/` e `POST /api/document_types/` | 201 | `CORRESPONDENT` e `DOCUMENT_TYPE` (`id`, `slug`, `name`, `match`, `matching_algorithm`, `is_insensitive`, `owner`, `user_can_change`) |
| F7 | `test_200_patch_document_updates_metadata_and_matches_schema` | `PATCH /api/documents/{id}/` | 200 | `DOCUMENT_DETAIL` (`id`, `title`, `correspondent`, `document_type`, `tags`, `modified`, `permissions`, `notes`, `custom_fields`) |
| F8 | `test_204_delete_correspondent_removes_entity_and_clears_document_fk` | `DELETE /api/correspondents/{id}/` + `GET /api/documents/{id}/` | 204, 200 | Corpo vazio no `204` e `DOCUMENT_DETAIL` com `correspondent: null` no `200` |
| F9 | `test_400_401_404_on_correspondents_document_types_and_document_patch` | 6 chamadas em `/api/correspondents/`, `/api/document_types/` e `/api/documents/{id}/` | 400, 401, 404 | `FIELD_ERRORS` (regex inválido, FK inexistente) e `DETAIL_ERROR` (sem autenticação e ID inexistente) |
| F10 | `test_500_unexpected_failure_on_document_patch_does_not_leak_internals` | `PATCH /api/documents/{id}/` com falha induzida | 500 | Resposta sem vazamento de credenciais/caminhos e documento preservado no banco |

Exemplo de schema com validação da diferença de representação entre `GET` e `PATCH`:

```python
DOCUMENT_DETAIL = {
    "type": "object",
    "required": [
        "id", "title", "content", "correspondent", "document_type",
        "storage_path", "tags", "created", "modified", "added",
        "archive_serial_number", "original_file_name", "archived_file_name",
        "owner", "notes", "custom_fields",
    ],
    "properties": {
        **DOCUMENT["properties"],
        "storage_path": {"type": ["integer", "null"]},
        "modified": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}T"},
        "user_can_change": {"type": "boolean"},
        "permissions": PERMISSIONS,
    },
    "oneOf": [
        {"required": ["user_can_change"]},
        {"required": ["permissions"]},
    ],
}
```

Descoberta: ao validar a resposta do `PATCH /api/documents/{id}/` com o mesmo schema de `GET /api/documents/{id}/`, o `Draft202012Validator` apontou a ausência de `user_can_change`. A inspeção de `DocumentSerializer.__init__` mostrou que métodos `PATCH` e `PUT` forçam `full_perms=True`, fazendo `OwnedObjectSerializer` substituir `user_can_change` pelo objeto completo `permissions` (`view`/`change` para `users` e `groups`). O schema `DOCUMENT_DETAIL` passou a expressar explicitamente essa invariante com `oneOf`.

### 2. Backend Moderno ↔ ACL

Código: [`packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/ocr/-/blob/feature/lab7-acl-schema-tests/packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py), branch `feature/lab7-acl-schema-tests` do repositório `ocr`.

| # | Teste | Direção | Schema do `openapi.json` | Mapeamento conferido |
| :-- | :--- | :--- | :--- | :--- |
| A6 | `test_outbound_and_inbound_without_archive_maps_empty_artifacts_schema` | Legado ↔ moderno | `OcrRequest`, `AcceptedJob`, `OcrResult` | Entrada `image/png` com `produce_archive=False` e `ocr_language="por+eng"` → `artifacts: []`, `get_text()` e `get_page_count()` preenchidos, `get_archive_path() is None` |
| A7 | `test_health_endpoint_matches_openapi_schema_for_ready_and_unavailable_states` | Moderno (`GET /health`) | `/health` `200` e `503` | Estado pronto (`200`, `ready: true`) e falha induzida (`503`, `ready: false`, `error_code: "engine_unavailable"`) aderentes ao contrato OpenAPI |
| A8 | `test_induced_idempotency_conflict_returns_409_error_schema_and_maps_to_parse_error` | Falha induzida | `Error` (`409`) | Reuso de `Idempotency-Key` (`task_id`) com documento distinto → `409 IDEMPOTENCY_CONFLICT` (`retryable: false`) → `OCRACLParseError(code="idempotency_conflict")` |
| A9 | `test_induced_corrupted_artifact_digest_fails_integrity_check_and_cleans_scratch` | Falha induzida | `AcceptedJob`, `OcrResult`, `Artifact` | Bytes do PDF adulterados após `OcrResult` válido → divergência de SHA-256 → `OCRACLParseError(code="invalid_artifact")` e remoção de `archive.pdf.part` |
| A10 | `test_transient_503_on_poll_retries_and_completes_with_valid_schemas` | Falha transitória induzida | `AcceptedJob`, `Error` (`503`), `OcrResult` | Primeiro `GET /v1/ocr-jobs/{id}` devolve `503 ENGINE_UNAVAILABLE` (`retryable: true`) → ACL faz backoff sem reenviar o `POST` e conclui com `OcrResult` válido |

Exemplo de carga útil de erro `409` capturada no teste A8 e validada contra `#/components/schemas/Error`:

```json
{
  "code": "IDEMPOTENCY_CONFLICT",
  "correlation_id": "corr-idem-2",
  "error": "idempotency_conflict",
  "message": "Idempotency key was reused with a different request",
  "request_id": "<uuid>",
  "retryable": false
}
```

### Matriz de execução

Executado em 15/11/2026 no WSL2 (Arch Linux, Python 3.12.16, pytest 9.1.1, Django 5.2.17), sem Docker.

| Suíte | Testes | Resultado | Tempo |
| :--- | :---: | :---: | :---: |
| Frontend ↔ Backend (acumulado: André + Rafael) | 10, com 12 subcasos | 10 aprovados | 6,42 s |
| Backend Moderno ↔ ACL (acumulado: André + Rafael) | 10 | 10 aprovados | 5,68 s |
| Regressão da ACL (suíte existente + 10 novos) | 293 | 293 aprovados | 15,21 s |

### Evidências

```text
platform linux -- Python 3.12.16, pytest-9.1.1, pluggy-1.6.0
django: version: 5.2.17, settings: paperless.settings (from ini)
collected 10 items

documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_200_document_list_matches_page_schema PASSED [ 10%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_200_patch_document_updates_metadata_and_matches_schema PASSED [ 20%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_201_create_correspondent_and_document_type_match_schemas PASSED [ 30%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_201_create_tag_returns_created_resource PASSED [ 40%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_204_delete_correspondent_removes_entity_and_clears_document_fk PASSED [ 50%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_204_delete_tag_has_no_body PASSED [ 60%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_400_401_404_on_correspondents_document_types_and_document_patch PASSED [ 70%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_400_401_404_return_error_schemas PASSED [ 80%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_500_unexpected_failure_does_not_leak_internals PASSED [ 90%]
documents/tests/test_api_frontend_contract.py::TestApiFrontendContract::test_500_unexpected_failure_on_document_patch_does_not_leak_internals PASSED [100%]

==================== 10 passed, 12 subtests passed in 6.42s ====================
```

```text
collected 10 items

packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_outbound_request_matches_ocr_request_schema PASSED [ 10%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_outbound_request_carries_service_identity_and_no_legacy_data PASSED [ 20%]
packages/paperless-ocr-acl/tests/test_inbound_responses_match_schema_and_map_to_parser_protocol PASSED [ 30%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_induced_engine_failure_maps_job_error_to_legacy_parse_error PASSED [ 40%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_induced_auth_failure_maps_error_schema_without_creating_job PASSED [ 50%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_outbound_and_inbound_without_archive_maps_empty_artifacts_schema PASSED [ 60%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_health_endpoint_matches_openapi_schema_for_ready_and_unavailable_states PASSED [ 70%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_induced_idempotency_conflict_returns_409_error_schema_and_maps_to_parse_error PASSED [ 80%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_induced_corrupted_artifact_digest_fails_integrity_check_and_cleans_scratch PASSED [ 90%]
packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py::test_transient_503_on_poll_retries_and_completes_with_valid_schemas PASSED [100%]

============================== 10 passed in 5.68s ==============================
```

### Para Marcus não repetir

Já cobertos (André + Rafael):
- **Frontend ↔ Backend**: `GET /api/documents/`, `PATCH /api/documents/{id}/`, `POST` e `DELETE` em `/api/tags/`, `POST` e `DELETE` em `/api/correspondents/`, `POST` e `GET` em `/api/document_types/`.
- **Backend Moderno ↔ ACL**: mapeamento de `OcrRequest` (PDF com arquivo e PNG sem arquivo), `AcceptedJob`, `OcrResult`, `Artifact`, `JobError`, `Error` (`401`, `409`, `503` transitório no polling), `/health` (`200` e `503`) e integridade de artefato (`invalid_artifact`).

Livres para o Marcus, entre outros:
- **Frontend ↔ Backend**: upload (`POST /api/documents/post_document/`), busca (`GET /api/documents/?query=`), tarefas (`GET /api/tasks/`), caminhos de armazenamento (`/api/storage_paths/`), visualizações salvas (`/api/saved_views/`) ou ações em lote (`/api/documents/bulk_edit/`).
- **Backend Moderno ↔ ACL**: `413` de limite de tamanho (`document_too_large` / `RESOURCE_LIMIT`), `415` de tipo MIME não suportado (`unsupported_mime` / `UNSUPPORTED_MEDIA`), `400` de idioma/opções inválidas (`LANGUAGE_UNAVAILABLE` / `INVALID_OPTIONS`), `timeout` / `504 DEADLINE_EXCEEDED` e roteamento condicional por feature flag (`route_to_acl_if_eligible` / `acl_feature_enabled`).
