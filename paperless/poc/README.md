# Integração OCR isolada

A composição integrada com Search e OpenSearch está documentada no [guia de
testes do Laboratório 8](../prototype/tests/README.md#1-provisionamento-docker-compose).
Consulte também os arquivos Compose para [imagens pré-construídas](../docker/compose/docker-compose.prebuilt.yml)
e [TLS](../docker/compose/docker-compose.search-tls.yml). O roteiro abaixo cobre
a integração somente com OCR.

Execute os comandos abaixo na raiz do Paperless, com Docker Compose que suporte
`additional_contexts` (2.17+). Use sempre `--env-file`; o `.env` pessoal não é
necessário. O backend vem deste checkout e o frontend compilado vem da imagem
oficial versionada. A ACL vem do checkout independente indicado em `OCR_REPO`.
O build acrescenta o idioma `por` ao Paperless para suas checagens de inicialização
e para o caminho legado, sem instalar idiomas durante o runtime na rede interna.

Copie `.env.ocr-poc.example` para `.env.ocr-poc`. Preencha `OCR_REPO`, senha do
banco, secret key e token com valores privados. Escolha projeto e namespace de
volumes exclusivos para a execução. O exemplo seleciona `tesseract`; sem
`OCR_ENGINE`, o Compose continua construindo `mock`. Ao trocar o motor, reconstrua
a imagem; não injete `OCR_ENGINE` no ambiente de runtime.

Em PowerShell, com a porta fixa configurada no exemplo:

```powershell
Copy-Item .env.ocr-poc.example .env.ocr-poc
# Edite .env.ocr-poc e preencha os valores obrigatórios antes de continuar.
$compose = @('--env-file', '.env.ocr-poc', '-f', 'docker/compose/docker-compose.ocr-poc-integration.yml')
docker compose @compose config --quiet
docker compose @compose build
docker compose @compose up --detach --wait --wait-timeout 300
docker compose @compose port paperless 8000
```

Se o Docker não puder ler caches protegidos no checkout OCR, prepare um contexto
temporário somente com o pacote, sem alterar esse repositório. Use o mesmo
caminho de `OCR_REPO` no comando abaixo; o override serve somente ao build:

```powershell
$ocrRepo = 'D:/caminho/para/ocr'
$aclPackage = Join-Path $ocrRepo 'packages/paperless-ocr-acl'
$aclStage = Join-Path (Get-Location).Path ('tmp/ocr-acl-' + [guid]::NewGuid().ToString('N'))
$aclSource = Join-Path $aclStage 'src/paperless_ocr_acl'
New-Item -ItemType Directory -Path $aclSource -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $aclPackage 'pyproject.toml') -Destination $aclStage
Get-ChildItem -LiteralPath (Join-Path $aclPackage 'src/paperless_ocr_acl') -Filter '*.py' -File | Copy-Item -Destination $aclSource
$buildOverride = Join-Path $aclStage 'compose-build.json'
@{services=@{paperless=@{build=@{additional_contexts=@{ocr_acl=$aclStage}}}}} | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $buildOverride -Encoding utf8
docker compose @compose -f $buildOverride build
```

O contexto temporário não contém `.env`, Git, testes nem seus caches. Na
inicialização normal use somente `$compose` e as imagens já construídas.

`PAPERLESS_OCR_POC_PROJECT_NAME` seleciona o projeto; seu default histórico é
`paperless-ocr-poc-integration`. `PAPERLESS_OCR_POC_VOLUME_NAMESPACE` nomeia todos
os volumes. A UI escuta somente em `127.0.0.1`; banco, broker e OCR não publicam
portas. Ao trocar a porta fixa, ajuste também `PAPERLESS_OCR_POC_URL`.
Somente o Paperless participa também da bridge `ocr-poc-ui`, necessária para
publicar a UI no host. Os outros serviços permanecem apenas na rede interna.

Para porta dinâmica, use a sequência abaixo em vez do `up` acima. O Compose
instalado precisa aceitar a porta publicada `0`. A primeira inicialização não
deve ser usada pela UI; descubra a porta, fixe-a e aplique a URL correspondente
antes de acessá-la. A segunda inicialização recria somente o Paperless.

```powershell
$env:PAPERLESS_OCR_POC_HOST_PORT = '0'
$env:PAPERLESS_OCR_POC_URL = 'http://127.0.0.1'
docker compose @compose up --detach --wait --wait-timeout 300
if ($LASTEXITCODE -ne 0) { throw 'Falha ao iniciar a integração' }
$published = docker compose @compose port paperless 8000
if ($LASTEXITCODE -ne 0 -or $published -notmatch '^127\.0\.0\.1:(\d+)$') { throw 'Porta publicada indisponível' }
$env:PAPERLESS_OCR_POC_HOST_PORT = $Matches[1]
$env:PAPERLESS_OCR_POC_URL = "http://127.0.0.1:$($Matches[1])"
docker compose @compose up --detach --no-deps --wait --wait-timeout 300 paperless
if ($LASTEXITCODE -ne 0) { throw 'Falha ao alinhar a URL da UI' }
docker compose @compose port paperless 8000
Write-Output $env:PAPERLESS_OCR_POC_URL
```

Mantenha essas duas variáveis na sessão (ou atualize o arquivo privado) nas
próximas inicializações. Não use uma URL com porta `0`.

Valide o runtime sem imprimir credenciais:

```powershell
docker compose @compose exec -T ocr-mock python -c "import json, urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=15)))"
docker compose @compose exec -T ocr-mock tesseract --list-langs
docker compose @compose exec -T ocr-mock python -c "import os, tempfile; print('uid=', os.getuid(), 'tmp=', tempfile.gettempdir()); f=tempfile.TemporaryFile(); f.close(); print('tmp gravavel')"
docker compose @compose exec -T paperless python3 manage.py shell -c "from paperless.config import OcrConfig, RemoteOCRConfig; from paperless_ocr_acl.parser import route_to_acl_if_eligible; from paperless.parsers.tesseract import RasterisedDocumentParser; c=OcrConfig(); r=RemoteOCRConfig(); print({'mode':str(c.mode),'language':c.language,'output_type':str(c.output_type),'clean':str(c.clean),'deskew':c.deskew,'rotate':c.rotate,'pages':c.pages,'user_args_present':bool(c.user_args),'remote_mode':str(r.remote_ocr_mode),'remote_allowed':r.remote_ocr_by_default}); print({mime:route_to_acl_if_eligible(RasterisedDocumentParser,mime,allow_remote=r.remote_ocr_by_default,ocr_mode=str(c.mode),output_type=str(c.output_type),ocr_config=c).name for mime in ('application/pdf','image/png','image/jpeg')})"
```

`ApplicationConfiguration` persistida tem precedência sobre settings/env. O
perfil deste Compose usa AUTO, PDF, `por+eng`, remoto `always`, limpeza `none`,
deskew e rotação desabilitados. Não altera registros existentes nem força
archive. Se a configuração efetiva for incompatível, use um namespace novo ou
reporte a incompatibilidade; PDF/A e opções fora do contrato ficam no legado.

Os prazos iniciais são 120 s por processo do motor, 300 s totais da ACL, 10 s por
requisição e duas retentativas, com retenção de 600 s. Não representam metas de
desempenho: o motor executa várias etapas e a ACL também envia, consulta e baixa
artefatos. O limite inicial de 10 MiB é o mesmo no serviço e na ACL. O OCR tem
`/tmp` em tmpfs de 512 MiB, configurável, e um volume privado em `/var/lib/ocr`
para jobs persistentes; não monta volumes do Paperless. O serviço aplica os
limites configurados de fila, concorrência, retenção, upload, artefatos, texto,
pixels e prazos, além dos limites de recursos Docker.

Saúde e elegibilidade não comprovam processamento E2E. A TEST-01 fornece dois
alvos separados. Execute sobre um Compose de testes **já iniciado** com o motor
correspondente; as fixtures nunca executam `up`, rebuild ou alteração de
configuração persistida. Exporte os mesmos caminhos, projeto e namespace usados
na inicialização (os testes não leem `.env`):

```powershell
$env:OCR_REPO = 'D:/caminho/para/ocr'
$env:PAPERLESS_OCR_POC_PROJECT_NAME = 'paperless-ocr-test01'
$env:PAPERLESS_OCR_POC_VOLUME_NAMESPACE = 'paperless-ocr-test01-v2'
$env:OCR_E2E_TIMEOUT_SECONDS = '360'

# Cenário mock: imagem de teste única, texto e hash determinísticos.
$env:OCR_ENGINE = 'mock'
python -m pytest -c tests/integration/pytest.ini tests/integration/test_ocr_acl_e2e.py -v

# Cenário real: requer Compose previamente construído/iniciado com Tesseract.
$env:OCR_ENGINE = 'tesseract'
python -m pytest -c tests/integration/pytest.ini tests/integration/test_ocr_acl_real_e2e.py tests/integration/test_ocr_acl_permissions_e2e.py -v
```

Use projetos e namespaces distintos para manter ambos os motores disponíveis.
O default histórico do projeto é `paperless-ocr-poc-integration`, com namespace
`paperless-ocr-poc-integration-v2`. O harness verifica os containers selecionados,
o Compose, os nomes dos volumes montados e seu proprietário antes de criar uma
identidade temporária. Nunca aponte para um ambiente pessoal.

O alvo real gera no Paperless uma imagem PNG RGB de 2400×1100 pixels a 300 DPI,
com a frase `BIBLIOTECA DOCUMENTO CENTRAL` em fonte de 90 pixels incluída no
Pillow. Não usa fontes do host, downloads ou camada de texto; uma pequena marca
visual de 128 bits fora da frase evita deduplicação. O gerador é determinístico
para uma semente, escolhida a cada execução. Exige Pillow com suporte a
`ImageFont.load_default(size=...)` e `pdfinfo`, `pdftotext`, `pdftoppm` já
disponíveis na imagem Paperless; a imagem OCR deve fornecer Tesseract e os
idiomas efetivos. Ausência de ferramentas, Docker ou serviços causa falha,
inclusive em execução explícita do alvo real; não há skip.

Antes do POST HTTP, o teste verifica banco, broker, health ampliado, motor,
idiomas, flag ACL e a configuração efetiva de `OcrConfig`/`RemoteOCRConfig`,
incluindo a precedência de `ApplicationConfiguration` e elegibilidade da rota.
Depois acompanha a task com relógio monotônico até sucesso, falha terminal ou
deadline. Confere o vínculo task/documento, todas as palavras esperadas no
conteúdo e no PDF pesquisável, uma página renderizável e busca HTTP pelo ID
recém-criado. Exige evento ACL concluído e operação OCR correlacionada; consulta
o resultado autenticado pela rede interna e compara tamanho/SHA-256 do archive
persistido com o artifact daquela operação. Metadados DEV-04 insuficientes
causam falha técnica, sem substituir a prova por health ou hash do mock.

`OCR_E2E_TIMEOUT_SECONDS` limita o worker inteiro, incluindo polling. Há deadline
e `timeout` dentro do container, com TERM e KILL limitado, sem threads de teste.
`OCR_E2E_PROCESS_MARGIN_SECONDS` tem default 90 s e mínimo 30 s para permitir a
finalização interna. Os clientes HTTP são fechados, a identidade descartável é
invalidada/removida e uma recuperação independente tenta removê-la também após
falhas. Tasks ainda pendentes desse upload são revogadas. Documentos sintéticos
ficam no namespace de testes para inspeção. Falhas exibem etapa, IDs conhecidos
e código seguro, sem tokens, multipart ou logs completos.

Verificações locais do harness, sem declarar aprovação do percurso E2E:

```powershell
python -m unittest discover -s scripts/tests -p 'test_ocr*.py'
```

A [TEST-03](TEST-03.md) acrescenta o alvo
`tests/integration/test_ocr_acl_permissions_e2e.py`, com usuários comuns,
preservação de owner, arquivos protegidos, busca pelo corpo reconhecido e
concessão/revogação de `view_document` no objeto. Usa a mesma infraestrutura
isolada do alvo real e não concede staff ou superuser.

O runner `OCR_REPO/scripts/test-ocr.sh` seleciona o alvo mock para `mock` e os
dois alvos real/permissões para `tesseract`. Usa a configuração pytest de
integração, valida os helpers antes do startup e compartilha o override Compose
entre build, execução e encerramento. O contexto de build da ACL contém somente
o `pyproject.toml` e os módulos Python exigidos pelo Dockerfile, conferidos com o
checkout, sem copiar caches ou credenciais.
O E2E valida o percurso HTTP/backend. A demonstração visual pela UI pertence à
etapa de entrega.

## Runner mantido e CI

O wrapper delega seleção, build e relatórios ao OCR. Em Linux/macOS/WSL2:

```bash
OCR_REPO=/work/ocr bash scripts/test-ocr-integration.sh --engine mock
OCR_REPO=/work/ocr bash scripts/test-ocr-integration.sh --engine tesseract
```

Não lê `.env` pessoal: gera credenciais, arquivo dotenv vazio exclusivo, projeto,
namespace e porta livre. Pode receber `--project-name`, `--volume-namespace`,
`--reports-dir` e `--cleanup`; o namespace deve começar por `PROJETO-`. O runner
rejeita recursos existentes para impedir senhas novas sobre volumes antigos.
Recursos locais permanecem após falha por padrão. `--cleanup` e CI tentam encerrar
somente esse projeto, preservando volumes. Nunca use o runner completo no Windows
nativo; as regressões rápidas e o harness direto acima são operações distintas.

Pré-requisitos do CI: Bash, Git, GNU timeout, Python **3.14.8**, uv **0.11.11** e
bibliotecas nativas do Paperless. O CI verifica o interpretador efetivo e a versão
do uv, sem downloads de Python. `ocr-docker` também exige daemon Docker autorizado,
Buildx/BuildKit e Compose >= 2.24. Não é necessário instalar ou registrar agentes.

Variáveis externas: `OCR_CI_REPOSITORY_URL` (HTTPS `.git` sem credenciais),
`OCR_CI_REVISION` (SHA OCR completo compatível) e
`OCR_CI_ENABLE_TESSERACT=true` para incluir o job real. O SHA obtido é validado;
não há fallback de branch. Os jobs são `paperless-ocr-compose`,
`paperless-ocr-focused`, `paperless-ocr-e2e-mock` e, com opt-in,
`paperless-ocr-e2e-tesseract`. O focused inclui `TestConsumerACL`,
`test_ocr_permissions.py`, configurações OCR/remotas e testes dos scripts.
Sem o opt-in Tesseract, o pipeline não valida OCR real. Falhas obrigatórias não
têm `allow_failure`.

Artifacts permitidos em `tmp/test-results/CI_JOB_ID/`: `ci-summary.json`,
`ci-junit.xml`, `focused/junit.xml` e
`run-*/integration/{summary.json,junit.xml}`. O sumário referencia os JUnits
funcionais, com contagens observadas de raízes `testsuite`/`testsuites`, alvos e
etapa do runner. O JUnit sintético de infraestrutura é identificado separadamente
e não soma testes funcionais. Build/health aprovados sem testes não aprovam o job.
Não publique `work/`, `.env`, contexto ACL, documentos ou logs brutos.

Falha de infraestrutura antes do pytest significa zero testes executados. Uma
regressão funcional de permissões mantém o job reprovado: registre etapa,
task/document/operation IDs e o código técnico do console, por exemplo
`OBJECT_PERMISSION_HTTP_SEARCH_REGRESSION`; não substitua essa verificação por
uma demonstração manual de busca.

O timeout externo inclui startup e os dois cenários reais com margens de
recuperação. GNU timeout envia TERM ao grupo; o runner registra interrupção e
tenta a limpeza selecionada. KILL após 30s limita travamentos e pode impedir a
finalização dos traps. Não há garantia de limpeza completa após timeout rígido.

Após publicar as revisões pelo processo normal da equipe, valide os YAMLs no CI
Lint de cada projeto, configure os SHAs cruzados e execute na branch contendo as
alterações. As tags existentes `ocr-linux`/`ocr-docker` e a autenticação efêmera
são preservadas. Validação local não substitui a execução dos pipelines.

Para encerrar o projeto selecionado, preservando todos os volumes:

```powershell
docker compose @compose down
```

Não use `down -v`, `prune` nem remova volumes de outros ambientes.
