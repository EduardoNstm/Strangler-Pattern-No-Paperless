# Sinalizadores de migração (Lab Semana 8, Atividade #2)

Estratégia de adoção dos feature flags que sustentam a migração do monólito
Paperless para os microsserviços de OCR e de busca.

## Por que sem FlagSmith

O enunciado sugere o FlagSmith, mas aceita na mesma frase "variáveis de ambiente
ou sinalizadores no `docker-compose.yml`". O projeto já decidia rota por
variável de ambiente em cinco pontos antes deste laboratório, e a transição de
busca já tinha override persistido em banco com comando de cutover. Subir um
servidor de flags com banco próprio acrescentaria um ponto de falha entre o
consumidor e o OCR sem resolver nada que a variável não resolva nesta escala.

O que faltava não era a ferramenta, era o registro: as flags estavam espalhadas
em `os.getenv` solto, em `settings` e em um modelo do banco, sem lugar que
dissesse quais existem, qual o padrão e como voltar atrás.

## Onde cada coisa vive

| Arquivo | Papel |
| --- | --- |
| `src/paperless/feature_flags.py` | registro que a aplicação usa, sem I/O de arquivo |
| `prototype/toggles/flags.yml` | o mesmo registro para operação e para o Compose |
| `prototype/toggles/toggles.py` | lê o estado e gera o bloco do Compose, sem subir o Django |
| `prototype/toggles/rollback.sh` | ensaio de rollback contra a stack no ar |
| `src/paperless/tests/test_feature_flags.py` | testes, incluindo o que impede os dois registros de divergirem |

A duplicação entre o YAML e o Python é proposital: a aplicação não depende de
ler um arquivo que pode não estar na imagem, e a operação não depende de subir o
Django para saber o estado. O teste
`test_o_yaml_de_operacao_nao_saiu_de_sincronia_com_o_registro` falha se os dois
divergirem.

## As flags

| Flag | Variável | Padrão | Escopo |
| --- | --- | --- | --- |
| `ocr_acl` | `PAPERLESS_OCR_ACL_ENABLED` | `false` | backend, frontend |
| `ocr_shadow` | `PAPERLESS_OCR_SHADOW_MODE` | `false` | backend |
| `search_mode` | `PAPERLESS_SEARCH_MODE` | `legacy` | backend, frontend |
| `search_external_indexing` | `PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED` | `false` | backend |
| `search_legacy_index_writes` | `PAPERLESS_SEARCH_LEGACY_INDEX_WRITES_ENABLED` | `true` | backend |

Precedência na resolução: override de runtime gravado no banco, depois a
variável de ambiente, depois o padrão declarado. Valor fora do que a flag aceita
falha na hora, em vez de cair no padrão em silêncio.

## Regras de adoção

1. **Toda rota nova entra desligada.** O padrão de uma flag de migração é o
   comportamento legado, para que subir a versão não mude nada sozinho.
2. **Ninguém lê a variável direto.** Quem precisa decidir chama
   `feature_flags.habilitado(...)` ou `feature_flags.valor(...)`. Foi assim que
   o `consumer.py` parou de ter o próprio `os.getenv`.
3. **Flag de migração tem três estados, não dois.** O `search_mode` passa por
   `shadow` antes de `external`: os dois lados respondem, o resultado do novo é
   comparado e descartado. O `ocr_shadow` faz o mesmo para o OCR.
4. **A escrita no legado só desliga por último.** Enquanto
   `search_legacy_index_writes` estiver ligada, o rollback é trocar uma flag. Se
   for desligada antes da hora, voltar passa a exigir reindexação.
5. **Toda flag declara como se volta atrás.** O campo `rollback` do registro é
   obrigatório e aparece em `toggles.py rollback-plano`.
6. **Flag não é configuração permanente.** Quando a rota nova virar a única, a
   flag e o caminho antigo saem juntos do código.

## Uso

```bash
# o que está ligado agora e de onde veio o valor
python3 toggles.py estado

# o mesmo em JSON, para anexar como evidência
python3 toggles.py estado --json

# bloco environment para colar no docker-compose
python3 toggles.py compose-env

# o que está fora do padrão e o procedimento de volta de cada um
python3 toggles.py rollback-plano
```

No Compose, cada flag entra como `${VARIAVEL:-padrao}`, então a stack sobe no
comportamento legado e a troca é feita pelo `.env` ou pela variável da shell:

```bash
PAPERLESS_SEARCH_MODE=shadow docker compose -f docker/compose/docker-compose.search-integration.yml up -d
```

## Frontend

As flags marcadas com escopo `frontend` saem em `/api/ui_settings/`, dentro de
`settings.feature_flags`, que é o mesmo payload que a SPA já consome no
carregamento para decidir o que mostrar. O Angular não está neste repositório
como fonte, só compilado em `static/frontend/`, então a integração acontece pelo
contrato da API e é isso que o teste
`test_o_frontend_recebe_as_flags_pelo_ui_settings` garante. O teste seguinte
vira a flag e confere que o valor entregue ao navegador muda junto.

Só as flags de escopo `frontend` saem nesse payload. As de infraestrutura, como
`search_legacy_index_writes`, ficam fora de propósito: o navegador não tem o que
fazer com elas e cada campo exposto é superfície que não precisa existir.

## Rollback

```bash
./rollback.sh estado    # onde cada flag está
./rollback.sh busca     # volta o search_mode para legacy, sem reiniciar
./rollback.sh ocr       # devolve o OCR ao parser local
```

A busca volta sem reinício porque o `search_mode` tem override em banco, lido a
cada consulta. O OCR exige recriar o container, porque a flag é lida do ambiente
do processo. Os dois caminhos estão cobertos por
`test_ensaio_de_rollback_devolve_a_busca_ao_legado`.
