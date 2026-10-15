# 04 — DESIGN To-Be: ACL e extração incremental

**Status:** proposta para aprovação; nenhum componente ou contrato remoto existe no As-Is. A ACL é mandatória. Esta especificação distingue fatos de código e proposta em todos os pontos operacionais.

## As-Is

Upload multipart gravado em scratch, `ConsumableDocument(Path)` publicado por Celery, `ConsumerPlugin` chama `ParserProtocol(Path, MIME, produce_archive)`, e registry seleciona por MIME/score/`allow_remote`. Tesseract/OCRmyPDF processa localmente; Azure é parser cliente distinto. Consumer persiste documento e arquivos, envia signals, atualiza Tantivy e expõe APIs de conteúdo/busca/status. Referências detalhadas: [01-research.md](01-research.md), inventário canônico [02-integrations.md](02-integrations.md).

No código atual, `allow_remote` é calculado depois dos workflows por `metadata.remote_ocr || RemoteOCRConfig().remote_ocr_by_default` (`src/documents/consumer.py:459-463`). Registry remove parsers `uses_remote_service=True` quando falso e em seguida escolhe maior score (`registry.py:332-407`). Azure configurado pontua 20 e parser Tesseract 10 (`remote.py:138-172`; `tesseract.py:81-94`). O registry não recebe task id, feature flag por task, cohort, nem opções OCR completas.

## To-Be e limites de responsabilidade

- **ACL mandatória:** adapter Python no worker, na fronteira com o parser. É código dentro do monólito, não microserviço. Traduz interface local, configuração aprovada, request/response/erros e materializa outputs temporários locais.
- **Serviço OCR:** processo/implantação/release independentes; recebe bytes e opções de OCR. Não tem DB, broker, media root, modelos ou credenciais de usuário Paperless.
- **Paperless:** mantém autenticação/autorização de usuário, upload e demais gatilhos, fila e status, workflows, parser legacy, modelos, persistência do original/archive, checksum, thumbnail quando aplicável, transações, signals e Tantivy/UI.
- **OCR legado:** Tesseract/OCRmyPDF continua como parser/engine de produção e rollback durante todas as fases de migração. O Azure atual mantém precedência legada até que sua substituição seja aprovada explicitamente.

## Posicionamento da ACL: alternativas

| Critério | A — adapter/plugin Python no monólito | B — ACL intermediária implantável |
|---|---|---|
| Mudança no monólito | implementar parser adapter e resolver/flag de rota | requer adapter legado mínimo + endpoint intermediário |
| Contrato | traduz `ParserProtocol` para contrato versionado do serviço OCR | traduz interface local em DTO da ACL, que traduz para OCR |
| Implantação | plugin segue release do worker; OCR é independente | ACL e OCR têm releases/deployments próprios |
| Observabilidade | correlation/task id em um hop remoto | propagação e operação em dois hops |
| Rollback | flag no monólito volta ao caminho local | flag no monólito mais health/availability do intermediário |
| Falha/isolamento | menos hops, mas client e credenciais ficam no worker | egress/credenciais centralizáveis; maior blast radius operacional |
| Recomendação | **posição inicial recomendada**, menor mudança na costura existente | usar se política de rede/egress exigir proxy dedicado |

Ambas opções mantêm ACL obrigatória e microserviço OCR independente. A existência de um plugin Python não transforma o plugin em serviço.

## Seleção do parser e decisão de rota são níveis distintos

**Nível 1 — elegibilidade/seleção do registry (As-Is):** validar MIME em `supported_mime_types`, respeitar `allow_remote`, chamar `score` e escolher maior score; externos precedem built-ins em empate. `allow_remote=False` deve continuar excluindo qualquer candidato remoto, inclusive ACL e Azure.

**Nível 2 — rota do OCR (To-Be):** decisão explícita por task em um resolver/adapter de rota novo, não uma porcentagem escondida em `score()`. A rota usa: flag server-side, decisão/cohort persistida, MIME e modo suportados, `produce_archive`, limites do engine e resultado do nível 1. Se a rota não for elegível, fica o winner do registry legado e registra `reason_code`.

### Precedência proposta com Azure e `allow_remote`

1. Feature de extração nova desligada (default): registry permanece idêntico ao comportamento atual, incluindo Azure quando configurado e permitido.
2. `allow_remote=False`: candidates ACL/Azure não elegíveis; preservar escolha local do registry. Não usar `score`/flag para contornar a restrição.
3. `allow_remote=True`, rollout ligado, mas arquivo fora do cohort ou matriz não aprovada: preservar vencedor legado (portanto Azure mantém score/precedência atuais se elegível); reason code `OUT_OF_COHORT`, `MIME_UNSUPPORTED`, `MODE_UNSUPPORTED`, `ARCHIVE_INCOMPATIBLE`, `SIZE_LIMIT` ou `LEGACY_AZURE_PRECEDENCE`.
4. Para o rollout inicial, incluir no shadow/canary somente arquivos para os quais o winner legado é `RasterisedDocumentParser`. Se `RemoteDocumentParser` vencer, deixá-lo como está. A migração ou substituição explícita do Azure exige aprovação separada.
5. Para coorte habilitada e elegível, o resolver escolhe a ACL explicitamente. Ela chama engine local ou remota conforme modo `LOCAL`, `SHADOW` ou `REMOTE` abaixo. O adapter declara `uses_remote_service=True`; o resolver não pode selecionar/acionar rota remota se `allow_remote=False`.

Para a PoC, não foi criado um segundo resolver nem entrypoint ACL: após a seleção existente, o adaptador mínimo do `ConsumerPlugin` substitui somente o vencedor `RasterisedDocumentParser`, se a flag estiver explicitamente ativa, `allow_remote=True` e MIME elegível. O vencedor Azure ou qualquer parser externo permanece intacto. A ACL obtém `task_id` de `celery.current_task.request.id`; o E2E confirmou a mesma ID na task, no evento da ACL e na chamada correlacionada ao mock. `ParserContext` continua contendo apenas `mailrule_id`. Para fases futuras, snapshots de rota/política e coortes ainda exigem decisão de persistência e não devem ser codificados em `score()`.

### Fonte do feature flag, identidade estável e reason code

- **Proposta:** configuração server-side do Paperless, default `OFF`; valor efetivo (modo, campaign/policy version, allowlist e cohort) é calculado no monólito. Nunca confiar em parâmetro enviado pelo usuário/upload.
- **Proposta:** usar `PaperlessTask.task_id` como chave de cohort/idempotência e persistir no registro da task a decisão inicial (`route`, `policy_version`, `reason_code`, parser/engine legado). Código confirma que retry é republicado com mesmo `task_id` e `get_or_create` mantém registro (`signals/handlers.py:1197-1208`). Retry reutiliza snapshot; reprocessamento que cria task nova pode receber policy nova.
- O local exato/campo do snapshot e seu ciclo de atualização exigem implementação e aprovação; `PaperlessTask.input_data` existe e é preenchido no publish (`handlers.py:1080-1116,1190-1208`), mas atualmente não armazena uma decisão de rota.
- Reason codes mínimos: `FLAG_DISABLED`, `REMOTE_NOT_ALLOWED`, `EMERGENCY_REMOTE_STOP`, `MIME_UNSUPPORTED`, `MODE_UNSUPPORTED`, `ARCHIVE_INCOMPATIBLE`, `SIZE_LIMIT`, `OUT_OF_COHORT`, `LEGACY_AZURE_PRECEDENCE`, `LOCAL_PRIMARY`, `SHADOW_SUBMITTED`, `SHADOW_REJECTED`, `REMOTE_PRIMARY`, `REMOTE_FALLBACK`, `REMOTE_FAILED`.

## Diagramas To-Be

### C4 de contêineres/componentes — proposta de implantação lógica

```mermaid
C4Component
    Person(user, "Usuário / cliente", "Interage com Paperless por HTTP/UI")
    System_Boundary(paperless, "Sistema Paperless — domínio e dados") {
        Container(web, "Web/API", "Django REST", "Auth, autorização, upload, leitura, busca e status")
        Container_Boundary(worker, "Worker Paperless — container/processo de ingestão") {
            Component(consumer, "ConsumerPlugin", "Python in-process", "Workflows, chamada ParserProtocol e persistência")
            Component(acl, "Anti-Corruption Layer", "Python in-process", "Implementa ParserProtocol e adapta LOCAL/SHADOW/REMOTE")
            Component(local, "OCR legado", "OCRmyPDF + Tesseract in-process/subprocess", "Parser local disponível como rota e rollback")
        }
        ContainerQueue(broker, "Broker", "Valkey/Redis + Celery", "Fila/status de tasks")
        ContainerDb(db, "Banco Paperless", "PostgreSQL ou engine configurada", "Modelos e estado de tasks")
        Container(storage, "Storage Paperless", "Volumes/filesystem", "Original, archive, thumbnail e scratch")
        Container(index, "Índice de busca", "Tantivy", "Conteúdo e campos para busca")
    }
    System_Boundary(ocr_system, "Implantação independente OCR") {
        Container_Boundary(ocr, "Serviço OCR — deployment separado") {
            Component(engine, "Engine OCR", "Engine isolada", "Extrai texto e produz PDF pesquisável")
            Component(comparator, "Comparador shadow", "Worker/componente isolado", "Compara saída remota com referência local recebida da ACL")
        }
        Container(ocrtemp, "Scratch/artifacts OCR", "Storage temporário isolado", "Input/resultados com TTL")
    }
    Rel(user, web, "HTTPS autenticado")
    Rel(web, broker, "publica task com referência Path e overrides")
    Rel(broker, consumer, "distribui task")
    Rel(consumer, acl, "chama ParserProtocol no mesmo processo")
    Rel(acl, local, "modo LOCAL / fallback aprovado")
    Rel(acl, engine, "HTTPS interno autenticado por workload")
    Rel(acl, comparator, "envia input e referência local minimizada para SHADOW")
    Rel(engine, comparator, "resultado OCR secundário")
    Rel(engine, ocrtemp, "artefatos temporários com TTL")
    Rel(comparator, ocrtemp, "referência/resultado e métricas temporários")
    Rel(consumer, db, "ORM/transação")
    Rel(consumer, storage, "filesystem sob ownership Paperless")
    Rel(consumer, index, "signals/atualização após persistência")
    Rel(web, db, "API autorizada")
    Rel(web, index, "busca autorizada")
```

O diagrama é To-Be e detalha o worker com `C4Component`: `Container_Boundary` delimita o worker e `Component` mostra ACL, ConsumerPlugin e parser local no mesmo processo/container. Os tokens `C4Component`, `Container_Boundary`, `Component`, `Container`, `ContainerDb`, `ContainerQueue`, `System_Boundary` e `Rel` constam na [sintaxe C4 documentada pelo Mermaid](https://mermaid.js.org/syntax/c4.html), que lista suporte a diagramas C4 Component e a esses elementos; Mermaid classifica C4 como experimental. O renderer Mermaid CLI (`mmdc`) não está instalado neste ambiente; confirmei conformidade com a sintaxe documentada como renderizável, mas não executei renderização visual. O Compose versionado mostra um único serviço `webserver`; `docker/rootfs/etc/s6-rc.d` declara webserver, consumer e worker como serviços internos do container multi-processo. Separar Web/API e Worker em containers continua sendo proposta lógica, pendente de decisão; broker, DB e volumes são os declarados no Compose (`docker/compose/docker-compose.postgres.yml:27-64`).

### LOCAL — ACL selecionada, resultado apenas legado local

```mermaid
sequenceDiagram
    participant W as Worker/ConsumerPlugin
    participant R as Resolver + Registry
    participant A as ACL Python
    participant L as RasterisedDocumentParser local
    participant D as Persistência Paperless
    W->>R: MIME, allow_remote, task id e snapshot de policy
    R->>R: verifica allow_remote, score e elegibilidade
    R-->>W: ACL por rota explícita; reason LOCAL_PRIMARY
    W->>A: ParserProtocol(Path, MIME, options, produce_archive)
    A->>L: delega OCR local
    L-->>A: texto/archive/thumbnail/page count
    A-->>W: getters compatíveis
    W->>D: uma gravação; signals depois do registro
```

### SHADOW — local é primário e único resultado persistido

```mermaid
sequenceDiagram
    participant W as Worker/ConsumerPlugin
    participant A as ACL Python
    participant L as OCR local primário
    participant O as Serviço OCR shadow
    participant C as Comparador isolado
    participant D as Persistência Paperless
    W->>A: parse de task elegível; snapshot SHADOW
    A->>L: OCR legado
    L-->>A: texto/archive opcional/thumbnail/page count
    Note over A: mantém resultado local em memória/TemporaryDirectory da task
    A->>O: POST /v1/shadow-comparisons; stream input + referência local + hashes
    O-->>A: 202 comparison_id ou erro de aceite
    Note over A,O: aceite confirma cópia isolada das duas entradas com TTL
    A-->>W: retorna exclusivamente resultado local
    W->>D: único registro/arquivo/signal/index local
    O->>C: agenda OCR remoto e comparação assíncronos
    C->>O: lê resultado remoto da operação correlacionada
    C->>C: compara texto; compara PDF apenas se ambos existirem; emite métricas agregadas
    C->>O: expira/remove entradas e resultados temporários
    Note over O,C: serviço não tem credenciais nem acesso ao ORM, media root, workflow, signals, índice ou notificações Paperless
```

O comparador recebe a referência **do resultado local calculado pela ACL**, e não tenta lê-la de storage Paperless nem de uma segunda execução do ConsumerPlugin. A ACL envia uma única requisição de aceite, com deadline limitado, que cria uma operação assíncrona de comparação contendo o documento original para o OCR secundário e uma parte `reference` com texto local e, se gerado, archive PDF local; inclui `task_id` de correlação, hash/tamanho de cada parte, `policy_version` e uma chave idempotente de shadow. A transferência usa a identidade de workload autenticada e o canal protegido aprovados para o serviço. Dados de usuário, permissões, paths locais, payload Celery e metadados Paperless desnecessários não são enviados.

A comparação não cria nova task de ingestão, documento, versão, workflow, signal, notificação nem atualização de índice. O único resultado devolvido ao `ConsumerPlugin` é o local. Referência e saída local ficam no `TemporaryDirectory` da task até o serviço confirmar `202` ou até falha/timeout; limpeza local ocorre em `finally`. Após `202`, o serviço assume cópias isoladas em scratch próprio, inacessível ao Paperless, e apaga input, referência, output e artifacts no TTL aprovado; expiração também deve cobrir cancelamento/erro. A operação shadow é idempotente por task/policy, checksum mismatch é rejeitado, logs não incluem texto/arquivo e métricas são agregadas. Falha de envio/comparação apenas registra status técnico e não falha o parse local. A espera síncrona da ACL limita-se ao stream e ao aceite com deadline curto aprovado; OCR e comparação rodam assíncronos. Retenção, criptografia em repouso, TTL e prazo de limpeza são decisões abertas.

### Rollback emergencial de tarefas REMOTE em andamento

O bloqueio global de admissão (`remote_admission=OFF`) impede que **novas tasks** usem a nova rota `REMOTE` via ACL; o resolver retorna ao winner legado permitido, preservando a precedência Azure e `allow_remote` vigentes. Um bloqueio de todo OCR remoto, incluindo Azure, exige política emergencial separada. A admissão OFF, por si só, não altera o `route_snapshot=REMOTE` já persistido para tasks em andamento ou retries.

Proposta segura com dois campos de estado: manter imutável o snapshot original (`route_snapshot`, `policy_version`) para auditoria e registrar separadamente um `execution_override=LOCAL`, motivo `EMERGENCY_REMOTE_STOP`, versão/instante da emergência e estado da operação OCR. Atualização por compare-and-set no registro da task evita que duas tentativas escolham rotas diferentes. Todo retry consulta primeiro esse estado; se o override local existir, não submete nem inicia outro job remoto.

- **REMOTO ainda não submetido:** antes da chamada externa, a tentativa observa o bloqueio, grava o override local e executa Tesseract na mesma execução/tarefa antes da persistência. Não publicar task substituta nem reiniciar workflows já executados.
- **Job aceito/em execução:** a ACL solicita cancelamento idempotente da operação remota e consulta até estado terminal. Se terminal `cancelled`, grava override local e executa Tesseract; se terminal `completed` e o resultado ainda não foi aceito pelo consumer, aplica a mesma regra de descarte/override antes do parse local. A resposta remota atrasada fica descartada pela geração/estado da tentativa e nunca pode vencer o resultado local. O mesmo `operation_id`/idempotency key é consultado em retries; não abrir operação duplicada.
- **Cancelamento não suportado ou não confirmado:** interromper o avanço e manter a task suspensa/falha controlada para reconciliação; não iniciar OCR local em paralelo com job remoto não terminal. A retomada deve consultar/cancelar a operação existente e validar checkpoint antes de continuar.
- **Resultado remoto terminal, ainda não aceito pelo consumer e antes da persistência:** registrar override por compare-and-set, descartar a resposta remota e selecionar uma única execução local; não persistir ambas. **Resultado já aceito pelo consumer ou persistência iniciada:** não trocar rota no meio da gravação; concluir o único caminho ou reconciliar por `task_id`/document ID antes de qualquer reprocessamento. Nunca criar task de ingestão automaticamente.

Para esse mecanismo, o contrato futuro precisa oferecer cancelamento idempotente e leitura do estado terminal; o campo/armazenamento de override, checkpoint após workflows e autorização de substituição emergencial ainda requerem aprovação e implementação. Se não houver checkpoint durável para retomar depois dos workflows, a tentativa não pode ser reiniciada do início sem provar idempotência desses efeitos.

```mermaid
sequenceDiagram
    actor Ops as Operação
    participant P as Policy de rota
    participant Q as Celery/Task
    participant A as ACL no worker
    participant O as Serviço OCR
    participant L as OCR local
    participant D as Persistência Paperless
    Ops->>P: remote_admission=OFF + emergency_version
    Note over P: bloqueia REMOTE em novas tasks; snapshots antigos não são apagados
    Q->>A: executa task com route_snapshot=REMOTE
    A->>P: consulta bloqueio e execution_override por task_id
    alt operação remota ainda não submetida
        P-->>A: autoriza compare-and-set execution_override=LOCAL
        A->>L: parse local na mesma execução/checkpoint
        L-->>A: resultado local único
    else job remoto aceito/em execução
        A->>O: DELETE idempotente operation_id
        O-->>A: status terminal (cancelled/completed) ou ainda running
        alt terminal e resultado ainda não aceito pelo consumer
            A->>P: grava override LOCAL por compare-and-set
            A->>L: parse local sem reenfileirar task/workflows
            L-->>A: resultado local único
            O-->>A: resposta remota tardia descartada pela geração/override
        else não terminal ou persistência já iniciada
            A-->>Q: suspende/reconcilia; não inicia local paralelo nem altera gravação
            Q->>A: retry consulta mesma operation_id e estado persistido
        end
    else persistência já iniciada
        A-->>Q: não altera rota; termina um caminho ou solicita reconciliação
    end
    opt um único resultado foi selecionado antes da persistência
        A->>D: uma gravação/signal/index do resultado selecionado
    end
```

### REMOTE — serviço é primário; fallback local somente por política explícita

```mermaid

sequenceDiagram
    participant W as Worker/ConsumerPlugin
    participant R as Resolver + Registry
    participant A as ACL Python
    participant O as Serviço OCR
    participant L as OCR local
    participant D as Persistência Paperless

    W->>R: MIME, allow_remote, task id e snapshot
    R-->>W: ACL selecionada para REMOTE
    W->>A: parse(Path, MIME, produce_archive)
    A->>O: POST /v1/ocr-jobs
    O-->>A: 202 + operation_id
    A->>O: GET status com polling controlado

    alt Job completed com resultado válido
        O-->>A: texto + metadata + artifact ref
        A->>O: GET artifact PDF, se necessário
        O-->>A: PDF pesquisável
        A->>A: valida tamanho, checksum e contrato
        A-->>W: resultado remoto compatível
        W->>D: persiste uma única vez

    else Falha e fallback local autorizado
        A->>A: confirma estado terminal remoto
        A->>L: executa Tesseract local
        L-->>A: resultado local
        A-->>W: resultado local e reason code
        W->>D: persiste uma única vez

    else Falha definitiva ou estado incerto
        A-->>W: ParseError tipado
        Note over W,D: Nenhuma persistência do resultado OCR
    end

```


O modo REMOTE não realiza fallback silencioso: toda decisão registra a engine utilizada, a versão da política e o motivo do roteamento. O fallback para o OCR local somente ocorre quando autorizado pela política e após a confirmação do estado terminal da operação remota. Em caso de falha definitiva, a ACL propaga um `ParseError`; se o estado remoto permanecer incerto, a tarefa é suspensa ou encaminhada para reconciliação, sem executar OCR local em paralelo. O `ConsumerPlugin` persiste apenas um resultado validado, evitando duplicidade de documentos, sinais e indexação durante falhas, timeouts ou retries.


## Contrato remoto `/v1` — PoC aprovada, ainda não é contrato de produção

O contrato mínimo aprovado para a PoC está publicado em [`services/ocr-mock/openapi.json`](../../../services/ocr-mock/openapi.json) e implementado pelo serviço mock independente em `services/ocr-mock/`. O mock não executa OCR: devolve texto determinístico e um PDF sintético válido quando `produce_archive=true`. O contrato é versionado por `contract_version: "1"`; seu uso não comprova capacidades de engine de produção.

A ACL envia o documento em `multipart/form-data`, recebe `202` com `operation_id`, consulta o estado por JSON e busca o PDF pelo endpoint de artifact. A PoC aceita apenas `application/pdf`, `image/png` e `image/jpeg`, com limite padrão configurável de 10 MiB, `ocr_mode: "AUTO"` e idioma validado. `output_type` e demais opções OCR não suportadas pelo mock não são enviados nem declarados compatíveis. O mock mantém jobs/idempotência somente em memória.

### Request e headers

`POST /v1/ocr-jobs`:

- Parte `document`: o cliente ACL envia o stream do arquivo; o mock lê a requisição em memória sob o limite de 10 MiB e não persiste o input.
- Parte `options` JSON: `contract_version: "1"`, `mime_type`, `filename`, `produce_archive`, `ocr_mode: "AUTO"`, `language`, `correlation_id` e `task_id` técnico.
- Headers obrigatórios: `Idempotency-Key` derivada do task id, `X-Correlation-ID` e Bearer token de desenvolvimento recebido exclusivamente por variável de ambiente. Este mecanismo é limitado ao ambiente local isolado; autenticação de produção permanece aberta.
- Não enviar objeto Django, usuário, permission grants, `Path`, payload Celery ou override amplo. `task_id` é apenas correlação técnica, não autenticação.
- Limite PoC: 10 MiB por documento, configurável. MIME suportado: PDF, PNG e JPEG; modo: `AUTO`. Limites de produção para páginas, concorrência, duração, MIME e opções continuam **ABERTOS para aprovação** antes de teste de carga. Exceder limite não pode ser truncamento silencioso.

**Resposta de aceite:** `202 application/json` `{contract_version: "1", operation_id, status: "accepted", request_id, expires_at}`. A resposta `202` confirma que o mock assumiu o job em memória; o input não é persistido.

### Contratos candidatos de SHADOW e cancelamento emergencial

`POST /v1/shadow-comparisons` recebe `multipart/form-data` com `document` original (stream), `reference.text` (texto local) e `reference.archive` opcional (PDF local produzido nesta execução), mais `options` contendo MIME, `produce_archive`, `task_id` técnico, `policy_version`, correlation ID, tamanho e SHA-256 de cada parte. A chamada usa `Idempotency-Key: <task_id>:<policy_version>:shadow` e autenticação workload no canal protegido. Responde `202` com `comparison_id`, `expires_at` e status; a operação executa OCR remoto e compara de forma assíncrona. Chave repetida com hashes iguais retorna a mesma comparação; hashes diferentes são conflito e rejeição. A resposta nunca é consumida como resultado do documento.

`DELETE /v1/ocr-jobs/{operation_id}` é a operação candidata de cancelamento idempotente para REMOTE emergencial. A resposta distingue cancelamento confirmado/terminal de cancelamento solicitado ainda em curso; ACL consulta `GET` até estado terminal. Cancelamento não confirmado/não suportado ou operação ainda `running` bloqueia fallback paralelo. Se o status for `completed`, nenhum job está mais ativo; antes da persistência, um override compare-and-set pode descartar o resultado ainda não consumido e selecionar LOCAL. Estado incerto exige reconciliação conforme a seção de rollback acima. Esse endpoint não existe no As-Is e sua semântica, autenticação, timeout e retenção de estado estão **ABERTOS para aprovação**.

Os limites de bytes para `reference.text`/`reference.archive`, permissões de retenção e TTL devem ser aprovados separadamente. O serviço não pode registrar esses conteúdos em log; compara texto normalizado e só compara PDF quando ambas as saídas existem. Artefatos e referência recebem hash, expiração verificável e exclusão idempotente; a ACL limpa seu scratch em `finally`, e um janitor no serviço remove órfãos após TTL mesmo quando a task perde conexão.


`GET /v1/ocr-jobs/{operation_id}` responde `200 application/json` com um dos seguintes estados:

- `accepted`: operação recebida e aceita pelo serviço.
- `queued`: operação aguardando processamento.
- `running`: processamento OCR em execução.
- `cancel_requested`: cancelamento solicitado, mas ainda não confirmado.
- `completed`: processamento concluído com sucesso.
- `failed`: processamento encerrado com falha.
- `cancelled`: cancelamento confirmado e operação encerrada.

**Estados terminais:** `completed`, `failed` e `cancelled`. Os demais são não terminais.

Quando o estado é `completed`, a resposta inclui `text`, `date?`, `page_count?`, `engine`, `engine_version`, `warnings[]` e `artifacts[]` com `{id, media_type, size_bytes, sha256, expires_at}`.

O texto corresponde ao resultado textual completo, sem sidecar legado no contrato remoto. O PDF pesquisável é recuperado por `GET /v1/ocr-jobs/{operation_id}/artifacts/{id}`, utilizando `application/pdf` em streaming, com `Content-Length`, `Digest: sha-256=...` e expiração. A ACL valida tamanho e checksum antes de materializar o arquivo temporário local.

**Cancelamento:** `DELETE /v1/ocr-jobs/{operation_id}` solicita o cancelamento de maneira idempotente. A resposta pode indicar `cancel_requested` com HTTP `202`, sem garantir interrupção imediata, ou informar um estado terminal já confirmado.

A ACL deve consultar `GET /v1/ocr-jobs/{operation_id}` até confirmar o estado terminal antes de permitir fallback local de uma operação remota já iniciada. Se o estado não puder ser confirmado, a tarefa deve permanecer suspensa para reconciliação, sem executar OCR local em paralelo. Respostas remotas tardias não podem substituir resultados já selecionados ou persistidos.

Todos esses endpoints e estados pertencem à arquitetura proposta (To-Be) e ainda dependem de implementação e validação.


### Códigos e erros candidatos

| HTTP | Significado | Ação ACL |
|---|---|---|
| 202 | job aceito/idempotente | guardar operation id e iniciar polling |
| 200 | poll/status ou artifact | validar status, tamanho e digest |
| 400 | JSON/options inválidas | não retry; `ParseError` classificado |
| 401/403 | workload/escopo recusado | alerta de configuração/segurança; sem fallback automático, salvo override operacional explícito |
| 404/410 | operation/artifact inexistente ou expirado | erro de protocolo; não usar resposta parcial |
| 413 | arquivo/limite acima do permitido | route para legado se policy permitir e tamanho local for válido; reason `SIZE_LIMIT` |
| 415 | MIME não suportado | legado; reason `MIME_UNSUPPORTED` |
| 422 | arquivo/modo/opção semanticamente não suportado, criptografado ou inválido | legado só conforme capability e policy; códigos específicos |
| 429 | limite concorrência/rate | respeitar `Retry-After`, retry finito e idempotente |
| 500/503 | falha transitória de serviço/engine | retry finito com mesmo idempotency key; depois fallback somente se habilitado |
| 504 | deadline de operação excedido | não esperar indefinidamente; fallback conforme policy ou `ParseError` |

Erro JSON candidato: `{code, message, retryable, request_id, correlation_id}` sem conteúdo, path ou segredo. Códigos: `UNSUPPORTED_MEDIA`, `INVALID_OPTIONS`, `INPUT_ENCRYPTED`, `INPUT_INVALID`, `OCR_NO_TEXT`, `RESOURCE_LIMIT`, `DEADLINE_EXCEEDED`, `ENGINE_UNAVAILABLE`, `INTERNAL`. Taxa de polling/backoff, timeout total, timeout conexão, tentativas, idempotency retention e TTL: **ABERTO** até medição/aprovação. Idempotency key repetida deve mapear ao mesmo job/result dentro da janela aprovada; request com mesma chave e hash de bytes distinto deve ser recusada.

## Transporte: comparação e escolha proposta

| Opção | Trade-offs | Decisão proposta |
|---|---|---|
| **Multipart streaming (candidato escolhido)** | autocontido e sem shared storage; exige stream sem buffering integral, banda/cópia, limite explícito e retenção scratch | usar para POST inicial em ambiente de teste e primeira versão, condicionado a limite/throughput aprovados |
| **Referência segura a storage** | menos cópia para arquivo grande; adiciona IAM por objeto, URL expirada, egress/SSRF, retenção e lifecycle | não usar inicialmente; reabrir se medições justificarem, sempre com referência opaca, somente leitura, escopo/TTL curto e identidade workload |
| **PDF na resposta JSON ou multipart** | binário em JSON aumenta tamanho; multipart de resposta complica streaming/parser | rejeitada para a proposta; `202 + JSON + GET artifact` permite resposta pequena e fluxo binário separado |

Todo arquivo remoto fica em scratch isolado, criptografado conforme política da plataforma e com TTL aprovado. Não aceitar filesystem path nem URL arbitrária indicada por usuário. `expires_at`, sha256 e `size_bytes` são obrigatórios para artifact. Não logar documento/texto.

## Segurança, ownership, observabilidade

- mTLS/workload identity e autorização do escopo OCR entre ACL e serviço; API Paperless continua a validar usuário antes de criar task. Não presumir JWT de usuário.
- Segredo Azure existente não é credencial para serviço novo. Segredos de OCR residem no serviço/secret store; validar egress/redirect e nunca registrar credentials ou conteúdo.
- Serviço não acessa tabelas Paperless, Redis/Celery ou media volume; retorna dados/artefatos e o worker local decide persistência.
- Propagar task id/correlation id, `policy_version`, route/reason, contract version e engine. Métricas: erro por tipo/MIME/mode, bytes, latência/polling, p95/p99 e timeout. Conteúdo OCR não vai a log/metric label.
- Persistência pós-OCR tem duas fases não atômicas: handlers podem gravar Tantivy/publicar LLM antes de cópia FS; rollback DB não reverte isso. Implementação futura precisa planejar compensação (limpar arquivos gravados, reindex/remove por ID, identificar/enxugar tasks pendentes) e reconciliação idempotente. Falha após qualquer fronteira deve ser testada antes do canary; não prometer exactly-once.

### Sequência observada e tratamento de falha a especificar

| Ordem As-Is | Efeito confirmado | O que rollback DB cobre | Ação/validação exigida antes de canary |
|---|---|---|---|
| 1. `transaction.atomic`; criar/salvar documento ou versão | gravação ORM inicial | rollback da conexão Django | confirmar que não sobra registro incompleto; testar falha imediatamente após save |
| 2. `document_consumption_finished.send()` antes da cópia final | receivers síncronos aplicam metadados/workflows; Tantivy atualiza; LLM pode publicar task | efeitos DB dos receivers na mesma conexão podem voltar; índice/broker/efeito externo não é revertido pelo DB | registrar outbox/reconciliação ou compensação necessária; testar cada receiver relevante e remoção/reindex por ID |
| 3. copiar original; copiar thumbnail quando aplicável | arquivos persistentes | nada sobre filesystem | remover órfão/reconciliar idempotentemente em falha e retry |
| 4. copiar archive e calcular checksum | arquivo persistente e digest | nada sobre filesystem | validar arquivo/checksum e limpar archive parcial/órfão |
| 5. salvar paths/checksum; `document_updated.send()` quando aplicável | save final e outros receivers/workflows/status/LLM | dados ORM retornam ao estado transacional anterior; efeito externo pode persistir | testar status/sinais duplicados e reconstruir índice/efeitos conforme política aprovada |
| 6. remover staging e encerrar bloco | limpa input de trabalho no sucesso | falha antes da limpeza pode deixar scratch | cleanup seguro em retry/falha e rotina para órfãos |

O código estabelece a ordem acima (`consumer.py:604-820`, `apps.py:10-34`, `handlers.py:800-808,1425-1436`), mas não prova mecanismo de compensação geral. As ações na última coluna são requisitos To-Be, não capacidades presentes. A política final deve atribuir responsável, gatilhos e idempotência a cada ação; nenhuma estratégia de compensação está aprovada nesta etapa.

## Matriz de elegibilidade e engines

Matriz testável completa por MIME, documento (nativo/scan/misto), modo, `produce_archive`, PDF/A, limites e engine está em [02-spec.md](02-spec.md). Para as primeiras fases, assumir serviço novo **sem suporte comprovado**; somente corpus/capability tests aprovados podem habilitar célula. Local permanece disponível para todas as combinações cobertas pelo parser legado. Células OCR novo incompatíveis usam legacy e registram reason code.

## Alertas técnicos

1. Não transformar `score()` em roteador de cohort: API atual não recebe task id/flag/policy. Resolver precisa receber task id e `allow_remote` fora do score; preservar ranking legado quando feature off.
2. `allow_remote=False` deve bloquear ACL e Azure. Com a feature off, a precedência Azure (20) sobre Tesseract (10) permanece sem alterações. Inicialmente excluir tasks onde Azure é winner; substituí-lo é decisão separada.
3. Worker faz discovery lazy no primeiro lookup (`celery.py:41-54`, `registry.py:71-99`); não depender de plugin terceiro até confirmar imagem/worker.
4. Parser Azure atual suporta uma lista MIME diferente de Tesseract (sem HEIC) e usa `prebuilt-read`; não prova capability, modo, timeout ou comportamento do futuro OCR (`remote.py:42-50,435-509`).
5. Compose usa `ghcr.io/paperless-ngx/paperless-ngx:latest`; o daemon não estava acessível nesta rodada. Código no checkout pode não corresponder ao worker real.

Ver ADR e pendências em [adr-001-acl.md](adr-001-acl.md); plano incremental em [05-migration-plan.md](05-migration-plan.md).
