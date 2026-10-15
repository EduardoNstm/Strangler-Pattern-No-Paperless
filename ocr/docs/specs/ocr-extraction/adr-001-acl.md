# ADR-001 — ACL obrigatória na extração de OCR

- **Status:** proposta para aprovação; ACL mandatória conforme decisão de arquitetura fornecida.
- **Data:** 2026-10-14.
- **Contexto:** o consumer chama parser síncrono por `ParserProtocol` e espera `Path` local para resultado/thumbnail/archive; persiste ORM e arquivos em transação. O novo OCR deverá ser implantado independentemente, preservando ownership do monólito. Evidência: `src/paperless/parsers/__init__.py:243-285`, `src/documents/consumer.py:500-589,604-820`.

## Decisão

Inserir uma **Anti-Corruption Layer obrigatória** entre código legado e microserviço OCR. Proposta inicial: ACL como adapter/plugin Python residente no monólito, implementando `ParserProtocol` e convertendo opções, arquivo, sucesso e falha para um contrato remoto versionado. Esse plugin não é microserviço. O serviço OCR roda e é implantado independentemente. O OCR local permanece disponível para rollback durante a migração.

## Alternativas de posicionamento

- **A — adapter Python no monólito:** reaproveita a fronteira parser existente (`consumer.py:465-472`), tem um hop remoto e conserva persistência local. Requer controlar score/flag e adicionar client HTTP.
- **B — ACL intermediária independente:** centraliza rede, credenciais e policy de transporte, potencialmente útil se worker não puder ter egress. Acrescenta componente/deployment, latência e nova disponibilidade; ainda exige um adapter do contrato legado no monólito.

## Consequências

- O novo adapter ACL implementa o contrato legado `ParserProtocol`, traduz sua entrada `Path`/configuração em DTO versionado e materializa respostas em arquivos locais temporários compatíveis. O parser Tesseract legado permanece uma implementação independente da rota local; ele não consome o DTO remoto.
- Nenhum ORM, payload Celery, `Path` local ou grant de usuário atravessa a fronteira remota.
- Monólito continua dono de autenticação/autorização de usuário, ingestão, workflow, modelo, arquivo original/archive persistente, thumbnail, transações e indexação.
- OCR recebe apenas input e opções necessárias e não escreve diretamente nas tabelas Paperless.
- Roteamento determinístico, shadow sem efeitos colaterais, canary com métricas e rollback para OCR local formam portões sequenciais.
- Elegibilidade do registry (`supported_mime_types`, `allow_remote`, `score`) permanece distinta do resolver de rota por task. A resolução precisa ter snapshot estável para retries e preservar precedência Azure até aprovação explícita de mudança.
- Escolha A minimiza mudanças no fluxo atual; B continua possível se política de egress/segurança justificar hop extra.

## Riscos e questões abertas

- `score` do registry e precedência de externos podem alterar seleção; medir/validar em workers reais (`registry.py:332-407`).
- Discovery é lazy dentro da task depois de inicialização built-in-only (`celery.py:41-54`, `registry.py:71-99`); imagem/container efetiva é desconhecida.
- Azure existente é integração de um engine, não contrato genérico; diferenciar migração Azure da nova ACL (`remote.py:42-95,435-509`).
- Multipart vs referência segura, mTLS/workload identity, limites, timeouts/retry, idempotência, equivalência textual e gates quantitativos aguardam aprovação e baseline.
