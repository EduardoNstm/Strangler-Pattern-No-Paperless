# OCR Mock — implementação da PoC

O serviço independente em [`services/ocr-mock/`](../../services/ocr-mock/) implementa o contrato HTTP v1 para validar a integração. O motor é escolhido na construção da imagem, pelo build arg `OCR_ENGINE`, e os dois ficam atrás da mesma interface em [`engine.py`](../../services/ocr-mock/engine.py):

| Motor | Imagem | Comportamento |
| --- | --- | --- |
| `mock` (padrão) | 177 MB | responde `OCR mock result` e entrega um PDF sintético válido |
| `tesseract` | 584 MB | OCR real com OCRmyPDF e Tesseract, texto extraído do documento |

O padrão continua sendo `mock`, então nada muda para quem não pedir o contrário. O contrato HTTP não depende dessa escolha: é o mesmo código servindo os dois motores, e a mesma suíte passa em ambos.

O motor real roda inteiramente dentro do contêiner. Não há serviço pago, chave de API nem saída para a internet, e por isso o isolamento de rede do Compose continua valendo. Os pacotes de idioma `eng` e `por` vêm na imagem.

O OCR roda fora do ciclo da requisição: o `POST` devolve `202` com um job `accepted`, e um executor limitado o leva a `running` e depois `completed` ou `failed`. Erros do motor têm código próprio no contrato — `500 INTERNAL`, `503 ENGINE_UNAVAILABLE` e `504 DEADLINE_EXCEEDED`, os dois últimos marcados como retentáveis.

O contrato OpenAPI está em [`openapi.json`](../../services/ocr-mock/openapi.json). O serviço aceita `Idempotency-Key`, valida autenticação de desenvolvimento, limite de tamanho e MIME suportados, e expõe `/health`.

A integração com Paperless é realizada pelo pacote ACL em `packages/paperless-ocr-acl/`. O Paperless E2E, seu Compose isolado e o teste de ingestão permanecem no repositório `paperless`; consulte [como reproduzir](../testing/reproduzir-poc.md).

A ACL tem três limites independentes, todos inteiros positivos e configuráveis:

| Variável | Padrão | Aplicação |
| --- | --- | --- |
| `PAPERLESS_OCR_ACL_MAX_DOCUMENT_BYTES` | 10 MiB | Documento enviado |
| `PAPERLESS_OCR_ACL_MAX_ARTIFACT_BYTES` | 50 MiB | PDF recebido, que pode ser maior que a entrada |
| `PAPERLESS_OCR_ACL_MAX_RESPONSE_BYTES` | 10 MiB | Corpo de cada resposta JSON/textual, incluindo texto reconhecido, metadados e erros |

O tamanho anunciado é conferido antes de ler o corpo, e o limite também é
aplicado aos bytes recebidos em streaming. O PDF continua sujeito à validação
de tamanho real, SHA-256, `Digest`, MIME e assinatura; falhas removem o arquivo
parcial. A ACL solicita `Accept-Encoding: identity` e rejeita respostas HTTP
comprimidas antes da descompressão, para impedir expansão em memória antes da
checagem do limite. O limite JSON abrange o envelope completo em bytes.

As fixtures binárias usam atributos Git `binary` para preservar os hashes em
checkouts Windows/Linux. As regressões locais podem ser executadas sem OCR:

```bash
python -m unittest discover -s services/ocr-mock/tests -p test_corpus.py -v
python -m unittest discover -s scripts/tests -p test_corpus_checkout.py -v
python -m unittest discover -s packages/paperless-ocr-acl/tests -p test_acl_limits.py -v
```

O último comando requer HTTPX e simula as dependências de importação do
Paperless e o transporte HTTP; ele exercita o código da ACL, sem reconhecimento
real. Os testes de integração com o Paperless e o motor real são separados.

## Limites

O serviço reserva capacidade **antes de ler um upload novo**. A reserva atômica
inclui uma vaga entre execução/fila/upload, um registro retido e bytes suficientes
para o maior resultado permitido. Sem capacidade, responde `503`, com o envelope
existente (`ENGINE_UNAVAILABLE`, `retryable: true`) e `Retry-After` em segundos;
nenhum job ou associação de idempotência é criado. Após o commit de aceitação,
falhas na submissão ao executor preservam o job para nova tentativa pelo dispatcher.
Repetições verificam novamente o hash e as opções, mesmo
com a capacidade de novos jobs esgotada, e preservam a operação original.

| Variável do serviço | Padrão | Limite |
| --- | --- | --- |
| `OCR_MOCK_MAX_WORKERS` | 2 | Trabalhos executados simultaneamente |
| `OCR_MOCK_MAX_QUEUE` | 2 | Vagas adicionais; uploads novos também ocupam vagas; aceita zero |
| `OCR_MOCK_MAX_HTTP_CONNECTIONS` | 16 | Threads/conexões HTTP, incluindo clientes lentos e downloads |
| `OCR_MOCK_MAX_DOCUMENT_BYTES` | 10 MiB | Documento recebido em blocos de até 64 KiB |
| `OCR_MOCK_MAX_ARTIFACT_BYTES` | 50 MiB | PDF final e imagem preparada, inclusive durante subprocessos |
| `OCR_MOCK_MAX_TEXT_BYTES` | 1 MiB | Texto final e arquivos de texto intermediários |
| `OCR_MOCK_MAX_RETAINED_JOBS` | 128 | Jobs ativos/terminais mais reservas de upload |
| `OCR_MOCK_MAX_RETAINED_BYTES` | 256 MiB | Resultados e reservas conservadoras |
| `OCR_MOCK_CLEANUP_INTERVAL_SECONDS` | 1 | Intervalo do coletor periódico |
| `OCR_MOCK_UPLOAD_TIMEOUT_SECONDS` | 15 | Prazo de cabeçalhos/corpo HTTP, incluindo upload interrompido |
| `OCR_MOCK_RETRY_AFTER_SECONDS` | 1 | Espera anunciada em respostas 503 |
| `OCR_MOCK_SHUTDOWN_SECONDS` | 10 | Graça para concluir trabalhos antes de cancelar |
| `OCR_ENGINE_TIMEOUT_SECONDS` | 120 | Deadline único desde a reserva, incluindo upload, fila, preparação, OCR e extração |
| `OCR_ENGINE_MAX_IMAGE_PIXELS` | 25 milhões | Pixels antes de decodificar/normalizar uma imagem |

Cada reserva cobra `MAX_DOCUMENT_BYTES + MAX_ARTIFACT_BYTES + 6 * MAX_TEXT_BYTES + 128 KiB`:
o fator seis cobre escapes JSON; a margem cobre envelope e estruturas de estado.
Um job terminal cobra entrada + PDF retido + JSON serializado + 64 KiB de metadados;
a reserva máxima continua cobrada enquanto um worker cancelado ainda estiver ativo. Limites
inválidos ou um orçamento incapaz de reservar um único resultado impedem a partida.
O limite em bytes controla o orçamento de retenção; o limite de memória do Compose
também abrange Python, buffers transitórios, ferramentas nativas e tmpfs.

O multipart é processado incrementalmente para um diretório temporário privado,
sem cópias integrais do upload em memória. Apenas opções/cabeçalhos pequenos ficam
em memória; opções e cabeçalhos de cada parte têm limite de 8 KiB. O arquivo é
finalizado no armazenamento privado antes do aceite; o motor trabalha sobre
uma cópia descartável, inclusive com dados e tmpfs em volumes diferentes. Saídas são
verificadas durante a execução e antes de leituras limitadas. Estourar o limite de
saída termina o job com `RESOURCE_LIMIT` e `retryable: false`.

O coletor funciona sem novas requisições e remove apenas jobs terminais. O
`expires_at` inicial inclui deadline + retenção; a conclusão garante pelo menos
`OCR_MOCK_RETENTION_SECONDS` adicionais sem encurtar a data anunciada. Jobs ativos
nunca somem por retenção. Downloads e replays mantêm o resultado contabilizado
até liberar sua referência, inclusive quando a data expira durante a transferência.

Todos os subprocessos compartilham o prazo restante. A normalização de imagem
também roda em subprocesso; OCRmyPDF usa `--jobs 1`, e os threads OpenMP/BLAS são
limitados. Grupos de processos POSIX e Job Objects no Windows encerram também os
descendentes, inclusive aqueles deixados por um pai que já saiu. Diagnósticos das
ferramentas são descartados; a pequena saída de probes é limitada a 64 KiB.

SIGINT/SIGTERM interrompem a admissão e os uploads pendentes. O serviço aguarda a
graça configurada, cancela jobs restantes, encerra suas árvores de processos e
remove temporários. O Compose próprio usa `init`, CPU/memória/swap/PIDs limitados
(`OCR_CPUS=2.0`, `OCR_MEMORY_LIMIT=1g`, `OCR_PIDS_LIMIT=128`) e
`OCR_STOP_GRACE_PERIOD=20s`; mantenha essa graça maior que a graça da aplicação +
5 segundos. Usuário 10001, raiz somente leitura, tmpfs limitado, rede interna e
autenticação de jobs/artefatos permanecem em vigor.

Os logs `ocr_capacity` e `ocr_admission_rejected` expõem limites e uso
(`inflight`, `pending_uploads`, `replay_uploads`, `retained_jobs`, `retained_bytes`,
`reserved_bytes`), sem documentos, texto, nomes de arquivo ou credenciais.

Regressões sem toolchain OCR (incluem subprocessos e descendentes reais):

```bash
python -m unittest discover -s services/ocr-mock/tests -p test_limits.py -v
python -m unittest discover -s services/ocr-mock/tests -p test_process.py -v
```

- O motor `mock`, que é o padrão, não demonstra qualidade, idioma ou capacidade de um mecanismo OCR de produção.
- O motor `tesseract` demonstra que o contrato suporta OCR real, não desempenho nem qualidade de produção. Não houve ajuste de pré-processamento, idioma por página ou paralelismo.
- O backend SQLite exige uma única instância coordenadora e um sistema de arquivos local com locking e rename atômico. Múltiplas réplicas compartilhando SQLite e volumes NFS/SMB não são suportados.
- Autenticação e credenciais documentadas são exclusivamente de desenvolvimento.


## Persistência privada e recuperação

`storage.py` mantém `jobs.sqlite3` (SQLite transacional, WAL e `synchronous=FULL`)
e `jobs/<operation_id>/input` e `archive.pdf` em `OCR_MOCK_DATA_DIR`. Fora do
contêiner, o padrão é `services/ocr-mock/data/`, ignorado pelo Git; o Compose
próprio monta o volume nomeado `ocr-data` em `/var/lib/ocr`, gravável pelo UID
10001. Esse diretório pertence exclusivamente ao OCR: não apontar para banco,
ORM, diretórios ou volumes privados do Paperless. A composição integrada do
Paperless será atualizada separadamente e não recebe alterações nesta etapa.

Há exatamente **uma instância coordenadora por diretório de dados**, com lock
exclusivo de processo mantido durante toda a execução. Uma segunda instância
com o mesmo diretório falha na partida. Esse bloqueio não transforma SQLite em
um backend para múltiplas réplicas. Reinícios preservam os dados; apagar o volume
os remove.

Antes do `202`, o serviço escreve a entrada em arquivo temporário no próprio
volume, faz flush/fsync, finaliza com `os.replace` e confirma uma transação com
job, referência e SHA-256 da entrada, chave única e fingerprint. O fingerprint
considera bytes do documento e opções JSON normalizadas. Os dicionários do
runtime são caches limitados, reconstituídos do banco na partida. Replays
iguais recuperam o aceite original durante toda a retenção, mesmo com o motor
indisponível; bytes ou opções diferentes na mesma chave retornam `409`.

Na partida, jobs `accepted` voltam ao executor respeitando workers/fila e o
deadline absoluto original: upload e espera não ganham um novo prazo. Se o
prazo acabou, falham com `DEADLINE_EXCEEDED`. Jobs encontrados em `running`
falham deterministicamente com `INTERRUPTED`, sem texto ou artefatos; o
serviço não infere sucesso a partir de arquivos deixados no volume.
Jobs concluídos conservam texto, metadados e artefatos. PDF ausente ou com
checksum divergente invalida o resultado com `STORAGE_ERROR`.

O PDF é escrito como `archive.pdf.tmp` no diretório do próprio job, sincronizado
e finalizado atomicamente antes do commit de `completed` com checksum e tamanho.
Uma queda antes desse commit deixa o job interrompido, mesmo se o rename já
tiver ocorrido. Temporários e PDFs não publicados são removidos na recuperação.
No POSIX, também há fsync dos diretórios; no Windows, usa-se o rename atômico
oferecido por `os.replace`, sem fsync de diretório portátil. Os testes de queda
exercitam reinício de processo, não perda de energia do equipamento.

`DELETE /v1/ocr-jobs/{operation_id}` exige o mesmo Bearer token dos demais
endpoints privados. Persiste `cancelled`, com erro tipado `CANCELLED` e
`retryable: false`, antes de sinalizar cancelamento cooperativo de subprocessos.
Repetições retornam o estado terminal; conclusão/falha já confirmada permanece
com esse resultado. Worker tardio não sobrescreve cancelamento. A chave continua
reservada até a retenção expirar. A ACL converte `cancelled` em
`OCRACLParseError(code="cancelled")`, sem baixar artefatos, reenviar o job ou
acionar fallback local. Job desconhecido/expirado retorna `404`.

A coleta ignora jobs ativos e referências em uso. Para cada expirado, confirma
um tombstone `deleting=1`, remove somente nomes de arquivo conhecidos no
diretório derivado do UUID e então remove a linha, incluindo chave e fingerprint.
Falhas deixam o tombstone para repetir a coleta; uma nova instância termina essa
remoção antes de aceitar trabalho. Arquivos desconhecidos impedem a exclusão do
diretório e exigem inspeção, sem exclusão recursiva. Órfãos de aceitação sem
commit são recolhidos só em diretórios com UUID canônico. Referências gravadas
nos metadados nunca escolhem o alvo de exclusão. Use a retenção para descarte;
não manipule arquivos ou o SQLite de uma instância ativa.

As regressões incluem encerramento abrupto entre aceite e execução, durante
processamento, com PDF temporário/finalizado e depois da conclusão, além de
replay/conflito, cancelamento, integridade e coleta interrompida:

```bash
python -m unittest discover -s services/ocr-mock/tests -p test_storage.py -v
python -m unittest discover -s services/ocr-mock/tests -p test_process.py -v
python -m unittest discover -s packages/paperless-ocr-acl/tests -p test_acl_limits.py -v
```

## Operação local

O serviço exige `OCR_MOCK_DEV_TOKEN`, não publica porta no host, já que a rede do Compose é interna, usa somente o volume privado `ocr-data` e não se conecta ao Paperless. `GET /health` e `GET /openapi.json` ficam disponíveis sem autenticação; os endpoints `/v1/ocr-jobs` exigem Bearer token. `OCR_MOCK_MAX_DOCUMENT_BYTES` configura o limite (padrão 10 MiB) e `OCR_MOCK_RETENTION_SECONDS` a retenção persistente (padrão 300 segundos).

Os oito testes HTTP podem ser executados pelo runner integrado. Eles também são descobertos como `unittest` pelo pytest. Para rodar os dois motores de uma vez, sem o Paperless no caminho, use [`scripts/testar-ocr.sh`](../../scripts/testar-ocr.sh), descrito em [como reproduzir](../testing/reproduzir-poc.md). O runner único inicia o Compose E2E; ele não executa `down` nem apaga volumes. Para repetição do E2E com o mesmo namespace, use a mesma senha descartável de banco em cada execução. Se for necessário gerar novas credenciais, use novo `PAPERLESS_OCR_POC_VOLUME_NAMESPACE`; os volumes anteriores ficam preservados.
