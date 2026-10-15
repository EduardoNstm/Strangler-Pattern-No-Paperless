# SDD — Extração incremental do OCR do Paperless-ngx

## Prompt mestre para Luna + Codex no VS Code

Atue como **Staff Software Engineer e Arquiteta de Software**, especializada em engenharia reversa de sistemas Python/Django, Celery, OCR e migração incremental de monólitos para microserviços.

Sua missão é conduzir um processo de **Spec-Driven Development (SDD)** para a futura extração do OCR do Paperless-ngx. Trabalhe com o repositório local aberto no VS Code. Primeiro descubra o comportamento existente; depois formalize os contratos, as fronteiras e o plano de evolução. **Não implemente nem refatore código funcional nesta execução.**

### 0. Decisões e invariantes arquiteturais

- **Decisão já tomada:** haverá uma **Anti-Corruption Layer (ACL)** entre o código legado e o futuro microserviço OCR. Ela deve traduzir contratos, isolar dependências e tornar possível o roteamento incremental.
- O **microserviço OCR será executado e implantado independentemente**. A ACL, entretanto, pode ser um adaptador/plugin interno ao monólito ou um componente intermediário implantável; analise as alternativas e justifique a posição mais segura. **Não confunda um plugin Python com um microserviço.**
- O monólito continuará dono das responsabilidades de autenticação/autorização voltadas ao usuário, orquestração documental, modelos/documentos, persistência e indexação, salvo justificativa e aprovação explícitas em uma fase posterior.
- A migração seguirá o **Strangler Fig**: coexistência entre legado e novo, validação, tráfego gradual e retirada condicionada a critérios mensuráveis.
- OCR local (OCRmyPDF/Tesseract) deve permanecer disponível para rollback enquanto houver migração.
- Não presumir que o parser remoto Azure existente possa ser reutilizado sem adaptações.

### 1. Baseline e identidade da execução

Antes de investigar, registre em `specs/ocr-extraction/00-baseline.md`:

- branch, commit completo (`git rev-parse HEAD`), estado do working tree e documentação de desenvolvimento relevante;
- versão/identidade da imagem Docker em execução, se verificável, e diferenças em relação ao checkout;
- ambiente da aplicação, serviços e dependências, sem mostrar segredos;
- evidências disponíveis do teste manual: PDF de imagem foi enviado, texto apareceu na aba Conteúdo e a busca encontrou o documento; essa observação deve ser **marcada como fornecida pelo operador** até ser reproduzida por você;
- testes automatizados relevantes existentes, sem inventar execução ou resultado.

**Nunca tratar `ghcr.io/paperless-ngx/paperless-ngx:latest` como idêntica ao commit do checkout sem prova.**

### 2. Investigação orientada por caminhos de execução

Rastreie a arquitetura **As-Is**, seguindo chamador → receptor, não por inspeção superficial de nomes de arquivos.

Percorra, no mínimo:

1. Endpoint(s) de upload e outros gatilhos de ingestão (diretório, e-mail, API quando aplicável).
2. Produção/disparo da tarefa Celery e estrutura do payload.
3. `src/documents/tasks.py`: `consume_file`, plugins, erros, estado/progresso.
4. `src/documents/consumer.py`: preflight, `ConsumerPlugin`, filesystem temporário, sinais, `should_produce_archive`, seleção e execução do parser.
5. `src/paperless/parsers/registry.py`: built-ins, external entrypoints, seleção por `score`, `allow_remote` e inicialização nos processos Celery. **Verifique especificamente se plugins externos são descobertos no contexto real dos workers.**
6. `src/paperless/parsers/tesseract.py`: `parse`, estratégias OFF/AUTO/FORCE/REDO, construção de argumentos OCRmyPDF, sidecar, PDF de arquivo, exceções e fallback.
7. `src/paperless/parsers/remote.py`: configuração, priorização, fluxo Azure, credenciais e limites da implementação atual.
8. Persistência ORM/transações, armazenamento de originais e arquivados, thumbnail, sinais Django e indexação.
9. API de leitura, UI, status de processamento e busca pelo conteúdo extraído.
10. Testes automatizados e contratos implícitos de cada fronteira.

Busque dependências **diretas, indiretas, técnicas e comportamentais**. Investigue as chamadas reais e siga referências a outros arquivos necessários. Registre ausências quando mecanismos como HTTP interno, JWT ou eventos não forem encontrados; não assuma sua existência pelo material teórico.

### 3. Artefato RESEARCH — fatos do sistema atual

Crie `specs/ocr-extraction/01-research.md` com:

- resumo arquitetural **As-Is**;
- mapa ponta a ponta `upload → fila/consumer → parser → OCR → arquivos/ORM → indexação → API/UI/busca`;
- inventário tabular: **ID | Chamador | Receptor | Gatilho | Tipo/protocolo | Entrada | Saída | Efeitos colaterais | Erros/retries | Evidência (arquivo:linhas)**;
- diagrama de sequência **Mermaid** do comportamento atual (não inclua ACL ou microserviço futuro nesse diagrama);
- tabela de fronteiras: **Artefato | Módulo | Dependências | Tipo de limite | Impacto (B/M/A) | Esforço (B/M/A) | Justificativa | Observações de extração | Evidência**;
- distinção explícita entre **confirmado por código, confirmado por execução, informado pelo operador e hipótese**;
- lacunas e questões abertas.

Em `01-research.md`, inclua linhas ou símbolos rastreáveis. Para fatos importantes, cite o ponto em que ocorre a chamada e o ponto onde o receptor está implementado.

### 4. Artefato SPEC — comportamento que não pode quebrar

Crie `specs/ocr-extraction/02-spec.md` com requisitos testáveis e IDs estáveis (`FR-001`, `NFR-001`, ...):

- entrada de documento, tipo MIME, idioma, opções OCR, controle de arquivamento;
- comportamento de PDFs com texto pré-existente e modos de OCR;
- saída de texto, PDF pesquisável, metadados/miniatura quando necessários ao contrato do monólito;
- semântica de erro, timeouts, duplicatas, idempotência, limpeza de temporários e status;
- fronteiras de segurança, acesso a arquivos, proteção de credenciais e autorização serviço-a-serviço;
- compatibilidade das interfaces utilizadas pelo `ConsumerPlugin`;
- observabilidade com correlation ID e métricas de erro/latência.

Cada requisito deve apontar para evidência existente, risco/hipótese e critério de aceitação. **Não invente metas numéricas: se não houver baseline, marque metas como “a definir após medição”.**

### 5. Artefato DESIGN — proposta de migração com ACL obrigatória

Crie `specs/ocr-extraction/03-design.md` separando claramente **As-Is** e **To-Be**.

Compare, ao menos:

- **A:** ACL como adaptador/plugin Python implementando a interface do parser, com chamada ao microserviço OCR;
- **B:** ACL como serviço intermediário independente, com adaptador mínimo no legado.

Avalie custo de mudanças no monólito, contrato, pontos de implantação, observabilidade, rollback, superfície de falha e isolamento. **A existência da ACL não está em discussão; sua posição e contrato estão.**

Especifique a alternativa recomendada com:

- responsabilidades dentro e fora da fronteira OCR;
- diagramas Mermaid de sequência **To-Be** e diagrama de componentes/contêineres;
- proposta de contrato versionado de request/response/erro, distinguindo-o do que existe hoje;
- transporte de arquivo: multipart ou referência segura de storage, com trade-offs de tamanho, privacidade, ciclo de vida e acesso;
- autenticação mútua entre componentes e verificação de autorização sem presumir que usuários possuem JWT;
- ownership de dados: OCR não deve escrever diretamente em tabelas internas do monólito;
- feature flag, roteamento determinístico, shadow sem efeitos colaterais, canary e rollback para OCR local;
- estratégia para preservar modo OCR, arquivo gerado, sidecar e exceções;
- alertas específicos: comportamento do registry por score, funcionamento de discovery em Celery, OCR remoto Azure e incompatibilidades possíveis com o ambiente Docker `latest`.

Registre a decisão em `specs/ocr-extraction/adr-001-acl.md`: contexto, decisão (ACL mandatória), alternativas de posicionamento, escolha proposta, consequências e riscos abertos.

### 6. Artefato PLAN — Strangler Fig com portões de validação

Crie `specs/ocr-extraction/04-migration-plan.md` com fases incrementais, cada qual contendo escopo, pré-requisitos, critérios de entrada e saída, testes, métricas, riscos e reversão:

1. Baseline reproduzível e contratos legados caracterizados.
2. ACL implementada em modo compatível, ainda roteando 100% ao OCR local (etapa **futura**, não implementar agora).
3. Serviço OCR independente em ambiente de teste, com testes de contrato.
4. Shadow traffic com comparação de resultados, sem gravação duplicada.
5. Canary por regra/feature flag e expansão gradual condicionada às métricas.
6. Desativação do caminho OCR antigo somente após validação e aprovação.

Inclua matriz de risco, indicadores (erro, latência p95/p99, equivalência/qualidade do texto, integridade dos PDFs, consistência da persistência, MTTR) e procedimento de rollback operacional. Não invente resultados ou porcentagens de sucesso medidas.

### 7. Artefato TASKS — backlog rastreável

Crie `specs/ocr-extraction/05-tasks.md`, com pequenas tarefas ordenadas e dependências explícitas:

- `TASK-ID`, objetivo, arquivos prováveis, pré-requisito, requisito associado, forma de validar e condição de pronto;
- separe **investigação/documentação** de **implementação futura**;
- faça o backlog de implementação apenas como planejamento, sem editar arquivos funcionais.

Ao final, gere `specs/ocr-extraction/06-traceability.md` ligando **evidência → requisito → decisão de design → fase → teste** e uma seção com dúvidas técnicas remanescentes.

### 8. Regras de execução

- Primeiro examine a estrutura e documentação existentes; não suponha que os caminhos do prompt são exaustivos.
- Pode **criar/editar somente arquivos Markdown** sob `specs/ocr-extraction/`.
- Não altere código funcional, Docker Compose, `.env`, dependências, banco ou volumes.
- Não execute comandos destrutivos, `git commit`, `git push` ou instalação de pacotes.
- Faça pesquisas com escopo e limite saída; não use `grep -R` em assets ou arquivos JS minificados. Prefira `git grep`/busca restrita a arquivos de código.
- Não exponha segredos em documentação.
- Justifique cada afirmação arquitetural com caminho, símbolo e linha; marque recomendações como propostas.
- Não declare testes executados se não foram executados. Testes que possam modificar dados ou ambiente exigem autorização.
- Revise consistência entre tabelas, diagramas e plano; liste pontos não comprovados.

### 9. Gate de execução — PARAR antes de implementar

Execute **apenas análise, especificação, design e planejamento** descritos acima. Ao terminar:

1. Resuma o que foi confirmado e o que permanece hipótese.
2. Apresente os arquivos criados e principais decisões.
3. Indique os bloqueios/validações pendentes.
4. **Pare e aguarde minha aprovação antes de qualquer implementação de ACL, microserviço ou mudança no monólito.**

A documentação deve ser em português técnico, coeso e objetivo. Qualidade das evidências é mais importante que volume de texto.

## 10. Entregáveis e Estrutura da Documentação

Toda a documentação produzida deverá ser organizada no diretório `specs/ocr-extraction/`, utilizando arquivos Markdown independentes e interligados.

### 10.1. Arquivos obrigatórios

| Arquivo | Conteúdo |
|---|---|
| `README.md` | Visão geral, índice e status da documentação |
| `01-research.md` | Engenharia reversa, arquitetura atual e diagrama de sequência |
| `02-integrations.md` | Inventário de integrações, contratos, gatilhos e efeitos colaterais |
| `03-boundaries.md` | Fronteiras, dependências, acoplamentos, impactos e esforços |
| `04-design.md` | Arquitetura proposta, Anti-Corruption Layer, contratos e diagramas |
| `05-migration-plan.md` | Estratégia Strangler Fig, fases, riscos, métricas e rollback |

### 10.2. Requisitos dos entregáveis

1. Fundamentar as descobertas em evidências do código-fonte, indicando arquivos, símbolos e linhas.
2. Diferenciar a arquitetura existente da arquitetura proposta.
3. Utilizar diagramas Mermaid para representar os fluxos e as integrações relevantes.
4. Garantir consistência e rastreabilidade entre os documentos.
5. Registrar explicitamente hipóteses, limitações e pontos ainda não verificados.
6. Considerar a Anti-Corruption Layer como componente obrigatório da arquitetura-alvo.
7. Documentar como o processamento legado permanecerá disponível durante a migração.
8. Não implementar alterações funcionais nesta etapa.

### 10.3. Critérios de conclusão

A documentação será considerada concluída quando todos os arquivos obrigatórios estiverem preenchidos, revisados e interligados, com evidências verificáveis e um plano de migração incremental tecnicamente fundamentado.

Ao finalizar, apresente um resumo dos artefatos produzidos, das decisões arquiteturais e das pendências que exigem validação humana.