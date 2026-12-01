# Cutover da busca externa

### O problema

Mudar `PAPERLESS_SEARCH_MODE` para `external` não é suficiente. A busca passa a responder:

```
503 External search cutover prerequisites are incomplete.
```

Existe um portão de verificação antes da troca, em `documents/search/cutover.py`. Ele só libera quando o índice externo está provadamente equivalente ao legado. É proposital: sem isso dava para cortar a busca para um índice vazio e ninguém perceber.

### Os três comandos

Rodar dentro do contêiner `paperless`, nesta ordem:

```bash
python3 manage.py search_index_sync backfill
python3 manage.py search_index_audit
python3 manage.py search_cutover external --generation <gen> --probe-user-id <id> --apply
```

A geração sai do próprio relatório:

```bash
python3 manage.py search_cutover external
```

O campo `checks.generation` traz o valor, algo como `C1OsutKMRpKNerHSC0_MzA`. O `--probe-user-id` é o id de um usuário real; ele serve para o portão validar uma consulta autorizada de verdade.

### O que cada verificação cobra

| Verificação | Significa | Como satisfazer |
|---|---|---|
| `active_without_sync` | documentos no Paperless que nunca foram para o índice externo | `search_index_sync backfill` |
| `remote_integrity` | auditoria recente que confirma o que o índice tem | `search_index_audit` |
| `expected_generation` | a geração ativa é a que se espera | `--generation <gen>` |
| `public_consumers` | uma consulta autorizada real funcionou | `--probe-user-id <id>` |

O `active_without_sync` é o que mais pega. Ele conta **todos** os documentos que já estão no Paperless, não só os novos. Se o ambiente subiu documentos antes de ligar a indexação externa, todos precisam do backfill.

### Não use PAPERLESS_SEARCH_EXPECTED_GENERATION

A variável de ambiente também satisfaz o `expected_generation`, mas com ela ligada **toda busca quebra**:

```
SearchResponseError | Search generation changed during the query.
```

A resposta de `/internal/v1/search` do serviço de busca não traz o campo `index_generation`, vem nulo. O cliente do Paperless, em `documents/search/remote/client.py`, compara esse campo com a geração fixada e aborta.

O `openapi.json` do serviço de busca declara o campo e descreve ele como *"Compare with capabilities for reconciliation"*, mas nenhum caminho do código preenche: nem `application/search.py`, nem `infrastructure/opensearch/results.py`. É divergência entre o contrato publicado e a implementação.

Enquanto isso não for corrigido do lado do serviço de busca, passe a geração por `--generation` na linha de comando, que não liga a variável e não afeta as consultas.

### Atraso de indexação

A entrega ao índice externo é assíncrona. Um documento recém-enviado pode não aparecer na busca por alguns segundos. Em demonstração ao vivo vale subir o documento, mostrar outra coisa, e só então pesquisar.

### Rollback, e por que a variável não basta

```bash
python3 manage.py search_cutover legacy --apply
```

Depois do cutover, **mudar `PAPERLESS_SEARCH_MODE` de volta para `legacy` não tem efeito**. Em `search_mode()` o override gravado no banco é lido primeiro, e a variável de ambiente só vale quando não existe `SearchRuntimeState`:

```python
runtime = SearchRuntimeState.objects.filter(pk=1).first()
mode = runtime.mode if runtime else settings.SEARCH_MODE
```

Na prática: depois de um cutover, derrubar o contêiner e subir de novo com a variável em `legacy` continua servindo busca externa. Quem estiver demonstrando vê a tela do legado com os resultados vindo do microsserviço, sem nenhum aviso. O comando acima é o único jeito de voltar.

O rollback é seguro porque `search_legacy_index_writes` fica em `true` durante toda a migração: o índice legado continua sendo escrito e está pronto para responder de novo.

### Como conferir de qual índice veio o resultado

O log do contêiner `search-service` não serve para isso: depois de alguns reinícios o `docker logs` para de devolver as linhas novas, inclusive com `--since`. O teste que não depende de log é tirar um documento do índice externo e repetir a busca.

```bash
docker exec <search-backend> curl -s -X DELETE \
  "http://localhost:9200/search-documents-v1/_doc/<id>?refresh=true"
```

Se o documento sumir do resultado da API, a busca está vindo do microsserviço. Depois é só recolocar:

```bash
python3 manage.py search_index_sync backfill
```
