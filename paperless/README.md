# Paperless-ngx

O monólito recebe e armazena documentos, oferece a interface e gerencia o acesso. As integrações com [OCR](../ocr/README.md) e [Search](../search/README.md) permitem migrar etapas do processamento para serviços externos.

## Guia por tarefa

- [Configurar o Compose de integração do OCR](poc/README.md)
- [Executar testes de contrato e de ponta a ponta](prototype/tests/README.md)
- [Consultar as flags e o roteiro de reversão](prototype/toggles/README.md)
- [Consultar o roteiro de deploy e observabilidade no GitLab](docs/deployment.md)

Os guias de integração usam a pasta `paperless/` como diretório de trabalho. Neste checkout, OCR e Search ficam nas pastas irmãs `../ocr` e `../search`. Quando um comando exige `OCR_REPO` ou `SEARCH_REPO`, informe o caminho absoluto da pasta correspondente. Preencha as credenciais somente nas cópias privadas dos [modelos de OCR](.env.ocr-poc.example) e de [Search](.env.search-integration.example).
