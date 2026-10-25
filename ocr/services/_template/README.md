# Template de serviço

Esqueleto mínimo para um serviço novo nascer com a mesma forma do `ocr-mock`:
stdlib do Python, imagem `python:3.12-slim`, processo sem root, configuração por
variável de ambiente e rota `/health` sem autenticação.

O primeiro uso previsto é o serviço de busca, que sai do monólito depois do OCR.

## Como criar um serviço a partir daqui

```bash
cp -r services/_template services/search
```

Depois, dentro da pasta nova:

1. Em `Dockerfile`, troque o usuário `service` por um nome próprio (`searchsvc`).
2. Em `server.py`, as rotas de verdade entram em `do_GET` e nos métodos irmãos.
   O `/health` e a checagem de token já ficam prontos e não precisam mudar.
3. Em `tests/test_server.py`, acrescente os casos do contrato do serviço. Os
   quatro que já estão aqui cobrem saúde, recusa sem token, recusa com token
   errado e rota inexistente.
4. Registre o serviço num Compose em `docker/compose/`, no mesmo molde do
   `docker-compose.mock.yml`: rede interna, `read_only`, `cap_drop: ALL`,
   `no-new-privileges` e healthcheck apontando para `/health`.
5. Acrescente as variáveis novas ao `.env.example` da raiz.

## Variáveis

| Variável | Padrão | Para que serve |
| --- | --- | --- |
| `SERVICE_NAME` | `template` | Nome que aparece no log e na resposta do `/health` |
| `SERVICE_PORT` | `8080` | Porta dentro do contêiner |
| `SERVICE_DEV_TOKEN` | vazio | Token descartável exigido no `Authorization`. Vazio recusa tudo que é autenticado |

Renomeie o prefixo `SERVICE_` para o do serviço novo (`SEARCH_`) assim que a
pasta for copiada, para duas instâncias não disputarem a mesma variável.

## Rodar os testes

```bash
cd services/_template && python -m unittest discover -s tests
```

## Subir em contêiner

```bash
docker build -t service-template services/_template
docker run --rm -p 127.0.0.1:18090:8080 -e SERVICE_DEV_TOKEN=token-local service-template
curl http://127.0.0.1:18090/health
```
