# Reproduzir a PoC

## Requisitos

- Acesso às pastas `ocr` e `paperless`. No repositório consolidado elas ficam lado a lado, e `PAPERLESS_REPO` deve apontar para o caminho absoluto de `paperless`.
- Docker Compose com suporte a `additional_contexts` (o ambiente validado nesta reorganização usa Compose v5.5.1).
- `uv` instalado e dependências do grupo `testing` disponíveis no checkout Paperless.
- Variáveis de desenvolvimento descartáveis no ambiente: `PAPERLESS_OCR_POC_DB_PASSWORD`, `PAPERLESS_OCR_POC_SECRET_KEY` e `OCR_MOCK_DEV_TOKEN`. Não coloque valores em arquivos versionados ou na linha de comando.

## Execução única

A partir do checkout `ocr`, informe o caminho absoluto para Paperless:

```bash
PAPERLESS_REPO=/caminho/absoluto/para/paperless bash scripts/testar-ocr.sh --suite integration --engine mock --env-file /caminho/para/arquivo-descartavel.env
```

O runner define `OCR_REPO` a partir do próprio local e usa o Compose do checkout Paperless. Por padrão cria projeto, namespace, imagens e diretório de execução exclusivos; publica uma porta loopback livre. Não executa `down` sem `--cleanup` e não remove volumes. O alias `test-ocr-acl.sh` executa somente a ACL, sem Docker. Para gerar credenciais descartáveis automaticamente, prefira o wrapper Paperless descrito no [roteiro de testes do Paperless](../../../paperless/poc/README.md).

`integration/mock` seleciona somente `test_ocr_acl_e2e.py`. `integration/tesseract` seleciona `test_ocr_acl_real_e2e.py` e `test_ocr_acl_permissions_e2e.py`, incluindo upload HTTP, Celery, ACL, OCR real, persistência, archive, busca e permissões. As contagens publicadas vêm do pytest executado; health e build não contam como testes aprovados.

## OCR Mock independente

Para iniciar apenas o serviço, no checkout `ocr`:

```bash
docker compose -f docker/compose/docker-compose.mock.yml up -d --build
```

É necessária a variável `OCR_MOCK_DEV_TOKEN`. Esse compose é separado do projeto de integração Paperless.

## Os dois motores de OCR

O serviço tem dois motores atrás da mesma interface, escolhidos pelo build arg `OCR_ENGINE`. Para construir as duas imagens, rodar a suíte do contrato em cada uma e provar que o motor real lê o documento, basta um comando, sem Paperless e sem `.env`:

```bash
bash scripts/testar-ocr.sh --suite contract --engine tesseract
```

A última etapa é a prova de leitura, feita por [`scripts/ocr-arquivo.py`](../../scripts/ocr-arquivo.py) em modo `OCR_PROVA=1`: ele monta um PDF com uma frase conhecida, rasteriza com o Ghostscript e manda a imagem pelo contrato. A imagem não tem camada de texto, então o texto que voltar só pode ter saído do OCR, e a etapa só passa com 100% das palavras recuperadas. No motor `mock` a prova falha de propósito, porque o mock não lê o documento.

Todos os contêineres desta verificação rodam com `--network none`: nenhum serviço pago, nenhuma chave e nenhuma saída para a internet.

Rodar um motor isolado, com o nome de cada caso:

```bash
docker build --build-arg OCR_ENGINE=tesseract -t ocr-engine:tesseract services/ocr-mock
docker run --rm --network none -v "$PWD/services/ocr-mock/tests:/app/tests:ro" \
  ocr-engine:tesseract python -m unittest discover -s /app/tests -v
```

Trocar `tesseract` por `mock` roda a mesma suíte no motor padrão. É essa repetição que evidencia o ponto da ACL: a implementação muda, o contrato não.

## Testar com um documento qualquer

Para ver o motor real trabalhando sobre um arquivo escolhido por quem avalia, coloque qualquer `.pdf`, `.png` ou `.jpg` em `entrada/` e rode:

```bash
./scripts/ocr-arquivo.sh                      # tudo que estiver em entrada/
./scripts/ocr-arquivo.sh ~/Downloads/nota.pdf # ou um caminho direto
```

O PDF pesquisável e o texto extraído aparecem em `saida/`. As duas pastas estão no `.gitignore`, então documentos de teste não entram no repositório.

PDF que nasceu digital já tem camada de texto, e o motor usa `--skip-text` para preservá-la: nesse caso o texto volta, mas veio do arquivo, não do OCR. Para forçar o OCR num arquivo desses, use `--escanear`, que rasteriza o documento antes de enviar, como um papel que passou pelo scanner, e no fim compara o que o OCR leu com o texto original:

```bash
./scripts/ocr-arquivo.sh --escanear entrada/contrato.pdf
```

O idioma padrão é `por+eng` e muda por `OCR_IDIOMA`.
