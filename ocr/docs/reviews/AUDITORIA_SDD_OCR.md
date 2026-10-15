# Auditoria técnica — SDD de extração de OCR do Paperless-ngx

**Escopo:** revisão documental dos 13 Markdown recebidos em 14/10/2026. **Não** foram recebidos os arquivos do código-fonte correspondentes às linhas citadas; logo, as referências de código são evidências **declaradas pela Luna**, não verificadas independentemente nesta auditoria. Alguns trechos de `registry.py` e `remote.py` foram confrontados com saídas de terminal compartilhadas previamente. Testes e Docker não foram executados nesta auditoria.

## Veredito

- **Mapeamento As-Is:** boa base documental; precisa corrigir a descrição do payload de Celery e aprofundar a cadeia real de sinais/indexação e a interface UI.
- **Fronteira e decisão arquitetural:** a ACL obrigatória como adaptador Python implementando `ParserProtocol` é uma hipótese técnica bem motivada, ainda sujeita à validação no runtime/worker real.
- **Plano Strangler Fig:** estrutura adequada de gates e rollback; não há métricas inventadas; falta tornar roteamento, shadow e condições de elegibilidade executáveis e internamente consistentes.
- **Liberação para implementação:** **não recomendada nesta revisão**. Corrigir os pontos P0 e obter aprovação das decisões abertas; não equivale a invalidar o material.

## Correções prioritárias

| ID | Prioridade | Local | Problema concreto | Ajuste solicitado / critério de aceite |
|---|---|---|---|---|
| P0-01 | Crítica | `02-spec.md`, FR-001, linha 7; `01-research.md`, I-01, linha 49 | FR-001 diz que parser Python recebe **bytes**, embora `ParserProtocol.parse` aceite `Path`. I-01 mistura bytes do POST multipart com payload da task Celery; `02-integrations.md`, linha 7, corretamente identifica `ConsumableDocument` e caminho. | Dividir fronteiras explicitamente: cliente→API (bytes multipart), API→Celery (`ConsumableDocument` com referência ao arquivo e overrides), Consumer→parser (`Path` + MIME + `produce_archive`), ACL→microserviço (bytes stream ou referência segura, ainda a decidir). Sem afirmar que bytes são enfileirados como payload da task. |
| P0-02 | Crítica | `02-spec.md`, FR-006, linha 12; `01-research.md`, linhas 38–40; `04-design.md` | O requisito promete ausência de persistência parcial, mas DB e filesystem não oferecem atomicidade distribuída. O diagrama atual representa a ordem de DB, FS e sinais como linear sem demonstrar transações/callbacks reais. | Caracterizar a ordem exata dos efeitos no código e especificar limpeza/compensação/reconciliação, idempotência de gravação e política de reprocessamento. Escrever testes de falha em cada fronteira DB/arquivo/índice. Não prometer atomicidade que a infraestrutura não garante. |
| P0-03 | Crítica | `04-design.md`, linhas 26–68 | O desenho mostra `Worker → OCR local` durante fallback enquanto a ACL é definida como roteadora. A sequência de shadow chama o OCR remoto primeiro e só depois menciona processamento primário local, não estabelecendo primário/segundário de forma inequívoca. | Atualizar diagramas To-Be: **LOCAL:** ACL→parser local; **SHADOW:** local é primário e único resultado persistido, OCR remoto é secundário somente para comparação; **REMOTE:** serviço é primário, fallback local somente pela política explícita. Especificar se shadow é síncrono ou assíncrono, sua latência, tratamento de falhas e descarte seguro. |
| P0-04 | Crítica | `04-design.md`, linhas 98–100 e 110–115; `03-boundaries.md`, linhas 11 e 23; `06-traceability.md`, linhas 21–23 | Seleção por `score()` e `allow_remote` não equivale a roteamento por documento. O registry não recebe `task_id`, percentual de canary ou todas as opções OCR, e `allow_remote=False` descarta parsers marcados como remotos. | Especificar **dois níveis** separados: seleção/eligibilidade do parser no registry e decisão de rota no adapter/ACL. Confirmar comportamento de `allow_remote` configurado no ConsumerPlugin e coexistência com parser Azure; definir origem da feature flag, identificador estável para retries, precedência e reason code. Criar testes de matriz MIME × flag × allow_remote × Azure × score. Não burlar a semântica de `uses_remote_service`. |
| P1-05 | Alta | `04-design.md`, linhas 71–86; `03-design.md`, linha 22 | O sucesso do contrato HTTP declara `200` com JSON e PDF binário/stream ou referência, mas não escolhe uma representação efetiva. Tempo longo de OCR e tamanho de PDF tornam isso uma decisão importante. | Escolher e documentar formato de requisição e resposta (ex.: JSON + endpoint de artefato temporário, ou multipart response), códigos HTTP, cabeçalhos, limites, streaming, checksum, expiração, retry/idempotência e contrato OpenAPI futuro. Manter opções não decididas como `ABERTO`, não como contrato aprovado. |
| P1-06 | Alta | `01-research.md`, linhas 49, 57–59; `02-integrations.md`, linhas 14–16 | Inventário de chamadas está em dois arquivos com granularidades distintas. Sinais, workflows e indexação aparecem agrupados e a interface frontend real não possui localização específica. | Definir um inventário canônico de IDs `I-xx` em `02-integrations.md`; referenciar os IDs no Research. Expandir receptores/handlers concretos, função/arquivo/linha, gatilho, sincronismo, efeitos, ordenação e eventual índice. Investigar arquivos do frontend e o caminho real até busca/status, marcando não verificado onde necessário. |
| P1-07 | Alta | `02-spec.md`, FR-002–005 e FR-007; `05-migration-plan.md`, fases 3–5 | O plano exige paridade de todos os modos/OCR sem definir escopo inicial ou matriz de elegibilidade de documentos/engines. | Criar tabela MIME × `OCR_MODE` × `produce_archive` × documento (nativo/scan/misto) × PDF/A × limites × engine suportada. Rotear incompatíveis para legado, não marcá-los como sucesso remoto. Definir corpus e baseline antes do canary. |
| P1-08 | Alta | `00-baseline.md`, linhas 26–43; `05-migration-plan.md`, fase 1 | A Luna corretamente registrou sem acesso ao Docker; portanto não há prova da versão em execução, nem testes reproduzidos. | Pedir ao operador para executar verificação de digest/revisão de imagem, testes apropriados e caso scan→texto→busca no ambiente autorizado, sem registrar segredos. Registrar resultados e hashes de fixture. Não confundir evidências de operador com execução da Luna. |
| P2-09 | Média | `03-design.md` e `04-design.md`; `04-migration-plan.md` e `05-migration-plan.md` | Os pares são intencionalmente complementares por dois índices SDD, mas causam duplicação e maior custo de manutenção. | Manter `04-design.md` e `05-migration-plan.md` como fontes canônicas; incorporar acréscimos úteis dos complementares e remover/arquivar os redundantes mediante atualização do `README.md` e dos links. `02-spec.md`, `05-tasks.md` e ADR continuam sendo documentos distintos úteis. |
| P2-10 | Média | `04-design.md`, linhas 26–42 | Há um `flowchart LR` de componentes, mas ele não é um diagrama C4 explícito de contêineres solicitado no roteiro original. | Se mantida a exigência, criar um C4 de contêineres com limites de implantação e responsabilidades distintas: web/API Paperless, worker, broker, DB, armazenamento, ACL in-process e serviço OCR. Rotular como **To-Be**. |
| P2-11 | Média | `adr-001-acl.md`, linha 18 | “Parser legado vira consumidor de DTO versionado” pode sugerir alteração do parser Tesseract. | Reformular: **o novo adaptador ACL implementa o contrato legado e é cliente do contrato remoto**; o Tesseract original permanece disponível sem depender do DTO. |

## Pontos positivos confirmados na documentação

1. O `README.md` aponta para todos os documentos canônicos e complementares, e os links relativos locais foram verificados nesta auditoria: **nenhum alvo faltante**.
2. O baseline diferencia alegações de código, observação manual e itens não executados.
3. O inventário reconhece explicitamente o parser Azure existente, sem presumir que ele seja o futuro microserviço.
4. A proposta mantém autenticação de usuário, ORM, storage persistente, workflows e busca sob ownership do monólito.
5. O ADR registra a ACL como decisão obrigatória, mas a localização específica como proposta a aprovar.
6. O plano evita fabricar métricas e exige aprovação humana antes de retirar o OCR local.

## Gate mínimo para aprovar o Design (antes de qualquer código)

- [ ] FR-001 e inventário Celery corrigidos com quatro fronteiras distintas de payload.
- [ ] Ordem de persistência/sinais/indexação demonstrada por código, com política de compensação.
- [ ] Diagramas LOCAL, SHADOW e REMOTE sem ambiguidades.
- [ ] Estratégia de seleção registry/`allow_remote`/Azure/flag/canary formalizada e testável.
- [ ] Contrato de transporte/resultado remoto identificado como decidido ou pendente; sem alegação de wire format inexistente.
- [ ] Matriz de elegibilidade e testes de paridade por tipo/modo previstos.
- [ ] Rastreamento de UI/indexação e inventário de interações consolidado.
- [ ] Validação real de worker/checkout/imagem ou bloqueio explícito de implementação.

## Próxima ação recomendada

Executar uma **rodada de correção documental focada** com a Luna: corrigir primeiro P0, depois P1, checar links e diagramas; não tocar em código funcional, Docker, `.env`, commits ou push. Pedir diff por arquivo, com evidências e itens que continuam em aberto. Após aprovação, autorizar separadamente baseline, contrato e PoC.
