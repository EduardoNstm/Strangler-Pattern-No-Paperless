# Atividade #2 - Arquitetura de alto nível dos contêineres principais (C3) no sistema moderno - EM GRUPO

## Objetivos da Atividade
* Visualizar e documentar a arquitetura de microsserviços extraída do Paperless-ngx.
* Aplicar conceitos de padrões arquitetônicos e design de contêineres a um caso real.
* Atualizar os diagramas C1 e C2 com base no diagnóstico e planejamento do modelo dos 12 Fatores realizado na Atividade #1.

---

## 1. Atualização dos Diagramas C1 e C2

### 1.1 Análise de Aplicabilidade e Motivação dos 12 Fatores

A atualização dos diagramas C1 e C2 é plenamente aplicável e necessária. O diagnóstico realizado na Atividade #1 evidenciou que a modernização do Paperless-ngx exige transformar componentes internos acoplados, como o pipeline de OCR e o motor de indexação Tantivy, em serviços autônomos, sem estado e com vínculos de rede independentes.

No Laboratório 3, o diagrama C2 representou a Prova de Conceito da Anti-Corruption Layer, introduzindo um primeiro contêiner externo isolado com um simulador OCR Mock. Contudo, o sistema de busca ainda se mantinha dentro do monólito como biblioteca embutida disputando travas em volume de disco local, o armazenamento físico dependia de caminhos compartilhados no host e as filas Celery não estavam segregadas por perfil de consumo de recursos.

A incorporação das diretrizes dos 12 Fatores altera a topologia dos contêineres e o contexto do sistema nos seguintes aspectos:

1. **Fator 1 e Fator 2:**
   * O módulo de OCR e o módulo de Busca ganham repositórios e ciclos de release próprios.
   * Dependências binárias e bibliotecas pesadas, como Tesseract, OCRmyPDF, Ghostscript e bindings compilados do Tantivy, são extraídas da imagem Docker do Paperless-ngx, reduzindo o tamanho e a superfície de vulnerabilidade da aplicação principal.

2. **Fator 4:**
   * O mecanismo de OCR e o mecanismo de Busca deixam de ser rotinas locais do processo e passam a ser tratados como recursos de apoio conectáveis via rede, substituíveis por configurações sem alteração no código de negócio.
   * O armazenamento de documentos originais, PDFs processados e miniaturas é abstraído como um serviço de armazenamento de objetos compatível com S3, como MinIO ou nuvem, desacoplando a persistência do sistema de arquivos local do host.

3. **Fator 6 e Fator 9:**
   * Os processos web e workers passam a ser estritamente sem estado stateless.
   * A dependência de índices gravados em disco compartilhado no monólito é extinta, viabilizando destruição, reinicialização rápida e escalonamento horizontal dos nós da aplicação sem risco de corrupção de dados.

4. **Fator 7:**
   * Tanto o Microsserviço de OCR quanto o Microsserviço de Busca publicam portas de rede próprias, 8080 e 8081, respectivamente, e expõem contratos de API RESTful versionados com endpoints de verificação de integridade operacional `/health`.

5. **Fator 8:**
   * O broker de mensagens Valkey ou Redis passa a contar com filas segregadas por perfil de computação, como `ocr_jobs` para processamento gráfico intensivo de CPU, `search_index_events` para escrita assíncrona do índice e `default_tasks` para orquestração geral.
   * Na busca, adota-se a separação estrita entre o fluxo de escrita orientado a eventos Single-Writer e o fluxo de leitura concorrente Multi-Reader, eliminando a contenção de disco.

---

### 1.2 Diagrama C1 Atualizado: Contexto do Sistema

O diagrama C1 representa a fronteira do ecossistema modernizado do Paperless-ngx em relação aos usuários humanos, dispositivos externos e serviços de retaguarda.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 300, "nodeSpacing": 45, "rankSpacing": 60}, "themeVariables": {"fontSize": "15px"}}}%%
flowchart TB
    user(["<b>Usuário / Operador</b><br/>[Pessoa]<br/>Faz upload, organiza, visualiza e pesquisa documentos digitais"])
    scanner(["<b>Scanner de Rede / Dispositivo</b><br/>[Sistema Externo / Hardware]<br/>Digitaliza documentos físicos e despacha arquivos para consumo"])
    mail_server["<b>Servidor de E-mail</b><br/>[Sistema Externo]<br/>Origem corporativa de anexos para ingestão automatizada"]

    subgraph PL_SYS["<b>Ecossistema Paperless-ngx Modernizado</b><br/>[Sistema de Software — 12-Factor App]"]
        core["<b>Plataforma Paperless-ngx</b><br/>[Monólito Modular + Microsserviços Desacoplados]<br/>Gerencia ciclo documental, autenticação IAM, orquestra pipelines de OCR sem estado e provê busca textual de alta performance"]
    end

    storage_ext[("<b>Armazenamento de Objetos</b><br/>[Backing Service / S3-Compatible]<br/>MinIO ou AWS S3 para retenção persistente e segura de originais e PDFs pesquisáveis")]
    cloud_ocr["<b>Provedor de OCR Cloud</b><br/>[Sistema Externo Opcional]<br/>Serviço de visão em nuvem como Azure Vision ou AWS Textract conectável"]

    user -- "Acessa UI Web e consome API REST<br/>[HTTPS]" --> core
    scanner -- "Ingestão automatizada de arquivos<br/>[SMB / NFS / Webhook]" --> core
    mail_server -- "Coleta periódica de anexos<br/>[IMAPS]" --> core
    core -- "Armazena e recupera PDFs e miniaturas<br/>[S3 API / HTTPS]" --> storage_ext
    core -. "OCR de alta precisão ou multilíngue opcional<br/>[HTTPS REST]" .-> cloud_ocr

    classDef person fill:#08427b,stroke:#052e56,color:#fff
    classDef mainsystem fill:#1168bd,stroke:#0b4884,color:#fff
    classDef externalsystem fill:#6c757d,stroke:#495057,color:#fff
    class user person
    class core mainsystem
    class scanner,storage_ext,cloud_ocr,mail_server externalsystem
    style PL_SYS fill:#ffffff,stroke:#1168bd,stroke-width:2px,stroke-dasharray: 6 4,color:#0b4884
```

#### Detalhamento das Interações de Contexto:
* **Usuário / Operador:** Acessa a interface web SPA Angular e consome os endpoints REST protegidos por autenticação e controle de permissões granular RBAC.
* **Entradas Automatizadas:** Interfaces legadas de entrada que continuam sendo suportadas pelo núcleo de ingestão, garantindo continuidade operacional sem impacto na experiência de digitalização física.
* **Armazenamento de Objetos Desacoplado:** Substitui o acoplamento ao disco local por um recurso externo gerenciado via API S3, assegurando persistência durável e alta disponibilidade dos binários.
* **Provedor Opcional Cloud:** O sistema passa a prever a substituição transparente do motor de OCR local por provedores de nuvem através de configuração de ambiente, respeitando o Fator 4.

---

### 1.3 Diagrama C2 Atualizado: Contêineres Principais

O diagrama C2 detalha os contêineres de software, as tecnologias adotadas, as fronteiras de rede, os protocolos de comunicação e os fluxos de dados e segurança do sistema modernizado.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 320, "nodeSpacing": 40, "rankSpacing": 55}, "themeVariables": {"fontSize": "15px"}}}%%
flowchart TB
    user(["<b>Usuário</b><br/>[Pessoa]<br/>Envia, visualiza e pesquisa documentos via Web ou API"])

    subgraph PL["Paperless-ngx — Monólito Modular  [Sistema de Software]"]
        direction TB
        web["<b>Web / API</b><br/>[Contêiner: Django + DRF + SPA Angular]<br/>Autentica usuários, valida permissões IAM, recebe uploads e responde a consultas de busca"]
        
        subgraph WK["Worker de Ingestão  [Contêiner: Celery Worker]"]
            direction LR
            consumer["<b>ConsumerPlugin</b><br/>[Componente: Python]<br/>Orquestra pipeline documental e seleciona o parser"]
            acl["<b>Anti-Corruption Layer (ACL)</b><br/>[Componente: pacote paperless-ocr-acl]<br/>Traduz chamadas para o contrato HTTP do microsserviço OCR"]
            search_adapter["<b>Search Adapter / Client</b><br/>[Componente: Python]<br/>Despacha eventos de indexação assíncronos e submete queries"]
            legacy_tess["<b>OCR Legado Local</b><br/>[Componente: Tesseract/OCRmyPDF]<br/>Mecanismo de fallback / rollback emergencial"]
        end
    end

    subgraph BACKING["Serviços de Apoio"]
        direction LR
        broker[("<b>Message Broker & Filas</b><br/>[Contêiner: Valkey / Redis]<br/>Filas segregadas:<br/>• ocr_jobs<br/>• search_index_events<br/>• default_tasks")]
        db[("<b>Banco de Dados Relacional</b><br/>[Contêiner: PostgreSQL]<br/>Metadados, usuários, grupos, permissões e tarefas")]
        storage[("<b>Armazenamento de Objetos</b><br/>[Contêiner / Serviço: S3 / MinIO]<br/>Armazenamento seguro de originais, PDFs de arquivo e miniaturas")]
    end

    subgraph OCR_SYS["Microsserviço de OCR  [Contêiner Independente]"]
        ocr_service["<b>Serviço de OCR</b><br/>[Contêiner: FastAPI + Tesseract / OCRmyPDF]<br/>Porta HTTP 8080 · API REST (/api/v1/ocr, /health)<br/>Processamento stateless e imagem Docker isolada"]
    end

    subgraph SEARCH_SYS["Microsserviço de Busca  [Contêiner Independente]"]
        search_service["<b>Serviço de Busca (Search Service)</b><br/>[Contêiner: Python/Rust + Tantivy Engine]<br/>Porta HTTP 8081 · API REST (/api/v1/search, /health)<br/>Padrão Single-Writer (Eventos) e Multi-Reader (Consultas)"]
    end

    user -- "HTTPS · Sessão ou Token Bearer<br/>IAM Paperless" --> web

    web -- "Publica task consume_file com correlation_id" --> broker
    broker -- "Entrega task de consumo" --> consumer
    web -- "ORM · Autenticação e Permissões" --> db
    consumer -- "ORM · Transação de persistência de metadados" --> db
    consumer -- "Persiste arquivos via S3 API ou Storage" --> storage

    consumer -- "Flag ON + allow_remote<br/>Parser selecionado" --> acl
    consumer -. "Flag OFF / Rollback emergencial<br/>Caminho legado" .-> legacy_tess
    acl == "HTTP REST · Porta 8080 · Bearer de Serviço<br/>Idempotency-Key = task_id<br/>POST /jobs · GET /status · GET /artifact" ==> ocr_service
    ocr_service -. "Consumo assíncrono de jobs da fila ocr_jobs" .- broker

    consumer -- "Documento persistido com sucesso" --> search_adapter
    search_adapter -- "Publica evento de indexação na fila search_index_events" --> broker
    broker -- "Consome eventos de indexação Single-Writer" --> search_service
    web -- "Consulta síncrona de busca Multi-Reader HTTP GET /api/v1/search" --> search_service

    classDef person fill:#08427b,stroke:#052e56,color:#fff
    classDef container fill:#1168bd,stroke:#0b4884,color:#fff
    classDef comp fill:#85bbf0,stroke:#5d82a8,color:#000
    classDef acl fill:#f5a623,stroke:#b57a12,color:#000
    classDef modern fill:#107c41,stroke:#0b5a2f,color:#fff
    classDef backing fill:#5c6b73,stroke:#2b2d42,color:#fff

    class user person
    class web container
    class consumer,search_adapter,legacy_tess comp
    class acl acl
    class broker,db,storage backing
    class ocr_service,search_service modern

    style PL fill:#ffffff,stroke:#1168bd,stroke-width:2px,stroke-dasharray: 6 4,color:#0b4884
    style WK fill:#eef5fc,stroke:#1168bd,stroke-dasharray: 4 3,color:#000
    style BACKING fill:#f8f9fa,stroke:#6c757d,stroke-dasharray: 4 3,color:#000
    style OCR_SYS fill:#eafaf1,stroke:#107c41,stroke-width:2px,color:#0b5a2f
    style SEARCH_SYS fill:#eafaf1,stroke:#107c41,stroke-width:2px,color:#0b5a2f
```

---

### 1.4 Descrição dos Fluxos e Fronteiras de Segurança

#### Fluxos de Dados
1. **Ingestão e Despacho:** O usuário realiza o upload via API ou Web. A aplicação web valida permissões e publica a tarefa assíncrona `consume_file` no broker Valkey com um `task_id` único gerado para correlação `correlation_id`.
2. **Interceptação pelo Consumer:** O worker Celery recebe a mensagem. O `ConsumerPlugin` inspeciona o arquivo e aciona a Anti-Corruption Layer caso a feature flag esteja ativa.
3. **Comunicação Segura de OCR:** A ACL despacha o documento via HTTP REST para a porta 8080 do Microsserviço de OCR, passando o `task_id` no cabeçalho `Idempotency-Key`. O serviço realiza a extração do texto e a renderização do PDF de arquivo de forma totalmente stateless e retorna os artefatos.
4. **Persistência Atômica:** O `ConsumerPlugin` recebe o resultado, grava o registro documental no banco relacional PostgreSQL e salva os arquivos físicos no Armazenamento de Objetos, como S3 ou MinIO.
5. **Atualização Assíncrona do Índice de Busca:** O `Search Adapter` no worker dispara um evento de indexação para a fila exclusiva `search_index_events` no broker. O Microsserviço de Busca consome esse evento em modelo Single-Writer, atualizando o índice Tantivy sem concorrência de disco no monólito.
6. **Consultas Rápidas de Busca:** O usuário submete um termo de pesquisa na Web UI. A Web/API consulta síncronamente a porta 8081 do Microsserviço de Busca em modo Multi-Reader, filtra os resultados pelo controle de permissões do usuário e retorna os documentos correspondentes.

#### Fluxos de Autenticação e Fronteiras de Confiança
* **Fronteira Externa:** Autenticação por sessão de cookies ou token HTTP Bearer/API Key. O IAM do Django/Paperless continua sendo a fonte da verdade para credenciais, grupos e permissões nos documentos.
* **Fronteira Interna:** Autenticação de serviço a serviço via tokens estáticos ou mTLS definidos estritamente em variáveis de ambiente.
* **Isolamento de Domínio:** Nem o Microsserviço de OCR nem o Microsserviço de Busca possuem acesso direto ao banco PostgreSQL ou às credenciais de usuários do Paperless-ngx. Eles operam estritamente sobre contratos de dados tipados.

---

### 1.5 Destaque das Alterações Realizadas

A tabela a seguir consolida as modificações implementadas entre o estado prévio (Laboratório 1 e 3) e o estado atual resultante da análise do modelo dos 12 Fatores:

| Elemento / Contêiner | Estado Anterior (Lab 1 / Lab 3) | Estado Atual Modernizado (Lab 4 — 12FA) | Fator 12FA Aplicado | Justificativa Arquitetural e Benefício |
| :--- | :--- | :--- | :--- | :--- |
| **Microsserviço de OCR** | OCR Mock de teste em contêiner básico (Python stdlib HTTP) validando apenas o contrato inicial. | Microsserviço de OCR autônomo com runtime próprio, Tesseract/OCRmyPDF nativos isolados, porta 8080 e endpoints `/api/v1/ocr` e `/health`. | **Fator 1**<br/>**Fator 2**<br/>**Fator 7** | Isola o ciclo de vida e a computação pesada de OCR fora do monólito, eliminando conflitos de dependências C e permitindo escala independente. |
| **Mecanismo de Busca** | Biblioteca Tantivy acoplada diretamente ao monólito Django, operando com arquivos de índice em volume local com contenção de travas. | Microsserviço de Busca independente com porta 8081, arquitetura Single-Writer para eventos de indexação assíncronos e Multi-Reader para consultas HTTP síncronas. | **Fator 4**<br/>**Fator 6**<br/>**Fator 7**<br/>**Fator 8** | Elimina o gargalo de concorrência e contenção de disco no monólito, permitindo que as instâncias web do Paperless sejam 100% stateless. |
| **Anti-Corruption Layer & Search Adapter** | Apenas a ACL para OCR existia no worker. A busca era invocada diretamente pelo modelo Django. | Componentes especializados no worker: ACL traduz para o microsserviço de OCR e o novo `Search Adapter` desacopla a indexação por eventos de mensageria. | **Fator 1**<br/>**Fator 6** | Preserva o domínio do Paperless-ngx inalterado, mantendo compatibilidade com `ParserProtocol` e permitindo rollback imediato via feature flags. |
| **Message Broker** | Canal único e indiscriminado de tarefas Celery, onde o OCR disputava threads com tarefas gerais do sistema. | Broker particionado em canais de mensageria especializados, como `ocr_jobs`, `search_index_events` e `default_tasks`. | **Fator 8** | Garante isolamento de recursos computacionais: tarefas demoradas de OCR não degradam o tempo de resposta das buscas nem da fila de upload. |
| **Armazenamento de Arquivos** | Diretório montado no sistema de arquivos local do Docker host, criando forte acoplamento estático. | Abstração formal de Armazenamento de Objetos, tratado como serviço de apoio anexável via rede. | **Fator 4**<br/>**Fator 6** | Permite que contêineres sejam criados, movidos ou destruídos sem risco de inconsistência de arquivos locais. |
| **Configuração de Execução** | Variáveis de OCR e Busca compartilhadas e acopladas, com precedência ambígua entre arquivos de configuração e banco. | Configurações 100% externalizadas via variáveis de ambiente (`.env`), com validação rigorosa na subida dos contêineres e precedência explícita. | **Fator 3** | Elimina dependência implícita de idioma entre OCR e Busca e viabiliza paridade entre ambientes de teste, homologação e produção. |

---

## 2. Projeto C3 de alto nível dos contêineres principais: Fase 1 (OCR)

### 2.1 Escopo escolhido

O C3 foi feito sobre a versão mais recente do projeto: a `develop` do Paperless, que já contém o merge da PoC da ACL, e as branches da PoC e do template de serviços no repositório OCR. O critério de escopo foi o pedido da atividade: incluir só os contêineres onde há decisão de código ou de esquema, e documentar padrões, não casos de uso.

| Contêiner | Incluído | Motivo resumido |
| :--- | :---: | :--- |
| Worker de ingestão (Backend) | Sim | Pipeline de plugins, registry de parsers e o único ponto de corte da ACL no monólito |
| Anti-Corruption Layer | Sim | Código novo do grupo, com decisões de adaptação, erro e configuração |
| Serviço OCR | Sim | Código novo do grupo, com decisões de contrato, idempotência e forma do contêiner |
| Web / API (Backend) | Sim | Esquema e permissões que a extração precisa respeitar, inclusive para a futura busca |
| Frontend (SPA Angular) | Não | O grupo não versiona o `src-ui`; a interface vem compilada na imagem oficial |

### 2.2 Diagramas produzidos

Os diagramas completos, com legenda, tabelas de padrões e estrutura de pastas, estão na página [C4 Nível 3: Componentes dos contêineres principais, Fase 1 (OCR)](../../Diagrams/C4/C4-Nivel3-Fase1-OCR.md). Resumo do que cada um mostra:

1. **Worker de ingestão, diagrama de componentes.** A cadeia fixa de plugins da task `consume_file`, o `ParserRegistry` escolhendo por MIME e score, o `ParserProtocol` como contrato estrutural, o Feature Toggle `route_to_acl_if_eligible` decidindo entre ACL e Tesseract, a persistência em transação e os signals que alimentam o índice Tantivy.
2. **Anti-Corruption Layer, diagrama de classes.** `ACLDocumentParser` satisfazendo o `ParserProtocol`, `OCRACLConfig` lendo o ambiente, `OCRACLParseError` estendendo `ParseError`, o cliente HTTP e a função de roteamento que preserva o parser legado quando não elegível.
3. **Serviço OCR, diagrama de componentes.** Servidor HTTP da biblioteca padrão, roteador, autorização por Bearer, validação do contrato, mapa de idempotência, JobStore em memória com TTL, engine substituível e artefato por referência, tudo configurado por variáveis de ambiente num contêiner read-only e sem root.
4. **Web / API, diagrama de componentes.** Camadas View, Serializer e Model, permissões por objeto com `django-guardian`, publicação da task como comando assíncrono e leitura do índice como read model separado.

### 2.3 Padrões arquitetônicos consolidados

| Padrão | Onde se aplica | Decisão do grupo |
| :--- | :--- | :--- |
| **Pipeline de plugins** | Worker | A ACL não virou um plugin novo; entra no passo de seleção do parser dentro do `ConsumerPlugin` |
| **Registry + Strategy** | Worker, Serviço OCR | A ACL não é registrada como parser, para não disputar score com o Azure; no serviço, o engine é trocável sem mudar o contrato |
| **Protocol + Adapter + ACL** | Worker, ACL | O `ParserProtocol` é o contrato que permite trocar Tesseract por ACL sem tocar o restante do pipeline |
| **Feature Toggle** | Worker, ACL | `PAPERLESS_OCR_ACL_ENABLED`, desligada por padrão. Desligar é o rollback |
| **Configuração 12-Factor** | ACL, Serviço OCR | Tudo por variável de ambiente; nada novo em `paperless/settings` |
| **Async job + artefato por referência** | ACL e Serviço OCR | 202 com `operation_id`, status por `GET`, PDF por endpoint próprio com `Digest` |
| **Idempotência por `task_id`** | Web, ACL, Serviço OCR | O mesmo id vai da API ao serviço como chave de idempotência e correlação |
| **Erro classificado sem fallback silencioso** | ACL, Serviço OCR | Falha remota vira `ParseError` com código estável; não cai no Tesseract escondido |
| **Unit of Work + Observer** | Worker | Persistência em uma transação; signals alimentam workflows e índice |
| **Object-level RBAC** | Web | O IAM fica inteiro no monólito. O serviço OCR nunca vê usuário nem permissão |
| **Read model separado** | Web, Worker | Escrita do índice pelo worker, leitura pela API com filtro de permissão. É o ponto de corte do futuro serviço de busca |
| **Contêiner mínimo e template** | Serviço OCR | Imagem slim, stdlib, read-only, sem root, rede interna; `services/_template` replica a forma para a busca |

### 2.4 Estruturas de pastas

A página do C3 traz a árvore de pastas dos dois repositórios, limitada ao que carrega decisão: em `paperless/src`, os módulos `documents/` e `paperless/parsers/` mais o Compose e o Dockerfile da PoC; em `ocr`, as pastas `services/`, `packages/`, `docker/`, `scripts/` e `docs/`. A separação entre os dois repositórios é ela própria uma decisão: o Paperless guarda só o adaptador de 13 linhas, o Compose isolado e o teste ponta a ponta; tudo que é do serviço e da ACL vive no repositório OCR.

---

## 3. Referências

* **Diagrama C4 Nível 1 Formal (Contexto):** [Diagrams/C4/C4-Nivel1-Contexto.md](../../Diagrams/C4/C4-Nivel1-Contexto.md)
* **Diagrama C4 Nível 2 Formal (Contêineres):** [Diagrams/C4/C4-Nivel2-Modernizado.md](../../Diagrams/C4/C4-Nivel2-Modernizado.md)
* **Diagrama C4 Nível 3 (Componentes, Fase 1 OCR):** [Diagrams/C4/C4-Nivel3-Fase1-OCR.md](../../Diagrams/C4/C4-Nivel3-Fase1-OCR.md)
* **Diagrama C4 Nível 2 Histórico (PoC ACL Lab 3):** [Diagrams/C4/C4-Nivel2-OCR-ACL.md](../../Diagrams/C4/C4-Nivel2-OCR-ACL.md)
* **Diagnóstico e Plano de Priorização 12 Fatores:** [Laboratories/Lab4/Lab4-Atv1.md](Lab4-Atv1.md)
* **Prova de Conceito da Anti-Corruption Layer:** [Laboratories/Lab3/Lab3-Atv2.md](../Lab3/Lab3-Atv2.md)
