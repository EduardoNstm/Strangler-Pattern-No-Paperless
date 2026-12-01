# Validação INFRA-01 — Paperless

Executada em 31/10/2026, com Docker Compose v5.1.3, em projeto exclusivo
`paperless-infra01-dca19d6132`. O `.env` pessoal não foi lido ou alterado.
O arquivo privado criado para a execução é `.env.ocr-poc.infra01-validation`,
ignorado pelo Git. Senha do banco, secret key e token foram gerados localmente;
seus valores não são registrados aqui.

## Parâmetros usados

| Variável | Valor |
| --- | --- |
| `OCR_REPO` | Checkout independente `../ocr`, resolvido como caminho absoluto |
| `OCR_ENGINE` | `tesseract` (argumento de build, sem override no runtime) |
| `OCR_ENGINE_LANGUAGE` | `por+eng` |
| `OCR_ENGINE_TIMEOUT_SECONDS` | `120` |
| `OCR_MOCK_RETENTION_SECONDS` | `600` |
| `OCR_TMPFS_SIZE` | `512m` |
| `PAPERLESS_OCR_POC_MAX_DOCUMENT_BYTES` | `10485760`, compartilhado pelo serviço e ACL |
| `PAPERLESS_OCR_ACL_TIMEOUT_SECONDS` | `300` |
| `PAPERLESS_OCR_ACL_REQUEST_TIMEOUT_SECONDS` | `10` |
| `PAPERLESS_OCR_ACL_MAX_RETRIES` | `2` |
| `PAPERLESS_OCR_POC_BASE_IMAGE` | `ghcr.io/paperless-ngx/paperless-ngx:3.3.1` |
| `PAPERLESS_OCR_POC_PROJECT_NAME` | `paperless-infra01-dca19d6132` |
| `PAPERLESS_OCR_POC_VOLUME_NAMESPACE` | `paperless-infra01-dca19d6132` |
| `PAPERLESS_OCR_POC_HOST_PORT` | Inicialmente `0`; descoberta por `compose port` e fixada em `32768` |
| `PAPERLESS_OCR_POC_URL` | `http://127.0.0.1:32768`, aplicada após descobrir a porta |
| `PAPERLESS_TIME_ZONE` | `America/Fortaleza` |

## Comandos de reprodução neste workspace

```powershell
$compose = @('--env-file', '.env.ocr-poc.infra01-validation', '-f', 'docker/compose/docker-compose.ocr-poc-integration.yml')
docker compose @compose config --quiet
docker compose @compose -f tmp/infra01-build-override.yml build
docker compose @compose up --detach --no-build --wait --wait-timeout 300
docker compose @compose port paperless 8000
# Encerramento sem remover volumes:
docker compose @compose down
```

O build direto encontrou acesso negado a `.pytest_cache` no checkout OCR. Para
validá-lo nesta máquina, `tmp/infra01-build-override.yml` aponta `ocr_acl` para
`tmp/infra01-acl-context`: uma cópia dos três arquivos necessários (`pyproject.toml`
e os dois fontes Python), conferidos byte a byte com a origem. Nenhum arquivo ou
permissão do OCR foi alterado. O procedimento para preparar esse contexto em
outra execução está em [README.md](README.md). O override e o contexto são locais
e ignorados pelo Git; não são necessários para iniciar as imagens já construídas.

## Resultados

- Configuração resolvida validada sem imprimir segredos: motor real, fallback
  `mock`, parâmetros personalizados, limites iguais na ACL/serviço, namespace,
  porta e nome configurável do runner com default histórico.
- Imagens OCR e Paperless construídas; dependências da ACL satisfeitas sem
  atualizar as dependências Python da base. Django `5.2.17`, Celery `5.6.3` e
  HTTPX `0.28.1` coincidem com a imagem oficial; ACL `0.1.0` importada no runtime.
- Idioma `por` acrescentado no build do Paperless; `por` e `eng` disponíveis nos
  dois serviços. Nenhuma instalação de idioma exigida durante a inicialização.
- Frontend compilado do checkout excluído do contexto. O hash do índice en-US
  na imagem final coincide com o da imagem oficial.
- Quatro serviços saudáveis. OCR reportou `ready=true`, motor
  `ocrmypdf-tesseract`, versão `16.7.0`.
- `/tmp` do OCR validado como tmpfs gravável de `536870912` bytes, UID/GID `10001`,
  modo `0700`; rootfs somente leitura, `cap_drop=ALL`, `no-new-privileges` e nenhum
  volume do Paperless montado no OCR.
- Configuração efetiva consultada no banco novo: AUTO/PDF, `por+eng`, remoto
  `always`, limpeza `none`, deskew/rotação desativados, páginas e argumentos
  adicionais ausentes. Registry e ACL reais elegíveis para PDF, PNG e JPEG.
  Registros existentes de outros ambientes não foram sobrescritos.
- Banco, broker e OCR somente na rede interna e sem portas publicadas. Apenas
  Paperless participa também da bridge da UI; publicação confirmada somente em
  `127.0.0.1:32768`. Login HTTP respondeu `200` e `PAPERLESS_URL` coincidiu.
- Smoke com imagem gerada: registry → ACL → serviço OCR real; texto esperado
  reconhecido, PDF retornado com uma página e evento ACL `completed`. Não houve
  uso de documentos pessoais nem alteração da política de archive.
- Asserções funcionais do E2E existente comparadas por AST e mantidas intactas;
  somente configuração de projeto/interpolação do runner foi ajustada.

O smoke não é o E2E completo de upload HTTP → Celery → persistência/indexação.
Esse fluxo não foi executado; o runner existente ainda espera artefatos do mock
e sua adaptação ao motor real pertence à TEST-01.

O projeto de validação foi encerrado com `down`, preservando seus cinco volumes.
Não foram usados `down -v`, `prune`, remoção de volumes, commit, push ou merge.
