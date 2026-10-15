# Reproduzir a PoC

## Requisitos

- Checkouts independentes dos repositórios `ocr` e `paperless`.
- Docker Compose com suporte a `additional_contexts` (o ambiente validado nesta reorganização usa Compose v5.5.1).
- `uv` instalado e dependências do grupo `testing` disponíveis no checkout Paperless.
- Variáveis de desenvolvimento descartáveis no ambiente: `PAPERLESS_OCR_POC_DB_PASSWORD`, `PAPERLESS_OCR_POC_SECRET_KEY` e `OCR_MOCK_DEV_TOKEN`. Não coloque valores em arquivos versionados ou na linha de comando.

## Execução única

A partir do checkout `ocr`, informe o caminho absoluto para Paperless:

```bash
PAPERLESS_REPO=/caminho/absoluto/para/paperless ./scripts/test-ocr-acl.sh
```

O script define `OCR_REPO` a partir do próprio local, constrói e sobe exclusivamente `paperless-ocr-poc-integration` com o Compose localizado no checkout Paperless e então chama pytest para os três grupos. Não executa `down`, não remove volumes e não usa containers do Paperless original. Se uma execução falhar, o projeto isolado permanece disponível para inspeção.

A saída esperada contém 13 casos pytest: sete de ACL, cinco de contrato do OCR Mock e um E2E. O E2E usa API HTTP real para upload e busca; acompanha a task Celery, valida log da ACL correlacionado, persistência, conteúdo e hash do PDF retornado pelo mock.

## OCR Mock independente

Para iniciar apenas o serviço, no checkout `ocr`:

```bash
docker compose -f docker/compose/docker-compose.mock.yml up -d --build
```

É necessária a variável `OCR_MOCK_DEV_TOKEN`. Esse compose é separado do projeto de integração Paperless.
