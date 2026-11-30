# Lab 9 — Atividade 3 — Deploy funcional

O pipeline do commit `6a5b45b3` publicou as imagens de Paperless, OCR e Search
e executou `deploy-azure-vm` no staging Azure. A inspeção posterior confirmou
que os três contêineres usavam a tag `6a5b45b3`.

![Job deploy-azure-vm aprovado](evidencias/Atv1/deploy-azure-vm-passed.jpg)

O Paperless concentra o acesso ao fluxo de documentos. O OCR e o Search operam
na rede da composição, com sondas locais para diagnóstico. O Grafana permanece
em `127.0.0.1:13000` na VM, com acesso por túnel SSH. O ambiente privado de
observabilidade está fora do Git e tem permissão `600`.

| Verificação na VM após a recuperação | Resultado |
| --- | --- |
| Paperless `/api/documents/` sem autenticação | HTTP 401, esperado |
| OCR `/health` | HTTP 200 |
| Search `/health/ready` | HTTP 200 |
| Grafana `/api/health` | HTTP 200 |

Os volumes existentes foram preservados. Os procedimentos de CI/CD e operação
estão em `paperless/docs/deployment.md`. A análise do incidente está em
`paperless/docs/troubleshooting-lab9.md` e os dados das sondas no
[registro da recuperação](evidencias/Atv3/recuperacao.jsonl).

## Fluxo funcional em staging

Em 29/11/2026, um PNG sintético foi enviado pela API autenticada do Paperless
(HTTP 200). O OCR concluiu a tarefa em cerca de quatro segundos e devolveu
o texto esperado. O mesmo documento foi encontrado na busca do Paperless e
na consulta autenticada ao serviço Search, ambas com HTTP 200. A rota pública
do monólito estava em modo `legacy` e a consulta direta confirmou a indexação
externa. A exclusão do documento pelo endpoint de teste retornou HTTP 204.

[Registro do fluxo funcional](evidencias/Atv3/fluxo-funcional.jsonl) ·
[Correlação com logs e spans](evidencias/Atv2/correlacao-trace.jsonl)
