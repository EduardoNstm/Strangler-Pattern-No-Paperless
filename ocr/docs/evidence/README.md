# Evidências e limitações

## Execução pós-migração

- Data: 2026-10-15.
- Comando: `PAPERLESS_REPO=<checkout Paperless> ./scripts/test-ocr-acl.sh`.
- Compose: `paperless-ocr-poc-integration`, Docker Compose v5.5.1; imagem Paperless baseada em `ghcr.io/paperless-ngx/paperless-ngx:3.3.1`.
- Resultado pytest: **13 passed in 8.30s**, 0 failed (execução final após retirar os originais do Paperless).
- E2E: task `54b242ff-c1b9-4663-b10c-89e8de97f050`, document ID `1`; upload HTTP, conclusão Celery, evento ACL correlacionado, texto e PDF persistidos e busca HTTP confirmados.
- Tempo total impresso pelo runner: **88s**.
- As credenciais de desenvolvimento foram geradas para o processo e não foram gravadas nem impressas.
- Os volumes dessa execução usaram namespace novo; volumes anteriores foram preservados.

## Histórico informado antes da reorganização

O baseline desta tarefa informa 13 testes pytest aprovados, incluindo o E2E real. Essa afirmação antecede a execução registrada acima; a execução pós-migração confirmou os mesmos 13 casos.

## Capturas

- `[RESERVADO]` Saída terminal consolidada da primeira execução pós-migração.
- `[RESERVADO]` Captura da saída com TASK_ID, DOCUMENT_ID e resumo pytest.

Não há imagens anexadas neste checkout no momento. Não foram criados prints artificiais.

## Limitações confirmadas

- O OCR Mock retorna texto determinístico e não realiza OCR real.
- O serviço mock mantém jobs/idempotência em memória e tem retenção curta configurável.
- O E2E comprova o caminho técnico de integração no Compose isolado, não qualidade ou desempenho de produção.
