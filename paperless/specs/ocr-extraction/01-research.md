# 01 — Pesquisa e engenharia reversa As-Is

## Resumo arquitetural

O Paperless-ngx recebe documentos por API/UI, pasta de consumo e e-mail. Os produtores criam um arquivo em storage temporário/visível ao worker e publicam uma task Celery contendo um `ConsumableDocument` com `Path`, mais overrides; o upload HTTP multipart em bytes termina na API e não vira campo de bytes no payload Celery. A task executa plugins sequenciais. `ConsumerPlugin` copia o documento, detecta MIME, consulta registry e invoca `ParserProtocol` localmente com path, MIME e `produce_archive`. OCR local usa OCRmyPDF/Tesseract; o parser remoto existente chama Azure por SDK dentro do monólito.

Depois do parse, o consumer entra em `transaction.atomic()`, salva registro e dispara síncrono `document_consumption_finished`; receivers incluem workflows, Tantivy e publicação de atualização LLM. O código então copia original, thumbnail e archive no filesystem, salva paths/checksum, emite sinal de versão quando aplicável e remove staging. A transação protege DB, mas não é transação distribuída sobre filesystem, Tantivy ou broker. API de documento, busca e status permanecem no monólito. Não há RPC para serviço OCR próprio no As-Is.

## Caminho de execução As-Is

```mermaid
sequenceDiagram
    autonumber
    actor C as Cliente/operador
    participant API as API Paperless
    participant Q as Celery + broker
    participant T as consume_file
    participant P as ConsumerPlugin
    participant R as ParserRegistry
    participant O as Parser local ou Azure
    participant DB as ORM / banco
    participant SIG as Sinais e workflows
    participant FS as Storage persistente
    participant IDX as Tantivy / LLM
    participant UI as Browser / UI compilada

    C->>API: I-01 upload multipart em bytes
    API->>API: grava staging em SCRATCH_DIR
    API->>Q: I-02 publica ConsumableDocument(Path) + overrides
    Note over C,Q: Pasta e e-mail também criam arquivo e publicam Path (I-03/I-04)
    Q->>T: I-05 executa argumentos da task
    T->>P: I-06 plugins ordenados, progresso e tempdir
    P->>P: cópia temporária e detecção MIME
    P->>R: I-07 lookup MIME, allow_remote e score
    R-->>P: parser elegível de maior score
    P->>O: I-08 ParserProtocol(Path, MIME, produce_archive)
    O-->>P: texto/data/archive/thumbnail/page count
    P->>DB: I-11 cria/salva registro em transaction.atomic
    P->>SIG: I-12 document_consumption_finished.send()
    SIG->>IDX: Tantivy atualiza índice; LLM pode publicar task
    Note over P,FS: I-12 ocorre antes das cópias finais de arquivos
    P->>FS: I-11 grava original, thumbnail, archive; salva paths/checksum
    P->>DB: I-13 save final e sinal de versão quando aplicável
    P->>FS: remove staging depois do sucesso no bloco
    alt falha depois de sinal ou cópia
        P->>DB: rollback transacional do DB
        Note over DB,IDX: FS, índice e mensagens externas podem sobreviver ao rollback
    end
    UI->>API: I-14 leitura / I-15 busca / I-16 status
    API-->>UI: dados sob permissões Paperless
```

## Índice do caminho por integração

O inventário tabular canônico, com gatilho, protocolo, entrada/saída, sincronismo, efeitos, erros/retries e evidência, é [02-integrations.md](02-integrations.md). Seus IDs As-Is são:

| Trecho | IDs | Fronteira |
|---|---|---|
| Cliente → API → Celery | I-01, I-02 | bytes multipart são gravados no staging; Celery recebe `ConsumableDocument(Path)` + overrides, não o corpo multipart como bytes |
| Pasta/e-mail → Celery | I-03, I-04 | produtores abrem/gravam arquivo e publicam referência `Path` |
| Execução | I-05, I-06 | task, plugin chain, progresso e cleanup |
| Seleção e parse | I-07–I-10 | registry, `ParserProtocol`, OCR local e Azure remoto |
| Persistência/efeitos | I-11–I-13 | ordem database/sinal/index/filesystem e garantias distintas |
| Leitura/UX | I-14–I-16 | APIs de documento, busca e task/status; fonte UI não localizada |

## Fronteiras principais

| Artefato | Módulo | Dependências | Tipo de limite | Impacto | Esforço | Justificativa | Observações de extração | Evidência |
|---|---|---|---|---|---|---|---|---|
| Entrada API/UI | `PostDocumentView` | DRF, auth/permissions, `SCRATCH_DIR`, Celery | HTTP de usuário + filesystem → fila | M | M | valida usuário e cria arquivo de staging | manter no monólito; UI não chama OCR diretamente | `src/documents/views.py:3467-3535` |
| Entrada pasta/e-mail | `document_consumer`, `paperless_mail` | filesystem, mail rules, Celery | trigger → arquivo e payload Python | M | M | vários produtores convergem na mesma task | não reimplementar ingestão no serviço OCR | `document_consumer.py:321-374`; `paperless_mail/mail.py:1050-1120,1140-1198` |
| Task/progresso | `documents.tasks.consume_file` | Celery, plugin chain, scratch | execução de task | A | A | governa ordem, status e erros | manter task como dona do processamento visível | `src/documents/tasks.py:185-282` |
| Orquestração de consumo | `ConsumerPlugin` | Django, filesystem, workflows, parser | módulo do domínio legado | A | A | junta preprocessamento, parser e persistência | ACL deve ser adaptador na borda parser ou exigir decisão explícita de fronteira | `src/documents/consumer.py:404-589,604-820` |
| Seleção de parser | `ParserRegistry` | MIME, score, entrypoints, `allow_remote` | registry em memória | A | M | maior score vence; externos são avaliados primeiro no empate | canary não é capacidade existente do `score()`; requer decisão de rota própria | `src/paperless/parsers/registry.py:71-99,332-407` |
| Contrato parser | `ParserProtocol` | `Path`, `ParserContext`, settings, getters | interface Python local | A | A | contrato usa FS compartilhado e configuração indireta | ACL deve traduzir contrato legado para DTO versionado | `src/paperless/parsers/__init__.py:78-114,116-285` |
| OCR local | `RasterisedDocumentParser` | OCRmyPDF, Tesseract, Ghostscript, qpdf, settings | biblioteca/subprocess local | A | A | modos, fallbacks, sidecar e PDF estão acoplados | preservar para rollback durante migração | `src/paperless/parsers/tesseract.py:265-382,497-663` |
| Azure remoto | `RemoteDocumentParser` | SDK, API key, endpoint, rede externa | HTTPS terceiro iniciado no monólito | M | M | engine específica, parser remoto selecionado por score | não presumir reutilização como contrato genérico | `src/paperless/parsers/remote.py:42-95,237-282,399-512` |
| Persistência/indexação | `ConsumerPlugin`, handlers, Tantivy | ORM/transaction, FS, signals, index | efeitos locais com garantias diferentes | A | A | DB, arquivos, índice e mensagens não formam transação distribuída | manter ownership no monólito; planejar compensação/reconciliação | `consumer.py:604-820`; `apps.py:24-34`; `handlers.py:800-808` |
| API e UX | `DocumentViewSet`, `UnifiedSearchViewSet`, `TasksViewSet` | permissions, ORM, Tantivy, serializer, WebSocket | REST/status do monólito | M | M | conteúdo, busca e status lidos pelo cliente | API confirmada; ligação ao componente UI não verificável sem fonte Angular | `src/documents/views.py:1010-1047,2510-2559,4460-4547`; `src/paperless/urls.py:74-83` |

## Registry e plugins nos workers

**Confirmado por código:** `get_parser_registry()` carrega built-ins e faz `discover()` lazy (`src/paperless/parsers/registry.py:71-99,216-265`). `on_worker_process_init` chama apenas `init_builtin_parsers()` (`src/paperless/celery.py:41-54`). Depois, `ConsumerPlugin.run` chama `get_parser_registry()` durante a task (`src/documents/consumer.py:465-472`), então o processo worker que consome a task dispara discovery nesse caminho. Isso não confirma quais pacotes estão instalados nem que plugin real foi carregado no worker da imagem ativa; ambiente Docker não foi inspecionado.

## Sinais, persistência e limites de atomicidade

Em `consumer.py:607-693`, sob `transaction.atomic()`, o código cria/salva o registro e chama `document_consumption_finished.send()` antes de copiar arquivos persistentes (`:695-759`). `DocumentsConfig.ready` liga receivers, nessa ordem, de tags/metadados, workflow adicionado, `add_to_index` e atualização LLM (`apps.py:24-31`). `add_to_index` chama `get_backend().add_or_update(document)` (`handlers.py:800-808`); o handler LLM pode publicar `update_document_in_llm_index` (`handlers.py:1425-1436`). Depois são gravados original/thumbnail/archive, checksum e paths, `document.save()` e, para versão, `document_updated.send()` (`consumer.py:697-771`). Staging é apagado perto do final (`:773-794`).

Portanto, rollback protege operações do banco que participam da conexão transacional, mas não apaga automaticamente arquivo já copiado, commit Tantivy, mensagem Celery ou efeitos externos de workflow. O código inspecionado não demonstra rotina compensatória geral para esses casos. Testes futuros precisam falhar deliberadamente após criação de registro, emissão de signal/index, cópia de cada artefato, save final e limpeza, e validar estado DB/FS/índice/task. A política de compensação e reconciliação continua a definir; não há promessa de atomicidade ponta-a-ponta.

## API, busca e UI

`DocumentViewSet` aplica auth/permissions e busca inclui `effective_content` (`src/documents/views.py:1010-1047`). `UnifiedSearchViewSet` usa backend de busca, interseção com queryset permitido e serializa resultados (`:2510-2559,2684-2739`). `TasksViewSet` filtra tasks por usuário (`:4460-4547`). `paperless/urls.py` registra routers de documentos e tasks (`:74-83`). `ProgressManager` envia task id, status e percentuais via camada Channels (`src/documents/plugins/helpers.py:119-150`); updates de documento também têm payload (`:163-181`).

O checkout contém bundles Angular compilados em `src/documents/static/frontend/`, mas `git ls-files src-ui/` não lista fonte editável. Por isso não atribuo um componente UI concreto nem afirmo, só pelo checkout, como a aba Conteúdo liga ao serializer ou como busca/status são chamados na UI. O que se confirma pelo código é o contrato API; o teste manual segue informado pelo operador, não reproduzido.

## Estado da evidência, lacunas e hipóteses

- **Confirmado por código:** I-01–I-15, sequência de ordem e handlers citados em `02-integrations.md`; entrada parser é `Path`, não bytes.
- **Confirmado por execução:** nenhum teste de aplicação ou OCR foi executado; sem acesso ao daemon não se inspecionou container/worker real.
- **Informado pelo operador:** PDF de imagem enviado, texto visto na aba Conteúdo e achado via busca; não há log/hash de fixture fornecido para reprodução.
- **Hipótese/proposta:** adapter ACL no worker é candidato de menor mudança, mas runtime/score/allow_remote e política de rotas precisam ser aprovados e testados.
- Celery publica referência de arquivo que requer caminho acessível ao processo worker; identidade do serializer e layout de volumes da implantação ativa precisam ser confirmados.
- Nenhuma chamada HTTP/mTLS para OCR próprio nem JWT de usuário para parser existe no fluxo observado. Isso não prova ausência em configuração não versionada/extensões.
- Não foram medidos dimensões de PDF, p95/p99, erro, equivalência, retry de OCR, timeout remoto, comportamento no container ativo, nem política de compensação.
- Compose versionado referencia tag mutável `latest`; Docker daemon inacessível impede comparação com o commit do checkout.
