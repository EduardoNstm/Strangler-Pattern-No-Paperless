# OCR Mock — implementação da PoC

O serviço independente em [`services/ocr-mock/`](../../services/ocr-mock/) implementa o contrato HTTP v1 para validar a integração. Ele não executa OCR real: responde determinísticamente com `OCR mock result` e, quando solicitado, entrega um PDF sintético válido.

O contrato OpenAPI está em [`openapi.json`](../../services/ocr-mock/openapi.json). O serviço aceita `Idempotency-Key`, valida autenticação de desenvolvimento, limite de tamanho e MIME suportados, e expõe `/health`.

A integração com Paperless é realizada pelo pacote ACL em `packages/paperless-ocr-acl/`. O Paperless E2E, seu Compose isolado e o teste de ingestão permanecem no repositório `paperless`; consulte [como reproduzir](../testing/reproduzir-poc.md).

## Limites

- O mock não demonstra qualidade, idioma ou capacidade de um mecanismo OCR de produção.
- O estado de operações e idempotência é mantido em memória; reiniciar o processo elimina esse estado.
- Autenticação e credenciais documentadas são exclusivamente de desenvolvimento.


## Operação local

O serviço exige `OCR_MOCK_DEV_TOKEN`, não publica porta no host, já que a rede do Compose é interna, não usa volumes e não se conecta ao Paperless. `GET /health` e `GET /openapi.json` ficam disponíveis sem autenticação; os endpoints `/v1/ocr-jobs` exigem Bearer token. `OCR_MOCK_MAX_DOCUMENT_BYTES` configura o limite (padrão 10 MiB) e `OCR_MOCK_RETENTION_SECONDS` a retenção em memória (padrão 300 segundos).

Os cinco testes HTTP podem ser executados pelo runner integrado. Eles também são descobertos como `unittest` pelo pytest. O runner único inicia o Compose E2E; ele não executa `down` nem apaga volumes. Para repetição do E2E com o mesmo namespace, use a mesma senha descartável de banco em cada execução. Se for necessário gerar novas credenciais, use novo `PAPERLESS_OCR_POC_VOLUME_NAMESPACE`; os volumes anteriores ficam preservados.
