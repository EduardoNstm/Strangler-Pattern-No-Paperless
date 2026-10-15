# 00 — Baseline e identidade da execução

## Identidade do checkout

| Campo | Registro | Evidência |
|---|---|---|
| Diretório | checkout local do Paperless-ngx | contexto da execução |
| Branch | `develop` | `git rev-parse --abbrev-ref HEAD` |
| Commit | `ea4ab2eba08a141ae1cdeeaa7d89ad393604b76f` | `git rev-parse HEAD` |
| Último commit | 2026-10-07, “resolve merge conflict with README.md” | `git log -1 --format` |
| Working tree | preexistiam `M docker/compose/docker-compose.env`, `?? PARA A IA/`, `?? sdd.md`; artefatos deste diretório serão adicionados por esta execução | `git status --short --branch` antes das edições |

Os três itens preexistentes foram preservados. O arquivo `docker/compose/docker-compose.env` não foi lido nem reproduzido nesta documentação, para não expor configuração ou credenciais.

## Documentação e instruções existentes examinadas

- `README.md`: descreve o projeto acadêmico, setup local com Compose/PostgreSQL e declara como concluído um teste de upload, OCR visível e busca. É contexto de desenvolvimento, não evidência de que o processo Docker atual corresponde a este commit.
- `Dockerfile`, `pyproject.toml` e `docker/compose/docker-compose.postgres.yml`: usados para identificar imagem, serviços e dependências declarados. O arquivo `docker/compose/docker-compose.env` não foi lido; não se inferem valores dele nem de outros arquivos de ambiente. O compose versionado aponta `ghcr.io/paperless-ngx/paperless-ngx:latest`, PostgreSQL e Valkey; a tag `latest` não prova identidade com o checkout.
- `sdd.md`: especificação principal fornecida para esta execução.
- A busca por `AGENTS.md` em diretórios ancestrais não encontrou instruções adicionais.

## Ambiente, serviços e dependências

O arquivo `docker/compose/docker-compose.postgres.yml` declara os serviços `webserver`, `db` (PostgreSQL 18) e `broker` (Valkey 9), além dos volumes de dados/mídia/consumo/exportação. A configuração de runtime efetivamente carregada não foi verificada. O `Dockerfile` instala OCRmyPDF, Tesseract e utilitários de PDF/imagem; `pyproject.toml` declara Celery/Redis, Django/DRF e `ocrmypdf` como dependências. Não se inferem valores do `.env` nem de arquivos de ambiente.

## Imagem em execução

**Não verificada.** `docker ps` e `docker image ls` falharam com `permission denied` ao conectar ao socket `/var/run/docker.sock`. Portanto, identidade, digest, versão e diferenças da imagem em execução são desconhecidos. O Compose versionado refere `ghcr.io/paperless-ngx/paperless-ngx:latest`; isso não demonstra equivalência ao commit local.

## Observação manual fornecida pelo operador

O operador informa que enviou um PDF de imagem, viu texto na aba Conteúdo e encontrou o documento pela busca. Esta observação é **informada pelo operador**, não reproduzida nem confirmada por execução durante esta investigação. O `README.md` também declara tarefas iniciais similares concluídas, porém não há log, fixture ou protocolo de execução associado no checkout.

## Testes relevantes encontrados (não executados)

- `src/documents/tests/test_consumer.py`, `test_tasks.py`, `test_api_documents.py`, `test_api_search.py`, `test_api_tasks.py`.
- `src/paperless/tests/test_registry.py`, `tests/parsers/test_tesseract_parser.py`, `tests/parsers/test_remote_parser.py`.
- A configuração pytest e dependências de teste aparecem em `pyproject.toml`; nenhum comando de teste foi executado nesta etapa.

## Gate de validação pelo operador — pendente

Antes de habilitar qualquer fase com tráfego OCR novo, registrar em ambiente autorizado: data, branch/commit do checkout, imagem e digest/build efetivamente executados, comandos e resultados sanitizados, hash SHA-256 e características não sensíveis das fixtures, e o caminho observado upload → task/status → conteúdo → busca. Validar que o worker executa o código/contrato documentado e capturar testes de parser, consumer, registry, API e busca relevantes. Não registrar variáveis de ambiente, conteúdo de documentos, tokens ou credenciais.

Exemplos a adaptar ao nome real da imagem/container e ao ambiente autorizado: `docker image inspect --format '{{.Id}} {{json .RepoDigests}}' <imagem>` para identidade/digest; `pytest src/documents/tests/test_consumer.py src/documents/tests/test_tasks.py src/documents/tests/test_api_documents.py src/documents/tests/test_api_search.py src/documents/tests/test_api_tasks.py src/paperless/tests/test_registry.py src/paperless/tests/parsers/test_tesseract_parser.py src/paperless/tests/parsers/test_remote_parser.py` para os testes encontrados. Registrar a revisão/build da imagem via metadados disponíveis e comparar com o checkout. Não executar esses comandos nesta etapa documental.

Esta rodada não executou esses passos: o acesso ao Docker foi negado e não foi fornecido log de execução. O gate é trabalho futuro do operador; não é evidência de sucesso nem autorização para canary. Anotar resultados como evidência de execução separada das evidências de código.

## Classificação de evidência

- **Confirmado por código:** caminhos, assinaturas, efeitos e configuração declarada, com referências por arquivo/linha em `01-research.md`.
- **Confirmado por execução:** nenhum comportamento de ingestão/OCR foi executado nesta etapa. Apenas comandos de leitura Git e inspeções sem efeito foram usados; inspeção Docker foi negada.
- **Informado pelo operador:** upload do PDF de imagem, conteúdo visível e sucesso na busca.
- **Hipótese/proposta:** escolhas de arquitetura, transporte, autenticação interna, metas e limiares futuros, identificados como tais nos documentos.
