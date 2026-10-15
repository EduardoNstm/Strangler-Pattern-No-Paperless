# 05 — TASKS: backlog rastreável

## Investigação e documentação desta etapa

| TASK-ID | Objetivo | Arquivos prováveis | Pré-requisito | Requisito | Validação / condição de pronto |
|---|---|---|---|---|---|
| DOC-001 | registrar identidade e limites do ambiente | `00-baseline.md` | acesso ao checkout | NFR-006, gates | branch/commit/status e Docker indisponível descritos sem segredos; pronto |
| DOC-002 | mapear chamadas ingestion→OCR→persistência→busca | `01-research.md`, `02-integrations.md` | checkout | FR-001–008 | cada chamada tem caller, receiver e evidência; lacunas são explícitas; pronto |
| DOC-003 | especificar requisitos, matriz e contrato legado | `02-spec.md`, `02-integrations.md` | DOC-002 | FR/NFR | critérios de aceitação, riscos e limites de capacidade desconhecida; pronto |
| DOC-004 | avaliar fronteiras/posicionamento ACL | `03-boundaries.md`, `04-design.md`, ADR | DOC-002/003 | NFR-004–008 | A/B comparadas; ACL obrigatória, routing e ownership registrados; pronto |
| DOC-005 | produzir fases, gates, riscos e rastreabilidade | `05-migration-plan.md`, `06-traceability.md` | DOC-003/004 | todos | fase tem entrada/saída, validação, métrica e rollback; itens não comprovados listados; pronto |

## Implementação e rollout

| TASK-ID | Objetivo | Arquivos prováveis | Pré-requisito | Requisito associado | Forma de validar | Condição de pronto |
|---|---|---|---|---|---|---|
| OCR-001 | reproduzir baseline da ingestão e estabelecer corpus de avaliação | documentação/runbook, fixtures e pipeline de teste | DOC-001; runtime identificado e corpus autorizado | FR-001–008, NFR-007/008 | reproduzir upload→task/status→texto→busca; registrar imagem/digest, fixture/hash, comandos e resultados sanitizados; medir sem dados de produção | baseline aprovado, casos/imagem definidos e rastreáveis |
| OCR-002 | fechar contrato e ADR/segurança/limites | `02-spec.md`, `04-design.md`, contrato OpenAPI futuro | DOC-003/004 e validação humana | NFR-001–008 | revisão de schema, threat model, timeout, idempotência, elegibilidade e ownership | aprovações documentadas e contrato versionado |
| OCR-003 | implementar ACL compatível e roteamento PoC opt-in, mantendo parser legado padrão | `packages/paperless-ocr-acl/` e adaptador mínimo em `src/documents/consumer.py` no repositório Paperless | contrato PoC v1 aprovado; testes isolados | FR-001–008, NFR-001–003, NFR-006/008 | testes de protocolo, sucesso/erro/timeout, limite, `allow_remote` e precedência Azure | flag default OFF; falha REMOTE tipada sem fallback automático |
| OCR-004 | implementar mock HTTP independente do OCR real | `services/ocr-mock/`, OpenAPI e `docker/compose/docker-compose.mock.yml` | contrato PoC v1 aprovado | FR-001–005, NFR-001–006 | testes HTTP de contrato, auth, idempotência, artifact e isolamento | sem DB/broker/volume Paperless; credencial apenas por ambiente |
| OCR-005 | adicionar shadow e comparador de qualidade sem persistência | adapter, métricas e harness | OCR-003/004; privacidade aprovada | NFR-006/007 | prova de nenhuma gravação duplicada; comparação por corpus | resultado secundário descartado e alertas acionáveis |
| OCR-006 | habilitar canary/reversão operacional | config de roteamento, estado de override/cancelamento, dashboard, runbook | OCR-005; gates e plantão aprovados; matriz liberada e decisão Azure separada | FR-001–009, NFR-001–008 | falhas em DB/FS/index/broker; emergency stop de novas tasks; cancelamento e retry de REMOTE em andamento; prova de uma persistência e de cleanup shadow | compensação/reconciliação e cancelamento testados; critérios aprovados; fallback local comprovado |
| OCR-007 | expandir e eventualmente remover OCR local | configuração/dependências e docs de operação | OCR-006 e aprovação explícita | todos | manter gates pela janela aprovada e auditar tráfego | decisão humana registrada; legado só removido no escopo aprovado |

## Dependências

`DOC-001 → DOC-002 → DOC-003 → DOC-004 → DOC-005`. Futuro: `OCR-001 → OCR-002 → OCR-003 + OCR-004 → OCR-005 → OCR-006 → OCR-007`. `OCR-003` e `OCR-004` podem evoluir em paralelo apenas após contrato aprovado; rollout espera os dois gates.

### Estado da PoC

OCR-003 e OCR-004 foram reorganizadas nos repositórios `paperless` e `ocr`. Em 2026-10-15, a suíte integrada executou 13 casos pytest (7 ACL, 5 OCR Mock, 1 E2E): 13 passaram em 8,59s. O E2E confirmou upload/busca por HTTP, task Celery, evento ACL correlacionado, conteúdo e PDF persistidos no Compose isolado. Evidência sanitizada e IDs estão em [`docs/evidence/README.md`](../../evidence/README.md). OCR-005 (shadow), OCR-006 (canary/rollback distribuído) e OCR-007 permanecem fora do escopo desta PoC.
