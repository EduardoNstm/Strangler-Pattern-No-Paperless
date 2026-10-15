# Reorganização dos repositórios e integração ACL

## Ownership

`ocr` contém o microsserviço OCR Mock, contrato OpenAPI, pacote Python da ACL, testes próprios e documentação técnica/arquitetural. `paperless` contém o legado, o ponto mínimo de integração em `src/documents/consumer.py`, o Compose E2E isolado e o teste de ingestão.

O SDD e os documentos de `specs/ocr-extraction/` foram copiados para `docs/` no `ocr`. O mock foi copiado para `services/ocr-mock/`; a ACL e seus testes foram adaptados para `packages/paperless-ocr-acl/`. O teste E2E e seu auxiliar Django permanecem no Paperless porque consultam a task/modelos e verificam APIs e persistência do host. O runner único fica em `ocr/scripts/` e recebe `PAPERLESS_REPO` explicitamente.

## Decisão de integração no Paperless

A PoC não registra a ACL em `paperless_ngx.parsers`: mantém um único mecanismo de seleção. O registry Paperless seleciona o vencedor legado normalmente; somente depois, o pequeno adaptador em `ConsumerPlugin` pode substituir a classe vencedora se todas as condições forem verdadeiras:

1. `PAPERLESS_OCR_ACL_ENABLED` tem valor true explícito; o default é false.
2. `allow_remote` permite processamento remoto.
3. O MIME pertence ao escopo suportado.
4. O vencedor do registry é exatamente `RasterisedDocumentParser` (Tesseract).

Assim, Azure e qualquer parser externo que tenha vencido a seleção continuam sem substituição. Uma falha da ACL é propagada como `ParseError` classificado; não há nova seleção ou fallback automático para Tesseract depois da falha remota.

O registry atual ordena parsers externos antes dos built-ins em empate e seleciona o maior score. Um entrypoint ACL com score elevado poderia substituir Azure; score menor ainda poderia ultrapassar outros externos. Usar entrypoint para selecionar a ACL exigiria um segundo resolver ou critérios de score concorrentes. A instanciação direta pelo adaptador evita ambos.

## Compatibilidade e dados de operação

- O pacote ACL implementa a interface existente `ParserProtocol`; importa `documents.parsers.ParseError`, `ParserContext`, utilitários e `OcrConfig` do Paperless em runtime.
- A configuração específica ACL vem de variáveis de ambiente lidas pelo pacote, sem novas configurações em `paperless/settings`.
- `ParserContext` permanece sem campos de OCR. A ACL lê o ID da task via `celery.current_task.request.id`; quando executada fora de uma task Celery, usa correlation ID efêmero e não declara idempotência de retry nessa execução isolada.
- O E2E comprovou que, no caminho `consume_file`, o ID recebido pelo upload aparece no evento estruturado da ACL e na submissão correlacionada ao OCR Mock. O mesmo ID é a chave de idempotência do request.
- O pacote é instalado somente na imagem de integração via Docker build context nomeado (`OCR_REPO`). O Paperless original e seus volumes não são alterados.

## Rastreamento do código remanescente no legado

| Arquivo Paperless | Alteração atual | Motivo/evidência |
|---|---|---|
| `src/documents/consumer.py` | bloco pequeno após a seleção do registry; flag desligada por default, teste de `allow_remote`, substituição somente de Tesseract | único ponto que conhece o parser vencedor e preserva precedência existente. Validado pelo teste de roteamento e E2E correlacionado. |
| `docker/compose/docker-compose.ocr-poc-integration.yml` | Compose isolado recebe `OCR_REPO`, usa mock fora do checkout e contexto ACL nomeado; volumes têm namespace configurável | permite build reproduzível entre checkouts e evitar reutilizar volumes antigos com credenciais incompatíveis. Projeto continua `paperless-ocr-poc-integration`. |
| `poc/Dockerfile.paperless-ocr-poc` | instala o wheel ACL a partir do contexto nomeado | dependência runtime apenas da imagem de integração; não incorpora o pacote ao código legado. |
| `tests/integration/test_ocr_acl_e2e.py` e `tests/integration/support/ocr_e2e_worker.py` | E2E carrega o mock por `OCR_REPO`; valida flag pelo ambiente | upload e busca HTTP reais, consulta ORM apenas para task/persistência, e valida logs correlacionados. |

As alterações específicas anteriormente feitas em `src/paperless/settings/__init__.py` e `src/paperless/parsers/__init__.py` foram removidas depois da prova E2E: a flag/configuração é lida pelo pacote e a task ID chegou à ACL via contexto Celery. O `ParserProtocol` não foi alterado. A dependência `httpx` permanece declarada no projeto Paperless, que já importa `httpx` em módulos preexistentes como parsers Tika, rede e views; o pacote ACL também declara sua dependência.

## Execução e prova

A prova de migração está registrada em [evidências](../evidence/README.md). O procedimento de execução de um único comando está em [testing/reproduzir-poc.md](../testing/reproduzir-poc.md). O Compose integration é o único ambiente E2E e não usa serviços/volumes do Paperless original.

A Wiki tem duas páginas-fonte em `docs/wiki/`; são preparadas para publicação, mas a cópia/publicação no repositório GitLab Wiki depende da disponibilidade e aprovação do clone de Wiki.
