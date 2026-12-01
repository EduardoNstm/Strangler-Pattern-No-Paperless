# C4 Nível 1: Paperless-ngx

Este diagrama representa o Nível 1 da arquitetura modernizada, atualizado na atividade #2 do laboratório 4 com base na aplicação dos princípios do 12 Factor App.

O diagrama estabelece as fronteiras do sistema, destacando os usuários humanos, dispositivos externos e serviços de apoio que interagem com a plataforma.

> **Estado de implementação.** Os microsserviços de OCR e de Busca estão implementados e rodando dentro da fronteira do ecossistema. O armazenamento de objetos e o provedor de OCR em nuvem são destino arquitetural (`To-Be`): hoje os arquivos ficam em volumes do Docker e todo o OCR roda no serviço próprio.

---

## Diagrama de Contexto

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 300, "nodeSpacing": 45, "rankSpacing": 60}, "themeVariables": {"fontSize": "15px"}}}%%
flowchart TB
    user(["<b>Usuário / Operador</b><br/>[Pessoa]<br/>Envia documentos, gerencia metadados, visualiza arquivos e realiza buscas textuais"])
    scanner(["<b>Scanner de Rede / Dispositivo</b><br/>[Sistema Externo / Hardware]<br/>Digitaliza documentos físicos e despacha arquivos para pastas monitoradas ou endpoints de consumo"])
    mail_server["<b>Servidor de E-mail</b><br/>[Sistema Externo]<br/>Recebe correspondências eletrônicas com anexos para ingestão automatizada"]

    subgraph PL_SYS["<b>Ecossistema Paperless-ngx Modernizado</b><br/>[Sistema de Software — 12-Factor App]"]
        core["<b>Plataforma Paperless-ngx</b><br/>[Monólito Modular + Microsserviços Desacoplados]<br/>Gerencia ciclo documental, autenticação IAM, orquestra pipelines de OCR sem estado e provê busca textual de alta performance"]
    end

    storage_ext[("<b>Armazenamento de Objetos</b><br/>[Backing Service / S3-Compatible]<br/>MinIO ou AWS S3 para retenção persistente e segura de originais e PDFs pesquisáveis")]
    cloud_ocr["<b>Provedor de OCR Cloud</b><br/>[Sistema Externo Opcional]<br/>Serviço de visão em nuvem como Azure Vision ou AWS Textract conectável"]

    user -- "Acessa interface Web e consome API REST<br/>[HTTPS]" --> core
    scanner -- "Ingestão automatizada de arquivos<br/>[SMB / NFS / Webhooks]" --> core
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

---

## Descrição dos Elementos

| Elemento | Tipo | Descrição e Papel no Ecossistema |
| :--- | :--- | :--- |
| **Usuário / Operador** | Pessoa | Usuários finais autenticados que consomem a aplicação por meio do navegador SPA Angular ou integram rotinas corporativas via API REST. |
| **Scanner / Dispositivo** | Sistema Externo | Equipamentos físicos ou sistemas de escritório que realizam a digitalização de documentos e depositam arquivos em diretórios compartilhados de consumo ou chamam a API de upload. |
| **Servidor de E-mail** | Sistema Externo | Servidor de mensageria corporativo protocolo IMAP de onde a plataforma extrai periodicamente novos anexos documentais para ingestão. |
| **Plataforma Paperless-ngx** | Sistema de Software | O ecossistema modernizado, combinando o monólito modular responsável por identidade, permissões, orquestração e UI e microsserviços desacoplados de OCR e Busca orientados aos 12 Fatores. |
| **Armazenamento de Objetos** | Backing Service | Sistema externo ou contêiner independente compatível com a API S3 como MinIO, Ceph ou AWS S3 para desvincular o ciclo de vida do arquivo do disco local dos contêineres. |
| **Provedor de OCR Cloud** | Sistema Externo | Provedor de visão computacional em nuvem, configurável como recurso conectável via endpoint e chave de API sem alterar regras de negócio internas. |

---

## O que mudou em relação ao C1 Legado (Lab 1)

1. **Desacoplamento de Armazenamento:** O armazenamento de documentos deixou de ser concebido exclusivamente como pastas montadas no disco do servidor e passou a ser tratado como um recurso de rede anexável.
2. **Fronteira Clara para Microsserviços:** O ecossistema passa a encapsular internamente os módulos de OCR e Busca desacoplados, mantendo para o usuário externo uma experiência transparente e unificada.
3. **Pluggabilidade de Serviços de Apoio:** Abertura formal para backing services em nuvem para tarefas de alta demanda computacional.
