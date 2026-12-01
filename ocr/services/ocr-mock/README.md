# OCR Mock

Serviço de desenvolvimento para o contrato HTTP v1. Consulte a documentação canônica em [`docs/implementation/ocr-mock.md`](../../docs/implementation/ocr-mock.md) e o contrato em [`openapi.json`](openapi.json).

## Como testar

Um comando constrói as duas imagens, roda a suíte do contrato nas duas e prova
que o motor real lê o documento:

```bash
./scripts/testar-ocr.sh
```

A prova monta um PDF com uma frase conhecida, rasteriza em PNG e manda a imagem
pelo contrato. A imagem não tem camada de texto, então o que voltar só pode ter
saído do OCR. Tudo roda com `--network none`: nenhum serviço pago, nenhuma chave
e nenhuma saída para a internet.

Para olhar um motor de cada vez:

```bash
docker build --build-arg OCR_ENGINE=tesseract -t ocr-engine:tesseract services/ocr-mock
docker run --rm --network none -v "$PWD/services/ocr-mock/tests:/app/tests:ro" \
  ocr-engine:tesseract python -m unittest discover -s /app/tests -v
```

Troque `tesseract` por `mock` para o motor padrão. A mesma suíte passa nos dois:
é essa a prova de que trocar a implementação não mexe no contrato.

## Testar com um documento seu

Jogue qualquer `.pdf`, `.png` ou `.jpg` na pasta `entrada/` da raiz do repositório
e rode:

```bash
./scripts/ocr-arquivo.sh
```

O arquivo vai pelo contrato como qualquer cliente mandaria, e o PDF pesquisável
e o texto aparecem em `saida/`. As duas pastas estão no `.gitignore`, então nada
do que você testar entra no repositório. Também dá para apontar um caminho
direto, sem copiar nada:

```bash
./scripts/ocr-arquivo.sh ~/Downloads/conta-de-luz.pdf
```

Um detalhe que confunde: PDF que já nasceu digital **já tem camada de texto**, e
o motor usa `--skip-text` para preservá-la. O texto volta, mas veio de lá, não do
OCR. Para ver o OCR trabalhando de verdade num PDF desses, use `--escanear`: ele
rasteriza o arquivo antes de mandar, igual a um documento que passou pelo
scanner, e no fim compara o que o OCR leu com o texto original.

```bash
./scripts/ocr-arquivo.sh --escanear entrada/contrato.pdf
```

O idioma padrão é `por+eng`. Mude com `OCR_IDIOMA=eng ./scripts/ocr-arquivo.sh`.

## Dados do serviço

Jobs, idempotência, entradas e PDFs são persistidos em SQLite e arquivos privados.
`OCR_MOCK_DATA_DIR` configura o diretório na execução direta; o Compose próprio
monta `ocr-data:/var/lib/ocr`. O backend exige uma única instância coordenadora,
sem suporte a réplicas compartilhando SQLite. Não usar storage do Paperless.

`DELETE /v1/ocr-jobs/{operation_id}` cancela de forma idempotente e autenticada.
Veja [persistência e recuperação](../../docs/implementation/ocr-mock.md#persistência-privada-e-recuperação)
para política de reinício, retenção e testes.
