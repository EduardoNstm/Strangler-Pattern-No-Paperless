# Plano de execução — Laboratório 9

Este plano acompanha a conclusão da Atividade 1 e a execução das Atividades 2 e 3 nos três repositórios (`paperless`, `ocr` e `search`). O Paperless coordena a composição integrada; cada serviço mantém seu código e pipeline próprios.

## Etapa 1 — Completar a Atividade 1

- [x] Conectar a configuração de cinco estágios de `prototype/ci-cd/.gitlab-ci.yml` ao `.gitlab-ci.yml` da raiz do Paperless.
- [x] Fazer os builds usarem os contextos Compose, incluindo o contexto adicional da ACL de OCR.
- [x] Tornar os builds dos três serviços obrigatórios e fazer o push falhar quando uma imagem estiver ausente.
- [x] Fazer os testes de contrato e E2E bloquearem o push; publicar as três imagens antes do deploy.
- [x] Passar as tags publicadas ao deploy e autenticar no Registry também no job de deploy.
- [x] Automatizar checkouts privados OCR/Search por SHA, com `CI_JOB_TOKEN` e falha explícita se o acesso entre projetos não estiver autorizado.
- [ ] Configurar a allowlist do `CI_JOB_TOKEN` nos projetos OCR e Search e executar o CI Lint do GitLab.
- [ ] Obter uma execução verde real com `validate → build → test → push → deploy` após publicar as alterações.
- [ ] Antes de qualquer cutover público para Search externo, seguir o runbook da wiki: backfill, auditoria, geração e consulta autorizada. O deploy fica em modo `legacy` até esse gate ser aprovado.

## Etapa 2 — Atividade 2: observabilidade

- [x] Reunir a stack e as configurações em `prototype/observability/`.
- [x] Exportar logs OTel para Loki e manter uma cópia rotacionada no volume local.
- [x] Manter tracing OpenTelemetry em Jaeger e métricas de aplicação no Prometheus.
- [x] Adicionar cAdvisor para métricas de CPU e memória dos containers e painéis no Grafana.
- [ ] Resolver a configuração de segredos no runner/VM e subir a stack integrada.
- [ ] Confirmar no Grafana os alvos Prometheus, logs OCR/Search/Paperless e traces correlacionados.
- [ ] Simular a indisponibilidade controlada do Search, diagnosticar pelo dashboard/logs e registrar a recuperação.

## Etapa 3 — Atividade 3: deploy funcional

- [x] Preparar deploy com healthchecks da aplicação e do Grafana.
- [x] Documentar configuração, acesso seguro, deploy, validação e reversão sem apagar volumes.
- [ ] Atualizar a VM pelo SSH já aberto, subir a stack com observabilidade e validar healthchecks.
- [ ] Coletar evidências reais do pipeline, dashboard, logs Loki, tracing e troubleshooting.
- [ ] Montar o PDF único do laboratório com diagramas e as evidências capturadas.

## Critérios de encerramento

O Lab 9 fica pronto quando os três repositórios têm pipelines verdes, o Paperless integrado passa pelo deploy do runner, a VM responde nos healthchecks, Grafana mostra métricas e logs, o erro controlado é identificado e recuperado, e o PDF final contém as capturas reais. Alterações locais de código não substituem a execução na VM nem as evidências do GitLab.
