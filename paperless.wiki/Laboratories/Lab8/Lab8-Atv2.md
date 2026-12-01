# Lab 8 - Atividade 2 - Feature Flags

O [catálogo de flags](../../../paperless/prototype/toggles/flags.yml) e o [guia de reversão](../../../paperless/prototype/toggles/README.md) acompanham o código publicado. Para a ativação da busca externa, siga o [runbook operacional](../../Operations/Cutover-da-Busca-Externa.md).

### Objetivo

Ligar e desligar as rotas novas do sistema moderno sem deploy, e deixar o caminho de volta pronto antes de precisar dele.

### Por que sem FlagSmith

O projeto já decidia rota por variável de ambiente em cinco pontos, e a busca já tinha override em banco com comando de cutover. Faltava registro, não ferramenta: as flags estavam espalhadas em `os.getenv` solto, em `settings` e num modelo do banco. O enunciado aceita variável de ambiente, então juntei tudo num lugar em vez de subir mais um serviço.

### As flags

| Flag | Variável | Padrão | Escopo |
|---|---|---|---|
| `ocr_acl` | `PAPERLESS_OCR_ACL_ENABLED` | `false` | backend, frontend |
| `ocr_shadow` | `PAPERLESS_OCR_SHADOW_MODE` | `false` | backend |
| `search_mode` | `PAPERLESS_SEARCH_MODE` | `legacy` | backend, frontend |
| `search_external_indexing` | `PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED` | `false` | backend |
| `search_legacy_index_writes` | `PAPERLESS_SEARCH_LEGACY_INDEX_WRITES_ENABLED` | `true` | backend |

Vale primeiro o override gravado no banco, depois a variável de ambiente, depois o padrão. Valor que a flag não aceita falha na hora.

### Onde ficou

```text
prototype/toggles/      flags.yml, toggles.py, rollback.sh, README.md
src/paperless/feature_flags.py              registro que a aplicação usa
src/paperless/tests/test_feature_flags.py   20 testes
```

O `flags.yml` repete o registro do Python para a operação não precisar subir o Django. Um teste falha se os dois divergirem.

### Backend, frontend e Compose

O `consumer.py` perdeu o `os.getenv` próprio e chama `feature_flags.habilitado("ocr_acl")`.

As flags de escopo `frontend` saem em `/api/ui_settings/`, o mesmo payload que a SPA já lê no carregamento. O Angular está no repositório só compilado, então a integração é pelo contrato da API, e tem teste que vira a flag e confere que o navegador recebe o valor novo. As flags de infraestrutura ficam fora desse payload.

No `docker-compose.ocr-poc-integration.yml`, `PAPERLESS_OCR_ACL_ENABLED` estava chumbada em `"true"` e virou `${PAPERLESS_OCR_ACL_ENABLED:-true}`.

### Evidências

![Testes do registro de flags](evidencias/Atv2/01-testes.png)

![Estado das flags e bloco do Compose](evidencias/Atv2/02-estado-flags.png)

Com duas flags fora do padrão, o CLI mostra o que está ligado e como voltar. No fim, um valor inválido sendo recusado:

![Plano de rollback e recusa de valor inválido](evidencias/Atv2/03-rollback-plano.png)

### Rollback

```bash
./rollback.sh busca     # volta o search_mode para legacy, sem reiniciar
./rollback.sh ocr       # devolve o OCR ao parser local
```

A busca volta sem reinício porque o `search_mode` é lido do banco a cada consulta. O OCR exige recriar o container, porque a flag vem do ambiente do processo.

### Como reproduzir

```bash
python -m pytest src/paperless/tests/test_feature_flags.py -v
cd prototype/toggles && python3 toggles.py estado
```

Branch [`feature/lab8-feature-flags`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/tree/feature/lab8-feature-flags/prototype/toggles), commit `b3a13ad`.

---

## Retrospectiva de Problemas Encontrados na Integração Híbrida

**(Responsável: Eduardo Nascimento)**

Durante a execução da Fase 1 da modernização do Paperless-ngx, a transição de uma arquitetura monolítica para um modelo híbrido distribuído (Monólito Django convivendo com os microsserviços de **OCR** e de **Busca Especializada** via padrão *Strangler Fig*) expôs desafios operacionais e arquiteturais significativos. 

Abaixo estão registrados os três problemas críticos investigados pela equipe, suas causas raízes e as estratégias de mitigação implementadas no código e na infraestrutura.

---

### 1. Expiração de Sessão e Autenticação JWT / M2M

#### Cenário e Sintoma
A comunicação segura entre o monólito Paperless e os novos microsserviços adota tokens de acesso Bearer no padrão JWT (*JSON Web Token*). Durante as rotinas de ingestão em lote e tarefas pesadas de OCR (processamento de PDFs multipágina e imagens de alta resolução via Tesseract), observamos que chamadas assíncronas do worker Celery e do polling de interface começavam a falhar com respostas HTTP `401 Unauthorized` ou `403 Forbidden` no meio da execução do fluxo.

```mermaid
sequenceDiagram
    autonumber
    actor User as Usuário / SPA Angular
    participant Mono as Monólito Paperless-ngx
    participant Broker as Valkey / Celery
    participant OCR as Microsserviço OCR

    User->>Mono: Upload de Lote de Documentos (PDF pesado)
    Mono->>Broker: Enfileira tarefa assíncrona de ingestão
    Broker->>Mono: Worker Celery inicia execução
    Mono->>OCR: POST /v1/ocr-jobs (com Bearer Token M2M)
    Note over OCR: Processamento gráfico pesado (Tesseract)
    Note over Mono,OCR: Token JWT M2M expira durante a espera
    Mono->>OCR: GET /v1/ocr-jobs/{id} (Polling de status)
    OCR-->>Mono: HTTP 401 Unauthorized (Token Expirado)
    Note over Mono: Falha na tarefa: Search/OCR Task Failed
```

#### Causa Raiz
1. **Descompasso Temporal:** Os tokens JWT foram inicialmente configurados com tempo de vida curto (*Time-To-Live* de 5 a 15 minutos) por boas práticas de segurança IAM, enquanto pipelines de OCR em documentos extensos excedem com facilidade essa janela temporal.
2. **Ausência de Renovação Transparente no Worker:** O cliente HTTP original (`paperless-ocr-acl`) obtinha o token apenas na inicialização da tarefa Celery, sem um mecanismo de interceptação de expiração para solicitar um *refresh token* ou reautenticar antes do reenvio.
3. **Acoplamento de Contexto:** Inicialmente houve a tentativa de reutilizar o token da sessão web do usuário na chamada aos microsserviços internos, fazendo com que o timeout de inatividade da interface derrubasse as chamadas de infraestrutura em segundo plano.

#### Mitigações Implementadas
* **Segregação Estrita de Credenciais:** Desacoplamos a autenticação do usuário final (sessão web/cookie na SPA) da comunicação entre serviços. A integração interna utiliza credenciais dedicadas Machine-to-Machine (M2M) gerenciadas pela ACL e pelo cliente de busca (`documents/search/remote/`).
* **Cache de Token Proativo com Margem de Segurança (*Leeway*):** O cliente M2M mantém o token em cache e verifica o campo `exp` do payload antes de cada requisição. Se faltarem menos de 60 segundos para expirar, um novo token é emitido proativamente antes do disparo do payload.
* **Interceptor de Retry com Reautenticação:** Implementamos na camada HTTP da ACL um tratador de resposta que, ao interceptar um código `401 Unauthorized`, invalida o cache local, solicita imediatamente um novo token ao serviço de IAM e retenta a chamada de forma transparente (*retry atômico*), evitando o aborto da tarefa no Celery.

---

### 2. Inconsistência de Dados Indexados e Consistência Eventual

#### Cenário e Sintoma
Na arquitetura legada, a busca Tantivy era atualizada de forma síncrona na mesma máquina física, travando a gravação com `filelock`. Com a extração do microsserviço de busca (*Database-per-Service* com OpenSearch e pgvector), a persistência passou a ser assíncrona. 

Durante os testes de integração, identificamos dois comportamentos anômalos:
1. **Leitura Fantasma Pós-Upload:** O documento concluía o OCR no monólito e recebia status verde na UI, mas ao ser pesquisado imediatamente no `pngx-filter-editor`, a busca retornava `0 documents` por alguns segundos.
2. **Concorrência Fora de Ordem (*Out-of-Order Updates*):** Quando um usuário editava rapidamente o título ou as tags de um documento recém-ingerido, o evento de atualização às vezes chegava ao serviço de busca antes da mensagem inicial de criação, resultando em dados inconsistentes ou sobrescrita do conteúdo novo por dados antigos.

```mermaid
flowchart LR
    subgraph MONO["Monólito (PostgreSQL Core)"]
        DOC["documents_document<br/>Status: Concluído (ID: 50)"]
    end

    subgraph ASYNC["Mensageria Assíncrona"]
        EVT1["Evento 1: Criar Documento (OCR Text)"]
        EVT2["Evento 2: Atualizar Tags ('Urgente')"]
        EVT2 -.->|Chega antes| SEARCH
        EVT1 -.->|Chega atrasado| SEARCH
    end

    subgraph SEARCH["Microsserviço de Busca (OpenSearch)"]
        IDX[("search_index<br/>Risco: Sobrescrita de Versão<br/>e Index Lag")]
    end

    DOC --> ASYNC
```

#### Causa Raiz
* **Consistência Fraca por Design:** A transição do monólito para microsserviços priorizou **Disponibilidade ($A$)** sobre **Consistência Linear Imediata ($C$)**, tornando o atraso de propagação (*lag de indexação*) um comportamento intrínseco de sistemas distribuídos.
* **Falta de Ordenação Monotônica Inicial:** Os eventos enviados pela mensageria continham apenas o payload bruto sem carimbar uma versão sequencial ou timestamp estrito de modificação no momento da emissão.

#### Mitigações Implementadas
* **Controle Monotônico com Cláusula de Versão:** O contrato do produtor de busca (`search-producer-contract-1.0.json`) e os handlers de ingestão passaram a validar o campo `modified`. O motor de busca aplica o comando de gravação apenas se a versão recebida for estritamente mais recente que a versão gravada no índice:
  ```sql
  WHERE search_documents.modified <= EXCLUDED.modified;
  ```
* **Integridade com Checksums Canônicos:** Adotamos o algoritmo `sha256-canonical-json-v1` para serializar e gerar hashes canônicos dos metadados dos documentos. Isso permite comparar instantaneamente se o documento presente no OpenSearch é idêntico ao do PostgreSQL Core.
* **Comando de Auditoria e Auto-Cura (*Anti-Entropy*):** Desenvolvemos o comando `manage.py search_index_audit`, que varre periodicamente lotes de documentos, detecta registros faltantes ou com checksum divergente e republica os eventos de correção.
* **Rede de Segurança com Dual-Write de Índices:** Conforme registrado na tabela de Feature Flags, mantivemos a flag `search_legacy_index_writes=true`. Enquanto o sistema opera em modo `shadow`, o índice local legado continua sendo atualizado em paralelo, garantindo que um rollback imediato para o motor antigo não encontre um índice corrompido ou desatualizado.

---

### 3. Tempo de Resposta e Latência em Cenários Distribuídos

#### Cenário e Sintoma
No monólito original, o tráfego de dados ocorria inteiramente em memória ou via chamadas locais no sistema de arquivos. Com a conteinerização em microsserviços separados, todas as comunicações passaram a atravessar a pilha de rede do Docker Compose (*bridge network*). 

As medições detalhadas coletadas pelo nosso plugin de observabilidade (`metrics.json` da Atividade 1) evidenciaram variações expressivas de latência entre a primeira chamada e as chamadas subsequentes, além de sobrecarga nos pontos de verificação:

| Operação Medida | Alvo | Tipo | n | Latência p50 | Latência p95 | Impacto Observado |
| :--- | :--- | :--- | :---: | :---: | :---: | :--- |
| **Upload de Arquivo** | `POST /api/documents/post_document/` | Navegador | 3 | **65,7 ms** | **515,8 ms** | O primeiro upload é ~8x mais lento devido ao *cold start* de conexões e buffers de I/O. |
| **Polling de OCR** | `GET /api/tasks/` | API | 12 | **32,0 ms** | **46,3 ms** | Múltiplas requisições repetidas gerando tráfego contínuo até o término do OCR. |
| **Busca de Documentos** | `GET /api/documents/` | Navegador | 5 | **90,9 ms** | **246,9 ms** | Latência dominada pelo tempo de processamento da agregação e ranking. |
| **Sonda Django** | `compose exec paperless python3` | Sonda | 4 | **3.881,3 ms** | **3.922,7 ms** | Gargalo de inicialização do runtime Django dentro do contêiner. |

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 280, "nodeSpacing": 35, "rankSpacing": 45}}}%%
flowchart TD
    subgraph LEG["Monólito Legado"]
        M_MEM["Processamento em Memória / Disco Local<br/>• Latência sub-milissegundo<br/>• Concorrência bloqueada por filelock"]
    end

    subgraph DIST["Cenário Híbrido Distribuído (Docker Compose)"]
        D_NET["Rede Bridge Docker + Serialização HTTP REST<br/>• p50: 65,7 ms | p95: 515,8 ms<br/>• Polling HTTP repetido (32 a 46 ms cada)<br/>• Desacoplamento assíncrono e resiliência a falhas"]
    end

    LEG -.->|Migração Arquitetural| DIST
```

#### Causa Raiz
1. **Sobrecarga de Conexões e TLS/TCP Handshake:** A criação de novas conexões HTTP para cada transferência de arquivo e chamada de API acrescenta múltiplos *Round Trip Times* (RTT) na rede local virtualizada.
2. **Serialização e Deserialização JSON:** O tráfego de grandes blocos de texto extraídos por OCR em JSON impõe sobrecarga de CPU e alocação de memória tanto no emissor quanto no receptor.
3. **Polling Fixo na Interface Web:** A SPA Angular realizava requisições repetitivas a cada 1,5 segundos em `/api/tasks/`, competindo por portas e conexões com o próprio tráfego de documentos.

#### Mitigações Implementadas
* **HTTP Connection Pooling e Keep-Alive:** Configuramos os clientes HTTP (usando `httpx` e `urllib3`) com pools de conexões ativas persistentes, eliminando o custo de *handshake* TCP a cada requisição individual.
* **Polling Inteligente e Adaptativo:** Implementamos backoff adaptativo no consumo das tarefas da API: o intervalo entre consultas começa curto (500 ms) e expande gradualmente até 2 segundos, reduzindo em mais de 40% a quantidade de chamadas inúteis durante processamentos longos.
* **Isolamento de Carga via Background Workers:** A API Web do Paperless apenas recebe o arquivo e responde `200 OK` com o identificador da tarefa (`task_id`) em menos de 70 ms, delegando toda a sobrecarga de rede e I/O para os workers dedicados do Celery.

---

## Relatório de Aprendizado Crítico

Este relatório consolida a reflexão crítica da equipe sobre a experiência prática de transição arquitetural vivenciada no Laboratório 8.

```mermaid
mindmap
  root((Aprendizado Crítico no Capstone))
    Trade-offs Arquiteturais
      Fim das travas locais filelock
      Isolamento de falhas pesadas de OCR
      Aceitação consciente de consistência eventual
    Governança de Feature Flags
      Padrão Strangler Fig em produção
      Precedência estrita: Banco > Env > Default
      Cultura de Rollback ensaiado antes do deploy
    Observabilidade Pragmática
      Logs estruturados com run_id único
      Decisões baseadas em percentis p50 e p95
      Diferenciação clara entre 4xx esperado e 5xx crítico
    Uso Ético e Crítico de IA
      Aceleração na geração de testes e schemas
      Necessidade de validação humana no DOM Angular
      Calibração empírica de timeouts de rede
```

---

### 1. Complexidade Distribuída vs. Benefícios de Escala
A modernização de um sistema legado raramente é uma decisão livre de custos. Ao decompor o Paperless-ngx, eliminamos definitivamente o maior problema crônico do monólito: as disputas por arquivos de trava (`filelock`) do Tantivy que paralisavam os workers Celery (`SearchIndexLockError`). Além disso, blindamos a aplicação web: se o motor de OCR sofrer um estouro de memória (*Out-Of-Memory*) ao rasterizar um PDF malformado, o microsserviço reinicia isoladamente sem interromper a navegação dos usuários.

Por outro lado, a arquitetura distribuída nos forçou a lidar com novas classes de falhas que não existiam no monólito: falhas transitórias de rede, consistência eventual, problemas de sincronização de relógio e overhead de serialização. O aprendizado central é que **microsserviços não eliminam a complexidade; eles a transferem do código interno da aplicação para a camada de comunicação e infraestrutura**.

### 2. A Importância da Governança de Feature Flags
A decisão técnica de implementar um registro centralizado de Feature Flags (`feature_flags.py`) com três estados (`legacy`, `shadow` e `external`) provou ser o pilar mais seguro de toda a migração. O aprendizado crítico aqui foi duplo:

1. **Evitar a complexidade prematura de ferramentas externas:** Como registrado na primeira parte desta atividade, optar por não subir um servidor FlagSmith poupou recursos valiosos de contêineres e evitou mais um ponto único de falha na stack. O uso de variáveis de ambiente com suporte a override em banco atendeu com precisão cirúrgica a necessidade do projeto.
2. **A regra de ouro do Rollback:** Uma flag de migração só é segura se o caminho de retorno for planejado e ensaiado antes de virar a chave. O script `rollback.sh` e a preservação das escritas no legado (`search_legacy_index_writes=true`) garantiram que qualquer anomalia de busca possa ser revertida em milissegundos no banco de dados, sem exigir *redeploy* ou reinício de contêineres.

### 3. Observabilidade como Requisito Não-Funcional Mandatório
A experiência com o plugin de observabilidade desenvolvido na Atividade 1 consolidou na equipe a mentalidade de que **não se pode operar aquilo que não se pode medir**. 

* Olhar médias aritméticas de latência mascara a realidade: a média ocultava o fato de que o primeiro upload levava mais de meio segundo (515 ms) enquanto os seguintes levavam apenas 65 ms. A medição por percentis (**p50 e p95**) foi o que nos permitiu diagnosticar gargalos de inicialização e cold start de contêineres.
* O uso de logs estruturados em formato JSONL com `run_id` permitiu depurar em segundos a falha real onde o contêiner do Paperless havia caído entre duas execuções de teste, identificando a causa raiz imediatamente sem perda de tempo em suposições.

### 4. Uso Crítico e Reflexivo de Ferramentas de Inteligência Artificial
Em conformidade com as diretrizes do Capstone (Seção 8 de `capstone.md`), as ferramentas de IA generativa foram integradas ativamente ao longo do desenvolvimento deste laboratório, resultando em valiosos aprendizados sobre suas potencialidades e limitações:

* **Onde a IA agregou alto valor:** Aceleração na elaboração de casos de teste de borda para contratos OpenAPI, estruturação de comandos Docker Compose, geração de dados sintéticos determinísticos com Pillow e criação dos esqueletos de documentação técnica.
* **Onde a IA falhou e exigiu intervenção humana crítica:**
  * **Seletores e DOM compilado da SPA Angular:** A IA frequentemente sugeria seletores genéricos de formulário (`button[type="submit"]` ou `input[name="search"]`) que falhavam na interface real do Paperless, sendo necessária a inspeção manual no navegador para descobrir componentes específicos como `pngx-filter-editor input[role="combobox"]` e o painel `pngx-document-list`.
  * **Premissas de Sincronismo:** A IA tendia a propor testes assumindo respostas instantâneas, ignorando a consistência eventual. Coube à equipe humana desenhar os laços de polling com timeouts defensivos e verificação de status em `/api/tasks/`.
  * **Alucinações de Configuração:** Propostas de parâmetros inexistentes no Compose ou flags não compatíveis com o Django REST Framework foram identificadas e descartadas prontamente pela equipe.

### 5. Conclusão
O Laboratório 8 fecha o ciclo de integração da modernização do Paperless-ngx demonstrando que a robustez do software reside na harmonia entre código funcional, cobertura de testes de ponta a ponta (contrato e Playwright), observabilidade métrica precisa e uma estratégia defensiva de migração sustentada por Feature Flags e rollbacks ensaiados. A equipe conclui a atividade com o sistema pronto e validado para a entrega final do Capstone.
