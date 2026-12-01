# Lab 7 — Atividade 2 — Migração de dados, riscos e rollback

## 1. Estratégia e contexto

Para esta atividade, escolhemos **Expand/Migrate/Contract (EMC)** para a projeção de busca do Paperless. A fonte de verdade continua sendo o monólito; o serviço de busca recebe uma cópia preparada para consultas, com texto OCR, metadados, tags, permissões e embeddings. Os arquivos originais e o banco transacional não fazem parte desta migração.

Escolhemos Search em vez de OCR porque o serviço de OCR já processa documentos, mas não é dono de um banco de dados com o histórico a migrar. A busca, por outro lado, terá uma projeção própria derivada dos documentos do Paperless. Assim, a atividade trata de preencher e validar esse índice sem mover os documentos originais.

O Search Service ainda não está integrado ao Paperless: a busca atual continua no Tantivy. Por isso, não fizemos uma migração de dados reais. Usamos o conjunto sintético de 75 documentos da PoC do Lab 6 para executar e observar as etapas de backfill, retomada, verificação e rollback em um ambiente isolado. A proposta segue os temas dos PDFs da Semana 7 e as decisões de busca já registradas no [Lab 6 — modelagem e pipeline](../Lab6/Lab6-Atv5.md) e no [Lab 6 — consistência e reconciliação](../Lab6/Lab6-Atv6.md).

Escolhemos EMC porque o índice de busca pode ser reconstruído e o caminho antigo pode continuar disponível enquanto o destino é preparado. Não escolhemos dual-write como estratégia principal: ainda não há um Search Service integrado para receber as duas escritas, e falhas parciais poderiam deixar a fonte e o destino em estados diferentes. Em uma migração real, o período de coexistência precisaria sincronizar as alterações que chegassem durante o backfill. A outbox aparece como proposta nas páginas anteriores, mas ainda não está implementada; por isso, não a apresentamos como parte desta execução.

## 2. O que foi feito

Primeiro preparamos um PostgreSQL 16 com pgvector em um Compose e volume próprios. Essa separação foi importante porque a PoC anterior usa um script de inicialização que remove e recria a tabela principal. Para evitar qualquer interferência, esta atividade grava em `lab7_activity2.search_documents`.

| Arquivo | Alteração e finalidade |
|---|---|
| `paperless/poc/lab6-search/migrate_activity2.py` | Criado para validar o snapshot, fazer dry-run, carregar lotes, salvar checkpoint, retomar, repetir o backfill, comparar os dados e ensaiar a troca de rota. |
| `paperless/poc/lab6-search/docker-compose.activity2.yml` | Criado para subir o PostgreSQL da atividade em container e volume próprios. |
| `paperless/poc/lab6-search/tests/test_activity2_migration.py` | Criado com três testes de validação da entrada: IDs duplicados, dimensão do embedding e fingerprint/ordenação. |
| `paperless/poc/lab6-search/results/activity2_migration_evidence.json` | Criado para guardar os números observados e registrar as limitações do ensaio. |
| `paperless/poc/lab6-search/README.md` | Atualizado com os comandos para repetir esta atividade. |
| `paperless.wiki/Laboratories/Lab7/evidencias/Atv2/` | Criada com três imagens das saídas dos comandos executados. |

O snapshot de origem é `paperless/poc/lab6-search/dataset/documents_75.json`. O destino é `lab7_activity2.search_documents`, em um schema separado para não interferir na PoC existente. A tabela contém os campos usados na projeção, o vetor `vector(64)`, uma coluna textual gerada e índices GIN e HNSW. O GIN atende à busca textual e a campos de filtro; o HNSW atende à busca vetorial. Mantivemos as dimensões e os campos do modelo da PoC para testar a mesma estrutura que já havia sido escolhida no Lab 6.

O backfill usa o ID do documento como chave porque esse identificador permanece igual nos dois lados e permite reconhecer uma repetição do mesmo registro. O `UPSERT` faz com que essa repetição atualize o registro existente em vez de criar uma cópia. Cada lote e seu checkpoint são confirmados juntos; se o processo parar, ele pode continuar a partir do último ID gravado sem marcar como concluído um lote que não foi salvo. A condição sobre `modified` impede que uma versão mais antiga substitua uma mais nova.

A execução começou com um dry-run. Ele conferiu os 75 registros e seus embeddings, calculou o SHA-256 do arquivo e estimou oito lotes de dez documentos. Escolhemos lotes de dez porque são pequenos o bastante para observar e retomar o processo com facilidade, mas suficientes para exercitar mais de uma transação; esse tamanho não foi projetado como limite de produção. Em seguida, o ensaio interrompeu a carga depois de dois lotes, no ID 20. Na retomada, os 55 restantes foram carregados e o destino terminou com 75 registros. Depois repetimos o backfill completo: os mesmos 75 foram reprocessados e o total continuou em 75.

Por fim, comparamos os IDs, checksums, títulos e dados de proprietário e visualizadores entre a origem e o destino. A contagem total verifica se o volume copiado confere; os IDs ajudam a localizar ausências e extras; checksums e metadados mostram se o conteúdo e as permissões foram preservados. Não encontramos registros ausentes, extras ou divergências nesses campos. Também tentamos aplicar uma atualização mais antiga, que foi rejeitada. Para conferir o comportamento de leitura, mudamos a rota do harness para o destino novo e depois voltamos para `legacy`. A consulta de teste por `Enel` retornou os IDs `[1, 2, 3, 4, 5]` nos dois caminhos, e o arquivo de origem manteve o mesmo hash.

A execução foi feita em 15/11/2026, com PostgreSQL 16 (`pgvector/pgvector:pg16`), Python 3.13.5 e psycopg 3.3.9. O SHA-256 do snapshot usado foi `485157d06f60c94698c13c8afd2c1963ec1f43e2a3248e575103bf1eba4b0984`.

| Etapa | Resultado observado |
|---|---|
| Dry-run | 75 documentos válidos; 8 lotes estimados. |
| Interrupção | Checkpoint no ID 20, estado `running`. |
| Retomada | 55 documentos processados; destino com 75. |
| Replay | 75 reprocessados; destino permaneceu com 75. |
| Conciliação e ordem | Sem divergências nos campos comparados; atualização antiga rejeitada. |
| Rollback do harness | Rota voltou a `legacy`; consulta preservou os mesmos cinco IDs; origem preservada. |
| Testes da entrada | 3 aprovados. |

## 3. Execução, resultados e evidências

As imagens mostram as saídas dos comandos desta execução em formato de terminal. O registro estruturado também está em `paperless/poc/lab6-search/results/activity2_migration_evidence.json`.

**Dry-run e testes de validação**

![Saída do dry-run e dos testes](evidencias/Atv2/01-dry-run-testes.png)

**Interrupção, retomada e replay do backfill**

![Saída da execução do backfill](evidencias/Atv2/02-backfill-idempotencia.png)

**Troca para o destino novo e retorno ao legado**

![Saída do ensaio de rollback](evidencias/Atv2/03-rollback.png)

Para repetir o ensaio, a partir da raiz do workspace, use este runbook:

```bash
cd paperless/poc/lab6-search
docker compose -p ds6-lab7-activity2 -f docker-compose.activity2.yml up -d
uv pip install --python ../../.venv/bin/python -r requirements.txt

PGVECTOR_PORT=55432 ../../.venv/bin/python migrate_activity2.py migrate --dry-run
PGVECTOR_PORT=55432 ../../.venv/bin/python migrate_activity2.py exercise
PYTHONPATH=. ../../.venv/bin/python -m unittest tests/test_activity2_migration.py -v

docker compose -p ds6-lab7-activity2 -f docker-compose.activity2.yml stop
```

O serviço foi parado ao final, mas o volume ficou preservado para revisão e reprodução. Não usar `down --volumes`, porque esse comando removeria os dados do ensaio.

## 4. Riscos, janela e rollback

| Risco | Resposta prevista |
|---|---|
| Interrupção durante a carga | O checkpoint é confirmado junto com cada lote. A prova foi interrompida no ID 20 e retomada com os 55 restantes. |
| Duplicação ou evento fora de ordem | `UPSERT` com controle por `modified`; o replay manteve 75 registros e a atualização antiga foi rejeitada. |
| Divergência de dados ou permissões | Comparar IDs, checksum, título, proprietário e visualizadores. Se houver diferença, bloquear o corte e manter o legado ativo até conciliar. |
| Mudanças ocorridas durante o backfill | Esta prova usa um snapshot estático e não tem outbox/CDC. Não fazer cutover real até existir sincronização durável validada. |
| Carga pressionar o banco | Interromper o job, continuar usando o legado e ajustar lote e concorrência após medir o ambiente. O lote dez foi só para estes 75 documentos. |

A janela desta execução foi 15/11/2026, em ambiente local isolado. O Paperless e o Tantivy não foram interrompidos, e não houve downtime para usuários. Essa janela foi suficiente para observar o backfill sem competir com tráfego real. Para uma migração real, a equipe ainda precisa medir o baseline, escolher um período de menor uso e aprovar limites de atraso, erro e latência; EMC permite planejar a transição sem uma parada programada, mas isso depende da sincronização contínua e dos gates de validação.

O rollback ensaiado selecionou `legacy`, repetiu a consulta de verificação e deixou o destino disponível para diagnóstico. Como o índice é uma projeção derivada, a reversão troca o caminho de leitura; não exige copiar os dados do destino de volta para o Paperless. A fonte canônica permanece intacta e pode ser usada para reconstruir o índice. Essa troca foi feita no harness local; não está conectada ao BFF ou ao roteador real do Search Service.

Para produção, ainda seria necessário integrar o Search Service, sincronizar mudanças durante o backfill por outbox/CDC ou mecanismo equivalente e só então liberar o tráfego gradualmente. A fase *Contract* não foi executada.

