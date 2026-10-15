# Extração incremental do OCR — documentação SDD

**Status:** análise e proposta para revisão humana; nenhuma alteração funcional foi feita.

**Baseline:** branch `develop`, commit `ea4ab2eba08a141ae1cdeeaa7d89ad393604b76f`; ver [00-baseline](00-baseline.md).

## Índice

- [Baseline e identidade](00-baseline.md)
- [Pesquisa As-Is](01-research.md)
- [Integrações e contratos](02-integrations.md)
- [Requisitos funcionais e não funcionais](02-spec.md)
- [Fronteiras e acoplamentos](03-boundaries.md)
- [Design To-Be](04-design.md) e [ADR-001](adr-001-acl.md)
- [Plano Strangler Fig](05-migration-plan.md)
- [Backlog](05-tasks.md)
- [Rastreabilidade](06-traceability.md)

## Convenções e fontes de verdade

`01-research.md`, `02-integrations.md`, `03-boundaries.md`, `04-design.md` e `05-migration-plan.md` são os entregáveis principais da estrutura do §10 de `sdd.md`. `02-spec.md` consolida requisitos e matriz de elegibilidade; `06-traceability.md` liga evidência, requisito, decisão, fase e validação; `adr-001-acl.md` registra a decisão arquitetural obrigatória e sua posição proposta. Cada assunto tem uma fonte canônica; os demais documentos apontam para ela.

As citações usam caminho e linhas do checkout acima. O estado de execução Docker não pôde ser confirmado por falta de acesso ao socket. Nenhum teste foi executado nesta etapa; os testes listados são apenas candidatos existentes ou validações futuras.

## Decisões propostas para aprovação

1. Manter a ACL obrigatória como adaptador Python dentro do monólito, implementando a interface de parser, e deixar o serviço OCR independentemente implantável.
2. Fazer o monólito permanecer dono de identidade do usuário, autorização, ingestão, workflows, ORM, persistência de originais/arquivados, miniaturas e indexação.
3. Aprovar o contrato HTTP interno versionado, representação do arquivo, limites, timeouts, retry, idempotência, retenção/TTL e identidade de workload.
4. Aprovar a matriz de elegibilidade, origem/precedência da flag e rota, política de Azure, compensação/reconciliação e thresholds de shadow/canary.
5. Concluir o gate operador de imagem/runtime e reprodução upload→task→conteúdo→busca descrito em `00-baseline.md`.

Estas decisões não autorizam implementação. O gate permanece fechado até aprovação explícita.
