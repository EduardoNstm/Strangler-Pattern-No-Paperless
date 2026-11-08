# OCR Mock — implementação da PoC

O serviço independente em [`services/ocr-mock/`](../../services/ocr-mock/) implementa o contrato HTTP v1 para validar a integração. O motor é escolhido na construção da imagem, pelo build arg `OCR_ENGINE`, e os dois ficam atrás da mesma interface em [`engine.py`](../../services/ocr-mock/engine.py):

| Motor | Imagem | Comportamento |
| --- | --- | --- |
| `mock` (padrão) | 177 MB | responde `OCR mock result` e entrega um PDF sintético válido |
| `tesseract` | 584 MB | OCR real com OCRmyPDF e Tesseract, texto extraído do documento |

O padrão continua sendo `mock`, então nada muda para quem não pedir o contrário. O contrato HTTP não depende dessa escolha: é o mesmo código servindo os dois motores, e a mesma suíte passa em ambos.

O motor real roda inteiramente dentro do contêiner. Não há serviço pago, chave de API nem saída para a internet, e por isso o isolamento de rede do Compose continua valendo. Os pacotes de idioma `eng` e `por` vêm na imagem.

O OCR roda fora do ciclo da requisição: o `POST` devolve `202` e o job nasce em `running`, enquanto uma thread o leva a `completed` ou `failed`. Erros do motor têm código próprio no contrato — `500 INTERNAL`, `503 ENGINE_UNAVAILABLE` e `504 DEADLINE_EXCEEDED`, os dois últimos marcados como retentáveis.

O contrato OpenAPI está em [`openapi.json`](../../services/ocr-mock/openapi.json). O serviço aceita `Idempotency-Key`, valida autenticação de desenvolvimento, limite de tamanho e MIME suportados, e expõe `/health`.

A integração com Paperless é realizada pelo pacote ACL em `packages/paperless-ocr-acl/`. O Paperless E2E, seu Compose isolado e o teste de ingestão permanecem no repositório `paperless`; consulte [como reproduzir](../testing/reproduzir-poc.md).

## Limites

- O motor `mock`, que é o padrão, não demonstra qualidade, idioma ou capacidade de um mecanismo OCR de produção.
- O motor `tesseract` demonstra que o contrato suporta OCR real, não desempenho nem qualidade de produção. Não houve ajuste de pré-processamento, idioma por página ou paralelismo.
- O estado de operações e idempotência é mantido em memória; reiniciar o processo elimina esse estado.
- Autenticação e credenciais documentadas são exclusivamente de desenvolvimento.


## Operação local

O serviço exige `OCR_MOCK_DEV_TOKEN`, não publica porta no host, já que a rede do Compose é interna, não usa volumes e não se conecta ao Paperless. `GET /health` e `GET /openapi.json` ficam disponíveis sem autenticação; os endpoints `/v1/ocr-jobs` exigem Bearer token. `OCR_MOCK_MAX_DOCUMENT_BYTES` configura o limite (padrão 10 MiB) e `OCR_MOCK_RETENTION_SECONDS` a retenção em memória (padrão 300 segundos).

Os oito testes HTTP podem ser executados pelo runner integrado. Eles também são descobertos como `unittest` pelo pytest. Para rodar os dois motores de uma vez, sem o Paperless no caminho, use [`scripts/testar-ocr.sh`](../../scripts/testar-ocr.sh), descrito em [como reproduzir](../testing/reproduzir-poc.md). O runner único inicia o Compose E2E; ele não executa `down` nem apaga volumes. Para repetição do E2E com o mesmo namespace, use a mesma senha descartável de banco em cada execução. Se for necessário gerar novas credenciais, use novo `PAPERLESS_OCR_POC_VOLUME_NAMESPACE`; os volumes anteriores ficam preservados.
