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

## Limites

O serviço desta PoC é um mock determinístico, sem OCR real. Não comprova semântica de motores de produção, disponibilidade distribuída, shadow ou rollback distribuído.
