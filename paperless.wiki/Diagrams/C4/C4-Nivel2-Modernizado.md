# C4 Nível 2: Arquitetura Modernizada 12-Factor App

Este diagrama documenta a arquitetura de contêineres atualizada na atividade #2 do laboratório 4, incorporando os princípios do 12 Factor App derivados do diagnóstico de sistemas legados da Atividade 1.

O diagrama expande a visão arquitetural anterior, integrando a extração definitiva do microsserviço de OCR e o desacoplamento do microsserviço de Search, além da segregação de filas de concorrência e abstração de recursos de apoio.

> **Estado de implementação.** O microsserviço de OCR e a ACL estão implementados e cobertos por testes de contrato nos dois motores. O microsserviço de Busca, a segregação de filas e o armazenamento de objetos são destino arquitetural (`To-Be`) e ainda não existem em código: a busca continua no índice Tantivy interno do monólito. A tecnologia do serviço de Busca segue a decisão do Laboratório 6, que adotou PostgreSQL 16 com pgvector.

---

## Diagrama de Contêineres

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 320, "nodeSpacing": 40, "rankSpacing": 55}, "themeVariables": {"fontSize": "15px"}}}%%
flowchart TB
    user(["<b>Usuário</b><br/>[Pessoa]<br/>Acessa a interface web e gerencia documentos"])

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
        broker[("<b>Message Broker & Filas</b><br/>[Contêiner: Valkey / Redis]<br/>Filas segregadas:<br/>• default_tasks<br/>• search_index_events")]
        db[("<b>Banco de Dados Relacional</b><br/>[Contêiner: PostgreSQL]<br/>Metadados, usuários, grupos, permissões e tarefas")]
        storage[("<b>Armazenamento de Objetos</b><br/>[Contêiner / Serviço: S3 / MinIO]<br/>Armazenamento seguro de originais, PDFs de arquivo e miniaturas")]
    end

    subgraph OCR_SYS["Microsserviço de OCR  [Contêiner Independente]"]
        ocr_service["<b>Serviço de OCR</b><br/>[Contêiner: Python stdlib HTTP + Tesseract / OCRmyPDF]<br/>Porta HTTP 8080 · API REST (/v1/ocr-jobs, /health)<br/>Job assíncrono em thread interna · stateless · imagem isolada"]
    end

    subgraph SEARCH_SYS["Microsserviço de Busca  [Contêiner Independente]"]
        search_service["<b>Serviço de Busca (Search Service)</b><br/>[Contêiner: Python + PostgreSQL 16 / pgvector]<br/>Porta HTTP 8081 · API REST (/v1/search, /health)<br/>Padrão Single-Writer (Eventos) e Multi-Reader (Consultas)"]
    end

    user -- "HTTPS · Sessão ou Token Bearer<br/>IAM Paperless" --> web

    web -- "Publica task consume_file com correlation_id" --> broker
    broker -- "Entrega task de consumo" --> consumer
    web -- "ORM · Autenticação e Permissões" --> db
    consumer -- "ORM · Transação de persistência de metadados" --> db
    consumer -- "Persiste arquivos via S3 API ou Storage" --> storage

    consumer -- "Flag ON + allow_remote<br/>Parser selecionado" --> acl
    consumer -. "Flag OFF / Rollback emergencial<br/>Caminho legado" .-> legacy_tess
    acl == "HTTP REST · Porta 8080 · Bearer de Serviço<br/>Idempotency-Key = task_id<br/>POST /v1/ocr-jobs · GET /v1/ocr-jobs/{id}<br/>GET /v1/ocr-jobs/{id}/artifacts/{id}" ==> ocr_service

    consumer -- "Documento persistido com sucesso" --> search_adapter
    search_adapter -- "Publica evento de indexação na fila search_index_events" --> broker
    broker -- "Consome eventos de indexação Single-Writer" --> search_service
    web -- "Consulta síncrona de busca Multi-Reader HTTP GET /v1/search" --> search_service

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

## Descrição dos Contêineres e Responsabilidades

| Contêiner / Componente | Tecnologia | Responsabilidade | Fatores Atendidos |
| :--- | :--- | :--- | :--- |
| **Web / API** | Python / Django / Angular SPA | Ponto de entrada HTTP do usuário, autenticação, controle de acesso RBAC, upload de documentos e atendimento de consultas de busca textuais. | **Fator 6**: execução stateless.<br/>**Fator 7**: exporta portas HTTP standard. |
| **Worker de Ingestão** | Celery Worker Python | Executa o pipeline de ingestão de arquivos, coordena validações, chama a ACL e persiste metadados no banco. | **Fator 8**: dimensionamento horizontal por nós de trabalho. |
| **Anti-Corruption Layer** | Pacote Python `paperless-ocr-acl` | Componente embutido no worker que implementa o `ParserProtocol`, encapsulando a chamada de rede HTTP para o microsserviço de OCR e protegendo o domínio do monólito. | **Fator 1**: contrato versionado e desacoplamento.<br/>**Fator 9**: idempotência e tolerância a falhas. |
| **Search Adapter / Client** | Pacote Python | Adaptador no monólito que desacopla as operações de busca, enviando eventos de indexação para a fila assíncrona e consultas para a API de busca. | **Fator 6**: desvincula o monólito do disco do índice.<br/>**Fator 8**: segregação entre escrita e leitura. |
| **Microsserviço de OCR** | Contêiner independente com servidor HTTP da biblioteca padrão do Python e Tesseract | Processa imagens e documentos PDF para extração textual e geração de PDF pesquisável. Aceita o job, responde `202` e executa o reconhecimento em thread interna, sem fila externa. Opera sem estado de banco ou armazenamento fixo. | **Fator 1**: repositório próprio.<br/>**Fator 2**: imagem enxuta.<br/>**Fator 7**: porta 8080. |
| **Microsserviço de Busca** | Contêiner independente com Python e PostgreSQL 16 / pgvector | Mantém o índice textual e vetorial, processa eventos de atualização em fila Single-Writer e atende a requisições concorrentes de consulta Multi-Reader. | **Fator 4**: índice como recurso gerenciado.<br/>**Fator 7**: porta 8081. |
| **Broker de Mensagens** | Valkey / Redis | Fila de mensagens assíncronas segregada em canais exclusivos para evitar interferência mútua entre a ingestão e os eventos de indexação. O microsserviço de OCR não participa do broker: ele é alcançado apenas por HTTP, a partir da ACL. | **Fator 8**: segregação de filas por tipo de carga computacional. |
| **Banco de Dados** | PostgreSQL | Repositório relacional central de metadados de documentos, contas de usuários, permissões e status das tarefas de ingestão. | **Fator 4**: recurso de apoio anexável. |
| **Armazenamento de Objetos** | S3 / MinIO / Volume Anexável | Armazenamento de arquivos originais, arquivos gerados por OCR e miniaturas, desacoplado do ciclo de vida dos contêineres de execução. | **Fator 4** e **Fator 6**: dados persistentes fora dos nós efêmeros. |

---

## Matriz de Mudanças: C2 Lab 3 vs. C2 Lab 4

| Dimensão Arquitetural | Estado Anterior (Lab 3 — PoC ACL) | Estado Atual (Lab 4 — 12-Factor App) | Justificativa e Fatores 12FA |
| :--- | :--- | :--- | :--- |
| **Serviço de OCR** | OCR Mock simulado para validação de contrato e pipeline HTTP. | Microsserviço de OCR real com imagem Docker dedicada, Tesseract isolado e porta HTTP própria 8080. | **Fatores 1, 2, 6 e 7**: Código autônomo, dependências isoladas, processo stateless e porta própria. |
| **Mecanismo de Busca** | Biblioteca Tantivy incorporada ao monólito com índice mantido em volume de disco compartilhado local. | Microsserviço de Busca dedicado com porta HTTP 8081 sobre PostgreSQL 16 com pgvector, operando via API REST para queries e fila assíncrona para indexação. | **Fatores 4, 6, 7 e 8**: Elimina a contenção de file locking no disco do monólito e permite escalar leitura e escrita independentemente. |
| **Broker e Filas** | Fila genérica Celery única no Valkey para todas as tarefas assíncronas. | Segregação estrita de canais de mensageria entre ingestão e indexação. | **Fator 8**: Impede que a indexação concorra com a fila de ingestão. O OCR sai do broker e passa a ser chamado por contrato HTTP. |
| **Armazenamento** | Diretórios locais mapeados via volume do Docker host. | Abstração para Object Storage S3-compatible ou MinIO gerenciado como recurso anexável. | **Fator 4** e **Fator 6**: Habilita destruição e recriação de contêineres sem acoplamento a caminhos locais de disco. |
| **Configuração** | Configurações mescladas entre banco de dados e arquivos de configuração legados. | Variáveis de ambiente estritas validadas na inicialização de cada contêiner com precedência explícita. | **Fator 3**: Paridade total entre ambientes e independência de build. |
