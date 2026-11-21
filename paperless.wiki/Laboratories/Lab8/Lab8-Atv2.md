# Lab 8 - Atividade 2 - Feature Flags

### Objetivo

Ligar e desligar as rotas novas do sistema moderno sem deploy, e deixar o caminho de volta pronto antes de precisar dele.

### Por que sem FlagSmith

O projeto já decidia rota por variável de ambiente em cinco pontos, e a busca já tinha override em banco com comando de cutover. Faltava registro, não ferramenta: as flags estavam espalhadas em `os.getenv` solto, em `settings` e num modelo do banco. O enunciado aceita variável de ambiente, então juntei tudo num lugar em vez de subir mais um serviço.

### As flags

| Flag | Variável | Padrão | Escopo |
|---|---|---|---|
| `ocr_acl` | `PAPERLESS_OCR_ACL_ENABLED` | `false` | backend, frontend |
| `ocr_shadow` | `PAPERLESS_OCR_SHADOW_MODE` | `false` | backend |
| `search_mode` | `PAPERLESS_SEARCH_MODE` | `legacy` | backend, frontend |
| `search_external_indexing` | `PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED` | `false` | backend |
| `search_legacy_index_writes` | `PAPERLESS_SEARCH_LEGACY_INDEX_WRITES_ENABLED` | `true` | backend |

Vale primeiro o override gravado no banco, depois a variável de ambiente, depois o padrão. Valor que a flag não aceita falha na hora.

### Onde ficou

```text
prototype/toggles/      flags.yml, toggles.py, rollback.sh, README.md
src/paperless/feature_flags.py              registro que a aplicação usa
src/paperless/tests/test_feature_flags.py   20 testes
```

O `flags.yml` repete o registro do Python para a operação não precisar subir o Django. Um teste falha se os dois divergirem.

### Backend, frontend e Compose

O `consumer.py` perdeu o `os.getenv` próprio e chama `feature_flags.habilitado("ocr_acl")`.

As flags de escopo `frontend` saem em `/api/ui_settings/`, o mesmo payload que a SPA já lê no carregamento. O Angular está no repositório só compilado, então a integração é pelo contrato da API, e tem teste que vira a flag e confere que o navegador recebe o valor novo. As flags de infraestrutura ficam fora desse payload.

No `docker-compose.ocr-poc-integration.yml`, `PAPERLESS_OCR_ACL_ENABLED` estava chumbada em `"true"` e virou `${PAPERLESS_OCR_ACL_ENABLED:-true}`.

### Evidências

![Testes do registro de flags](evidencias/Atv2/01-testes.png)

![Estado das flags e bloco do Compose](evidencias/Atv2/02-estado-flags.png)

Com duas flags fora do padrão, o CLI mostra o que está ligado e como voltar. No fim, um valor inválido sendo recusado:

![Plano de rollback e recusa de valor inválido](evidencias/Atv2/03-rollback-plano.png)

### Rollback

```bash
./rollback.sh busca     # volta o search_mode para legacy, sem reiniciar
./rollback.sh ocr       # devolve o OCR ao parser local
```

A busca volta sem reinício porque o `search_mode` é lido do banco a cada consulta. O OCR exige recriar o container, porque a flag vem do ambiente do processo.

### Como reproduzir

```bash
python -m pytest src/paperless/tests/test_feature_flags.py -v
cd prototype/toggles && python3 toggles.py estado
```

Branch [`feature/lab8-feature-flags`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/tree/feature/lab8-feature-flags/prototype/toggles), commit `b3a13ad`.
