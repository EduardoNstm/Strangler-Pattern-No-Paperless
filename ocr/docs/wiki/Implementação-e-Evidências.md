# Implementação e Evidências

## Componentes

- [OCR Mock e contrato OpenAPI](../implementation/ocr-mock.md)
- [Pacote ACL](../../packages/paperless-ocr-acl/pyproject.toml)
- [Estratégia e comando de teste](../testing/reproduzir-poc.md)
- [Evidências e limitações](../evidence/README.md)

## Integração

O OCR Mock é construído como serviço independente. O ambiente E2E é definido pelo Compose versionado no repositório Paperless e usa banco, broker, rede e volumes próprios. O pacote ACL é enviado como contexto de build nomeado ao Dockerfile de integração; a flag da PoC é configurada apenas nesse ambiente.

O E2E faz upload e busca pela API HTTP real, observa a task Celery, correlaciona o evento ACL e verifica texto e PDF persistidos. O teste não usa `django.test.Client` para upload.

A separação de ownership e o contrato de integração entre checkouts estão em [reorganização dos repositórios](../architecture/reorganizacao-repositorios.md).

## Resultados

A quantidade planejada e preservada é de 13 casos pytest (7 ACL, 5 contrato do serviço, 1 E2E). O resultado pós-migração será registrado apenas depois de sua execução efetiva, em [evidências](../evidence/README.md). Prints permanecem marcados como reservados enquanto não forem capturados.

Os casos de contrato do serviço passaram de 5 para 8 com a entrada do motor real. A suíte integrada ainda não foi repetida depois dessa mudança, então o total dela não é afirmado aqui.

## OCR real

O serviço tem dois motores atrás da mesma interface, escolhidos na construção da imagem pelo build arg `OCR_ENGINE`: o `mock` determinístico, que segue como padrão, e o `tesseract`, com OCRmyPDF e Tesseract de verdade. Tudo roda local, sem serviço pago, sem chave de API e sem saída para a internet.

Os mesmos 8 testes passam nos dois motores, sem alteração. É a demonstração prática do que a ACL se propunha: trocar a implementação por trás sem o monólito perceber.

Um comando constrói as duas imagens, roda a suíte em cada uma e prova que o motor real lê o documento, conforme [como reproduzir](../testing/reproduzir-poc.md):

```bash
./scripts/testar-ocr.sh
```

Para avaliar com um documento próprio, `./scripts/ocr-arquivo.sh` passa qualquer `.pdf`, `.png` ou `.jpg` pelo contrato e grava o PDF pesquisável e o texto extraído. Os números medidos estão em [evidências](../evidence/README.md).

## Limites

O motor padrão da PoC é um mock determinístico. O motor real existe e é verificável, mas comprova que o contrato suporta OCR, não semântica de motores de produção, disponibilidade distribuída, shadow ou rollback distribuído. O E2E e os testes da ACL ainda rodam contra o mock; trocar o motor da integração depende de decisão do grupo, registrada na issue #3.
