# Atividade #1 - Integração Legacy: Orquestração e Coreografia no Paperless-ngx

## 1. Introdução e Fundamentação: O Dilema da Coordenação em Sistemas Legados

A modernização de aplicações legadas monolíticas raramente se resume à simples extração de código para contêineres autônomos. Quando nos debruçamos sobre a engenharia de sistemas consolidados como o Paperless-ngx, o desafio central reside em desatar os nós de coordenação e dependência mútua construídos ao longo de anos. A forma como diferentes módulos conversam entre si, como o estado é gerenciado através das fronteiras de execução e quem assume a responsabilidade pela conclusão de uma transação determinam a robustez, a resiliência e a viabilidade da transição arquitetural.

No centro dessa discussão encontram-se dois paradigmas fundamentais de integração distribuída: **Orquestração** e **Coreografia**.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 260, "nodeSpacing": 30, "rankSpacing": 40}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
    subgraph ORQ["Paradigma: Orquestração"]
        direction TB
        M["<b>Orquestrador Central</b><br/>(Process Manager)"]
        S1["Serviço A"]
        S2["Serviço B"]
        S3["Serviço C"]
        M -->|1. Invoca e aguarda| S1
        M -->|2. Avalia e despacha| S2
        M -->|3. Coordena compensação| S3
    end

    subgraph COR["Paradigma: Coreografia"]
        direction TB
        E1["Publicador"]
        B[("<b>Message Broker</b><br/>(Eventos / Tópicos)")]
        R1["Consumidor A<br/>(Reage a evento)"]
        R2["Consumidor B<br/>(Reage a evento)"]
        E1 -->|Publica evento| B
        B -.->|Dispersa evento| R1
        B -.->|Dispersa evento| R2
    end

    classDef central fill:#1168bd,stroke:#0b4884,color:#fff
    classDef comp fill:#85bbf0,stroke:#5d82a8,color:#000
    classDef broker fill:#5c6b73,stroke:#2b2d42,color:#fff
    classDef reactive fill:#107c41,stroke:#0b5a2f,color:#fff

    class M central
    class S1,S2,S3 comp
    class B broker
    class E1,R1,R2 reactive
```

A **Orquestração** fundamenta-se na figura de um coordenador explícito, frequentemente denominado *Process Manager* ou *Saga Orchestrator*. Esse componente central detém o conhecimento completo do fluxo de trabalho: ele decide a sequência temporal das chamadas, delega responsabilidades a serviços subordinados, avalia seus retornos e, caso ocorra alguma falha, aciona diretamente as rotinas de tratamento de erro ou compensação. 

As grandes vantagens da orquestração são a clareza analítica do fluxo de negócio, a facilidade de rastreamento do estado global e a capacidade de garantir consistência transacional forte em operações de escrita complexas. O contraponto técnico é o risco de acoplamento excessivo no coordenador, que pode se tornar um gargalo de desempenho e um ponto único de falha quando sobrecarregado.

A **Coreografia**, por sua vez, prescinde de uma autoridade centralizadora. Os serviços operam de maneira autônoma e colaborativa, comunicando-se exclusivamente pela publicação e escuta de eventos de domínio em um canal de mensageria intermediário. Cada participante conhece apenas as suas próprias responsabilidades e reage dinamicamente aos fatos ocorridos no sistema. 

Esse padrão maximiza o desacoplamento e a escalabilidade horizontal, além de proporcionar alta tolerância a falhas temporárias de nós individuais. Por outro lado, a coreografia introduz desafios significativos de observabilidade distribuída: o fluxo de negócio não está escrito em um único ponto do código, a governança exige monitoramento de eventos distribuídos e a gestão de consistência eventual demanda estratégias rigorosas de reconciliação.

No caso do **Paperless-ngx**, o sistema nasceu como uma aplicação Django monolítica projetada para rodar seus fluxos de trabalho através de workers Celery. Ao longo da nossa análise no projeto Capstone, evidenciamos que a aplicação combina esses dois modelos em camadas distintas. Compreender com exatidão onde a orquestração é estritamente necessária para manter a integridade dos dados e onde a coreografia deve ser promovida para viabilizar a extração dos microsserviços de OCR e Busca é o alicerce para uma modernização segura.

---

## 2. Diagnóstico Arquitetural do Paperless-ngx: As Quatro Questões Norteadoras

Para identificar com precisão técnica a convivência entre orquestração e coreografia no ecossistema do Paperless-ngx, analisamos as quatro perguntas fundamentais propostas para esta investigação, confrontando-as com o código-fonte real do projeto.

### 2.1 Existe algum serviço que controla tudo?

A resposta exige distinguir a **coordenação do ciclo de vida documental** da **arquitetura macroscópica do sistema**.

No âmbito do processamento de um documento individual, a resposta é **sim**: existe um controlador central claramente delimitado no código, materializado na classe `ConsumerPlugin` (`src/documents/consumer.py:80-220`). Quando uma tarefa de ingestão é retirada da fila pelo Celery, o `ConsumerPlugin` atua como um autêntico orquestrador sequencial de processo. É ele quem:
1. Valida as condições de contorno e preflight do documento (como tipo MIME e hash MD5 para evitar duplicidades);
2. Aloca e isola o diretório de sandbox temporário no sistema de arquivos;
3. Consulta o registro central `ParserRegistry` (`src/paperless/parsers/registry.py:332-407`) para arbitrar qual parser deve ser acionado;
4. Executa a chamada do parser (seja o Tesseract legado ou a Camada Anticorrupção);
5. Abre uma transação atômica relacional no PostgreSQL via `transaction.atomic` para gravar o modelo `Document` e suas entidades associadas (tags, correspondentes, tipos de documento);
6. Movimenta os arquivos físicos resultantes para os volumes finais de armazenamento;
7. Dispara os sinais de encerramento para acionar a indexação e workflows.

Caso qualquer uma dessas etapas intermediárias lance uma exceção não tratada, é o `ConsumerPlugin` quem intercepta o erro, aborta a transação de banco e executa o *cleanup* defensivo do diretório temporário.

Contudo, ao analisarmos a **arquitetura global do ecossistema**, a resposta torna-se **não**. Não existe um "controlador universal" ou serviço master que supervisione todas as partes da infraestrutura. O servidor web Django atende requisições HTTP de maneira stateless e independente, os workers Celery retiram tarefas concorrentemente à medida que têm capacidade, o banco de dados PostgreSQL gerencia sua própria concorrência ACID e, na topologia modernizada com os microsserviços de OCR e Busca, cada serviço possui seu próprio ciclo de vida e runtime isolados.

### 2.2 Os serviços chamam diretamente uns aos outros?

O projeto exibe uma abordagem híbrida bem definida, na qual chamadas diretas síncronas coexistem com intermediações desacopladas:

* **Onde há chamadas diretas síncronas:**
  * **ACL para o Microsserviço de OCR:** Conforme implementado na Prova de Conceito do Laboratório 3, o pacote `paperless-ocr-acl` (localizado no repositório `ocr`, diretório `packages/paperless-ocr-acl/`) faz uma chamada de rede direta ponto a ponto (`HTTP POST /jobs`) para o microsserviço de OCR, acompanhada de polling de status e recuperação do binário final. Essa invocação é síncrona dentro da perspectiva do worker Celery, pois a transação do documento depende do texto e do PDF retornados para prosseguir.
  * **Web/API para o Mecanismo de Busca:** Quando um usuário realiza uma pesquisa textual na interface SPA, a API do Paperless consulta diretamente o motor Tantivy (ou, no modelo modernizado, a API REST do microsserviço de busca na porta 8081). Essa comunicação é necessariamente direta e síncrona para garantir tempo de resposta imediato na navegação do usuário.
  * **ConsumerPlugin para o Parser Legado:** No código As-Is, o monólito utiliza subprocessos locais (`subprocess.run`) executando binários nativos de Tesseract e Ghostscript diretamente no mesmo espaço de kernel do host.

* **Onde NÃO há chamadas diretas:**
  * **Upload para Ingestão:** A camada Web/API nunca chama o worker de processamento diretamente. Ao receber um upload via `PostDocumentView` (`src/documents/views.py:3467-3535`), ela apenas grava o arquivo em área de staging temporária e enfileira uma mensagem assíncrona no broker. A API não sabe qual nó de worker executará o trabalho nem quando ele terá início.
  * **Gatilhos de Ingestão Externa:** O monitor de pastas locais (`document_consumer`, em `src/documents/management/commands/document_consumer.py:321-374`) e o importador de mensagens IMAP (`paperless_mail`, em `src/paperless_mail/mail.py:1050-1120`) igualmente depositam ponteiros de arquivos no broker de forma desacoplada, sem qualquer comunicação direta com os nós de processamento.

### 2.3 Existem eventos ou filas?

Sim, a arquitetura do Paperless-ngx apoia-se intensamente em eventos e filas em dois níveis distintos:

1. **Mensageria Assíncrona e Filas de Tarefas (Nível de Infraestrutura):**
   * O sistema utiliza o **Valkey / Redis** como message broker central para o Celery.
   * No modelo legado, uma fila comum recebe as tasks de ingestão (`consume_file`), forçando o processamento de OCR a competir por recursos de CPU com tarefas gerais do sistema.
   * Na arquitetura modernizada refinada no Laboratório 4 sob os princípios do 12-Factor App, introduziu-se a **segregação de filas por perfil de carga**:
     * `default_tasks`: Tarefas administrativas e de orquestração rápida;
     * `ocr_jobs`: Processamento visual intensivo de OCR;
     * `search_index_events`: Fila orientada a eventos consumida pelo microsserviço de busca sob o padrão Single-Writer.

2. **Eventos em Memória (Nível de Aplicação - Django Signals):**
   * O monólito faz amplo uso do mecanismo de sinais reativos em processo. O ponto mais crítico é o disparo de `document_consumption_finished` (`src/documents/consumer.py:681-693`).
   * O manipulador desse sinal (`src/documents/signals/handlers.py:1425-1436`) escuta o término da persistência do documento e aciona a indexação textual no Tantivy de forma reativa. O núcleo do `ConsumerPlugin` não precisa conhecer os detalhes de implementação do indexador; ele apenas sinaliza que um fato relevante de negócio ocorreu.

### 2.4 Quem decide o fluxo?

A decisão do fluxo de execução é **compartilhada de forma hierárquica**:

* **Quem decide a transição do ciclo documental:** O `ConsumerPlugin` (`src/documents/consumer.py`). Ele é a autoridade que dita a máquina de estados do documento. Se o reconhecimento de caracteres falhar ou se o arquivo estiver corrompido, é ele quem decide se aciona o fallback para o parser legado ou se cancela a operação e marca a task como `FAILURE`.
* **Quem decide a seleção do motor de processamento:** O `ParserRegistry` (`src/paperless/parsers/registry.py`), com base no tipo MIME do arquivo, na pontuação de compatibilidade calculada (`score`) e nas flags de configuração ativa (como a variável `PAPERLESS_OCR_ACL_ENABLED` introduzida na nossa Prova de Conceito).
* **Quem decide a distribuição e escala do processamento:** O **Message Broker** e o agendador Celery, que distribuem o volume de trabalho entre os workers disponíveis com base no algoritmo de concorrência e prefetch de tarefas.

---

## 3. Mapeamento Canônico: Onde Há Orquestração e Onde Há Coreografia

A coexistência harmoniosa entre orquestração e coreografia não decorre de uma preferência estética, mas sim de restrições de engenharia relacionadas a consistência transacional, isolamento de falhas e concorrência de recursos computacionais.

### 3.1 Onde há Orquestração e Por Quê

#### 1. No Pipeline de Ingestão e Consumo (`ConsumerPlugin`)
* **Localização no Código:** `src/documents/consumer.py:80-220` e `src/documents/tasks.py:185-282` (repositório `paperless`).
* **Por que orquestração?** A persistência de um documento é uma operação crítica de negócio regida por propriedades ACID. A aplicação precisa garantir que o documento original seja arquivado, que o PDF pesquisável com camada OCR seja salvo com checksum validado, que os metadados sejam persistidos no PostgreSQL e que as permissões IAM sejam respeitadas. Se a escrita no banco falhar após o processamento do OCR, ou se a cópia para o storage falhar, o orquestrador executa o rollback atômico e remove os arquivos intermediários órfãos. Deixar essa etapa para uma coreografia solta traria graves riscos de inconsistência entre o banco de dados e o sistema de arquivos.

#### 2. Na Camada Anticorrupção (`paperless-ocr-acl`)
* **Localização no Código:** Pacote `packages/paperless-ocr-acl/` (repositório `ocr`) e método de seleção em `src/documents/consumer.py:477-489` (repositório `paperless`).
* **Por que orquestração?** A ACL atua como uma orquestradora da interação de rede com o serviço externo de OCR. Ela submete a carga útil via `POST /jobs`, gerencia a chave de idempotência (`task_id`), realiza o polling controlado de status até a conclusão e faz o download do binário resultante. Além disso, ela encapsula as decisões de tolerância a falhas: se o microsserviço de OCR estiver fora do ar ou atingir o timeout estipulado, a ACL intercepta o erro e aciona a rota de contingência (*fallback*) para o parser Tesseract local legado. Essa lógica centralizada impede que erros transitórios de rede desestabilizem a aplicação cliente.

#### 3. No Atendimento de Consultas Textuais da Interface Web
* **Localização no Código:** `src/documents/views.py:1010-1047` e `src/documents/models.py:190-198` (repositório `paperless`).
* **Por que orquestração?** Uma consulta de usuário na SPA do Paperless não pode ser assíncrona ou eventual. O backend web recebe os termos de pesquisa, valida o token do usuário contra as tabelas de permissões do IAM, envia a query para o motor de busca, combina os identificadores de documentos retornados com os metadados relacionais e devolve a resposta paginada estruturada em uma única transação síncrona HTTP.

### 3.2 Onde há Coreografia e Por Quê

#### 1. Na Entrada e Enfileiramento de Documentos (Ingestão Inicial)
* **Localização no Código:** `src/documents/views.py:3467-3535` (`PostDocumentView`), `src/documents/management/commands/document_consumer.py:321-374` e `src/paperless_mail/mail.py:1050-1120` (repositório `paperless`).
* **Por que coreografia?** O processamento de OCR e reconhecimento óptico é computacionalmente pesado e pode durar dezenas de segundos ou minutos dependendo da quantidade de páginas. Se o endpoint de upload mantivesse uma conexão síncrona esperando o OCR terminar, as threads do servidor web seriam rapidamente exauridas, causando indisponibilidade geral. Ao publicar o evento de tarefa no broker Valkey/Redis, os pontos de entrada liberam a conexão imediatamente (retornando `200 OK` com o UUID da tarefa). Os workers Celery reagem de forma coreografada, consumindo tarefas conforme sua capacidade ociosa de processamento.

#### 2. Na Indexação de Busca no Sistema Modernizado (`search_index_events`)
* **Localização no Modelo Alvo:** [Diagrama C4 Nível 2 Modernizado](../../Diagrams/C4/C4-Nivel2-Modernizado.md).
* **Por que coreografia?** No sistema legado, a atualização do índice Tantivy ocorria de forma embutida no mesmo processo do worker Celery, disputando travas em arquivos locais de disco (`file locks`). Na modernização, a extração do serviço de busca adota coreografia pura orientada a eventos: ao salvar o documento, o monólito apenas emite um evento na fila `search_index_events`. O Microsserviço de Busca atua como um consumidor assíncrono independente sob o padrão *Single-Writer*, atualizando os segmentos do índice sem travar o worker de ingestão e sem exigir coordenação centralizada.

#### 3. Na Emissão de Sinais Internos Django (`document_consumption_finished`)
* **Localização no Código:** `src/documents/consumer.py:681-693` e `src/documents/signals/handlers.py:800-824` (repositório `paperless`).
* **Por que coreografia?** O uso do padrão Observer nativo do Django permite que múltiplos módulos periféricos (disparo de notificações por e-mail, avaliação de regras automáticas de fluxos de trabalho e indexação) reajam à criação de um novo documento sem poluir o código central do `ConsumerPlugin`. Cada listener decide se tem interesse no evento e executa sua lógica de forma independente.

---

## 4. Tabela Obrigatória de Componentes e Padrões de Integração

A tabela a seguir consolida o inventário arquitetural das partes do sistema, classificando seus respectivos padrões e fundamentando as razões técnicas que sustentam cada escolha:

| Parte do Sistema | Padrão Adotado | Justificativa Arquitetural |
| :--- | :--- | :--- |
| **Pipeline de Ingestão e Consumo (`ConsumerPlugin`)** | **Orquestração** | Exige coordenação sequencial rigorosa e transação atômica (`transaction.atomic`) no banco de dados e no sistema de arquivos. O orquestrador central é o único capaz de realizar *rollback* completo e limpeza de sandbox temporário em caso de falha. |
| **Camada Anticorrupção (`paperless-ocr-acl`)** | **Orquestração** | Atua como coordenador do ciclo de vida da requisição HTTP contra o serviço remoto: gerencia envio multipart, rastreia idempotência pelo `task_id`, faz *polling* de status, baixa o artefato final e decide pelo acionamento do *fallback* local. |
| **Pontos de Entrada e Ingestão Inicial (`PostDocumentView`, Pasta, E-mail)** | **Coreografia** | Desacopla a recepção rápida de arquivos do processamento pesado de CPU. As origens publicam mensagens assíncronas no broker Valkey/Redis sem travar o servidor web, e os workers reagem livremente conforme sua capacidade. |
| **Indexação de Busca Legada (Sinais Django)** | **Coreografia (In-Process)** | Utiliza o padrão Observer interno (`document_consumption_finished`) para acionar o manipulador do Tantivy sem que o pipeline central precise conhecer as regras e estruturas internas do motor de indexação. |
| **Pipeline de Busca Modernizado (`search_index_events`)** | **Coreografia (Event-Driven)** | O monólito emite eventos de atualização de documento em canal segregado do broker. O Microsserviço de Busca consome a fila de forma autônoma como *Single-Writer*, eliminando contenção de disco e travas compartilhadas. |
| **Consultas de Busca do Usuário (Web UI → Search Service)** | **Orquestração** | Fluxo estritamente síncrono que valida permissões de usuário no IAM do PostgreSQL, consulta o serviço de busca na porta 8081, enriquece os resultados relacionais e retorna a lista formatada para a interface SPA. |

* **Link para a Documentação Oficial do Projeto:** [`Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md`](../../Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md) e [`Diagrams/C4/C4-Nivel2-Modernizado.md`](../../Diagrams/C4/C4-Nivel2-Modernizado.md).

---

## 5. Modelagem do Sistema Legado: O Domínio da Orquestração Monolítica (As-Is)

### Pergunta Principal: O que acontece quando o usuário faz upload no sistema antigo?

No sistema legado do Paperless-ngx, o fluxo de ingestão desencadeado pelo upload é caracterizado por um **fluxo estritamente linear**, com **pouca divisão em serviços independentes** e dominado por **comunicação direta e síncrona** in-process:

1. O usuário submete o arquivo binário via HTTP POST (`multipart/form-data`) para a camada web (`PostDocumentView`).
2. A API valida a autenticação básica, grava o arquivo imediatamente no disco local temporário (`SCRATCH_DIR`) e enfileira uma tarefa Celery (`consume_file`) no broker Valkey/Redis, retornando o UUID da tarefa para o cliente.
3. Um worker Celery retira a tarefa e entrega a execução para o `ConsumerPlugin`. A partir desse instante, o `ConsumerPlugin` atua exatamente como um **orquestrador de saga centralizado** (conforme demonstrado no modelo clássico de saga por orquestração):
   - Aloca o sandbox isolado em disco local;
   - Consulta o `ParserRegistry` para determinar o parser compatível;
   - Aciona o `RasterisedDocumentParser`, que executa subprocessos locais de Tesseract e OCRmyPDF diretamente no processador e na memória do mesmo contêiner;
   - Aguarda a conclusão síncrona do OCR para obter o texto extraído e o PDF gerado;
   - Abre uma transação atômica relacional (`transaction.atomic`) no PostgreSQL para persistir o registro do documento, metadados e permissões;
   - Grava fisicamente os arquivos definitivos no sistema de arquivos local (`originals`, `archive`, `thumbnails`);
   - Emite o sinal Django `document_consumption_finished`, cuja reação aciona o manipulador embutido do Tantivy para gravar no índice invertido no disco do mesmo nó;
   - Finaliza o sandbox e encerra a tarefa.

O diagrama de sequência a seguir detalha essa dinâmica linear e orquestrada:

```mermaid
%%{init: {"sequence": {"mirrorActors": false, "messageSpacing": 35}, "themeVariables": {"fontSize": "14px"}}}%%
sequenceDiagram
    autonumber
    actor User as Usuário / Cliente
    participant Web as Web / API (Django)
    participant Broker as Broker Valkey/Redis (Celery)
    participant Worker as Worker Celery (ConsumerPlugin)
    participant Registry as ParserRegistry
    participant Tess as Tesseract / OCRmyPDF (Subprocesso)
    participant DB as PostgreSQL (ORM Django)
    participant Storage as Storage Local (Filesystem)
    participant Signal as Sinais Django / Tantivy

    Note over User,Web: Fase de Entrada (Despacho Inicial)
    User->>Web: POST /api/documents/post_document/ (Multipart)
    Web->>Storage: Grava arquivo temporário em SCRATCH_DIR
    Web->>Broker: Publica task consume_file(path, task_id)
    Web-->>User: Retorna 200 OK com Task UUID

    Note over Broker,Worker: Fase de Despacho
    Broker->>Worker: Entrega task de consumo para worker disponível

    Note over Worker,Storage: Fase de Orquestração Monolítica Centralizada
    activate Worker
    Worker->>Worker: Cria diretório sandbox isolado da tarefa
    Worker->>Registry: Consulta parser compatível por MIME e Score
    Registry-->>Worker: Retorna RasterisedDocumentParser
    
    Worker->>Tess: Executa subprocesso local Tesseract/OCRmyPDF
    activate Tess
    Note over Tess: Comunicação direta · Processamento pesado de CPU no mesmo nó
    Tess-->>Worker: Retorna texto extraído e PDF de arquivo
    deactivate Tess

    Worker->>DB: Abre transaction.atomic e persiste Document e metadados
    DB-->>Worker: Confirma gravação relacional

    Worker->>Storage: Move arquivos para diretórios definitivos (archive/originals)
    Storage-->>Worker: Checksum SHA-256 e gravação confirmados

    Note over Worker,Signal: Coreografia Interna em Memória
    Worker->>Signal: Dispara sinal document_consumption_finished
    activate Signal
    Signal->>Signal: Manipulador do Tantivy atualiza índice em disco
    deactivate Signal

    Worker->>Worker: Limpa diretório sandbox temporário
    deactivate Worker
```

### Análise Crítica do Fluxo Legado
O fluxo linear evidencia os gargalos clássicos do monólito: embora a orquestração centralizada pelo `ConsumerPlugin` proporcione fácil entendimento e controle atômico sobre o ciclo de vida do documento, ela acopla todas as dependências no mesmo runtime. O worker fica sobrecarregado com operações heterogêneas (I/O de rede, gravação em banco, I/O intensivo de disco e computação gráfica pesada do Tesseract). Uma falha ou lentidão no OCR degrada imediatamente a taxa de ingestão de novos arquivos.

* **Link para a Documentação Oficial do Projeto (Fluxo Legado):** [`Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md#3-diagramas-do-sistema-legado-as-is`](../../Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md).

---

## 6. Modelagem do Sistema Modernizado: O Equilíbrio entre Orquestração e Coreografia (To-Be)

### Pergunta Principal: O que acontece no sistema modernizado?

Na arquitetura modernizada orientada aos princípios do 12-Factor App, o processamento de um upload passa a adotar uma **separação estrita de responsabilidades**, comunicação rica baseada em **eventos assíncronos** e uma **integração transparente com o sistema legado** mediada pela Camada Anticorrupção:

1. **Recepção e Desacoplamento:** O usuário faz upload na Web/API, que deposita a tarefa na fila `default_tasks` do broker. A API não trava nem aguarda o processamento de imagens.
2. **Orquestração Local Preservada:** O worker de ingestão Celery retira a tarefa e executa o `ConsumerPlugin`. Este orquestrador mantém o controle sobre regras de negócio, permissões e transações de banco.
3. **Delegação via Strangler Fig (ACL):** Em vez de invocar o binário nativo do Tesseract local, o `ConsumerPlugin` delega o trabalho para a `Anti-Corruption Layer (ACL)`. A ACL orquestra a chamada externa HTTP REST contra o Microsserviço de OCR independente (porta 8080), enviando o binário, monitorando o status e baixando o PDF resultante. Caso o serviço remoto falhe, a ACL aciona o fallback para o Tesseract local de contingência.
4. **Coreografia Orientada a Eventos na Busca:** Ao salvar o documento no banco de dados e no Object Storage (S3/MinIO), o monólito **não trava** atualizando índices locais em disco. Ele simplesmente **emite um evento** na fila especializada `search_index_events`.
5. **Consumo Autônomo e Reativo:** O Microsserviço de Busca consome a fila de eventos de forma assíncrona sob o padrão *Single-Writer*, indexando o documento no Tantivy sem concorrer por CPU ou travas de arquivos com o processo de ingestão.
6. **Consultas Independentes:** As pesquisas de usuários na interface web passam a ser atendidas por consultas diretas à API REST do serviço de busca (porta 8081, padrão *Multi-Reader*), com enriquecimento das permissões IAM pelo monólito.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 260, "nodeSpacing": 45, "rankSpacing": 50}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart TB
    user(["<b>Usuário / Cliente</b><br/>[SPA Angular ou API]"])

    subgraph MONOLITO["<b>Paperless-ngx — Monólito Modular</b>"]
        direction TB
        web["<b>Web / API</b><br/>[Django / DRF]<br/>Valida IAM, autenticação e sessão"]
        
        subgraph WORKER["Worker de Ingestão Celery"]
            direction TB
            consumer["<b>ConsumerPlugin</b><br/>[Orquestrador de Negócio]<br/>Controla transação, permissões e ciclo de vida"]
            acl["<b>Anti-Corruption Layer (ACL)</b><br/>[Orquestrador de Rede]<br/>Contrato v1, polling, idempotência e fallback"]
            tess_fallback["<b>OCR Legado Local</b><br/>[Mecanismo de Rollback / Contingência]"]
        end
    end

    subgraph BROKER_SYS["<b>Message Broker (Valkey / Redis)</b>"]
        direction LR
        q_default[("<b>Fila: default_tasks</b><br/>[Tarefas de Ingestão e Sistema]")]
        q_ocr[("<b>Fila: ocr_jobs</b><br/>[Processamento Pesado de Imagem]")]
        q_search[("<b>Fila: search_index_events</b><br/>[Eventos de Indexação]")]
    end

    subgraph BACKING_SERVICES["<b>Recursos de Apoio (Backing Services)</b>"]
        direction LR
        db[("<b>PostgreSQL</b><br/>[Metadados e IAM]")]
        storage[("<b>Object Storage (S3 / MinIO)</b><br/>[Originais e Arquivos]")]
    end

    subgraph SERVICES["<b>Microsserviços Desacoplados</b>"]
        direction TB
        ocr_service["<b>Microsserviço de OCR</b><br/>[FastAPI + Tesseract / Porta 8080]<br/>Processamento stateless e imagem isolada"]
        search_service["<b>Microsserviço de Busca</b><br/>[Tantivy Engine / Porta 8081]<br/>Single-Writer para eventos / Multi-Reader para queries"]
    end

    %% Fluxos de Usuário
    user -- "1. Upload de documento<br/>[HTTPS POST]" --> web
    user -- "8. Pesquisa textual autorizada<br/>[HTTPS GET]" --> web

    %% Coreografia de Entrada
    web -- "2. Publica task consume_file" --> q_default
    q_default -. "3. Despacha task" .-> consumer

    %% Orquestração do ConsumerPlugin
    consumer -- "4. Seleciona parser e delega" --> acl
    acl -. "Fallback se serviço falhar" .-> tess_fallback
    
    %% Orquestração da ACL com o Microsserviço de OCR
    acl == "5. Contrato REST v1 (Porta 8080)<br/>POST job · Polling status · GET artifact" ==> ocr_service
    ocr_service -. "Consumo autônomo da fila" .- q_ocr

    %% Persistência Orquestrada
    consumer -- "6. transaction.atomic (ORM)" --> db
    consumer -- "6. Persiste binários" --> storage

    %% Coreografia de Busca
    consumer -- "7. Publica evento de conclusão" --> q_search
    q_search -. "Consome eventos (Single-Writer)" .-> search_service

    %% Consulta de Busca Orquestrada
    web -- "8. Consulta síncrona HTTP GET" --> search_service

    %% Estilos
    classDef person fill:#08427b,stroke:#052e56,color:#fff
    classDef container fill:#1168bd,stroke:#0b4884,color:#fff
    classDef comp fill:#85bbf0,stroke:#5d82a8,color:#000
    classDef acl fill:#f5a623,stroke:#b57a12,color:#000
    classDef broker fill:#5c6b73,stroke:#2b2d42,color:#fff
    classDef modern fill:#107c41,stroke:#0b5a2f,color:#fff
    classDef backing fill:#34495e,stroke:#2c3e50,color:#fff

    class user person
    class web,consumer container
    class tess_fallback comp
    class acl acl
    class q_default,q_ocr,q_search broker
    class db,storage backing
    class ocr_service,search_service modern

    style MONOLITO fill:#ffffff,stroke:#1168bd,stroke-width:2px,stroke-dasharray: 6 4,color:#0b4884
    style WORKER fill:#eef5fc,stroke:#1168bd,stroke-dasharray: 4 3,color:#000
    style BROKER_SYS fill:#f8f9fa,stroke:#6c757d,stroke-dasharray: 4 3,color:#000
    style SERVICES fill:#ffffff,stroke:#107c41,stroke-width:2px,color:#0b5a2f
```

### 6.1 Diagrama de Sequência Completo — Upload de Documento no Sistema Modernizado (To-Be)

Atendendo ao critério da rubrica de avaliação (*"Diagrama de sequência claro e completo, com todos os atores e serviços (legacy + modern) corretamente representados"*), o diagrama de sequência a seguir detalha passo a passo a interação temporal entre o usuário, os componentes legados do monólito (`Web/API`, `ConsumerPlugin`, `PostgreSQL`) e os componentes modernizados (`paperless-ocr-acl`, `Microsserviço de OCR`, filas segregadas no `Valkey/Redis`, `Object Storage` e `Microsserviço de Busca`):

```mermaid
%%{init: {"sequence": {"mirrorActors": false, "messageSpacing": 32}, "themeVariables": {"fontSize": "14px"}}}%%
sequenceDiagram
    autonumber
    actor User as Usuário / Frontend SPA
    participant Web as Web / API Legada (Django)
    participant QDef as Broker Valkey (default_tasks)
    participant Worker as Worker Legado (ConsumerPlugin)
    participant ACL as Camada ACL (paperless-ocr-acl)
    participant OCR as Microsserviço de OCR (Porta 8080)
    participant DB as PostgreSQL (Metadados & IAM)
    participant S3 as Object Storage (S3 / MinIO)
    participant QSearch as Broker Valkey (search_index_events)
    participant Search as Microsserviço de Busca (Porta 8081)

    Note over User,QDef: 1. Coreografia de Entrada (Upload Não-Bloqueante)
    User->>Web: POST /api/documents/post_document/ (Multipart PDF/PNG/JPG)
    activate Web
    Web->>Web: Autentica usuário (IAM Django) e gera task_id (UUID)
    Web->>S3: Armazena arquivo bruto em staging temporário
    Web->>QDef: Publica comando assíncrono consume_file(task_id, doc_ref)
    Web-->>User: 200 OK {"task_id": "<uuid>"}
    deactivate Web

    Note over QDef,OCR: 2. Orquestração do Pipeline e Mediação via ACL (Strangler Fig)
    QDef--)Worker: Entrega task consume_file ao Worker de Ingestão
    activate Worker
    Worker->>Worker: Preflight (MIME type, MD5 deduplication) e leitura de feature flags
    Worker->>Worker: route_to_acl_if_eligible() seleciona ACLDocumentParser
    Worker->>ACL: parse(document_path, mime_type, task_id)
    activate ACL
    ACL->>ACL: Valida tamanho (<= 10 MiB), MIME e monta headers (Bearer, Idempotency-Key, X-Correlation-ID)

    ACL->>OCR: POST /v1/ocr-jobs (Multipart file + options JSON)
    activate OCR
    OCR->>OCR: Valida token HMAC, verifica cache de idempotência por fingerprint SHA-256
    OCR->>OCR: Inicia processamento assíncrono em background (OCRmyPDF + Tesseract / Achata canal alfa)
    OCR-->>ACL: 202 Accepted {"operation_id": "op_...", "status": "running"}

    loop Polling com Backoff Exponencial (100ms -> 2s, respeita Retry-After)
        ACL->>OCR: GET /v1/ocr-jobs/{operation_id}
        OCR-->>ACL: 200 OK {"status": "running" | "completed", "result": {...}}
    end

    ACL->>OCR: GET /v1/ocr-jobs/{operation_id}/artifacts/searchable_pdf
    OCR-->>ACL: 200 OK (Stream application/pdf + Header Digest: sha-256=...)
    deactivate OCR

    ACL->>ACL: Verifica integridade (%PDF- header, byte_length e SHA-256 Digest)
    ACL-->>Worker: Retorna texto extraído validado e caminho do PDF pesquisável
    deactivate ACL

    Note over Worker,S3: 3. Orquestração Transacional de Persistência (Unit of Work)
    Worker->>DB: Abre transaction.atomic() e grava Document + Tags + Permissões IAM
    activate DB
    DB-->>Worker: Confirma commit relacional
    deactivate DB
    Worker->>S3: Persiste documento original e PDF pesquisável definitivos

    Note over Worker,Search: 4. Coreografia Orientada a Eventos para Indexação de Busca
    Worker-)QSearch: Publica evento DocumentConsumptionFinished(doc_id, text, metadata, acl_perms)
    Worker->>DB: Marca PaperlessTask como SUCCESS e encerra sandbox
    deactivate Worker

    QSearch--)Search: Consome evento assíncrono (Padrão Single-Writer, sem disputa de lock)
    activate Search
    Search->>Search: Atualiza segmentos do índice invertido Tantivy dedicado
    deactivate Search

    Note over User,Search: 5. Orquestração Síncrona na Consulta do Usuário
    User->>Web: GET /api/documents/?query=contrato
    activate Web
    Web->>DB: Valida escopo de permissões RBAC do usuário (django-guardian)
    Web->>Search: GET /v1/search?q=contrato&allowed_ids=... (Porta 8081 - Multi-Reader)
    activate Search
    Search-->>Web: 200 OK (Lista ranqueada de IDs, scores e highlights)
    deactivate Search
    Web->>DB: Enriquece metadados relacionais dos documentos retornados
    Web-->>User: 200 OK (JSON paginado para exibição na SPA)
    deactivate Web
```

* **Link para a Documentação Oficial do Projeto (Fluxo Modernizado):** [`Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md#4-diagramas-do-sistema-modernizado-to-be`](../../Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md) e [`Diagrams/C4/C4-Nivel3-Fase1-OCR.md`](../../Diagrams/C4/C4-Nivel3-Fase1-OCR.md).

---

## 7. Comparação Final: Respostas às Questões Críticas da Modernização

A partir da análise comparativa entre os modelos As-Is e To-Be, respondemos objetivamente às três perguntas fundamentais levantadas pelo roteiro da disciplina:

### 7.1 Qual sistema é mais acoplado?
**O Sistema Legado (As-Is).**
No modelo legado, existe um acoplamento temporal, de plataforma e de infraestrutura extremamente forte. O mesmo nó de worker Celery precisa conter em sua imagem Docker todas as dependências nativas de OCR (Tesseract, OCRmyPDF, Ghostscript, Unpaper), os drivers de banco PostgreSQL e o motor compilado Tantivy. Além disso, o processamento ocorre via chamadas bloqueantes de subprocesso no sistema operacional e gravação em discos compartilhados. Caso qualquer uma dessas dependências falhe ou consuma 100% da CPU, todo o ciclo de consumo de documentos do Paperless-ngx é paralisado.

No sistema modernizado, o acoplamento é drásticamente reduzido: o monólito comunica-se com o OCR através de um contrato REST HTTP v1 agnóstico e com a busca através de mensagens/eventos assíncronos no broker.

### 7.2 Onde há mais escalabilidade?
**O Sistema Modernizado (To-Be).**
A escalabilidade do sistema legado é limitada e ineficiente: para escalar o processamento de OCR, é necessário replicar instâncias completas do contêiner monolítico do Paperless-ngx, desperdiçando memória com o servidor web e o runtime do Django em cada réplica. Além disso, múltiplos processos disputam travas de escrita (`file locks`) no mesmo volume de índice do Tantivy, gerando contenção severa.

No sistema modernizado, as filas segregadas (`ocr_jobs` e `search_index_events`) viabilizam **escalabilidade horizontal elástica e independente**:
- O serviço de OCR pode ser escalado de 1 para 10 réplicas durante picos de digitalização sem alterar o monólito;
- O serviço de busca adota o padrão *Single-Writer* para eventos e *Multi-Reader* para consultas HTTP, eliminando contenções de disco;
- O armazenamento de arquivos migra para Object Storage compatível com S3, permitindo crescimento ilimitado sem gargalos de filesystem local.

### 7.3 Onde o fluxo é mais claro?
**O fluxo é mais explícito e fácil de rastrear visualmente no Sistema Legado (As-Is), porém é mais sustentável e resiliente no Sistema Modernizado (To-Be).**
Em termos de clareza imediata de código, o sistema legado é simples de compreender porque segue um modelo imperativo e linear dentro de um único método Python (`ConsumerPlugin.consume_file`). Qualquer desenvolvedor consegue ler o arquivo sequencialmente do topo à base para saber a ordem dos acontecimentos.

Por outro lado, essa simplicidade aparente oculta uma fragilidade sistêmica: não há isolamento de falhas. No sistema modernizado, o fluxo torna-se distribuído e baseado em eventos reativos. Embora exija ferramentas adequadas de observabilidade (como identificadores de correlação `correlation_id` e tracing distribuído), ele torna o comportamento de cada subsistema autônomo, testável isoladamente e transparente para a evolução da arquitetura.

---

## 8. Guia Prático para a Simulação Scrum (Sprint Review, Retrospective e Refinement)

Com base nas diretrizes práticas da disciplina, a equipe consolidou o seguinte roteiro de preparação para as sessões de simulação ágil:

### 8.1 Sprint Review (Atividade Principal de Apresentação)
* **Objetivo da Sprint:** Diagnosticar os padrões de orquestração e coreografia no legado, modelar os diagramas As-Is e To-Be e validar a integração da Camada Anticorrupção (ACL) com o protótipo de OCR.
* **Funcionalidades Desenvolvidas:**
  1. Mapeamento canônico dos pontos de integração e segregação das fronteiras transacionais;
  2. Implementação da Prova de Conceito da ACL (`packages/paperless-ocr-acl/`) e do serviço simulado `services/ocr-mock/`;
  3. Suíte de testes automatizados de contrato OpenAPI 3.1.0 e integração E2E com o `ConsumerPlugin`;
  4. Diagnóstico completo de orquestração vs. coreografia e modelagem dos diagramas Mermaid.
* **Roteiro da Demonstração Prática (Live Demo):**
  1. Submissão de um documento PDF via upload no Paperless-ngx com a flag `PAPERLESS_OCR_ACL_ENABLED=true`;
  2. Demonstração dos logs do worker evidenciando a interceptação da chamada pela ACL;
  3. Exibição do payload transmitido via rede HTTP REST para o contêiner `ocr-mock`;
  4. Verificação da recuperação do texto e exibição do documento final integrado na interface web do Paperless.
* **O que foi concluído vs. O que ficou pendente:**
  - *Concluído:* Isolamento da fronteira de rede, contrato HTTP v1, tolerância a falhas na ACL e documentação arquitetural completa.
  - *Pendente (Próximas Sprints):* Implementação do motor real Tesseract dentro do microserviço de OCR (substituindo o Mock) e extração da fila dedicada de eventos de busca para a Fase 2.

### 8.2 Sprint Retrospective
* **O que funcionou bem:** O uso do Strangler Fig Pattern permitiu validar a extração do OCR com zero alterações nas regras de negócio de IAM do monólito.
* **Pontos de atenção:** A coordenação síncrona na ACL exige monitoramento rigoroso de timeouts e circuit breaker para evitar retenção excessiva de workers Celery caso o OCR fique lento.

### 8.3 Sprint Refinement
* Refinamento das histórias de usuário para a substituição do container Mock pelo microserviço real de OCR com FastAPI e Tesseract dedicado (porta 8080).
* Definição dos critérios de aceitação para métricas de observabilidade estruturada (tempo por página e taxa de erro).

---

## 9. Síntese Arquitetural e Recomendações para o Capstone

A análise conduzida nesta atividade comprova que uma modernização de sucesso não consiste em adotar cegamente um único padrão arquitetural, mas em saber dosar com precisão os pontos fortes da orquestração e da coreografia.

Para o avanço das **Fases 1 (OCR)** e **2 (Search)** do projeto Capstone, o grupo consolida as seguintes diretrizes de engenharia:

1. **Preservar a Orquestração do ConsumerPlugin no Monólito:** A governança sobre usuários, grupos, permissões e integridade relacional do documento deve permanecer centralizada no monólito Django. Isso respeita a restrição de que o IAM não deve ser redesenhado do zero, mantendo o controle transacional em um único ponto confiável.
2. **Encapsular a Orquestração de Rede na Camada Anticorrupção:** Toda a complexidade decorrente de latência de rede, timeouts, retries e conversão de contratos deve permanecer contida no pacote `paperless-ocr-acl`. O núcleo do Paperless-ngx deve continuar interagindo apenas com o `ParserProtocol`, de modo que a substituição do OCR local pelo serviço remoto seja absolutamente transparente.
3. **Consolidar a Coreografia para os Eventos de Busca:** A migração do subsistema de busca na Fase 2 deve aproveitar plenamente a fila de eventos `search_index_events`. Ao transformar a escrita no índice em uma rotina coreografada assíncrona, eliminamos definitivamente a contenção de disco e travas compartilhadas no monólito, viabilizando a futura substituição do Tantivy por soluções elásticas de mercado caso a demanda corporativa exija.
4. **Governança com Base no Strangler Fig Pattern:** A coexistência demonstrada nos diagramas permite ligar e desligar a migração via flags de ambiente (`PAPERLESS_OCR_ACL_ENABLED`), viabilizando validação contínua, testes A/B de precisão de OCR e garantia de reversão sem riscos para o ambiente de produção.

---

## 10. Participação e Reflexão Crítica da Equipe

### 10.1 Consenso do Grupo: REST vs. Eventos vs. Padrão Híbrido no Capstone
Ao avaliar qual padrão de comunicação é mais adequado para os módulos de **OCR** e **Search** no Paperless-ngx, a equipe concluiu que uma **arquitetura híbrida (Orquestração + Coreografia)** é estritamente superior à adoção isolada de REST síncrono ou mensageria pura:
- **No OCR (Orquestração Assíncrona via ACL + REST `202 Accepted`):** O `ConsumerPlugin` do legado exige o texto extraído e o PDF/A pesquisável antes de efetivar o `transaction.atomic()` no PostgreSQL. Por isso, a `paperless-ocr-acl` orquestra o ciclo via REST Assíncrono (`POST /v1/ocr-jobs` → `202 Accepted`, seguido de polling com backoff exponencial de `100ms` a `2s`, `Idempotency-Key` e validação de `Digest: sha-256`), mantendo a transação sob controle do monólito e isolando o processamento pesado de CPU (`OCRmyPDF` + `Tesseract`) em um contêiner dedicado.
- **No Search (Coreografia Event-Driven na Escrita + Orquestração REST na Leitura):** Na indexação pós-consumo, o uso de eventos assíncronos na fila `search_index_events` permite que o Microsserviço de Busca opere como *Single-Writer*, erradicando as travas de arquivo (*file locks*) do Tantivy. Já na consulta do usuário pela interface SPA, a comunicação HTTP REST síncrona na porta `8081` (*Multi-Reader*) garante baixa latência com filtragem de permissões RBAC pelo monólito.

### 10.2 Reflexões Individuais e Contribuições na Semana 5

* **Eduardo Nascimento:** Liderou a investigação arquitetural das quatro questões norteadoras de coordenação no Paperless-ngx, o mapeamento canônico dos padrões de orquestração e coreografia no código-fonte (`ConsumerPlugin`, `ParserRegistry`, `PostDocumentView`, sinais Django) e a construção dos diagramas de interação do sistema legado e modernizado. Refletiu que o principal aprendizado foi perceber que o `ConsumerPlugin` funciona como um *Saga Orchestrator* local indispensável para garantir a atomicidade entre PostgreSQL e armazenamento físico.
* **Rafael Macedo:** Liderou a modelagem do diagrama de sequência completo do fluxo modernizado (`To-Be`), a documentação oficial de fluxos em `Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md`, a estruturação da simulação Scrum (Review, Retrospective e Refinement) e a gestão ágil da Sprint 5. Destacou que a combinação de *Strangler Fig* com *Anti-Corruption Layer* permite evoluir a infraestrutura sem comprometer o modelo de permissões IAM (`django-guardian`) do sistema legado.
* **Marcus Cabral:** Liderou a evolução técnica da Fase 2 no repositório `ocr`, implementando o motor real plugável (`OCRmyPDF` + `Tesseract` ao lado do `mock`), o tratamento de imagens RGBA com achatamento de canal alfa via Pillow, o processamento assíncrono real em background (`202 Accepted`), o catálogo padronizado de erros no `openapi.json` e a política de retry com backoff exponencial na ACL. Ressaltou na reflexão que manter o contrato OpenAPI 3.1.0 inalterado durante a troca do motor Mock pelo Tesseract real comprovou na prática o valor do desacoplamento via ACL.
* **André Figueira:** Conduziu os testes integrados e a validação dos fluxos de comunicação e contratos OpenAPI para o *Capstone Mid Term*, verificando a aderência entre os diagramas de sequência (Frontend SPA → Web/API → ACL → Microsserviço OCR) e o comportamento real dos contêineres. Refletiu sobre a importância dos testes de contrato e da verificação criptográfica (`SHA-256 Digest`) para evitar corrupção silenciosa de artefatos PDF em chamadas de rede.
* **Allisia França:** Atuou na consolidação da análise arquitetural acumulativa (Semanas 01 a 05) para o *Capstone Mid Term*, articulando os trade-offs entre monólito e microsserviços, a aplicação dos 12 Fatores e a justificativa do modelo híbrido de comunicação para OCR e Search. Destacou como a separação entre filas de comando (`ocr_jobs`) e filas de eventos (`search_index_events`) resolve simultaneamente os gargalos de CPU e de concorrência de disco.

---

## 11. Rastreabilidade e Referências

* **Diretrizes Gerais do Projeto:** `capstone.md`
* **Documentação Oficial de Fluxos (Legado vs. Moderno):** [Fluxos de Interação e Sequência — Upload e Processamento](../../Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md)
* **Laboratório 3 — Atividade 1:** [Inventário e Mapeamento do OCR Legado](../Lab3/Lab1-Atv1.md)
* **Laboratório 3 — Atividade 2:** [Prova de Conceito da Anti-Corruption Layer (ACL)](../Lab3/Lab3-Atv2.md)
* **Laboratório 3 — Atividade 3:** [Planejamento de Migração Segura e Incremental](../Lab3/Lab3-Atv3.md)
* **Laboratório 4 — Atividade 1:** [Diagnóstico dos 12 Fatores no Paperless-ngx](../Lab4/Lab4-Atv1.md)
* **Laboratório 4 — Atividade 2:** [Arquitetura de Alto Nível dos Contêineres Modernizados](../Lab4/Lab4-Atv2.md)
* **Diagrama C4 Nível 2 Formal (PoC ACL):** [Paperless-ngx, ACL e OCR Mock](../../Diagrams/C4/C4-Nivel2-OCR-ACL.md)
* **Diagrama C4 Nível 2 Formal (Modernizado 12-Factor):** [Arquitetura Modernizada 12-Factor](../../Diagrams/C4/C4-Nivel2-Modernizado.md)
* **Diagrama C4 Nível 3 Formal (Fase 1 OCR):** [Componentes C3 — Fase 1 OCR](../../Diagrams/C4/C4-Nivel3-Fase1-OCR.md)
* **Especificação SDD (Repositório OCR):** `docs/00-sdd.md`


