# Planejamento e Arquitetura

## Problema e objetivo

A extração OCR do Paperless é uma fronteira de substituição incremental. A migração deve preservar o parser legado e o fluxo de ingestão enquanto introduz um serviço desacoplado por uma Anti-Corruption Layer (ACL).

## Fontes canônicas

- [SDD principal](../00-sdd.md)
- [Baseline e engenharia reversa](../specs/ocr-extraction/00-baseline.md)
- [Pesquisa do legado](../specs/ocr-extraction/01-research.md)
- [Integrações e dependências](../specs/ocr-extraction/02-integrations.md)
- [Requisitos e critérios](../specs/ocr-extraction/02-spec.md)
- [Fronteiras arquiteturais](../specs/ocr-extraction/03-boundaries.md)
- [Design, diagramas e contratos](../specs/ocr-extraction/04-design.md)
- [ADR-001 — ACL](../specs/ocr-extraction/adr-001-acl.md)
- [Plano de migração](../specs/ocr-extraction/05-migration-plan.md)
- [Tarefas e rastreabilidade](../specs/ocr-extraction/05-tasks.md) · [matriz](../specs/ocr-extraction/06-traceability.md)

## Decisões e fronteiras

A implementação e a justificativa do único adaptador remanescente no Paperless estão em [reorganização dos repositórios](../architecture/reorganizacao-repositorios.md).

O Strangler Fig mantém Tesseract/OCRmyPDF como rota padrão. A ACL traduz o `ParserProtocol` para o contrato versionado HTTP e evita que tipos, exceções ou estados internos do Paperless atravessem a fronteira do serviço. A chamada remota só pode substituir o Tesseract quando a flag está habilitada e `allow_remote` permite; os demais parsers, inclusive Azure, mantêm a precedência. Falha remota é erro classificado, sem fallback silencioso.

O adaptador mínimo no `ConsumerPlugin` aplica a substituição após a seleção normal e somente quando o vencedor é Tesseract. Esta escolha evita um segundo mecanismo concorrente baseado em score.

## Diagramas

Os diagramas C4, sequência LOCAL/REMOTE/SHADOW e fluxos de persistência são mantidos em [04-design.md](../specs/ocr-extraction/04-design.md). A ACL é componente in-process do worker Paperless.

Esta página é fonte canônica preparada para publicação na GitLab Wiki; consulte o README do repositório para o índice completo.
