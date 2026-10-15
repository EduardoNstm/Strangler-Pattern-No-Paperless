# 06 — Rastreabilidade e dúvidas remanescentes

## Mapa evidência → requisito → decisão → fase → teste

IDs I-xx referem-se exclusivamente ao inventário canônico de [02-integrations.md](02-integrations.md). Evidência de código não equivale a validação do runtime ativo; a coluna de validação lista trabalho futuro.

| Evidência | Requisito(s) | Decisão de design | Fase | Validação futura |
|---|---|---|---|---|
| I-01/I-02: upload multipart gravado em scratch; Celery recebe `ConsumableDocument(Path)` e overrides (`views.py:3467-3535`, `data_models.py:175-201`) | FR-001, FR-007 | separar bytes HTTP de referência Celery; manter ingestão e status no monólito | 1–2 | inspecionar payload sanitizado no worker e provar leitura de arquivo compartilhado; nenhum corpo multipart em bytes na task |
| I-03/I-04: scanner/mail produzem staging e Path (`document_consumer.py:321-374`, `mail.py:1050-1120,1140-1198`) | FR-001, FR-007 | todos os produtores mantêm task existente; contrato OCR novo é outra fronteira | 1–2 | validar cada produtor e cleanup com fixtures aprovadas |
| I-05/I-06: task executa plugins sequenciais, tem task id e cleanup (`tasks.py:185-282`) | FR-007, NFR-003/006/008 | ACL é chamada síncrona compatível; retry deve preservar snapshot e idempotency key | 1–3 | retry no mesmo task ID; status/progresso e limpeza em sucesso/erro |
| Proposta T-01/T-02: API shadow envia resultado local; cancelamento/override remoto não existe no As-Is | FR-009, NFR-003/008 | referência local é enviada pela ACL a operação isolada; emergency override é persistido separado do snapshot; cancelamento confirmado antes de fallback | 3–6 | verificar hashes/TTL/expurgo das duas cópias; retry com snapshot REMOTE reutiliza operação/override; cancelamento não cria task, workflow, signal ou index duplicado |
| I-07: registry faz elegibilidade MIME, `allow_remote`, score e desempate (`consumer.py:459-488`, `registry.py:332-407`) | FR-008, NFR-008 | separar registry de resolver LOCAL/SHADOW/REMOTE; Azure permanece winner sob regra legada até decisão explícita | 1–3 | tabela MIME×mode×archive×tipo×PDF/A×limites×engine no worker alvo; confirmar `allow_remote=False` bloqueia remoto |
| I-08/I-09: ParserProtocol Path/MIME/archive e parser Tesseract modes/getters (`parsers/__init__.py:78-114,116-285`, `tesseract.py:235-382,497-663`) | FR-002–005, NFR-001/007 | adapter ACL implementa contrato legado; Tesseract continua parser independente e rota local de rollback | 1–4 | contract tests por modo e corpus PDF nativo/scan/misto, formatos, sidecar, archive e erros |
| I-10: Azure é parser remoto específico, MIME/score próprios (`remote.py:42-95,138-172,435-512`) | FR-008, NFR-004/005 | não generalizar Azure; preservar precedência e exigir aprovação para substituí-lo | 1, 3, 5 | teste de precedência, credencial/config, timeout e redirects no ambiente autorizado |
| I-11/I-12/I-13: atomic DB cria registro → signal síncrono → Tantivy/LLM/workflows → cópias FS → save/checksum → atualização de versão e cleanup (`consumer.py:604-820`, `apps.py:10-34`, `handlers.py:800-808,1425-1436`) | FR-006/007, NFR-002/003/007 | não prometer transação DB+FS+index+broker; consumer mantém persistência e plano exige compensação/reconciliação idempotente | 1–2, 5 | injetar falha após cada fronteira; examinar DB, original, thumbnail, archive, Tantivy, tasks externas e staging; validar compensação/runbook |
| I-14/I-15: APIs de documento/conteúdo e busca autorizada (`views.py:1010-1047,2510-2559,2684-2739`; `urls.py:74-83`) | FR-005/007, NFR-004/007 | leitura, auth e busca continuam Paperless | 1, 5 | validar API de conteúdo, busca e permission filtering após ingestão |
| I-16: bundles frontend existem, source Angular não está no checkout; task/WebSocket APIs existem | FR-007, NFR-004 | documentar contrato de API; não inferir ligação a componente visual específico | 1 | obter fonte editável ou trace de rede autorizado antes de afirmar a ligação UI; reproduzir percurso e registrar como evidência de operador |
| `celery.py:41-54`, `registry.py:71-99,216-265`: init built-ins e discovery lazy; Docker daemon não acessível | FR-008, NFR-006 | nenhuma afirmação sobre plugins/imagem efetivamente ativos | 1 | gate operador registra imagem/digest, checkout, parsers carregados e modo do worker |
| Compose versionado aponta `latest`; inspeção do daemon negada (`docker-compose.postgres.yml:27-64`) | NFR-001/007; baseline | bloquear canary até baseline runtime reproduzível | 1 | seguir procedimento pendente em [00-baseline.md](00-baseline.md); registrar comando, hash, resultado sem segredos |

## Dúvidas e aprovações pendentes

1. **Runtime/baseline:** qual digest, versão/build e código rodam no worker ativo; qual procedimento autorizado prova upload→task/status→conteúdo→busca? A fonte UI Angular necessária para rastrear componente está disponível?
2. **Rota/flag:** quem mantém configuração server-side, coortes e snapshot `route/policy_version/reason_code/engine`; em que registro/campo persiste? O task ID deve ser a chave estável de retry, como proposto?
3. **Azure:** rollout inicial exclui tasks cujo winner legado é Azure. Há intenção aprovada de migrar/substituir essa integração, ou ela permanece intacta?
4. **Matriz:** quais tipos de documento/corpus são representativos e autorizados? Quais engines comprovam MIME, `OCR_MODE`, `produce_archive`, documento nativo/scan/misto, PDF/A, idiomas, tamanhos/páginas e arquivos criptografados/assinados?
5. **Wire contract:** aprovar multipart streaming ou referência segura; schema/OpenAPI; autenticação workload/mTLS; limites; timeouts; polling/backoff; códigos; retries; janela idempotente; checksum; retenção e TTL.
6. **Falhas distribuídas:** quais compensações exatas limpam arquivos órfãos, corrigem Tantivy, tratam mensagens/LLM/workflows e mantêm status coerente após cada falha? Qual rotina de reconciliação e responsável operacional?
7. **SHADOW:** aprovar transferência do texto/archive local ao comparador, transporte/identidade, limites, métricas minimizadas, TTL, criptografia/expurgo e comportamento de falha do endpoint de comparação.
8. **Rollback emergencial:** aprovar estado durável de override/checkpoint, endpoint e garantia de cancelamento remoto, prazo antes de suspender/reconciliar, e responsável por tasks não terminais. Aprovar critérios de canary/expansão e condição para eventual retirada local.

## Revisão de consistência documental

- `02-integrations.md` é a fonte única de I-xx; `01-research.md` usa esses IDs e não cria inventário paralelo.
- As quatro fronteiras bytes HTTP, Path Celery, Path→ParserProtocol e ACL→serviço são distintas.
- Registry (`supported_mime_types`, `allow_remote`, `score`) não é o resolver de rota; a flag não contorna `allow_remote=False`.
- As sequências LOCAL, SHADOW e REMOTE, Azure, snapshot/retry e reason codes estão em [04-design.md](04-design.md).
- A ordem de signals e persistência explicita que DB rollback não reverte filesystem, Tantivy ou broker; compensação continua como requisito aberto a implementar/testar.
- A matriz conserva legacy nas células sem capacidade comprovada; o plano exige corpus e baseline antes de canary.
- SHADOW envia ao comparador uma referência da saída OCR local; ela não reentra no consumer e recebe retenção/limpeza explícitas local e remota.
- `remote_admission=OFF` bloqueia a nova rota OCR REMOTE para tasks novas e retorna ao winner legado, incluindo Azure se elegível; retries mantêm snapshot auditável e consultam override/operação existente. Bloqueio de Azure é separado e não ignora `allow_remote`.
- O OCR local permanece disponível durante migração; aposentadoria depende de aprovação humana.
- O gate de imagem/runtime e reprodução é procedimento futuro, não execução alegada nesta rodada.
