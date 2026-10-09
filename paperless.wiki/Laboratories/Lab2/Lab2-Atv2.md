## 1. Introdução

Este documento define como a equipe utilizará Inteligência Artificial durante o Capstone, que tem como objetivo modernizar o Paperless-ngx por meio da extração dos módulos OCR e Search para microserviços. A IA será utilizada como apoio no planejamento, desenvolvimento, testes e documentação, buscando melhorar a produtividade e a qualidade das entregas. Seu uso deverá ser ético, seguro e responsável, sem substituir o aprendizado, a análise crítica e as decisões dos integrantes.

## 2. Ferramentas de IA Selecionadas

A equipe escolheu **Gemini e Codex**, considerando a qualidade das respostas, a capacidade de desenvolvimento de código e o consumo de tokens.

| Ferramenta          | Modelo                                                        | Finalidade                                                                                 |
| ------------------- | ------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Gemini / Gemini CLI | Gemini Flash (versão disponível)                              | Análise de código, planejamento, documentação, explicações técnicas e sugestões de testes. |
| Codex               | Modelo de codificação disponível, priorizando custo-benefício | Implementação, refatoração, correção de erros, revisão de código e criação de testes.      |

A escolha dos modelos poderá ser ajustada conforme sua disponibilidade e desempenho. Serão priorizados modelos mais econômicos para tarefas simples e modelos com maior capacidade de raciocínio para problemas complexos.

**Limitações:** Ambas as ferramentas podem gerar código incorreto, informações desatualizadas, soluções incompatíveis com o projeto ou sugestões inseguras. Por isso, seus resultados deverão ser revisados.

O uso dessas ferramentas dependerá da autorização aplicável à atividade acadêmica. Quando houver exigência de utilização exclusiva de uma plataforma institucional, essa regra terá prioridade.

## 3. Mapeamento do Uso de IA no Fluxo do Projeto

### 3.1 Planejamento

**Uso permitido:** Apoiar a análise do sistema legado, identificação de dependências, organização do backlog e comparação de alternativas arquiteturais para extração dos módulos OCR e Search.

**Limitações:** A IA poderá sugerir soluções, mas as decisões arquiteturais deverão ser discutidas e aprovadas pela equipe, respeitando os requisitos do Capstone.

### 3.2 Codificação

**Uso permitido:** Auxiliar na compreensão do código existente, implementação dos microserviços, criação de endpoints, refatoração, correção de bugs e integração com o monólito.

**Limitações:** Nenhum código gerado será incorporado sem compreensão, revisão e validação. A equipe deverá verificar sua compatibilidade com a arquitetura e os padrões definidos.

### 3.3 Testes

**Uso permitido:** Sugerir e gerar testes unitários e de integração, identificar casos extremos, criar dados fictícios e auxiliar na análise de falhas.

**Limitações:** Os testes deverão ser executados e seus resultados verificados pela equipe. A IA não poderá substituir a execução real nem gerar resultados fictícios.

### 3.4 Documentação

**Uso permitido:** Apoiar a elaboração de README, documentação de APIs, diagramas C4, descrição de fluxos e registros de decisões técnicas.

**Limitações:** Todo conteúdo deverá ser revisado para garantir clareza, precisão e coerência com o sistema implementado. Informações não verificadas não deverão ser apresentadas como fatos.

## 4. Diretrizes de Uso Ético

### 4.1 Práticas Recomendadas

- Utilizar IA como apoio, sem substituir o raciocínio e o aprendizado humano.
- Compreender, revisar e validar todo conteúdo gerado.
- Registrar e informar o uso relevante de IA nas entregas.
- Verificar informações técnicas e manter a responsabilidade pelas decisões.

### 4.2 Práticas Não Permitidas

- Apresentar conteúdo gerado por IA como trabalho exclusivamente próprio.
- Submeter código ou documentação sem revisão e compreensão.
- Utilizar IA para contornar avaliações ou regras acadêmicas.
- Inventar resultados, testes ou informações.
- Utilizar ferramentas não autorizadas para a atividade.

## 5. Segurança no Uso de IA

### 5.1 Práticas Seguras

- Utilizar dados fictícios ou anonimizados.
- Revisar comandos e alterações antes da execução.
- Verificar vulnerabilidades no código gerado.
- Validar dependências externas sugeridas pela IA.
- Utilizar controle de versão para acompanhar modificações.

### 5.2 Práticas Inseguras

- Compartilhar senhas, tokens, chaves de API ou credenciais.
- Enviar informações confidenciais do projeto ou de terceiros.
- Executar comandos sem compreender seus efeitos.
- Aceitar automaticamente alterações realizadas pela IA.

## 6. Riscos para o Projeto e para a Organização

### 6.1 Riscos Potenciais

Os principais riscos são vazamento de informações, vulnerabilidades de segurança, código incorreto ou pouco otimizado, problemas de licenciamento e dependência excessiva da IA.

### 6.2 Medidas de Mitigação

Para reduzir esses riscos, a equipe realizará revisões de código, testes manuais e automatizados, verificação de dependências e licenças, validação de boas práticas e acompanhamento das alterações pelo Git.

## 7. Validação e Revisão Humana

Todo material produzido com auxílio de IA deverá ser revisado por pelo menos um integrante da equipe.

- **Código:** deverá ser compreendido, revisado e testado antes da integração.
- **Testes:** deverão ser executados e seus resultados confirmados.
- **Documentação:** deverá ser conferida quanto à clareza e precisão.
- **Decisões técnicas:** deverão ser analisadas e aprovadas pela equipe, especialmente as relacionadas à arquitetura, integração e IAM.

A responsabilidade final pelas entregas continuará sendo dos integrantes do grupo.

## 8. Exemplos de Uso

### Exemplo 1 - Codex (Codificação e Testes)

**Prompt de exemplo:**

> Analise o endpoint do microserviço OCR, identifique possíveis problemas de validação e tratamento de erros e sugira testes unitários. Não altere o código antes da revisão.

**Resultado esperado:** Identificação de possíveis melhorias e sugestões de cenários de teste.

**Ajustes manuais previstos:** Avaliar as sugestões, adaptar o código aos requisitos e executar os testes.

**Justificativa:** Garantir que as melhorias sejam adequadas à arquitetura e realmente funcionem.

### Exemplo 2 - Gemini (Planejamento)

**Prompt de exemplo:**

> Analise as possíveis estratégias de integração entre o monólito Paperless-ngx e o microserviço Search, apresentando vantagens, desvantagens e riscos.

**Resultado esperado:** Comparação de estratégias de integração e identificação de possíveis riscos.

**Ajustes manuais previstos:** Comparar as alternativas com os requisitos e selecionar a abordagem mais adequada.

**Justificativa:** Garantir que a decisão arquitetural seja tomada pela equipe com base nas necessidades do projeto.

*Estes exemplos representam usos planejados. Após sua execução, o grupo deverá registrar os resultados e ajustes realmente realizados.*

## 9. Restrições Definidas pelo Grupo

A equipe estabeleceu as seguintes regras:

- **Planejamento:** IA poderá sugerir alternativas, mas não decidir a arquitetura.
- **Codificação:** Código gerado somente será aceito após revisão e testes.
- **Testes:** IA poderá auxiliar na criação, mas não substituir a execução e validação.
- **Documentação:** IA poderá apoiar a escrita, mas o conteúdo deverá representar o trabalho real.
- **Segurança:** Não serão compartilhados dados sensíveis ou credenciais.
- **Avaliações:** Serão respeitadas as restrições de uso de IA definidas pela Universidade.

**Critérios de aceitação:** As sugestões deverão ser compreensíveis, corretas, seguras, testadas quando necessário e compatíveis com os requisitos. Caso contrário, serão corrigidas ou rejeitadas.

Para controlar o consumo de tokens, serão utilizados prompts objetivos, apenas o contexto necessário e modelos ou níveis de raciocínio proporcionais à complexidade da tarefa.

## 10. Conclusão

A equipe utilizará Gemini e Codex como ferramentas de apoio ao desenvolvimento do Capstone, buscando melhorar a produtividade e a qualidade do projeto. Todo conteúdo produzido com auxílio de IA deverá passar por revisão e validação humana. Dessa forma, o grupo pretende aproveitar os benefícios dessas ferramentas sem comprometer o aprendizado, a segurança e a responsabilidade pelas entregas.