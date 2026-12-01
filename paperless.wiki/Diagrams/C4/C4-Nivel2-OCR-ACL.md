# C4 Nível 2 — Contêineres: Paperless-ngx, ACL e microsserviço OCR

Versão formal do diagrama de contêineres para a Fase 1 do Capstone, revisada no Laboratório 3, Atividade 2, a partir das descobertas da Atividade 1 e da Prova de Conceito (PoC) da Anti-Corruption Layer (ACL). Esta é a referência principal da arquitetura proposta para a extração do OCR.

> **Este documento é o retrato do Laboratório 3.** O serviço de OCR deixou de ser simulado: ele roda OCRmyPDF e Tesseract de verdade, e só o nome do contêiner continua `ocr-mock`. A busca também saiu do índice Tantivy interno e virou microsserviço. O estado atual está no [C2 modernizado](C4-Nivel2-Modernizado.md).

![C4 Nível 2 — Paperless-ngx, ACL e OCR Mock](c4-nivel2-ocr-acl.png)

## Como ler o diagrama

| Elemento | Cor | Significado |
| --- | --- | --- |
| Usuário | azul escuro | Pessoa que envia e busca documentos |
| Contêineres do monólito | azul | Partes do Paperless-ngx que rodam ou guardam dados separadamente |
| Componentes do worker | azul claro | Código que roda dentro do processo do worker Celery |
| Anti-Corruption Layer | laranja | Camada de isolamento entre o modelo do Paperless e o contrato do serviço OCR |
| OCR Mock | cinza | Microsserviço OCR, implantado de forma independente. Simulado nesta versão do diagrama, real hoje |
| Seta contínua | | Fluxo ativo quando a flag da ACL está ligada |
| Seta pontilhada | | Caminho legado, usado quando a flag está desligada ou o documento está fora do escopo |
| Seta grossa | | Única fronteira de rede entre o monólito e o serviço OCR |

## Fluxos de dados

1. O usuário envia o documento para a Web/API, que publica a task `consume_file` no broker com um `task_id`.
2. O worker executa a task. O `ConsumerPlugin` pergunta ao registry qual parser usar.
3. Se a flag `PAPERLESS_OCR_ACL_ENABLED` está ligada, `allow_remote` permite e o vencedor é o Tesseract, o parser é trocado pela ACL. Em qualquer outro caso o caminho legado continua igual.
4. A ACL envia os bytes do documento e as opções de OCR ao serviço em `multipart/form-data`, consulta o status e baixa o PDF pesquisável.
5. A ACL devolve texto e PDF ao `ConsumerPlugin` no formato do `ParserProtocol`. O monólito persiste uma única vez no banco e no storage e atualiza o índice.

## Fluxos de autenticação

- **Usuário para o monólito:** sessão ou token do Paperless. O IAM do monólito continua sendo a única autoridade sobre usuários, grupos e permissões por documento. Ele não foi redesenhado.
- **ACL para o serviço OCR:** credencial de serviço, `Authorization: Bearer`, lida de variável de ambiente. Na PoC é um token de desenvolvimento descartável.
- **O que não atravessa a fronteira:** identidade do usuário, permissões, objetos do ORM, caminhos locais e payload do Celery. O `task_id` vai apenas como chave de idempotência e de correlação, nunca como autenticação.

## Decisões de modelagem

- **A ACL é componente, não contêiner.** Ela é um pacote Python, `paperless-ocr-acl`, instalado na imagem do worker e executado no mesmo processo. Por isso aparece dentro da fronteira do worker.
- **Web/API e worker aparecem separados.** Na imagem oficial os dois sobem no mesmo contêiner, gerenciados pelo s6. A separação no diagrama é lógica e mostra onde cada responsabilidade vive.
- **O serviço OCR é um sistema à parte.** Ele tem implantação, release e repositório próprios e não acessa banco, broker, volumes nem índice do Paperless.
- **O microsserviço era simulado nesta fase.** Na PoC o OCR Mock devolvia texto fixo e um PDF sintético: o objetivo era validar o contrato e a integração, não a qualidade do OCR. O motor real entrou depois, atrás do mesmo contrato, sem mudar nada do lado do monólito. Era esse o ponto de desenhar a fronteira primeiro.

## Código-fonte Mermaid

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 320, "nodeSpacing": 40, "rankSpacing": 55}, "themeVariables": {"fontSize": "15px"}}}%%
flowchart TB
    user(["<b>Usuário</b><br/>[Pessoa]<br/>Envia e busca documentos<br/>pela UI ou API"])

    subgraph PL["Paperless-ngx — monólito  [Sistema de software]"]
        direction LR
        web["<b>Web / API</b><br/>[Contêiner: Django + DRF + SPA Angular]<br/>Autentica o usuário, recebe upload,<br/>publica a task e atende a busca"]
        broker[("<b>Broker</b><br/>[Contêiner: Valkey/Redis]<br/>Fila de tasks Celery")]
        subgraph WK["Worker de ingestão  [Contêiner: Celery, mesmo processo do monólito]"]
            direction LR
            consumer["<b>ConsumerPlugin</b><br/>[Componente: Python]<br/>Seleciona o parser e persiste<br/>o resultado uma única vez"]
            acl["<b>Anti-Corruption Layer</b><br/>[Componente: pacote paperless-ocr-acl]<br/>Implementa ParserProtocol e traduz<br/>para o contrato HTTP OCR v1"]
            tess["<b>OCR legado</b><br/>[Componente: OCRmyPDF + Tesseract]<br/>Rota padrão e rollback"]
        end
        db[("<b>Banco</b><br/>[Contêiner: PostgreSQL]<br/>Documentos, tasks, permissões")]
        files[("<b>Storage</b><br/>[Contêiner: volumes]<br/>Original, archive, thumbnail")]
        idx[("<b>Índice</b><br/>[Contêiner: Tantivy em disco]<br/>Texto para busca")]
    end

    subgraph OS["Serviço OCR — implantação independente  [Sistema de software]"]
        mock["<b>OCR Mock (simulado)</b><br/>[Contêiner: Python stdlib HTTP, Docker read-only]<br/>Aceita job, simula OCR e devolve<br/>texto fixo + PDF sintético"]
    end

    user -- "HTTPS · sessão ou token<br/>do usuário (IAM Paperless)" --> web
    web -- "publica consume_file<br/>com task_id" --> broker
    broker -- "entrega task" --> consumer
    consumer -- "flag ON + allow_remote +<br/>vencedor = Tesseract" --> acl
    consumer -. "flag OFF ou fora do escopo<br/>(caminho legado)" .-> tess
    acl == "HTTP contrato v1 · Bearer de serviço<br/>Idempotency-Key = task_id<br/>POST job · GET status · GET artifact" ==> mock
    consumer -- "ORM · transação" --> db
    consumer -- "grava arquivos" --> files
    consumer -- "signals → indexação" --> idx
    web -- "ORM · checa permissões" --> db
    web -- "busca autorizada" --> idx

    classDef person fill:#08427b,stroke:#052e56,color:#fff
    classDef container fill:#1168bd,stroke:#0b4884,color:#fff
    classDef comp fill:#85bbf0,stroke:#5d82a8,color:#000
    classDef acl fill:#f5a623,stroke:#b57a12,color:#000
    classDef ext fill:#999999,stroke:#6b6b6b,color:#fff
    class user person
    class web,broker,db,files,idx container
    class consumer,tess comp
    class acl acl
    class mock ext
    style PL fill:#ffffff,stroke:#444,stroke-dasharray: 6 4,color:#000
    style WK fill:#eef5fc,stroke:#1168bd,stroke-dasharray: 4 3,color:#000
    style OS fill:#ffffff,stroke:#444,stroke-dasharray: 6 4,color:#000
```

## Referências

- [Laboratório 3 — Atividade 2: PoC da ACL](../../Laboratories/Lab3/Lab3-Atv2.md)
- [Laboratório 3 — Atividade 3: Planejamento de Migração Segura e Incremental](../../Laboratories/Lab3/Lab3-Atv3.md)
- Repositório OCR, branch `feature/lab3-ocr-acl-poc`: ACL em `packages/paperless-ocr-acl/` e OCR Mock em `services/ocr-mock/`
- Repositório Paperless, branch `feature/lab3-ocr-acl-poc`: adaptador em `src/documents/consumer.py` e Compose isolado em `docker/compose/docker-compose.ocr-poc-integration.yml`
