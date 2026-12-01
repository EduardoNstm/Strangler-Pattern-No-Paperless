# Scrum — Week 9 (Nov 23–29, 2026)

**Objetivo da sprint:** automatizar a integração de Paperless, OCR e Search no
Azure e demonstrar como identificar e recuperar uma falha usando telemetria.

| Entrega | Resultado |
| --- | --- |
| [CI/CD](../../Laboratories/Lab9/Lab9-Atv1.md) | Pipeline de cinco estágios aprovado em `develop`. |
| [Observabilidade](../../Laboratories/Lab9/Lab9-Atv2.md) | Quatro alvos no Prometheus, painel no Grafana, logs no Loki e traces no Jaeger. |
| [Deploy funcional](../../Laboratories/Lab9/Lab9-Atv3.md) | Imagens versionadas no staging Azure e sondas confirmadas após a recuperação do Search. |

Na simulação, a métrica de disponibilidade isolou a queda no Search enquanto os
outros serviços permaneceram acessíveis. O alerta encerrou após a recuperação.
A prática adotada foi usar o fluxo de deploy para identificar a versão em
execução e as métricas para confirmar o retorno do serviço.
