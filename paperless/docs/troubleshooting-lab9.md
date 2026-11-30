# Troubleshooting — indisponibilidade controlada do Search

Ensaio no staging Azure `capstone-azure-staging`, com Paperless, OCR e Search
na revisão de release `6a5b45b3`. As horas da tabela estão em UTC. No Recife,
o ensaio ocorreu na noite de 29/11/2026.

| Momento (UTC) | Observação |
| --- | --- |
| 30/11/2026 01:06:52 | O contêiner `search-service` encerrou após a parada planejada. |
| 01:07:32 | Início do estado ativo registrado pelo Prometheus para o alvo Search. A regra exige a condição por um minuto. |
| 01:17:37 | `up{job="search"} = 0` e `ServiceUnavailable` em `firing`. Paperless, OCR e cAdvisor permaneceram em `up = 1`. |
| 01:17:38 | O contêiner foi iniciado novamente com `docker start capstone-azure-staging-search-service-1`. |
| 01:18:35 | Search voltou a `up = 1`. O alerta encerrou e as quatro sondagens HTTP passaram. |

## Diagnóstico

A causa foi a parada controlada do processo do Search. O painel de disponibilidade
no Grafana isolou a queda na série do Search. O Prometheus confirmou que o alvo
deixou de responder e que o alerta disparou. Os logs no Loki mostraram que o
Paperless ainda emitia eventos HTTP e de tarefas no período. A captura de Loki
mostra o contexto do incidente, sem atribuir uma exceção específica à parada.
O trace `73610a2` (prefixo mostrado no Jaeger, 43 spans) pertence a uma operação
anterior em que Paperless e Search estavam disponíveis.

## Recuperação

A ação foi iniciar o contêiner existente. A confirmação ocorreu 57 segundos
depois do comando, sem recriar a stack ou remover volumes. O Search retomou o
endpoint de prontidão e o Prometheus voltou a coletar as quatro séries.

| Sonda após a recuperação | Resultado |
| --- | --- |
| OCR `/health` | HTTP 200 |
| Search `/health/ready` | HTTP 200 |
| Grafana `/api/health` | HTTP 200 |
| Paperless `/api/documents/` sem autenticação | HTTP 401, esperado para a rota protegida |
| Prometheus | Paperless, OCR, Search e cAdvisor em `up = 1`, alerta Search encerrado |

As capturas do alerta, da disponibilidade, dos logs e o registro de recuperação
estão na Wiki do projeto, em `Laboratories/Lab9/Lab9-Atv2` e
`Laboratories/Lab9/Lab9-Atv3`.

## Como reproduzir

Em uma janela combinada com a equipe, pare apenas `search-service` na
composição de staging. Use `up{job="search"}` no Prometheus e observe
`ServiceUnavailable` após a janela da regra. Restaure o mesmo contêiner e
confirme o retorno da coleta, a prontidão e o encerramento do alerta.

## Verificação funcional após a recuperação

Às 01:23:01 UTC, o Paperless aceitou um PNG sintético via API autenticada.
A tarefa de OCR terminou com sucesso e o texto esperado foi recuperado.
A consulta pelo Paperless em modo `legacy` e a consulta autenticada ao
serviço Search devolveram o mesmo documento. O endpoint de exclusão do
documento de teste retornou HTTP 204.

O Jaeger encontrou 52 spans de Paperless, OCR e Search no trace
`6dc22e31ace24bf98e56ebed7ac287a8`. A consulta ao Loki pelo mesmo ID retornou
registros dos três serviços. Esses dados confirmam a telemetria após a
recuperação.
