# Search Service

Microsserviço HTTP de indexação e busca que usa OpenSearch. O Paperless continua responsável pelo fluxo de documentos e chama o Search no modo externo.

- [Contrato OpenAPI da implementação](openapi.json)
- [Variáveis e opções de desenvolvimento](.env.example)
- [Runbook de ativação da busca externa no Paperless](../paperless.wiki/Operations/Cutover-da-Busca-Externa.md)

## Verificações locais

Execute na pasta `search/` com Bash, Python 3.14 e `uv`.

```bash
bash scripts/test-search.sh quality
bash scripts/test-search.sh unit
bash scripts/test-search.sh contract
```

A opção `integration` pode usar um OpenSearch de teste indicado por `OPENSEARCH_TEST_URL` ou iniciar um OpenSearch descartável via Docker. Os relatórios das suítes ficam em `reports/`.
