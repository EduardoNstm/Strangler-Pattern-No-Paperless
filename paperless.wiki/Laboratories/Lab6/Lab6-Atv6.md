# Lab 6 — Atividade 6 — Trade-offs de Consistência (CAP) e Mecanismos de Reconciliação

Esta página documenta a sexta parte da Atividade #1 (correspondente ao Item 5 dos Entregáveis): as decisões arquiteturais fundamentadas no Teorema CAP e o plano conceitual detalhado de reconciliação de dados entre o monólito Paperless-ngx e o banco de dados dedicado do serviço de busca.

---

## 6.1 Análise do Teorema CAP na Arquitetura de Busca Distribuída

Ao decompor a funcionalidade de busca do monólito em um microsserviço independente com banco de dados próprio (*Database-per-Service*), o Paperless-ngx opera formalmente como um **sistema distribuído**. Os serviços executam em processos e contêineres Docker distintos, utilizam bancos de dados isolados e comunicam-se exclusivamente por chamadas de rede HTTP e eventos assíncronos.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 260, "nodeSpacing": 40, "rankSpacing": 45}}}%%
flowchart TD
    subgraph CAP_TRIANGLE["Posicionamento no Teorema CAP"]
        direction TB
        C["Consistência (C)<br/>Todos os nós veem exatamente<br/>o mesmo dado simultaneamente"]
        A["Disponibilidade (A)<br/>O sistema sempre responde a requisições<br/>sem retornar erros de indisponibilidade"]
        P["Tolerância a Partição (P)<br/>O sistema continua operando mesmo<br/>com perda ou atraso de mensagens na rede"]
    end

    subgraph DECISION["Decisão do Microsserviço de Busca"]
        AP_CHOICE["Arquitetura AP (Disponibilidade + Tolerância a Partição)<br/>com Consistência Eventual na Camada de Consulta"]
    end

    P --- AP_CHOICE
    A --- AP_CHOICE
    AP_CHOICE -.->|Abre mão de| C

    classDef cap fill:#1168bd,stroke:#0b4884,color:#fff
    classDef choice fill:#107c41,stroke:#0b5a2f,color:#fff
    class C,A,P cap
    class AP_CHOICE choice
```

### 6.1.1 A Inevitabilidade da Partição de Rede ($P$)
Em redes reais de computadores e contêineres, falhas transitórias de comunicação, atrasos de pacotes, saturação de filas e reinicializações de contêineres são inevitáveis ($P$ é mandatório). Diante de uma partição entre o monólito e o subsistema de busca, o arquiteto de software é forçado a escolher entre:
* **Consistência Imediata ($CP$):** Recusar escritas ou bloquear leituras caso o banco de busca não consiga confirmar sincronismo absoluto em tempo real com o banco transacional.
* **Alta Disponibilidade ($AP$):** Permitir que os serviços continuem respondendo a seus usuários de forma autônoma, aceitando que a sincronização entre eles ocorra de forma eventual.

### 6.1.2 Decisão Formal e Respostas às Perguntas do Teorema (Slide 14 da Semana 6)

* **O que priorizamos?**
  * **Priorizamos a Disponibilidade ($A$).** O subsistema de busca existe para atender consultas dos usuários finais e integrações externas via `/search` e `/suggest`. Esse serviço deve estar permanentemente responsivo com baixa latência (sub-milissegundo no PostgreSQL + pgvector), mesmo se o monólito estiver processando uma carga pesada de OCR ou se a mensageria sofrer atrasos.
* **O que aceitamos perder / flexibilizar?**
  * **Aceitamos perder a Consistência Imediata (Linearizabilidade - $C$).** Adotamos a **Consistência Eventual (*Eventual Consistency*)**. Um documento salvo ou alterado no monólito não precisa aparecer no milissegundo exato no índice de busca; uma defasagem temporal controlada de centenas de milissegundos a poucos segundos é plenamente tolerável no domínio documental.

### 6.1.3 Matriz de Trade-offs Arquiteturais

| Dimensão de Análise | Opção CP (Consistência Estrita / Bloqueante) | Opção AP com Consistência Eventual (Escolhida) | Justificativa no Paperless-ngx |
| :--- | :--- | :--- | :--- |
| **Latência de Ingestão do Documento** | Alta: A API de upload precisa esperar o OCR, a inferência de Machine Learning e o commit no banco de busca. | **Baixa:** O upload retorna `201 Created` assim que o monólito grava localmente; a indexação ocorre em background. | Evita timeout em clientes HTTP e elimina o acoplamento de escrita. |
| **Disponibilidade da Busca sob Partição** | Baixa: Se houver atraso na rede, o endpoint `/search` bloqueia ou retorna erro `503 Service Unavailable`. | **Alta:** O endpoint `/search` continua respondendo consultas normalmente com base no snapshot local indexado. | A busca deve funcionar mesmo durante manutenções programadas do monólito. |
| **Resiliência a Travamentos** | Baixa: O modelo anterior com Tantivy sofria `SearchIndexLockError` por disputa de locks locais em disco. | **Alta:** Escritas e leituras ocorrem de forma assíncrona; escritas usam pool de conexões ACID isolado no PostgreSQL. | Elimina de forma definitiva as disputas por arquivos de trava no filesystem. |
| **Complexidade de Recuperação** | Baixa em caso de sucesso, catastrófica em caso de falha (requer transações distribuídas 2PC). | **Média:** Exige mecanismos de reconciliação, outbox pattern e garantia de idempotência. | Complexidade operacional gerenciável e amplamente documentada na indústria. |

---

## 6.2 Plano Conceitual de Reconciliação de Dados

Em um sistema baseado em consistência eventual, falhas na rede, reinicializações de workers ou mensagens corrompidas podem gerar três anomalias clássicas:
1. **Perda de eventos:** O documento é gravado no monólito, mas o evento nunca chega ao serviço de busca.
2. **Duplicação de eventos:** O mesmo documento é processado múltiplas vezes pelo worker de ingestão.
3. **Chegada fora de ordem:** Um evento antigo de atualização sobrescreve uma edição mais recente.

Para mitigar esses riscos e assegurar a **Consistência Fraca mas Convergente (Strong Eventual Consistency)**, estruturamos um plano de reconciliação em 4 pilares:

```mermaid
flowchart TD
    subgraph PILAR1["1. Prevenção de Perdas"]
        direction TB
        OUTBOX["Transactional Outbox Pattern<br/>Grava evento na mesma transação ACID do monólito"]
    end

    subgraph PILAR2["2. Garantia de Idempotência"]
        direction TB
        UPSERT["UPSERT Idempotente com Versão Monotônica<br/>ON CONFLICT (id) DO UPDATE ... WHERE modified <= EXCLUDED.modified"]
    end

    subgraph PILAR3["3. Isolamento de Falhas"]
        direction TB
        RETRY["Retentativas Exponenciais (Exponential Backoff)<br/>Tentativas: 1s, 5s, 30s"]
        DLQ["Dead-Letter Queue (DLQ)<br/>Isola mensagens tóxicas sem travar o broker"]
        RETRY -->|Esgotadas 3 tentativas| DLQ
    end

    subgraph PILAR4["4. Auditoria e Auto-Cura"]
        direction TB
        CRON["Job Periódico de Reconciliação (Anti-Entropy)<br/>Execução agendada noturna comparando checksums"]
        REINDEX["Auto-Cura Cirúrgica<br/>Republica eventos apenas para IDs divergentes"]
        CRON --> REINDEX
    end

    OUTBOX --> UPSERT
    UPSERT -->|Falha transitória| RETRY
    REINDEX -.->|Repara divergências| OUTBOX

    classDef p1 fill:#1168bd,stroke:#0b4884,color:#fff
    classDef p2 fill:#107c41,stroke:#0b5a2f,color:#fff
    classDef p3 fill:#d83b01,stroke:#a80000,color:#fff
    classDef p4 fill:#5c2d91,stroke:#3b1b60,color:#fff

    class OUTBOX p1
    class UPSERT p2
    class RETRY,DLQ p3
    class CRON,REINDEX p4
```

---

### Pilar 1: Garantia de Envio At-Least-Once com Transactional Outbox Pattern

Para evitar a perda de mensagens quando o broker de mensageria estiver inacessível no momento do salvamento do documento, o monólito não dispara eventos diretamente pela rede. Ele adota o **Transactional Outbox Pattern**:

1. Ao salvar um documento na tabela `documents_document`, o Django insere um registro na tabela auxiliar `outbox_events` dentro da **mesma transação SQL**:
   ```sql
   BEGIN;
   -- 1. Atualização do documento no banco Core
   INSERT INTO documents_document (id, title, content, ...) VALUES (...);
   -- 2. Registro do evento atômico na tabela Outbox
   INSERT INTO outbox_events (aggregate_id, event_type, payload, status)
   VALUES (76, 'DOCUMENT_INDEX_UPSERT', '{"id": 76, "title": "Fatura...", ...}', 'PENDING');
   COMMIT;
   ```
2. Um processo independente (*Outbox Publisher / Relay*) lê os registros com status `PENDING`, publica-os na fila `search_index_events` do Redis/Valkey e altera o status para `PUBLISHED`.
3. Se o broker de mensagens cair, as mensagens permanecem seguras no PostgreSQL do monólito até o restabelecimento da conectividade.

---

### Pilar 2: Consumo Idempotente e Controle de Versão Monotônica

Como a mensageria opera com semântica de entrega *at-least-once* (pelo menos uma vez), mensagens duplicadas podem chegar ao microsserviço de busca. Além disso, falhas transitórias podem fazer com que uma mensagem antiga chegue após uma atualização recente.

Para neutralizar ambas as situações, o worker de indexação aplica o comando SQL idempotente parametrizado com verificação temporal estrita:

```sql
INSERT INTO search_documents (
    id, title, content, correspondent, document_type, storage_path,
    original_filename, tags, checksum, page_count, created, modified,
    added, owner_id, viewer_ids, notes_text, semantic_category, embedding
) VALUES (
    :id, :title, :content, :correspondent, :document_type, :storage_path,
    :original_filename, :tags, :checksum, :page_count, :created, :modified,
    :added, :owner_id, :viewer_ids, :notes_text, :semantic_category, :embedding
)
ON CONFLICT (id) DO UPDATE SET
    title             = EXCLUDED.title,
    content           = EXCLUDED.content,
    correspondent     = EXCLUDED.correspondent,
    document_type     = EXCLUDED.document_type,
    tags              = EXCLUDED.tags,
    checksum          = EXCLUDED.checksum,
    modified          = EXCLUDED.modified,
    viewer_ids        = EXCLUDED.viewer_ids,
    notes_text        = EXCLUDED.notes_text,
    embedding         = EXCLUDED.embedding
WHERE search_documents.modified <= EXCLUDED.modified;
```

* **Idempotência:** Reprocessar o mesmo evento 10 vezes produz exatamente o mesmo estado final no banco de busca sem criar duplicatas.
* **Proteção contra Desordenação:** A cláusula `WHERE search_documents.modified <= EXCLUDED.modified` assegura que, se um evento de atualização antigo chegar atrasado, o PostgreSQL descarta a alteração, preservando o estado mais recente.

---

### Pilar 3: Resiliência Operacional, Retries e Dead-Letter Queue (DLQ)

Quando o worker de busca encontra falhas durante o processamento de um evento, o sistema distingue o tipo de erro:

1. **Erros Transitórios (ex.: banco de busca ocupado, indisponibilidade temporária de rede):**
   * O worker não descarta a mensagem; aplica **backoff exponencial** com até 3 tentativas (intervalos de 1s, 5s e 30s).
2. **Erros Irrecuperáveis (ex.: payload corrompido, caracteres inválidos que causam falha de parser):**
   * Após esgotar as 3 tentativas, o evento é roteado para a fila `search_index_events_dlq` (*Dead-Letter Queue*).
   * O desvio para a DLQ impede que um evento defeituoso (*poison pill*) trave os workers de indexação em loop infinito, permitindo que a fila principal continue fluindo normalmente.
   * Alarmes de observabilidade notificam a equipe operacional para inspeção manual do payload e replay posterior.

---

### Pilar 4: Job Periódico de Reconciliação (Anti-Entropy / Auto-Cura)

Mesmo com outbox e retries, eventos podem ser perdidos em desastres extremos (ex.: crash catastrófico do broker antes do flush de persistência). Para garantir a convergência final do estado, implementamos uma rotina de reconciliação periódica em segundo plano (*Reconciliation Job*):

1. **Agendamento:** Executado em horários de menor carga (ex.: diariamente às 03:00 da madrugada) ou disparado sob demanda pelo administrador via endpoint interno `/internal/reconcile`.
2. **Comparação Leve de Metadados:**
   * O job executa uma consulta comparativa rápida extraindo pares de identificação, checksum e data de modificação:
     ```sql
     -- Monólito (PostgreSQL Core)
     SELECT id, checksum, modified FROM documents_document ORDER BY id;

     -- Banco de Busca (PostgreSQL pgvector)
     SELECT id, checksum, modified FROM search_documents ORDER BY id;
     ```
3. **Detecção e Auto-Cura Cirúrgica:**
   * **Documento ausente no banco de busca:** O job emite um novo evento de indexação prioritário para o ID faltante.
   * **Documento com checksum divergente:** Indica que o monólito foi alterado mas o índice não refletiu a mudança; o evento de atualização é republicado.
   * **Documento presente na busca mas excluído no monólito:** O job dispara a exclusão correspondente (`DELETE FROM search_documents WHERE id = :id`).
4. **Impacto Desprezível de Recursos:** Como a verificação compara apenas chaves e hashes inteiros/strings (sem trafegar o conteúdo de texto do OCR nem os vetores), o job processa 100.000 documentos em menos de 10 segundos, sem onerar a rede ou os índices.

---

### Pilar 5: Procedimento de Reindexação Total a Quente (Zero-Downtime Full Reindex)

Se o projeto evoluir para um novo modelo de linguagem vetorial (ex.: migração de vetores de 64 dimensões da PoC para um modelo de 384 ou 768 dimensões em produção) ou se uma nova regra de ponderação léxica for adotada, o sistema de busca deve suportar reindexação total sem interrupção de serviço:

1. **Criação de Tabela Espelho (*Shadow Table*):** Cria-se a tabela `search_documents_v2` com a nova estrutura de colunas e índices.
2. **Carga em Background:** O pipeline popula a tabela `search_documents_v2` a partir dos dados do monólito sem interromper as consultas na tabela ativa `search_documents`.
3. **Alternância Atômica de Ponteiro (*Atomic Swap*):**
   ```sql
   BEGIN;
   ALTER TABLE search_documents RENAME TO search_documents_old;
   ALTER TABLE search_documents_v2 RENAME TO search_documents;
   COMMIT;
   DROP TABLE search_documents_old;
   ```
4. Essa alternância ocorre em microssegundos no PostgreSQL, garantindo disponibilidade de 100% para os endpoints `/search` e `/suggest` durante todo o ciclo de manutenção.

