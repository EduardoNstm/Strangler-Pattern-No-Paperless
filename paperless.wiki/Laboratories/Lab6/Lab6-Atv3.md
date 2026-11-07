# Lab 6 — Atividade 3 — Tabela Comparativa e Justificativa da Escolha

Esta página documenta exclusivamente a terceira parte da Atividade #1. Ela utiliza os resultados comparativos obtidos nas partes 1 e 2 da PoC.

## 3.1 Método de Decisão

A escolha foi feita por uma matriz ponderada com escala de **1 (inadequado)** a **5 (excelente)**. Os pesos refletem o estágio atual do Paperless-ngx: uma PoC que precisa entregar busca textual e semântica correta, operar com poucos recursos e permitir evolução sem introduzir complexidade desnecessária. A nota ponderada é calculada por `nota × peso`, e a soma máxima possível é 5,00.

As métricas de desempenho e recursos são as medições reais descritas na Tarefa 2. Elas servem para comparar a PoC local de 75 documentos e **não constituem um benchmark de produção**. Escala, concorrência, alta disponibilidade e recuperação de falhas precisam ser novamente avaliadas antes de produção.

## 3.2 Matriz de Decisão Ponderada

| Critério | Peso | PostgreSQL + pgvector | Elasticsearch | Justificativa baseada na PoC e no projeto |
| :--- | :---: | :---: | :---: | :--- |
| Qualidade de texto completo e busca híbrida | 20% | 4 | 5 | Os dois retornaram resultados corretos e realce. Elasticsearch possui BM25, analisadores e ferramentas linguísticas mais maduras; pgvector usa `tsvector` + RRF de forma suficiente para o escopo atual. |
| Desempenho medido na PoC | 20% | 5 | 3 | Latência média de **0,75 ms** no PostgreSQL contra **12,61 ms** no Elasticsearch; indexação de **59,42 ms** contra **76,76 ms**. |
| Consumo de memória e custo operacional | 15% | 5 | 2 | O contêiner PostgreSQL consumiu **39,11 MiB**, enquanto Elasticsearch consumiu **1,08 GiB**, aproximadamente 28 vezes mais nesta execução. |
| Busca semântica e filtros estruturados | 15% | 5 | 5 | Ambos oferecem HNSW por cosseno, acertaram 100% do top 3 semântico e atenderam filtros por tipo, correspondente, tag, data e proprietário. |
| Operação e conhecimento da equipe | 10% | 5 | 3 | SQL, transações, backup e observabilidade PostgreSQL já são familiares. Elasticsearch exige operação e ajuste de heap, shards, mappings e cluster adicionais. |
| Escalabilidade horizontal e alta disponibilidade | 10% | 3 | 5 | Elasticsearch oferece sharding e réplicas distribuídas nativas. PostgreSQL escala verticalmente com facilidade, mas distribuição exige componentes e decisões adicionais. |
| Idempotência, consistência e reconciliação | 5% | 5 | 4 | Transações, chaves únicas e `INSERT ... ON CONFLICT DO UPDATE` simplificam o consumidor idempotente e a reconciliação. Elasticsearch também suporta versões e operações idempotentes, mas com semântica diferente da fonte relacional. |
| Integração e esforço de migração | 5% | 5 | 4 | pgvector preserva SQL e o ecossistema PostgreSQL já usado pelo projeto, reduzindo a curva de adoção. |
| **Nota final ponderada** | **100%** | **4,60 / 5,00** | **3,85 / 5,00** | **PostgreSQL + pgvector vence por adequação ao cenário atual.** |

## 3.3 Decisão e Justificativa

**Decisão: adotar PostgreSQL 16 + pgvector como banco exclusivo do microsserviço de busca.**

A decisão não afirma que PostgreSQL é universalmente superior ao Elasticsearch. Ela indica que pgvector é o melhor ajuste para o contexto observado:

1. entregou texto completo, filtros, busca semântica e busca híbrida com a mesma correção funcional do Elasticsearch na PoC;
2. apresentou menor latência e consumo de memória no conjunto testado;
3. reduz custo operacional e especialização da equipe sem violar o padrão de banco de dados por serviço — o microsserviço de busca continua sendo o único proprietário de seu banco;
4. oferece transações e UPSERT, úteis para aplicar eventos de forma idempotente e reconciliar divergências;
5. permite evoluir do embedding sintético de 64 dimensões da PoC para um modelo real sem mudar o contrato externo da API.

O Elasticsearch permanece como **alternativa de evolução** caso testes futuros revelem necessidade de sharding horizontal nativo, grande volume de ingestão/consulta, múltiplas réplicas distribuídas, relevância textual muito sofisticada ou recursos específicos do ecossistema Elastic. Os gatilhos para reavaliar a decisão serão definidos por SLOs de produção, e não apenas pelo número absoluto de documentos.

## 3.4 Riscos e Mitigações da Tecnologia Escolhida

| Risco | Impacto | Mitigação preliminar |
| :--- | :--- | :--- |
| Crescimento do índice HNSW e pressão de memória | Aumento de latência ou custo | Medir `recall@k`, tamanho do índice e p95; ajustar `m`, `ef_construction` e `hnsw.ef_search`. |
| Escala horizontal menos direta | Limite de throughput em um único nó | Réplicas de leitura quando aplicável, particionamento planejado e nova ADR se os SLOs não forem atendidos. |
| Recursos linguísticos menos sofisticados | Relevância textual inferior em consultas complexas | Dicionário português, `unaccent`, pesos A–D, sinônimos controlados e avaliação periódica de relevância. |
| Defasagem eventual da projeção | Resultado ausente ou desatualizado por alguns segundos | Outbox, consumidor idempotente, DLQ, métricas de atraso e job de reconciliação por versão/checksum. |
