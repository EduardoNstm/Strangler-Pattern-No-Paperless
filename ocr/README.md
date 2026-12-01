# OCR Extraction

Repositório independente do serviço OCR, da Anti-Corruption Layer (ACL), dos contratos, testes e documentação da extração OCR para Paperless-ngx.

## Navegação

- [Documentação técnica e arquitetural](docs/README.md)
- [SDD principal](docs/00-sdd.md)
- [Especificação e rastreabilidade](docs/specs/ocr-extraction/README.md)
- [Planejamento e Arquitetura — página para GitLab Wiki](docs/wiki/Planejamento-e-Arquitetura.md)
- [Implementação e Evidências — página para GitLab Wiki](docs/wiki/Implementação-e-Evidências.md)
- [Microsserviço OCR Mock](services/ocr-mock/README.md)
- [Pacote ACL](packages/paperless-ocr-acl/pyproject.toml)
- [Evidências e limitações](docs/evidence/README.md)
- [Template para serviço novo](services/_template/README.md)

## Ambiente de desenvolvimento do mock

Copie `.env.example` para `.env`, preencha `OCR_MOCK_DEV_TOKEN` e use:

```bash
./scripts/dev-up.sh     # sobe o mock e espera o healthcheck ficar verde
./scripts/dev-down.sh   # derruba
```

A rede do Compose é interna: o mock não publica porta no host. Quem consome o serviço usa o nome dele na rede, `http://ocr-mock:8080`, como faz o Compose de integração.

## OCR real

O serviço tem dois motores atrás da mesma interface, escolhidos pelo build arg `OCR_ENGINE`: o `mock` determinístico, que é o padrão, e o `tesseract`, com OCRmyPDF e Tesseract de verdade, rodando local e sem serviço pago. Sem Paperless e sem `.env`:

```bash
./scripts/testar-ocr.sh --suite contract --engine mock
./scripts/testar-ocr.sh --suite contract --engine tesseract
./scripts/ocr-arquivo.sh    # passa pelo contrato o que estiver em entrada/
```

Os testes HTTP usam o motor selecionado; as simulações e as verificações de reconhecimento real ficam em módulos separados. O corpus inclui sete documentos sintéticos com manifesto e hashes de entrada. Comandos, resultados e limitações da TEST-02 estão em [resultados da execução TEST-02](docs/evidence/test02-results.json).

## Execução da suíte integrada

A suíte da ACL reutiliza as interfaces do checkout Paperless e não inicia o Compose. Requer Linux/macOS/WSL2, `uv`, dependências nativas e caminho explícito do Paperless:

```bash
PAPERLESS_REPO=/caminho/absoluto/para/paperless ./scripts/test-ocr-acl.sh
PAPERLESS_REPO=/caminho/absoluto/para/paperless ./scripts/test-ocr-acl.sh --engine tesseract
```

`--engine tesseract` acrescenta os testes reais da ACL aos testes rápidos. O E2E Compose é uma suíte separada: `scripts/testar-ocr.sh --suite integration --engine mock|tesseract`. O motor real seleciona os alvos de reconhecimento e de permissões, sem executar o mock. Consulte [roteiro de reprodução da PoC](docs/testing/reproduzir-poc.md).
