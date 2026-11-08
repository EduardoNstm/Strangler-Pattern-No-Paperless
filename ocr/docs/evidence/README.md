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

## Execução complementar sem Docker (Lab 3, Atividade 2)

- Data: 2026-10-17, Windows, Python 3.12.3, sem Docker.
- `pytest services/ocr-mock/tests/test_server.py`: **5 passed in 0.55s**.
- `python scripts/demo-ocr-contract.py`: 8 de 8 etapas aprovadas. Percorre as mesmas chamadas da ACL (submissão multipart, polling, download do artifact com validação de tamanho, SHA-256 e `Digest`) e as rejeições 401, 409 e MIME fora do escopo.
- Divergência encontrada: para MIME não suportado o mock respondia `400 unsupported_mime`, enquanto [04-design.md](../specs/ocr-extraction/04-design.md) prevê 415. O corpo de erro usava `{"error": ...}`, diferente do formato candidato `{code, message, retryable, request_id, correlation_id}`. **Resolvida na issue #1:** o mock passou a responder 415 e a emitir o formato do desenho, que agora tem schema no `openapi.json`. A chave `error` segue como alias obsoleto para não quebrar consumidor em andamento e sai na v2.
- Os 7 testes da ACL e o E2E não foram repetidos nesta máquina: o lockfile do Paperless só suporta Linux/macOS e o Docker Desktop caiu ao extrair a imagem base.
- Capturas publicadas na Wiki do projeto Paperless, página `Laboratories/Lab3/Lab3-Atv2`.

## OCR real e motor pluggable

- Data: 2026-10-28, Windows 11, Docker 29.7.2, sem Paperless no caminho.
- Comando: `./scripts/testar-ocr.sh`.
- Motor `mock`: imagem de 177 MB, **8 testes de contrato aprovados em 0,56s**.
- Motor `tesseract`: imagem de 584 MB, **os mesmos 8 testes aprovados em 4,57s**.
- A suíte é a mesma nos dois, sem uma linha de diferença. É essa repetição que evidencia que trocar a implementação não altera o contrato, que era a tese da ACL desde o início.
- Prova de leitura (`scripts/testar-ocr.sh`, etapa 5): PDF de 622 bytes com frase conhecida, rasterizado para 38.301 bytes de imagem pura, sem camada de texto. O serviço devolveu `202`, o job foi acompanhado até `completed` em 6 consultas e o texto voltou idêntico à frase, **4 de 4 palavras, 100%**. PDF de 40.868 bytes com `sha256` e cabeçalho `Digest` conferindo.
- Documento real (`scripts/ocr-arquivo.sh --escanear`): PDF de três páginas em português, rasterizado a 300 dpi para ficar só imagem. **408 de 414 palavras recuperadas, 98,6%**, comparadas com a camada de texto do original.
- Todos os contêineres rodaram com `--network none`. Nenhum serviço pago, nenhuma chave de API e nenhuma saída para a internet.

### Defeito encontrado ao testar com arquivo de terceiro

- Um PNG de captura de tela foi recusado com `input_invalid`. O `ocrmypdf` sai com código 2 e a mensagem `The input image has an alpha channel`.
- O mapeamento de erro estava correto; recusar uma captura de tela, não. O motor passou a achatar a transparência sobre branco antes de chamar o OCR, o que custou `pillow==11.1.0` e levou a imagem do motor real de 565 MB para 584 MB.
- Regressão coberta por `test_png_with_alpha_channel_is_accepted`. Para confirmar que o teste de fato pega o defeito, a imagem foi reconstruída sem o Pillow: **uma única falha, a do canal alfa, com `input_invalid`**.

### Não executado nesta data

- A suíte integrada `./scripts/test-ocr-acl.sh` não foi repetida. O lockfile do Paperless só suporta Linux e macOS, e esta execução foi em Windows. Os casos de contrato do serviço passaram de 5 para 8; o total da suíte integrada só será afirmado depois de uma execução real em ambiente compatível.

## Histórico informado antes da reorganização

O baseline desta tarefa informa 13 testes pytest aprovados, incluindo o E2E real. Essa afirmação antecede a execução registrada acima; a execução pós-migração confirmou os mesmos 13 casos.

## Capturas

- `[RESERVADO]` Saída terminal consolidada da primeira execução pós-migração.
- `[RESERVADO]` Captura da saída com TASK_ID, DOCUMENT_ID e resumo pytest.

Não há imagens anexadas neste checkout no momento. Não foram criados prints artificiais.

## Limitações confirmadas

- O motor padrão do serviço continua sendo o `mock`, que retorna texto determinístico. O OCR real existe no motor `tesseract` e é escolhido na construção da imagem.
- O motor real comprova que o contrato suporta OCR de verdade, não qualidade nem desempenho de produção. Não houve ajuste de pré-processamento, idioma por página ou paralelismo, e a medição de 98,6% vem de um único documento.
- O serviço mantém jobs e idempotência em memória, com retenção curta configurável.
- O E2E comprova o caminho técnico de integração no Compose isolado, não qualidade ou desempenho de produção.
- O E2E e os 7 testes da ACL ainda rodam contra o motor `mock`. Trocar o motor da integração depende de decisão do grupo, registrada na issue #3.
