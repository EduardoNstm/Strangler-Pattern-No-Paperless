---
title: Lab3 Atv1
---
# Laboratório 3 — Atividade #1: Mapeamento de Pontos de Integração e Fronteiras do Módulo OCR

> **Repositórios e Branches:** `grupo2/paperless` e `grupo2/ocr` (branch `feature/lab3-ocr-acl-poc`)

---

## 1. Introdução e Objetivos da Atividade

No âmbito da evolução arquitetural do Paperless-ngx, este documento consolida a investigação técnica e o mapeamento aprofundado realizados pelo grupo para compreender o acoplamento do processamento de OCR no monólito. O Paperless-ngx é uma solução madura de gerenciamento eletrônico de documentos, cujo núcleo foi projetado originalmente como uma aplicação Django monolítica com dependências intrínsecas entre orquestração, regras de negócio e infraestrutura do sistema operacional.

O processo de reconhecimento óptico de caracteres (OCR) representa uma das cargas de trabalho mais críticas e computacionalmente pesadas do sistema. Ele envolve a manipulação de binários complexos (PDFs com múltiplas páginas, digitalizações ruidosas, imagens em alta resolução), dependências nativas de sistema operacional (como Tesseract OCR, Ghostscript, OCRmyPDF e qpdf) e subprocessos que competem diretamente por CPU e memória com as rotinas web e tarefas assíncronas da aplicação.

Para viabilizar uma evolução tecnológica sustentável, a equipe definiu os seguintes objetivos centrais nesta atividade:

1. **Compreensão Aprofundada da Integração do OCR:** Mapear em nível de código-fonte como o módulo de OCR interage com as demais camadas do Paperless-ngx, identificando interfaces síncronas, assíncronas, chamadas ORM, sinais e acesso a disco.
2. **Delimitação de Fronteiras e Dependências:** Identificar com precisão os limites funcionais, técnicos, de dados, de segurança e de sistema de arquivos que amarram o OCR ao monólito, avaliando o impacto e o esforço de desacoplamento de cada elemento.
3. **Plano de Migração Incremental (Strangler Fig):** Desenvolver uma estratégia estruturada para estrangular gradualmente o OCR legado em favor de um microsserviço independente, eliminando riscos de interrupção e assegurando total paridade funcional por meio de uma Anti-Corruption Layer (ACL).

---

## 2. Visão Geral da Arquitetura e o Ciclo de Vida do Dado

Antes de detalhar os pontos específicos de integração, é fundamental compreender a jornada completa do documento através das camadas do sistema. No Paperless-ngx, o OCR não opera como um utilitário isolado; ele é uma etapa central dentro do pipeline contínuo de ingestão de documentos.

```mermaid
flowchart TD
    subgraph Ingestao["1. Ingestão e Enfileiramento"]
        A1["Upload Web / API REST<br/>(PostDocumentView)"] --> B["Staging / SCRATCH_DIR<br/>(Arquivo temporário em disco)"]
        A2["Consumo de Pasta<br/>(document_consumer)"] --> B
        A3["Importação de E-mail<br/>(paperless_mail)"] --> B
        B --> C["Broker Celery (Redis/Valkey)<br/>Task consume_file(Path)"]
    end

    subgraph Processamento["2. Orquestração e Reconhecimento (Worker)"]
        C --> D["Worker Celery<br/>ConsumerPlugin"]
        D --> E["ParserRegistry<br/>(Lookup por MIME e Score)"]
        E -->|Rota Legada| F1["RasterisedDocumentParser<br/>(Tesseract / OCRmyPDF local)"]
        E -->|Rota Strangler Fig| F2["Anti-Corruption Layer (ACL)<br/>(Chamada HTTP ao Microsserviço)"]
        F1 --> G["Texto Extraído + PDF Pesquisável"]
        F2 --> G
    end

    subgraph Persistencia["3. Persistência e Pós-Processamento"]
        G --> H["ORM Django (PostgreSQL)<br/>transaction.atomic"]
        G --> I["Storage / Filesystem<br/>(Original, Archive, Thumbnail)"]
        H --> J["Sinais Django<br/>(document_consumption_finished)"]
        J --> K["Índice Textual Tantivy<br/>(Indexação para Busca)"]
    end

    subgraph Consulta["4. Descoberta e Exibição"]
        L["Usuário / Frontend SPA"] --> M["API REST / Search View"]
        M --> H
        M --> K
    end
```

### As Quatro Fronteiras Críticas de Payload de Dados

Um dos resultados mais importantes da investigação de engenharia reversa foi a distinção explícita entre as quatro fronteiras de payload por onde os dados trafegam:

1. **Fronteira Cliente → API:** O cliente externo submete o arquivo binário via HTTP POST (`multipart/form-data`). A API valida permissões e grava o binário imediatamente no sistema de arquivos temporário (`SCRATCH_DIR`).
2. **Fronteira API → Celery:** Ao contrário do que uma visão superficial sugeriria, **o arquivo binário nunca trafega como payload na mensagem da fila Celery**. A API instancia um objeto `ConsumableDocument` que transporta apenas o caminho absoluto (`Path`) para o arquivo em staging, metadados e o UUID da tarefa.
3. **Fronteira Consumer → Parser:** O worker do Celery lê o arquivo do disco temporário e aciona a interface local `ParserProtocol.parse(document_path, mime_type, produce_archive)`. O contrato é síncrono, operando em memória no processo do worker.
4. **Fronteira ACL → Microsserviço OCR:** A Anti-Corruption Layer traduz o arquivo local em um fluxo de bytes seguro (`stream multipart/form-data`) e transmite-o via rede HTTP REST v1 autenticada com Bearer Token de serviço, mantendo idempotência por meio do Task UUID no cabeçalho `Idempotency-Key`.

---

## 3. Tarefa 1 — Inventário Canônico dos Pontos de Interação do Módulo OCR

A exploração minuciosa do código-fonte do Paperless-ngx permitiu mapear dezesseis pontos de integração nativos (`I-01` a `I-16`), além do ponto de costura arquitetural introduzido pela Prova de Conceito (`P-01`).

A tabela a seguir consolida o inventário técnico com rastreabilidade direta para arquivos e números de linha do código-fonte.

| ID | Chamador → Receptor | Tempo / Gatilho | Tipo de Integração | Estrutura Básica de Dados | Efeitos Colaterais e Tratamento de Falhas | Evidência no Código-Fonte |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **I-01** | Cliente HTTP → `PostDocumentView` | Requisição externa de upload via Web UI ou API REST | Chamada síncrona HTTP POST (`multipart/form-data`) | Arquivo binário, metadados opcionais (título, correspondente, tags) | Grava binário em staging (`SCRATCH_DIR`). Retorna 200 OK com Task UUID ou 400 em caso de payload inválido. | `src/documents/views.py:3467-3535`; rota `src/paperless/urls.py:145-153` |
| **I-02** | `PostDocumentView` → Broker Celery | Imediatamente após a gravação bem-sucedida em staging | Enfileiramento de mensagem assíncrona (Celery Publish) | `ConsumableDocument` contendo `Path` do arquivo, nome original e metadados | Mensagem publicada na fila Redis/Valkey. Não trafega o binário, apenas o ponteiro do filesystem. | `src/documents/views.py:3492-3535`; `src/documents/data_models.py:175-201` |
| **I-03** | `document_consumer` → Broker Celery | Detecção de novo arquivo em diretório local monitorado | Monitoramento de filesystem + enfileiramento Celery | `Path` absoluto do arquivo detectado e configurações de ingestão | Se o enfileiramento falhar, retorna `False` para permitir reavaliação no próximo scan; binário não trafega na fila. | `src/documents/management/commands/document_consumer.py:321-374` |
| **I-04** | `paperless_mail` → Broker Celery | Execução periódica de regras de e-mail com anexos | Parsing de mensagens `.eml` + enfileiramento Celery | Anexo extraído gravado em scratch, `Path` e regras associadas | Anexo não suportado é ignorado; mensagens compatíveis geram task via helper de consumo. | `src/paperless_mail/mail.py:1050-1120,1140-1198` |
| **I-05** | Broker Celery → `consume_file` (Task) | Consumo assíncrono pelo worker livre | Mensagem de fila / Despacho de processo assíncrono | ID da tarefa, caminho do arquivo temporário e overrides | Inicia contabilidade de progresso e aloca diretório temporário isolado da tarefa. Limpeza no `finally`. | `src/documents/tasks.py:185-282`; `src/documents/data_models.py:204-224` |
| **I-06** | `consume_file` → `ConsumerPlugin` | Início do ciclo de vida da ingestão | Invocação síncrona de método Python in-process | Instância de `DocumentMetadataOverrides` e contexto da task | Orquestrador sequencial de plugins; exceções não tratadas abortam o fluxo e disparam cleanup. | `src/documents/tasks.py:202-247,256-280`; `src/documents/consumer.py:80-220` |
| **I-07** | `ConsumerPlugin` → `ParserRegistry` | Após cópia defensiva para sandbox da tarefa | Chamada síncrona de método Python in-process | Tipo MIME identificado, nome do arquivo e flag `allow_remote` | Varre parsers registrados, calcula scores de compatibilidade e descarta remotos se `allow_remote=False`. | `src/documents/consumer.py:412-488`; `src/paperless/parsers/registry.py:332-407` |
| **I-08** | `ConsumerPlugin` → Parser Escolhido | Execução do parsing após resolução do registry | Invocação síncrona de interface `ParserProtocol` | Chamadas `configure(ParserContext)` e `parse(Path, mime_type)` | O parser deve preencher internamente texto, data, thumbnail e archive. Erro levanta `ParseError`. | `src/documents/consumer.py:500-589`; `src/paperless/parsers/__init__.py:78-285` |
| **I-09** | `RasterisedDocumentParser` → Tesseract / OCRmyPDF | Processamento de OCR local no parser legado | Execução síncrona de subprocessos do SO (`subprocess.run`) | Parâmetros de linha de comando, caminhos de entrada e saída | Consumo massivo de CPU/memória no worker; falha do Tesseract pode abortar o consumo. | `src/paperless/config.py:48-111`; `src/paperless/parsers/tesseract.py:265-382,497-663` |
| **I-10** | `RemoteDocumentParser` → Azure Document Intelligence | Processamento remoto nativo quando configurado | Chamada HTTPS externa via SDK Azure | Payload binário enviado para endpoint de nuvem de terceiro | Dependência de rede pública, credenciais de nuvem e latência externa variável. | `src/paperless/parsers/remote.py:42-95,237-282,435-512` |
| **I-11** | `ConsumerPlugin` → ORM Django | Após término bem-sucedido do parse | Chamada ORM relacional dentro de `transaction.atomic` | Modelos `Document`, `DocumentType`, `Tag`, `Correspondent` | Criação das linhas no PostgreSQL. Garante rollback de dados em caso de falha de banco. | `src/documents/consumer.py:604-750` |
| **I-12** | `ConsumerPlugin` → Sinais Django | Disparo síncrono antes da cópia final dos arquivos | Invocação de receptores via `signal.send` no Django | Instância do modelo `Document` salvo e metadados contextuais | Aciona handlers de workflow e atualização do índice Tantivy. **Ocorre antes da cópia física final**. | `src/documents/consumer.py:681-693`; `src/documents/apps.py:10-34`; `src/documents/signals/handlers.py:800-824` |
| **I-13** | `ConsumerPlugin` → Storage / Filesystem | Finalização do registro e cópia definitiva | Operações de I/O de arquivos locais / volumes montados | Binário original, arquivo PDF pesquisável (`archive`) e thumbnail | Gravação física com cálculo de checksum SHA-256. Fora da transação relacional do banco. | `src/documents/consumer.py:751-820` |
| **I-14** | Manipulador de Sinal → Índice Tantivy | Reação ao sinal `document_consumption_finished` | Chamada síncrona ao motor Tantivy | Texto integral extraído, título, tags, datas e ID do documento | Atualiza o índice invertido em disco; essencial para que o documento seja localizável na busca. | `src/documents/signals/handlers.py:1425-1436` |
| **I-15** | Cliente Web / Mobile → API REST de Busca | Consulta do usuário final por termos ou documentos | Chamada síncrona HTTP GET autenticada | Termos de busca em query params, paginação e token de sessão | Consulta combinada: pesquisa por texto no índice Tantivy e filtros relacionais no ORM. | `src/documents/views.py:1010-1047,2510-2559`; `src/documents/models.py:190-198` |
| **I-16** | Cliente Web → API de Status de Tarefas | Acompanhamento do progresso de ingestão na interface | Chamada síncrona HTTP GET ou WebSocket | Task UUID | Retorna status da tarefa (`PENDING`, `STARTED`, `SUCCESS`, `FAILURE`) e documento gerado. | `src/documents/views.py:4460-4547`; `src/paperless/urls.py:74-83` |
| **P-01** | `ConsumerPlugin` → Anti-Corruption Layer (PoC) | Invocação no worker quando a migração está ativa | Chamada interna Python + Requisições HTTP REST v1 | Multipart binário, `Idempotency-Key` e Bearer Token de serviço | Encaminha job ao serviço OCR isolado, faz polling de status e baixa artefato PDF validado. | `src/documents/consumer.py:477-489`; `packages/paperless-ocr-acl/` |

---

## 4. Diagrama de Sequência e Análise Crítica da Atomicidade

O diagrama a seguir modela de ponta a ponta a interação entre os componentes, contrastando o caminho original com a interceptação operada pela Anti-Corruption Layer.

```mermaid
sequenceDiagram
    autonumber
    actor U as Usuário / Produtor
    participant API as API REST Paperless
    participant FS0 as Scratch / Staging
    participant Q as Broker Celery
    participant W as Worker (consume_file)
    participant C as ConsumerPlugin
    participant R as ParserRegistry
    participant ACL as Anti-Corruption Layer (ACL)
    participant OCR as Microsserviço OCR v1
    participant DB as Banco de Dados (PostgreSQL)
    participant SIG as Sinais Django
    participant IDX as Índice Tantivy
    participant FS as Storage Definitivo

    U->>API: 1. POST /api/documents/post_document/ (Multipart)
    API->>FS0: 2. Grava arquivo binário temporário
    API->>Q: 3. Enfileira task com referência (Path) e UUID
    API-->>U: 4. Responde HTTP 200 com task_id
    Q->>W: 5. Despacha task para worker disponível
    W->>C: 6. Instancia plugins e prepara sandbox
    C->>R: 7. Consulta parser por MIME e allow_remote
    R-->>C: 8. Parser elegível vitorioso (Tesseract)

    alt Roteamento Strangler Fig (Flag Ativa + allow_remote + Vencedor Tesseract)
        C->>ACL: 9a. Invocação ParserProtocol.parse(document_path, mime_type)
        ACL->>OCR: 10a. POST /v1/ocr-jobs (Multipart + Idempotency-Key + Bearer)
        OCR-->>ACL: 11a. HTTP 202 Accepted + operation_id
        loop Polling de status até estado terminal
            ACL->>OCR: 12a. GET /v1/ocr-jobs/{operation_id}
            OCR-->>ACL: 13a. HTTP 200 OK (status: completed + texto extraído)
        end
        opt Geração de Archive (produce_archive=true)
            ACL->>OCR: 14a. GET /v1/ocr-jobs/{operation_id}/artifacts/{artifact_id}
            OCR-->>ACL: 15a. Stream binário PDF + Digest SHA-256
            ACL->>ACL: 16a. Valida integridade, formato PDF e checksum
        end
        ACL-->>C: 17a. Retorna texto e caminhos temporários no contrato local
    else Rota Legada (Flag Desligada, allow_remote=false ou outro parser)
        C->>R: 9b. Executa parser nativo local (RasterisedDocumentParser)
        R-->>C: 10b. Retorna resultado do Tesseract/OCRmyPDF local
    end

    C->>DB: 18. Inicia transaction.atomic e persiste Document
    C->>SIG: 19. Dispara sinal document_consumption_finished
    SIG->>IDX: 20. Atualiza índice invertido Tantivy com texto extraído
    C->>FS: 21. Grava original, PDF de arquivo e miniatura em storage
    C->>DB: 22. Salva checksum e paths definitivos no banco
```

### O Desafio da Atomicidade e a Ordem Real dos Efeitos Colaterais

Uma descoberta arquitetural crucial (formalizada no apontamento `P0-02` da auditoria de engenharia) é que **não existe atomicidade distribuída entre o banco de dados, o sistema de arquivos e o índice Tantivy**:

- A transação relacional (`transaction.atomic`) garante rollback estrito apenas para as tabelas do PostgreSQL.
- O sinal `document_consumption_finished` é emitido **antes da cópia física final dos arquivos** para o storage definitivo. Isso significa que o índice Tantivy pode ser atualizado com o texto do documento mesmo antes da conclusão da escrita em disco.
- Se ocorrer uma falha de sistema durante a gravação dos arquivos no storage, o banco de dados sofre rollback, mas arquivos residuais podem permanecer no disco e entradas podem existir temporariamente no índice.

**Diretriz Arquitetural Derivada:** O microsserviço de OCR independente **nunca deve tentar acessar ou gravar diretamente no banco de dados ou no sistema de arquivos do Paperless-ngx**. A responsabilidade pela persistência e pelo tratamento de inconsistências deve permanecer 100% concentrada no monólito, mantendo o microsserviço estritamente funcional e sem estado persistente de domínio.

---

## 5. Tarefa 2 — Identificação de Fronteiras e Dependências do Módulo OCR

A extração de um componente como o OCR exige delimitar com rigor as fronteiras lógicas, técnicas e operacionais que o amarram ao monólito. O módulo não é uma simples biblioteca utilitária; ele se apoia fortemente no ambiente do sistema operacional e interage intimamente com as regras de negócio da ingestão.

### Classificação dos Tipos de Limites

- **Limite Lógico:** Interfaces de código, assinaturas de métodos e protocolos em memória (ex: `ParserProtocol`).
- **Limite de Dados:** Modelos relacionais do Django ORM, metadados de classificação e esquemas de persistência.
- **Limite de Sistema de Arquivos:** Dependência direta de caminhos físicos locais (`pathlib.Path`), permissões de leitura/escrita e diretórios compartilhados de staging.
- **Limite de Autenticação / Segurança:** Diferenciação entre a autenticação do usuário final (sessão/token Paperless) e a autenticação serviço-a-serviço (Bearer Token interno de microsserviço).
- **Limite Operacional / Runtime:** Subprocessos nativos do SO (`tesseract`, `gs`, `qpdf`) e alocação pesada de memória e CPU.

### Matriz de Fronteiras, Dependências e Estimativa de Desacoplamento

A tabela a seguir apresenta a análise técnica de cada artefato. Para a estimativa do esforço de desacoplamento, adotou-se o dimensionamento padrão da indústria em **tamanhos de camiseta (PP, P, M, G, GG, XGG)**, acompanhado do nível de impacto arquitetural (**Baixo [B], Médio [M], Alto [A]**):

| Artefato Analisado | Módulo Pertencente | Dependências Críticas | Tipo de Limite | Impacto | Esforço | Justificativa e Observações sobre a Extração |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Entrada API / UI** | `PostDocumentView` | Django REST Framework, autenticação de usuário, `SCRATCH_DIR`, Celery | Autenticação, HTTP de usuário e Sistema de Arquivos | **Médio (M)** | **M** | **Permanece no monólito.** Responsável por autenticar o usuário e criar o staging inicial. O microsserviço de OCR jamais deve ser exposto diretamente ao navegador ou à internet pública. |
| **Gatilhos de Diretório e E-mail** | `document_consumer`, `paperless_mail` | Monitor de filesystem (`inotify`), IMAP/POP3, Celery | Sistema de Arquivos, eventos e dados locais | **Médio (M)** | **M** | **Permanece no monólito.** Os múltiplos canais de ingestão convergem para a mesma fila Celery, garantindo que o ponto de extração a jusante atenda a todos os fluxos indistintamente. |
| **Enfileiramento e Gestão de Tarefas** | `consume_file` (Task) | Celery, Broker (Redis), `SCRATCH_DIR`, status da task | Fila assíncrona, serialização e ciclo de vida | **Alto (A)** | **G** | **Permanece no monólito.** O Paperless continua responsável por reportar progresso ao usuário. A tarefa do Celery no monólito é quem gerencia o ciclo de vida da requisição à ACL. |
| **Orquestração da Ingestão** | `ConsumerPlugin` | ORM Django, workflows automatizados, sinais, filesystem, parsers | Lógico, de domínio e orquestração interna | **Alto (A)** | **GG** | **Ponto de costura do Strangler Fig.** O `ConsumerPlugin` é adaptado minimamente apenas para delegar a chamada à ACL quando as condições de migração forem satisfeitas. |
| **Registro e Resolução de Parsers** | `ParserRegistry` | Sistema de plugins, tipos MIME, scores numéricos, flag `allow_remote` | Lógico e regras de seleção | **Alto (A)** | **M** | **Preservado sem sobrecarga de lógica.** O registry avalia apenas adequação técnica. A decisão de roteamento (local vs remoto) é delegada à ACL/feature flag, sem distorcer o cálculo de score. |
| **Contrato de Parsing** | `ParserProtocol` | Módulo `pathlib.Path`, `ParserContext`, métodos de extração | Lógico (Interface Python em memória) | **Alto (A)** | **G** | **Fronteira canônica do desacoplamento.** O contrato local é estrito e síncrono. A ACL deve implementar exatamente esse protocolo para que o monólito nem perceba a existência da rede. |
| **Mecanismo de OCR Legado** | `RasterisedDocumentParser` | OCRmyPDF, Tesseract, Ghostscript, qpdf, variáveis locais | Sistema Operacional, subprocessos e filesystem | **Alto (A)** | **GG** | **Mantido como rede de segurança.** O código legado permanece totalmente operacional no monólito durante toda a migração, servindo como rota de fallback imediato caso a rota remota falhe. |
| **Mecanismo de OCR Azure** | `RemoteDocumentParser` | SDK Azure Cognitive Services, endpoints públicos, credenciais | Integração com terceiro e rede externa | **Médio (M)** | **M** | **Isolado do escopo inicial.** A migração foca primariamente na substituição do peso computacional do Tesseract. Parsers comerciais de nuvem permanecem inalterados nesta fase. |
| **Anti-Corruption Layer (ACL)** | `paperless-ocr-acl` (Novo pacote Python) | `ParserProtocol`, cliente HTTPX, token de serviço, configurações | Adaptador Lógico *in-process* + Fronteira de Rede | **Médio (M)** | **M** | **Componente chave da arquitetura.** Atua no mesmo processo do worker do monólito, traduzindo objetos Python locais em chamadas REST padronizadas para o microsserviço. |
| **Microsserviço de OCR** | Serviço Independente (`ocr-mock` / serviço real) | Docker, runtime próprio de OCR, API REST v1 | Rede segura, ciclo de vida independente | **Médio (M)** | **G** | **Totalmente desacoplado.** Possui ciclo de implantação, escalabilidade e monitoramento próprios. Não tem acesso ao banco de dados nem ao disco do Paperless. |
| **Persistência Relacional e Storage** | ORM Django, Modelos, Filesystem | PostgreSQL, volumes de armazenamento montados | Dados relacionais e arquivos físicos | **Alto (A)** | **XGG** | **Ownership exclusivo do monólito.** O microsserviço de OCR devolve apenas streams e textos brutos. Toda a escrita no banco e nos diretórios finais é mantida no monólito. |
| **Indexação e Busca Textual** | Tantivy, Sinais Django, Search Views | Motor Tantivy em disco, manipuladores de sinais | Dados indexados e API de consulta | **Alto (A)** | **G** | **Inalterados.** A busca textual consome o texto que o `ConsumerPlugin` persistiu, tornando a transição transparente para o usuário final que realiza buscas. |

---

## 6. Tarefa 3 — Plano de Migração Incremental com o Padrão Strangler Fig

O padrão **Strangler Fig** (*Estrangulamento Incremental*), fundamentado por Martin Fowler, permite modernizar partes críticas de sistemas monolíticos fazendo com que novos componentes cresçam ao redor do código legado, interceptando chamadas e substituindo funcionalidades de maneira gradual e atômica.

A estratégia concebida pelo grupo divide-se em seis fases estruturadas, com critérios mensuráveis de entrada e saída.

```mermaid
timeline
    title Roteiro de Migração Incremental do OCR (Strangler Fig)
    Fase 1 : Baseline e Mapeamento : Inventário completo : Auditoria técnica SDD : Contrato de interface
    Fase 2 : ACL e Serviço Isolado (PoC) : Contrato OpenAPI v1 : Validação de contratos : Mock em Docker
    Fase 3 : Roteamento Condicional (Opt-In) : Feature Flags : Interceptação no worker : Fallback seguro
    Fase 4 : Modo Shadow (Espelhamento) : Carga dupla assíncrona : Sem duplicar persistência : Métricas de acurácia
    Fase 5 : Rollout Canary e Expansão : 5% a 100% do tráfego : Gates de latência e erro : Escala independente
    Fase 6 : Aposentadoria do OCR Legado : Remoção de Tesseract/qpdf : Redução drástica da imagem : Limpeza final
```

### 6.1 Detalhamento das Fases do Roteiro

#### Fase 1 — Baseline, Mapeamento e Especificação Técnica (Concluída)
- **Foco:** Diagnóstico aprofundado do código e modelagem de contratos sem intervenção no monólito em produção.
- **Entregas:** Inventário dos 16 pontos de integração, auditoria arquitetural formal (`AUDITORIA_SDD_OCR.md`), formalização dos requisitos em `02-spec.md` e ADR-001 aprovado.

#### Fase 2 — Construção da ACL e Serviço Isolado com Contrato v1 (Concluída na PoC)
- **Foco:** Criação dos artefatos em repositório dedicado antes da modificação do monólito.
- **Entregas:** Criação do pacote `paperless-ocr-acl`, especificação OpenAPI 3.1.0, desenvolvimento do contêiner `ocr-mock` e suíte de testes de integração via Docker Compose.

#### Fase 3 — Roteamento Condicional e Opt-in por Feature Flag (Validada na PoC)
- **Foco:** Interceptação mínima e controlada no `ConsumerPlugin` do monólito.
- **Condições de Roteamento:**
  - Arquivo com tipo MIME elegível (PDF, PNG, JPEG).
  - Configuração `allow_remote=True` habilitada.
  - Feature Flag `PAPERLESS_OCR_POC_ENABLED=true` ativa no ambiente.
  - O parser vitorioso retornado pelo `ParserRegistry` deve ser o Tesseract (preservando outros fluxos, como Azure).
- **Tratamento de Falhas:** Erros no serviço remoto levantam exceções tipadas (`ParseError`) e abortam a tarefa sem persistir dados corrompidos. O sistema **não realiza fallback silencioso** para evitar custos e tempos de execução duplicados em um mesmo documento.

#### Fase 4 — Modo Shadow (Espelhamento Passivo para Validação de Acurácia) (Futura)
- **Foco:** Avaliar em produção a acurácia do novo microsserviço de OCR frente ao Tesseract local.
- **Diretrizes Inegociáveis:**
  - O processamento legado local continua sendo o caminho primário que atende ao usuário.
  - A requisição para o microsserviço ocorre em paralelo de forma assíncrona.
  - **O resultado do modo shadow nunca grava no banco, nunca grava arquivos e nunca emite sinais ou atualiza o índice Tantivy**.
  - As métricas de divergência textual (CER - *Character Error Rate*, WER - *Word Error Rate*) são encaminhadas para buckets analíticos.

#### Fase 5 — Rollout Progressivo Canary e Expansão de Carga (Futura)
- **Foco:** Migração controlada do tráfego produtivo.
- **Estratégia:** Transferência gradual de cotas (5% → 15% → 50% → 100%) baseada em amostragem determinística pelo Hash do Task UUID.
- **Critérios de Avanço:** O avanço de cada degrau depende do cumprimento rigoroso dos SLOs de latência e estabilidade.

#### Fase 6 — Aposentadoria Definitiva do OCR Legado no Monólito (Futura)
- **Foco:** Limpeza estrutural e otimização de infraestrutura.
- **Ações:** Remoção da classe `RasterisedDocumentParser` e desinstalação dos binários nativos (`tesseract-ocr`, `ghostscript`, `qpdf`, `ocrmypdf`) da imagem Docker do monólito.
- **Ganhos:** Redução de aproximadamente 1.5 GB no tamanho da imagem Docker do Paperless-ngx e isolamento completo de falhas operacionais.

---

### 6.2 Protocolo Operacional de Rollback e Matriz de Riscos

O protocolo de reversão operacional foi projetado para garantir que qualquer anomalia no microsserviço possa ser contida imediatamente sem perda de documentos:

1. **Bloqueio Imediato de Admissão:** Gravar `remote_admission=OFF` (ou desligar a Feature Flag). Imediatamente, todas as novas tarefas que chegam ao worker voltam a executar o parser local Tesseract sem necessidade de reiniciar contêineres.
2. **Tratamento de Tarefas sem Submissão Externa:** Caso a task tenha iniciado com rota remota mas ainda não tenha chamado a rede, aplicar *compare-and-set* no Task UUID, registrando `execution_override=LOCAL` e executando o parser local.
3. **Tratamento de Tarefas em Voo (In-Flight):** Se a chamada HTTP já foi despachada para o microsserviço, emitir solicitação de cancelamento idempotente (`DELETE /v1/ocr-jobs/{operation_id}`). Somente após a confirmação do cancelamento pelo serviço remoto é permitida a execução local de segurança, evitando que dois resultados concorrentes disputem a persistência.
4. **Descarte de Resultados não Consumidos:** Se o resultado remoto já chegou mas a transação do banco ainda não foi iniciada, o resultado pode ser descartado com segurança em favor do processamento local. Se a persistência já foi iniciada, a operação deve ser concluída até o fim ou reconciliada pelo Task UUID.

| Risco Técnico / Operacional | Como Detectar em Produção | Medidas Preventivas e Mitigação | Procedimento de Rollback |
| :--- | :--- | :--- | :--- |
| **Indisponibilidade ou Lentidão Excessiva do Microsserviço** | Picos de erro HTTP 5xx, timeouts de conexão e elevação das métricas de latência p95/p99 na ACL. | Deadlines de timeout estritos na ACL, circuit breaker no cliente HTTPX e limitação de conexões simultâneas. | **Desligamento imediato da Feature Flag** (`PAPERLESS_OCR_POC_ENABLED=false`). As novas tarefas de ingestão voltam a ser atendidas instantaneamente pelo Tesseract local sem reiniciar a aplicação. |
| **Retorno de Artefato PDF Corrompido ou Inválido** | Falhas na abertura do PDF retornado, divergência de tamanho ou incompatibilidade de cabeçalhos. | A ACL valida obrigatoriamente o MIME type, o tamanho máximo permitido e o checksum SHA-256 antes de aceitar o artefato. | Descarte do artefato pela ACL e lançamento de `ParseError`. O documento original permanece intacto no staging para reprocessamento seguro. |
| **Divergência na Qualidade e Fidelidade do Texto Extraído** | Feedback de usuários em buscas textuais ou monitoramento comparativo do algoritmo CER (*Character Error Rate*). | Fase prévia de validação em modo Shadow com amostragem representativa de documentos corporativos. | Congelamento da expansão do Canary e retorno do grupo afetado para a rota do parser local até calibração do modelo. |
| **Duplicação de Ingestão e Concorrência de Estado** | Registros duplicados no PostgreSQL para um mesmo arquivo ou disparos múltiplos de sinais de workflow. | Garantia de que **apenas o `ConsumerPlugin`** tem permissão de escrita no banco e geração de `Idempotency-Key` atrelada ao Task UUID. | Como o serviço externo não grava em banco, não há risco de escrita concorrente. Tarefas canceladas são descartadas por reconciliação de ID. |
| **Regressão na Rota de Parsers de Terceiros (ex: Azure)** | Documentos que deveriam usar Azure sendo indevidamente direcionados para a ACL. | O `ConsumerPlugin` só aciona a ACL se o parser vitorioso for especificamente o `RasterisedDocumentParser`. | Testes unitários contínuos no `ParserRegistry` e reversão imediata caso haja detecção de desvio de rota. |

---

### 6.3 Métricas de Validação e Service Level Objectives (SLOs)

Nenhum degrau da migração deve ser avançado sem validação quantitativa baseada em métricas objetivas. Os seguintes limites foram delineados para governar os gates das Fases 4 e 5:

1. **Taxa de Erro Técnico:** Erros na comunicação entre ACL e Microsserviço não podem ultrapassar **0.1%** do volume total de requisições em uma janela contínua de 24 horas.
2. **Latência de Processamento:** A latência p95 de processamento de documentos de até 5 páginas não deve exceder em mais de **15%** o tempo equivalente medido no OCR local em mesma classe de hardware.
3. **Integridade de Integrabilidade:** Taxa de **100% de correspondência** nos hashes SHA-256 e digest dos PDFs pesquisáveis transferidos.
4. **Equivalência Textual (Acurácia):** Em ambiente Shadow, a taxa de similaridade textual ponderada entre o OCR legado e o novo serviço deve alcançar índice de conformidade superior a **98%** no corpus de validação.
5. **Consumo de Recursos do Monólito:** Observar queda mensurável no consumo médio de CPU e contenção de concorrência nos workers Celery do monólito.

---

## 7. Evidências Visuais da Arquitetura e da Prova de Conceito

Para demonstrar a viabilidade prática da arquitetura proposta e comprovar as fronteiras documentadas, a equipe desenvolveu e validou uma Prova de Conceito funcional. Os diagramas e capturas a seguir registram as evidências arquiteturais e de execução obtidas.

### 7.1 Arquitetura de Contêineres — C4 Nível 2

O diagrama formal de contêineres a seguir ilustra a distribuição de responsabilidades entre o monólito Paperless-ngx, os contêineres de suporte (PostgreSQL, Valkey, Tantivy), o pacote `paperless-ocr-acl` hospedado no processo do worker e o contêiner isolado do microsserviço OCR simulado.

![Diagrama C4 Nível 2 — Contêineres do Paperless-ngx, ACL e Microsserviço OCR](../../Diagrams/C4/c4-nivel2-ocr-acl.png)

*Figura 1: Visão C4 Nível 2 evidenciando o isolamento de rede, a autenticação de serviço e a preservação da persistência exclusivamente no monólito.*

---

### 7.2 Diagrama Visual da Sequência da PoC

A figura abaixo apresenta a sequência de comunicação validada durante os testes da Prova de Conceito, demonstrando a interação do monólito com a Anti-Corruption Layer e o serviço simulado.

![Sequência Validada pela PoC](evidencias/01-sequencia-poc.png)

*Figura 2: Sequência de execução prática da PoC — desde a requisição do usuário na API até a entrega dos artefatos processados pela ACL e persistência única no monólito.*

---

### 7.3 Execução e Demonstração do Contrato OCR v1 no Terminal

Para assegurar que o serviço externo atende aos requisitos de idempotência, segurança e tratamento de exceções, foi desenvolvido um utilitário de demonstração formal do contrato (`demo-ocr-contract.py`). A captura a seguir evidencia a execução desse validador no terminal.

![Demonstração do Contrato OCR v1 no Terminal](evidencias/02-demo-contrato.png)

*Figura 3: Execução real da demonstração de contrato — validação de health check, submissão assíncrona com Idempotency-Key, polling de status, download de PDF com verificação de hash SHA-256 e rejeição de requisições sem credenciais ou com formatos não suportados.*

---

### 7.4 Testes Automatizados de Contrato do OCR Mock

O comportamento do microsserviço de OCR simulado é coberto por uma suíte rigorosa de testes de unidade e conformidade com a especificação OpenAPI 3.1.0. A imagem abaixo documenta a execução bem-sucedida da suíte `test_server.py`.

![Execução dos Testes Automatizados de Contrato do OCR Mock](evidencias/03-testes-contrato-mock.png)

*Figura 4: Suíte pytest de testes de contrato do OCR Mock executada com sucesso, comprovando idempotência estrita, proteção contra requisições não autorizadas e tratamento de erros de contrato.*

---

## 8. Uso de Inteligência Artificial: Acelerador de Engenharia e Refinamento Manual

O desenvolvimento desta atividade e a formulação da estratégia de modernização contaram com o suporte ativo de ferramentas de Inteligência Artificial generativa, adotadas sob a metodologia de **Spec-Driven Development (SDD)** em formato de *pair programming* entre a equipe de engenharia e o assistente de IA.

É fundamental destacar que **a IA foi utilizada primariamente como um acelerador de produtividade para adiantar tarefas investigativas e estruturar rascunhos de documentação**. Nenhum documento, requisito ou linha de código foi aceito cegamente ou incorporado sem intervenção direta. Todo o material gerado passou por auditoria técnica independente, questionamento crítico e múltiplos ciclos de **refinamento e ajuste manual** realizados pelos membros do grupo.

### 8.1 Documentos Gerados por IA e o Processo de Refinamento Manual

O fluxo de trabalho foi intencionalmente dividido em fases com pontos de parada obrigatórios (*approval gates*), impedindo que a IA tomasse decisões autônomas sem a chancela do time:

1. **Geração Inicial de Esboços Documentais:** A IA foi incumbida de varrer a árvore de arquivos e produzir o primeiro rascunho de 13 documentos técnicos da pasta `specs/ocr-extraction/` (englobando baseline, pesquisa As-Is, inventário de integrações, especificação e matriz de fronteiras).
2. **Auditoria Técnica Humana (`AUDITORIA_SDD_OCR.md`):** A equipe analisou criticamente as saídas da IA e identificou equívocos conceituais graves que poderiam comprometer a arquitetura se fossem aceitos sem revisão:
   - *Correção no Payload Celery (P0-01):* A IA afirmou inicialmente que os bytes brutos do arquivo trafegavam pela fila Celery. A equipe confrontou o código-fonte em `src/documents/data_models.py:175-201` e corrigiu a especificação para demonstrar que o Celery transporta apenas o objeto `ConsumableDocument` com o caminho local (`Path`) em `SCRATCH_DIR`.
   - *Correção da Não-Atomicidade Distribuída (P0-02):* A IA presumiu que a transação do banco garantia atomicidade total. A equipe demonstrou que o rollback do PostgreSQL não desfaz arquivos gravados no filesystem nem entradas no índice Tantivy, exigindo o desenho de rotinas de reconciliação idempotente.
   - *Separação entre Registry e Decisão de Roteamento (P0-04):* A IA tentou embutir o roteamento percentual dentro do cálculo de score do `ParserRegistry`. A equipe vetou essa abordagem e determinou que o registry apenas afere adequação técnica, mantendo o roteamento Strangler Fig sob controle exclusivo da ACL e de Feature Flags.
3. **Refinamento e Ajustes Manuais no Código da PoC:** Durante a implementação da suíte de testes ponta a ponta, a experiência prévia da equipe evitou armadilhas comuns: o time instruiu explicitamente a IA a **não utilizar `django.test.Client`**, pois em execuções anteriores o arquivo temporário em staging era removido antes de o worker Celery conseguir consumi-lo, causando erros de `File not found`. A equipe desenhou o fluxo para utilizar requisições HTTP reais contra a API em execução no Docker.

---

### 8.2 Evidências Visuais da Interação com a IA no Chat

As capturas de tela a seguir documentam a condução dos trabalhos no ambiente de desenvolvimento, evidenciando como a equipe direcionou a IA, estabeleceu restrições rígidas, solicitou correções pontuais e validou os resultados.

#### Figura 5 — Prompt Mestre de Investigação e Geração Inicial dos Esboços SDD
A equipe estabelece as diretrizes iniciais, proibindo qualquer alteração funcional no código e exigindo que a IA produza apenas os artefatos de especificação arquitetural fundamentados no código-fonte.

![Prompt Mestre de SDD e Criação dos Artefatos de Especificação](evidencias/04-ia-investigacao-sdd.png)

*Figura 5: Formulação do prompt mestre em conformidade com o SDD — geração dos 13 arquivos iniciais de documentação sob demanda de aprovação prévia antes de qualquer código.*

---

#### Figura 6 — Ciclo de Auditoria e Refinamento Manual dos Documentos
Após a identificação dos apontamentos na auditoria técnica, a equipe comanda a revisão focada dos documentos afetados, determinando ajustes no fluxo SHADOW, no mecanismo de rollback emergencial com snapshot imutável e na sintaxe do diagrama C4.

![Comando de Revisão Pontual e Refinamento de Documentos](evidencias/05-ia-revisao-shadow-rollback.png)

*Figura 6: Interação de refinamento — a equipe delimita os pontos exatos a serem ajustados em 6 documentos de especificação, assegurando que o fluxo shadow não cause persistência duplicada.*

---

#### Figura 7 — Definição do Escopo e Fronteiras do Contrato da PoC
A equipe define as regras inegociáveis do contrato v1 da API: protocolo assíncrono baseado em jobs, autenticação via Bearer token de serviço, escopo restrito a PDF/PNG/JPEG até 10 MiB em modo AUTO e proibição expressa de fallback silencioso.

![Diretrizes de Contrato, Escopo e Segurança da PoC](evidencias/08-ia-escopo-contrato-poc.png)

*Figura 7: Estabelecimento formal das fronteiras da PoC — a equipe dita os endpoints versionados, os limites operacionais e os critérios de validação de artefatos.*

---

#### Figura 8 — Instruções Rígidas para a Automação do Teste E2E
A equipe repassa as diretrizes para a criação do runner integrado `test-ocr-acl.sh`, proibindo expressamente o uso de `django.test.Client` (devido a falhas anteriores de `File not found`) e exigindo assertions em todas as etapas da ingestão.

![Especificação Rigorosa do Teste Ponta a Ponta](evidencias/06-ia-especificacao-e2e.png)

*Figura 8: Condução humana no desenho do teste automatizado — foco em robustez, reutilização do Compose isolado e validação da correlação entre tarefa Celery e resultado do Mock.*

---

#### Figura 9 — Execução Automatizada e Validação dos Resultados
O assistente de IA apresenta os resultados da execução do script unificado, comprovando a aprovação de todos os 19 testes automatizados (7 de ACL, 5 de contrato do Mock e 7 passos do teste E2E real) no Compose isolado.

![Resultado Consolidado da Suíte de Testes da PoC](evidencias/07-ia-execucao-e2e-resultado.png)

*Figura 9: Resultado consolidado apresentado pela IA — 19 testes aprovados em 15 segundos, registrando Task ID e Document ID sem tocar nos contêineres do Paperless original.*

---

## 9. Rastreabilidade com os Requisitos da Atividade

A matriz a seguir correlaciona cada um dos requisitos da Atividade 1 com as respectivas seções e artefatos de entrega deste documento.

| Requisito Formal da Atividade | Onde foi Abordado | Artefatos e Evidências Vinculadas | Status de Atendimento |
| :--- | :--- | :--- | :--- |
| **Compreensão profunda da integração do módulo OCR no Paperless-ngx** | Seções 2 e 3 | Mapeamento textual do ciclo de vida e inventário dos pontos `I-01` a `I-16` referenciando arquivos e linhas de código do Paperless. | **Integralmente Atendido** |
| **Identificação dos limites funcionais, de dados e técnicos do OCR** | Seção 5 | Matriz completa de fronteiras categorizadas (lógico, dados, filesystem, autenticação, operacional) com estimativa de impacto e esforço em tamanhos de camiseta. | **Integralmente Atendido** |
| **Diagrama de sequência mostrando a interação entre o OCR e o sistema** | Seções 4 e 7.2 | Diagrama de sequência completo em formato Mermaid nativo e imagem do fluxo validado pela PoC (`01-sequencia-poc.png`). | **Integralmente Atendido** |
| **Desenvolvimento da primeira versão do plano de migração Strangler Fig** | Seção 6 | Roadmap estruturado em 6 fases com justificativas de priorização, mecanismos de roteamento condicional via ACL, matriz de riscos, protocolos de rollback e métricas de validação. | **Integralmente Atendido** |
| **Documentação oficial na Wiki do projeto** | Documento consolidado | Publicação na Wiki corporativa com diagramas visuais embutidos e rastreabilidade bidirecional entre os repositórios. | **Integralmente Atendido** |
| **Registro transparente e fundamentado do uso de IA** | Seção 8 | Descrição metodológica da supervisão da equipe, catálogo de prompts essenciais e inserção de espaço dedicado para as capturas de tela do chat. | **Integralmente Atendido** |

---

## 10. Conclusão da Atividade

A execução desta primeira atividade permitiu ao grupo dissecar com profundidade a mecânica de funcionamento do monólito Paperless-ngx, desmistificando a atuação do OCR dentro da esteira de ingestão de documentos. 

Ficou evidente que a simples substituição do Tesseract por uma chamada de rede ingênua causaria severos problemas de acoplamento, vazamento de abstrações e riscos de inconsistência nos dados persistidos e no índice de busca. A introdução da **Anti-Corruption Layer (ACL)**, aliada ao padrão **Strangler Fig**, revelou-se a decisão de engenharia mais sólida e elegante: ela viabiliza a modernização incremental da infraestrutura, permite que o monólito continue operando com sua semântica nativa e oferece uma rede de segurança operacional completa, pavimentando com segurança o caminho para a independência do serviço de OCR nas próximas etapas do projeto.
