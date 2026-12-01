# Strangler Pattern no Paperless-ngx

Projeto acadêmico do Grupo 2 da Jala University. O projeto aplica o padrão Strangler Fig ao Paperless-ngx. A modernização extrai o OCR e a busca para serviços independentes, mantendo o monólito responsável pelo fluxo de documentos, pela interface e pelas permissões.

## Estrutura do repositório

| Diretório | Conteúdo |
| --- | --- |
| [paperless](paperless/README.md) | Monólito, integração com os serviços, Docker Compose e automação de deploy |
| [ocr](ocr/README.md) | Serviço de OCR, motores mock e Tesseract e camada de adaptação (ACL) |
| [search](search/README.md) | Serviço de indexação e busca com OpenSearch |
| [paperless.wiki](paperless.wiki/README.md) | Diagramas, laboratórios, evidências e registros das sprints |

O [diagrama C4 de contêineres](paperless.wiki/Diagrams/C4/C4-Nivel2-Modernizado.md) mostra como os componentes se comunicam. O [guia do OCR](ocr/README.md) explica como executar testes locais, e o [guia de deploy e observabilidade](paperless/docs/deployment.md) documenta o ambiente usado no GitLab.

## Por que o CI/CD não roda no GitHub

O projeto foi desenvolvido no GitLab em três repositórios de código e uma wiki. Este repositório reúne o código e o histórico disponíveis em um único lugar. As configurações originais estão em [Paperless](paperless/.gitlab-ci.yml), [OCR](ocr/.gitlab-ci.yml) e [Search](search/.gitlab-ci.yml).

As definições `.gitlab-ci.yml` são executadas pelo GitLab CI/CD. O pipeline integrado foi configurado para o GitLab Runner da equipe, o GitLab Container Registry e o deploy em uma VM na Azure. O GitHub Actions procura workflows em `.github/workflows/`, e esta publicação não inclui uma migração do pipeline para esse formato. Um push aqui, portanto, não dispara os testes, a publicação de imagens nem o deploy do GitLab.

[Referência do GitLab CI/CD](https://docs.gitlab.com/ci/yaml/) · [Workflows do GitHub Actions](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflows)
