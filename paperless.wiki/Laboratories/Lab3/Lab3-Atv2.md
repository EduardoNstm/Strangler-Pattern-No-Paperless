# Laboratório 3 — Atividade 2: Prova de Conceito da Anti-Corruption Layer (ACL)

## 1. Introdução

Esta atividade formaliza a Anti-Corruption Layer como camada de isolamento entre o monólito Paperless-ngx e o microsserviço de OCR, e valida essa camada com uma Prova de Conceito (PoC). O objetivo não é implementar OCR real. O objetivo é confirmar que a ACL recebe as chamadas do monólito, conversa com um OCR simulado por um contrato versionado e devolve o resultado no formato que o Paperless já espera, sem acoplar o monólito ao serviço.

A PoC foi implementada pelo grupo a partir das descobertas da Atividade 1 e está publicada nos repositórios do projeto. Esta página reúne o diagrama C4 Nível 2 formal, onde está o código, como ele foi validado, as decisões técnicas, as descobertas, as limitações, os ajustes feitos na arquitetura e os riscos com suas mitigações.

## 2. Arquitetura formal: C4 Nível 2

O diagrama de contêineres foi revisado para refletir a arquitetura planejada com base na Atividade 1. Ele identifica o monólito, a camada ACL, o microsserviço OCR simulado e os fluxos de dados e de autenticação.

![C4 Nível 2 — Paperless-ngx, ACL e OCR Mock](../../Diagrams/C4/c4-nivel2-ocr-acl.png)

A legenda, a descrição de cada fluxo e o código-fonte Mermaid editável estão na página [C4 Nível 2 — Contêineres](../../Diagrams/C4/C4-Nivel2-OCR-ACL.md), que passa a ser a referência principal da arquitetura proposta.

### 2.1 O que mudou em relação ao C4 do Laboratório 1

| Antes | Agora | Motivo |
| --- | --- | --- |
| Microsserviços OCR e Search tracejados, ainda sem forma | Serviço OCR como sistema separado, com o OCR Mock implementado | A PoC criou o primeiro contêiner real fora do monólito |
| OCR como passo interno da tarefa do worker | Worker detalhado com `ConsumerPlugin`, ACL e OCR legado | A Atividade 1 mostrou que a costura é a escolha do parser no consumer |
| Nenhuma camada entre monólito e serviço | ACL destacada como único ponto que conhece o contrato remoto | Exigência do padrão Anti-Corruption Layer |
| Autenticação só do usuário | Dois fluxos separados: usuário para o monólito e serviço para o OCR | A identidade do usuário não pode atravessar a fronteira |

## 3. Prova de Conceito

### 3.1 Onde está o código

| O quê | Repositório | Caminho na branch `feature/lab3-ocr-acl-poc` |
| --- | --- | --- |
| ACL, pacote Python `paperless-ocr-acl` | [ocr](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/ocr/-/tree/feature/lab3-ocr-acl-poc) | `packages/paperless-ocr-acl/` |
| OCR Mock e contrato OpenAPI | ocr | `services/ocr-mock/` |
| Testes da ACL e de contrato do mock | ocr | `packages/paperless-ocr-acl/tests/`, `services/ocr-mock/tests/` |
| Runner da suíte integrada e demonstração do contrato | ocr | `scripts/test-ocr-acl.sh`, `scripts/demo-ocr-contract.py` |
| Adaptador mínimo no monólito | [paperless](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/tree/feature/lab3-ocr-acl-poc) | `src/documents/consumer.py` |
| Imagem e Compose isolados da PoC | paperless | `poc/Dockerfile.paperless-ocr-poc`, `docker/compose/docker-compose.ocr-poc-integration.yml` |
| Teste ponta a ponta | paperless | `tests/integration/test_ocr_acl_e2e.py` |
| Documentação técnica completa | ocr | `docs/`, com SDD, especificações, ADR-001 e plano de migração |

### 3.2 Fluxo validado

![Sequência validada pela PoC](evidencias/01-sequencia-poc.png)

O diagrama mostra o caminho que o teste ponta a ponta percorre. O upload entra pela API HTTP real, a task Celery chega ao `ConsumerPlugin`, a ACL substitui o Tesseract, conversa com o OCR Mock pelo contrato v1 e devolve texto e PDF. O documento é persistido uma única vez e fica disponível na busca.

### 3.3 Critérios da atividade e como foram verificados

| Critério da atividade | Como foi verificado | Resultado |
| --- | --- | --- |
| Recebe solicitações do monólito | Teste ponta a ponta: o upload HTTP gera a task, e o mesmo `task_id` aparece no log da ACL e na submissão ao mock | Atendido |
| Simula o processamento de OCR | OCR Mock aceita o job, devolve `completed`, o texto `OCR mock result` e um PDF sintético | Atendido |
| Retorna respostas no formato esperado | A ACL entrega `get_text()` e `get_archive_path()` do `ParserProtocol`. O Paperless persiste e a busca encontra o texto | Atendido |
| Mantém o contrato original | `ParserProtocol` não foi alterado. A ACL implementa a interface existente | Atendido |
| Evita acoplamento desnecessário | Nenhum objeto do ORM, `Path`, usuário ou payload Celery é enviado. A ACL vive em pacote separado e o monólito só tem um bloco de 13 linhas atrás de uma flag | Atendido |

### 3.4 Resultados das execuções

| Data | Quem | Ambiente | O que rodou | Resultado |
| --- | --- | --- | --- | --- |
| 15/10/2026 | Eduardo | Linux, Docker Compose isolado | Suíte integrada completa: 7 testes da ACL, 5 de contrato do mock e 1 ponta a ponta | 13 aprovados em 8,30 s. Runner total de 88 s |
| 17/10/2026 | André | Windows, sem Docker | 5 testes de contrato do mock | 5 aprovados em 0,55 s |
| 17/10/2026 | André | Windows, sem Docker | Demonstração do contrato v1 percorrendo as mesmas chamadas da ACL | 8 de 8 etapas aprovadas |

Na execução de 15/10, a task `54b242ff-c1b9-4663-b10c-89e8de97f050` gerou o documento de ID 1. O teste confirmou upload HTTP, conclusão da task Celery, evento da ACL correlacionado, texto e PDF persistidos e busca HTTP. O registro completo está em `docs/evidence/README.md` no repositório OCR.

Os 7 testes da ACL cobrem: conformidade com o `ParserProtocol`, roteamento opcional que preserva o Azure, ida e volta com PDF verificado, reuso da chave de idempotência em retry, erro classificado sem fallback, rejeição de arquivo grande antes da rede e timeout classificado.

### 3.5 Evidências

**Demonstração do contrato v1.** O script sobe o OCR Mock e faz as mesmas chamadas HTTP da ACL: envio do documento, consulta de status e download do PDF com verificação de tamanho, SHA-256 e cabeçalho `Digest`. Também exercita as três rejeições do contrato.

![Demonstração do contrato OCR v1](evidencias/02-demo-contrato.png)

**Testes de contrato do OCR Mock.**

![Testes de contrato do OCR Mock](evidencias/03-testes-contrato-mock.png)

As duas imagens reproduzem a saída real do terminal das execuções de 17/10/2026, convertida em imagem a partir do log. O token exibido foi gerado só para aquela execução e aparece truncado.

Para reproduzir a demonstração, a partir da raiz do repositório OCR:

```bash
python scripts/demo-ocr-contract.py
```

Para reproduzir a suíte completa, em Linux ou macOS com Docker:

```bash
PAPERLESS_REPO=/caminho/para/paperless ./scripts/test-ocr-acl.sh
```

## 4. Decisões técnicas

| # | Decisão | Alternativa descartada | Justificativa |
| --- | --- | --- | --- |
| D1 | ACL como pacote Python executado dentro do worker | ACL como serviço intermediário implantável | Menor mudança no monólito, um único salto de rede e rollback por flag. A alternativa só se justifica se a política de rede proibir o worker de chamar o serviço diretamente |
| D2 | Trocar o parser depois da seleção do registry, e só quando o vencedor é o Tesseract | Registrar a ACL como parser com pontuação própria | Pontuação alta tiraria o Azure da frente. Pontuação baixa ainda poderia vencer outros parsers. A troca pontual preserva a precedência existente |
| D3 | Feature flag `PAPERLESS_OCR_ACL_ENABLED`, desligada por padrão, respeitando `allow_remote` | Ativação permanente | Padrão Strangler Fig: o legado continua intacto e desligar a flag é o rollback |
| D4 | Contrato HTTP v1 assíncrono: `POST` multipart com resposta 202, consulta de status e download separado do PDF | PDF dentro do JSON ou resposta síncrona | Mantém a resposta pequena, permite processamento demorado e separa o binário do status |
| D5 | `task_id` do Celery como `Idempotency-Key` e como ID de correlação | Chave aleatória por chamada | Retry da mesma task reaproveita o mesmo job e o rastreamento liga log da ACL e log do serviço |
| D6 | Autenticação de serviço por Bearer token lido de variável de ambiente | Repassar a identidade do usuário ao serviço | O serviço OCR não precisa saber quem é o usuário. O IAM continua todo no monólito, como exige o Capstone |
| D7 | Falha remota vira `ParseError` com código estável, sem fallback automático para o Tesseract | Fallback silencioso | Fallback escondido mascara falhas e pode gerar dois resultados. O fallback só será permitido por política explícita e após estado terminal confirmado |
| D8 | Validação do PDF recebido por tamanho, SHA-256, `Digest` e cabeçalho `%PDF` | Confiar na resposta | Impede gravar artefato truncado ou corrompido |
| D9 | OCR Mock só com biblioteca padrão, contêiner somente leitura, sem privilégios e em rede interna | Mock em framework web | Zero dependências, superfície mínima e facilidade de rodar em qualquer ambiente |
| D10 | ACL, mock e documentação no repositório OCR. O Paperless guarda só o adaptador, o Compose isolado e o teste ponta a ponta | Tudo no repositório Paperless | Separa ownership e prepara o serviço para ter ciclo de release próprio |

O registro formal da decisão principal está no ADR-001, em `docs/specs/ocr-extraction/adr-001-acl.md` no repositório OCR.

## 5. Descobertas da PoC

1. **A costura certa é a escolha do parser no `ConsumerPlugin`.** Bastou um bloco de 13 linhas para desviar o fluxo, sem alterar o `ParserProtocol`, as configurações nem o modelo de dados do Paperless.
2. **O `task_id` chega à ACL sem mudar o `ParserContext`.** A ACL lê o ID da task pelo contexto do Celery, e o teste ponta a ponta confirmou o mesmo ID na task, no log da ACL e na chamada ao serviço.
3. **O mock diverge do desenho em códigos de erro.** Para MIME fora do escopo o mock responde 400, e o desenho prevê 415. O corpo de erro usa `{"error": ...}`, e o desenho prevê `{code, message, retryable, request_id, correlation_id}`. A ACL trata qualquer 4xx como falha classificada, então hoje isso não quebra nada, mas precisa ser alinhado antes do serviço real.
4. **O mock conclui o job na hora.** O status volta `completed` já na primeira consulta, então o laço de polling com estados intermediários nunca foi exercitado contra o serviço. O timeout só foi testado com uma exceção simulada.
5. **Web/API e worker rodam no mesmo contêiner.** Na imagem oficial os dois processos sobem juntos. A separação no C4 é lógica, e escalar o OCR independentemente depende do serviço externo, não do worker.
6. **A suíte completa só roda em Linux ou macOS.** O lockfile do Paperless não suporta Windows, e os testes da ACL carregam a configuração Django inteira. No Windows, só os testes do mock e a demonstração rodam fora do Docker.
7. **Reprodução local depende de um Docker estável.** Em 17/10, o Docker Desktop no Windows caiu duas vezes ao extrair a camada de 414 MB da imagem do Paperless, o que impediu repetir o ponta a ponta nessa máquina.

## 6. Limitações e próximos passos

### 6.1 Limitações

- O OCR Mock não faz OCR real. O texto é fixo e o PDF é sintético.
- Jobs e idempotência ficam em memória. Reiniciar o mock perde o estado.
- A credencial de serviço é um token de desenvolvimento, sem rotação e sem mTLS.
- Os modos SHADOW e REMOTE com fallback, o cancelamento por `DELETE` e o comparador não foram implementados.
- O PDF é carregado inteiro em memória pela ACL. O limite atual é 10 MiB nos dois lados.
- A PoC cobre só PDF, PNG e JPEG em modo `AUTO`.

### 6.2 Próximos passos

1. Alinhar o mock ao desenho: 415 para MIME, 413 para tamanho, 422 para conteúdo inválido e o corpo de erro padronizado.
2. Fazer o mock passar por `queued` e `running` com atraso configurável, para testar polling, deadline e cancelamento.
3. Rodar a suíte integrada no GitLab CI em runner Linux, para não depender da máquina de cada integrante.
4. Implementar o modo SHADOW, em que o local continua primário e o remoto só é comparado.
5. Trocar o token de desenvolvimento por credencial de workload com rotação.
6. Fazer streaming do artefato em vez de carregá-lo inteiro em memória.
7. Abrir merge request das branches `feature/lab3-ocr-acl-poc` depois da revisão do grupo.

## 7. Ajustes na arquitetura após a PoC

| Ajuste | Antes da PoC | Depois da PoC |
| --- | --- | --- |
| Configuração da ACL | Novas configurações em `paperless/settings` | Lida pelo próprio pacote ACL a partir de variáveis de ambiente. As mudanças em settings foram removidas |
| Propagação do `task_id` | Adicionar campos ao `ParserContext` | Leitura pelo contexto do Celery. `ParserContext` ficou intacto |
| Seleção da ACL | Entrypoint com pontuação no registry | Troca pontual depois do registry, só para o Tesseract |
| Localização do código | Tudo dentro do Paperless | ACL e mock no repositório OCR. O Paperless instala o pacote só na imagem de integração |
| Posição da ACL no C4 | Contêiner próprio | Componente dentro do worker, porque roda no mesmo processo |
| Ambiente de teste | Compose de desenvolvimento do Paperless | Compose isolado com banco, broker, rede e volumes próprios |

## 8. Riscos e mitigação

| # | Risco | Impacto | Mitigação proposta | Situação |
| --- | --- | --- | --- | --- |
| R1 | Mock e contrato divergirem, e o serviço real se comportar diferente do que a ACL espera | Alto | Testes de contrato gerados a partir do OpenAPI e corrigir o mock antes do serviço real | Aberto. Divergência em códigos de erro identificada |
| R2 | Polling e deadline falharem com serviço lento | Médio | Estados intermediários e atraso configuráveis no mock, com testes de deadline | Aberto |
| R3 | Falha remota deixar o documento sem processamento | Alto | Desligar a flag volta tudo ao Tesseract na hora. Fallback só por política explícita após estado terminal | Mitigado por flag |
| R4 | Retry criar job ou documento duplicado | Alto | `Idempotency-Key` igual ao `task_id`, e 409 para mesma chave com conteúdo diferente | Mitigado e testado |
| R5 | Vazamento de credencial de serviço | Alto | Token só por variável de ambiente, nunca logado. Próxima fase com secret store, rotação e mTLS | Parcial |
| R6 | Vazamento de dados do usuário ou do conteúdo | Alto | A ACL envia só bytes e opções. Logs registram código e duração, nunca texto ou arquivo | Mitigado |
| R7 | PDF corrompido ou truncado ser gravado | Médio | Validação de tamanho, SHA-256, `Digest` e cabeçalho antes de gravar | Mitigado e testado |
| R8 | Mudar a precedência do Azure sem aprovação | Médio | Troca só quando o vencedor é o Tesseract | Mitigado e testado |
| R9 | PoC não reproduzível fora da máquina de quem a criou | Médio | Rodar a suíte no GitLab CI em Linux e documentar os requisitos | Aberto |
| R10 | Arquivos grandes estourarem a memória do worker | Médio | Limite de 10 MiB nos dois lados, rejeitado antes da rede. Streaming na próxima fase | Parcial |

## 9. Conclusão

A PoC confirma que a ACL consegue isolar o Paperless-ngx do microsserviço de OCR. O monólito continua dono de usuários, permissões, persistência e busca, enquanto o serviço recebe apenas bytes e opções por um contrato versionado. A integração exige uma mudança mínima no legado, protegida por flag, o que permite migrar de forma incremental e voltar atrás a qualquer momento. As divergências de erro do mock, a falta de estados intermediários e a dependência de Linux para a suíte completa são os pontos a resolver antes de trocar o mock por um OCR real.
