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
./scripts/testar-ocr.sh     # constrói as duas imagens, roda a suíte nas duas e prova o OCR
./scripts/ocr-arquivo.sh    # passa pelo contrato o que estiver em entrada/
```

Os mesmos 8 testes de contrato passam nos dois motores, sem alteração. Detalhes em [execução e testes](docs/testing/reproduzir-poc.md) e os números em [evidências](docs/evidence/README.md).

## Execução da suíte integrada

A suíte preserva 7 casos da ACL, os do OCR Mock e 1 E2E real. Os casos de contrato do serviço passaram de 5 para 8 com a entrada do motor real, e a suíte integrada ainda não foi repetida depois disso. Requer checkouts independentes e caminho explícito do Paperless:

```bash
PAPERLESS_REPO=/caminho/absoluto/para/paperless ./scripts/test-ocr-acl.sh
```

O script constrói e inicia somente o projeto Compose isolado `paperless-ocr-poc-integration`; não aponta para o Compose/volumes do Paperless de desenvolvimento. As variáveis de credencial descartável da PoC devem estar configuradas no ambiente, sem serem gravadas no repositório. Consulte [execução e testes](docs/testing/reproduzir-poc.md).
