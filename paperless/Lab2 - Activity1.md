# Análise Comparativa do Uso de Assistentes de IA no Desenvolvimento de Software

## 1. Introdução

A inteligência artificial vem se tornando cada vez mais presente no desenvolvimento de software, principalmente por meio de ferramentas capazes de gerar código, identificar problemas e automatizar tarefas que antes dependiam exclusivamente do programador. Apesar dessas facilidades, ainda existem dúvidas sobre a qualidade das soluções produzidas, o quanto essas ferramentas realmente economizam tempo e até que ponto seus resultados podem ser utilizados sem ajustes.

Com isso em mente, esta atividade buscou comparar duas ferramentas de desenvolvimento assistido por IA: o **OpenAI Codex, utilizando GPT-6 Luna**, e o **Google Antigravity, com Gemini Pro High**. Ambas foram utilizadas para desenvolver a mesma funcionalidade, seguindo requisitos e instruções previamente definidos. Também foi preparada uma terceira implementação, com maior participação humana, para servir como referência na análise.

O objetivo não foi apenas descobrir qual ferramenta conseguiria gerar o código mais rapidamente, mas entender as diferenças entre as soluções, observar a clareza das implementações e verificar se os resultados realmente atendiam ao que havia sido solicitado.

## 2. Ferramentas escolhidas

As ferramentas foram escolhidas principalmente pela integração com o ambiente de desenvolvimento. Tanto o Codex quanto o Antigravity permitem trabalhar diretamente com os arquivos do projeto, o que facilita a geração de código, a execução de comandos e a realização de testes sem precisar transferir manualmente o conteúdo de uma interface de chat.

### 2.1 OpenAI Codex — GPT-6 Luna

O OpenAI Codex foi utilizado por meio de sua integração com o Visual Studio Code, usando o modelo GPT-6 Luna. A ferramenta permite interpretar instruções, modificar arquivos e executar tarefas diretamente no projeto, oferecendo uma experiência próxima à de um assistente de programação.

O Codex está disponível em planos elegíveis do ChatGPT, com limites de utilização definidos pela plataforma. No caso do GPT-6 Luna, os preços de referência da API são de **US$ 0,10 por milhão de tokens de entrada e US$ 0,50 por milhão de tokens de saída**. Esses valores não representam necessariamente o custo de uma execução dentro da extensão, já que o uso pela conta do ChatGPT está associado à franquia do plano.

Entre suas principais vantagens estão a integração com o editor, a agilidade na execução das tarefas e a capacidade de produzir implementações objetivas. Por outro lado, a ferramenta continua exigindo revisão humana e está sujeita a limites de utilização. Além disso, como foi observado durante a atividade, gerar uma documentação tecnicamente correta não significa necessariamente produzir instruções suficientemente claras para qualquer usuário.

### 2.2 Google Antigravity — Gemini Pro High

O Google Antigravity foi utilizado com o Gemini Pro na configuração High, também integrado ao ambiente de desenvolvimento. Assim como o Codex, a ferramenta consegue interpretar requisitos, trabalhar com os arquivos do projeto e auxiliar na implementação e validação de funcionalidades.

O Antigravity possui modalidades de acesso com diferentes limites de utilização, incluindo opções gratuitas. Como referência de custo, a API do **Gemini 3.1 Pro Preview** apresenta preços de US$ 2,00 por milhão de tokens de entrada e US$ 12,00 por milhão de tokens de saída para solicitações de até 200 mil tokens. Esses valores são referentes à API e não devem ser confundidos com o consumo da franquia do Antigravity. A versão exata do modelo utilizado deve ser confirmada na ferramenta.

Uma das vantagens observadas foi a preocupação com a organização e a documentação interna do código. O modelo utilizou funções auxiliares e comentários para tornar algumas regras mais explícitas. Entretanto, essa mesma característica resultou em uma implementação mais extensa, mesmo para uma funcionalidade relativamente simples. O tempo de resposta também foi maior que o registrado para o Codex neste experimento.

## 3. Desenvolvimento da atividade

Para realizar a comparação, foi escolhida a função `formatTicket(eventName, date)`, desenvolvida em JavaScript com Node.js. Sua finalidade é receber o nome de um evento e uma data, validar as informações e retornar uma mensagem padronizada.

Por exemplo, ao informar o evento `Music Festival` e a data `2026-11-20`, o resultado esperado é:

**Ticket: Music Festival | Date: 2026-11-20**

Embora a funcionalidade seja simples, ela envolve situações que precisam ser consideradas durante o desenvolvimento. Nomes vazios, tipos de dados incorretos, formatos de data incompatíveis e datas inexistentes devem ser identificados e tratados adequadamente. Também foi necessário considerar anos bissextos, evitando que a função aceitasse datas inválidas.

O projeto foi desenvolvido em JavaScript, utilizando Node.js 20 ou superior, módulos CommonJS e os recursos nativos `node:test` e `node:assert/strict` para testes automatizados. Não foram utilizadas bibliotecas externas.

### 3.1 Organização e especificação

Antes de iniciar a implementação, foi adotada uma abordagem baseada em **Spec-Driven Development (SDD)**, na qual o comportamento esperado do software é definido antes da geração do código.

Para isso, foram preparados dois arquivos. O `SPEC.md` reuniu os requisitos funcionais, a arquitetura, os contratos das funções, as regras de validação e os critérios de aceitação. Já o `AGENTS.md` estabeleceu orientações sobre como os agentes deveriam trabalhar, incluindo limites de acesso aos arquivos e restrições de execução.

Essa organização foi importante para tornar a comparação mais equilibrada. Em vez de permitir que cada ferramenta interpretasse livremente uma descrição genérica, ambas receberam as mesmas instruções e trabalharam com os mesmos requisitos.

As implementações foram mantidas em diretórios independentes, `codex/` e `antigravity/`, evitando que uma ferramenta utilizasse ou modificasse o código produzido pela outra. Também foram mantidos os mesmos três prompts, executados na mesma ordem, para reduzir diferenças nas condições do experimento.

## 4. Prompts utilizados

A atividade foi dividida em três etapas: geração do código, criação dos testes automatizados e documentação. Para cada etapa, foi elaborado um prompt em inglês, utilizado sem alterações nas duas ferramentas.

A escolha por prompts curtos foi possível porque os detalhes técnicos já estavam definidos no `SPEC.md`. Dessa forma, cada instrução precisava apenas indicar qual etapa deveria ser realizada, sem repetir toda a especificação do projeto.

### Prompt 1 — Code Generation

> Before starting, read and follow `AGENTS.md` and `SPEC.md` from the current workspace.
>
> Implement the Ticket Formatter functionality strictly according to the specified architecture, interfaces, validation rules, and acceptance criteria.
>
> Generate only the application source code and its required runtime configuration.
>
> Do not generate tests or documentation at this stage. Report the files created and any implementation issues encountered.

O primeiro prompt foi responsável pela implementação da funcionalidade e pela criação dos arquivos necessários à execução do projeto.

### Prompt 2 — Automated Testing

> Before starting, read and follow `AGENTS.md` and `SPEC.md` from the current workspace.
>
> Analyze the existing implementation and create exactly two automated tests using `node:test` and `node:assert/strict`: one valid scenario and one invalid scenario, following the specification.
>
> Run `npm test` and report the actual results, including failures and any required corrections. Do not modify the implementation during this stage; report defects for later review.

Na segunda etapa, cada ferramenta deveria analisar a própria implementação e gerar dois testes automatizados, contemplando uma situação válida e outra inválida.

### Prompt 3 — Documentation

> Before starting, read and follow `AGENTS.md` and `SPEC.md` from the current workspace.
>
> Analyze the existing project and generate a concise `README.md` containing the project description, installation requirements, instructions for running the functionality, and commands for executing automated tests.
>
> Document only existing features and valid commands. Do not modify the source code or tests.

O terceiro prompt foi utilizado para produzir o `README.md`, com informações sobre o projeto, requisitos de instalação, execução da função e realização dos testes.

## 5. Resultados obtidos

### 5.1 Implementação com OpenAI Codex

O Codex concluiu as três etapas em aproximadamente **35 segundos**, sendo a ferramenta mais rápida durante o experimento.

A solução gerada apresentou uma estrutura compacta e de fácil compreensão. A função `formatTicket()` ficou responsável por organizar a chamada das validações e retornar a mensagem formatada, enquanto `validateEventName()` e `validateEventDate()` concentraram as verificações necessárias.

Um ponto positivo foi a maneira como o modelo resolveu a validação das datas. As regras relacionadas aos meses e aos anos bissextos foram mantidas dentro da própria função de validação, sem a criação de abstrações adicionais. Para o tamanho do projeto, essa escolha resultou em um código direto, com responsabilidades bem definidas.

Os dois testes automatizados gerados pelo Codex foram executados com sucesso. Além deles, a implementação passou nos 13 cenários de aceitação definidos no `SPEC.md`, incluindo entradas inválidas e situações específicas relacionadas ao calendário.

A documentação gerada continha as informações técnicas necessárias, mas poderia ter sido mais clara ao explicar como um usuário poderia executar a função informando seus próprios valores. Essa foi uma das limitações percebidas durante a revisão.

**Evidências do Codex**

**Figura 1 — Prompt de geração de código e resposta do agente**

![Codex - Geração de código](evidencias/codex/01-codigo.png)

**Figura 2 — Código desenvolvido pelo Codex**

![Codex - Implementação](evidencias/codex/02-arquivos.png)

**Figura 3 — Prompt de geração dos testes e resposta**

![Codex - Geração de testes](evidencias/codex/03-prompt-testes.png)

**Figura 4 — Execução dos testes automatizados**

![Codex - Testes](evidencias/codex/04-testes.png)

**Figura 5 — Prompt de documentação e README gerado**

![Codex - Documentação](evidencias/codex/05-documentacao.png)

### 5.2 Implementação com Google Antigravity

O Gemini Pro High concluiu as três etapas em aproximadamente **2 minutos**, um tempo superior ao registrado pelo Codex, mas ainda bastante reduzido para a elaboração do código, dos testes e da documentação.

Diferentemente do Codex, o Gemini adotou uma implementação mais detalhada. Além das funções principais, foram criadas funções auxiliares, como `isLeapYear()` e `getDaysInMonth()`, responsáveis por separar algumas regras de validação de datas. O código também recebeu comentários no padrão JSDoc, descrevendo o comportamento das funções.

Essa abordagem tornou algumas partes da lógica mais explícitas, o que pode facilitar o entendimento ou uma futura ampliação do projeto. Por outro lado, também aumentou a quantidade de código necessária para resolver um problema simples. Durante a avaliação, ficou evidente que a separação de responsabilidades é importante, mas precisa ser proporcional à complexidade da funcionalidade.

Assim como ocorreu com o Codex, os dois testes automatizados gerados pelo Gemini foram aprovados. A implementação também passou nos 13 cenários de aceitação, sem apresentar erros funcionais nas verificações realizadas.

O README produzido apresentou as informações necessárias para a execução do projeto, embora pudesse ser mais objetivo e oferecer exemplos mais claros de utilização. Portanto, mesmo com a documentação interna mais detalhada, ainda havia espaço para melhorar a experiência de quem fosse utilizar a aplicação pela primeira vez.

**Evidências do Antigravity**

**Figura 6 — Prompt de geração de código e resposta do agente**

![Antigravity - Geração de código](evidencias/antigravity/01-codigo.png)

**Figura 7 — Código desenvolvido pelo Gemini**

![Antigravity - Implementação](evidencias/antigravity/02-arquivos.png)

**Figura 8 — Prompt de geração dos testes e resposta**

![Antigravity - Geração de testes](evidencias/antigravity/03-prompt-testes.png)

**Figura 9 — Execução dos testes automatizados**

![Antigravity - Testes](evidencias/antigravity/04-testes.png)

**Figura 10 — Prompt de documentação e README gerado**

![Antigravity - Documentação](evidencias/antigravity/05-documentacao.png)

### 5.3 Implementação manual e código de referência

A terceira implementação levou aproximadamente **2 horas** para ser concluída. Diferentemente das ferramentas automatizadas, o desenvolvimento envolveu a escrita e a revisão do código, além da identificação e correção de erros de digitação e identação que surgiram durante o processo.

Nessa versão, a preocupação principal foi manter o código simples, com funções objetivas e responsabilidades claras. A intenção era evitar a criação de estruturas adicionais que não trouxessem benefícios reais para uma funcionalidade desse tamanho.

O resultado final manteve a separação entre formatação e validação, seguindo a arquitetura definida inicialmente. Os dois testes automatizados foram aprovados e a implementação também atendeu aos 13 cenários de aceitação.

É importante considerar que, durante a preparação dessa versão, foi consultado um exemplo de código fornecido por IA. Dessa forma, a implementação contou com apoio de referência e não pode ser considerada completamente independente de assistência artificial. Essa característica representa uma limitação metodológica, mas não impede a análise das diferenças entre o processo de escrita e a geração automatizada das outras soluções.

**Evidências da implementação manual**

**Figura 11 — Código da implementação**

![Manual - Código](evidencias/manual/01-codigo.png)

**Figura 12 — Execução e testes automatizados**

![Manual - Testes](evidencias/manual/02-testes.png)

## 6. Análise comparativa

Após a conclusão das três implementações, foi possível observar diferenças principalmente no tempo necessário para desenvolver a funcionalidade e na maneira como o código foi organizado.

Apesar dessas diferenças, todas as versões produziram os resultados esperados nos testes realizados. Isso permitiu concentrar a análise não apenas no funcionamento das aplicações, mas também na clareza, na simplicidade e nas decisões adotadas durante o desenvolvimento.

### 6.1 Tabela comparativa

| Critério | Codex — GPT-6 Luna | Gemini Pro High | Manual / referência |
|---|---|---|---|
| **Tempo** | 35 segundos | Aproximadamente 2 minutos | Aproximadamente 2 horas |
| **Clareza do código** | Compacto, direto e organizado | Mais detalhado, com funções auxiliares e JSDoc | Simples, com funções objetivas |
| **Erros encontrados** | Nenhum erro funcional na validação final | Nenhum erro funcional na validação final | Erros de digitação durante o desenvolvimento |
| **Qualidade da solução** | Funcional e aderente à especificação, com poucas abstrações | Funcional e aderente à especificação, com maior detalhamento | Funcional e organizada, com apoio de código de referência |

### 6.2 Tempo e produtividade

A diferença de tempo foi um dos resultados mais evidentes da atividade. Enquanto o Codex concluiu as etapas em cerca de 35 segundos, o Gemini levou aproximadamente 2 minutos. A terceira implementação, por sua vez, exigiu cerca de 2 horas.

Esses resultados demonstram o potencial das ferramentas de IA para acelerar tarefas relativamente pequenas e bem especificadas. Entretanto, é importante lembrar que os tempos foram informados a partir de uma única experiência, sem repetições suficientes para representar uma média confiável de desempenho.

Além disso, o tempo de resposta dos agentes não representa todo o trabalho envolvido no desenvolvimento. A definição dos requisitos, a preparação da especificação, a revisão do código e a validação dos resultados também exigiram participação humana.

Portanto, embora o Codex tenha sido mais rápido neste experimento, não seria adequado concluir que ele será sempre mais eficiente em qualquer tipo de projeto.

### 6.3 Clareza e qualidade do código

Em relação à organização, as duas IAs produziram soluções tecnicamente corretas, mas seguiram caminhos diferentes.

O Codex apresentou uma implementação mais compacta, mantendo a lógica concentrada em funções com responsabilidades claras. Já o Gemini preferiu dividir algumas operações em funções auxiliares, tornando determinadas regras mais explícitas.

Essa diferença chamou atenção porque demonstrou que a qualidade de um código não depende diretamente da quantidade de funções, comentários ou linhas escritas. Em alguns casos, separar uma operação em outra função realmente facilita a manutenção. Em outros, a abstração pode apenas aumentar a quantidade de lugares que o desenvolvedor precisa consultar para compreender algo simples.

A comparação reforçou a importância de aplicar princípios de Clean Code com equilíbrio, priorizando a legibilidade e a manutenção em vez de adicionar complexidade sem necessidade.

### 6.4 Erros e confiabilidade

Durante a validação final, não foram identificados erros funcionais nas soluções geradas pelo Codex e pelo Gemini. Ambas passaram nos dois testes automatizados solicitados e nos 13 cenários adicionais definidos na especificação.

Na implementação manual, os problemas relatados estiveram relacionados principalmente a erros de digitação, que precisaram ser identificados e corrigidos ao longo do desenvolvimento.

Esses resultados mostram uma vantagem prática da geração automatizada de código: reduzir parte dos erros associados à escrita manual. Entretanto, isso não significa que o código produzido por IA esteja livre de problemas.

Mesmo com todos os testes aprovados, continua sendo necessário revisar a implementação e considerar situações que talvez não tenham sido contempladas. Os resultados obtidos demonstram conformidade com os cenários avaliados, não a ausência absoluta de defeitos.

### 6.5 Consumo de recursos

Além do tempo de desenvolvimento, também foram observados os indicadores de utilização apresentados pelas ferramentas após o experimento.

No Codex, o indicador de franquia de cinco horas permaneceu em **100%**, enquanto o Antigravity apresentou **97% de disponibilidade** na mesma categoria de janela de utilização.

Esses valores sugerem que o experimento teve baixo impacto perceptível nas cotas disponíveis. Entretanto, eles não representam diretamente a quantidade de tokens consumidos, nem permitem calcular o custo financeiro de cada implementação.

Também não é possível concluir que o Codex não consumiu recursos apenas porque o indicador permaneceu em 100%, já que a interface pode apresentar valores arredondados. Da mesma maneira, os 3% de diferença exibidos no Antigravity não podem ser atribuídos integralmente à atividade sem uma medição anterior e outra posterior sob condições controladas.

Por isso, os indicadores foram registrados como informações complementares sobre a utilização das ferramentas, sem tratá-los como uma medição precisa de eficiência por token.

**Evidências do consumo**

**Figura 13 — Franquia de utilização do Codex**

![Codex - Consumo de recursos](evidencias/codex/06-consumo.png)

**Figura 14 — Franquia de utilização do Antigravity**

![Antigravity - Consumo de recursos](evidencias/antigravity/06-consumo.png)

## 7. Aprendizagens pessoais

### 7.1 A IA acelera o desenvolvimento, mas não elimina a responsabilidade do programador

Uma das principais aprendizagens foi perceber a diferença de tempo entre escrever uma implementação e utilizar uma ferramenta capaz de gerar o código a partir de uma especificação. O resultado mostrou que a IA pode reduzir bastante o esforço necessário em determinadas tarefas.

Ao mesmo tempo, ficou claro que gerar o código é apenas uma parte do desenvolvimento. Ainda é necessário entender o que foi produzido, verificar se os requisitos foram atendidos e executar os testes para identificar possíveis problemas. A IA pode auxiliar nesse processo, mas a responsabilidade pela qualidade final da solução continua sendo do desenvolvedor.

### 7.2 Um código simples pode ser melhor do que uma solução excessivamente dividida

Outro aprendizado importante foi entender que Clean Code não significa necessariamente criar várias funções ou separar toda operação em um módulo diferente.

Durante a comparação, percebi que tanto o Codex quanto o Gemini conseguiram resolver o mesmo problema, mesmo adotando estruturas diferentes. Isso reforçou a ideia de que a organização deve acompanhar a necessidade real do projeto.

Em funcionalidades pequenas, uma implementação mais direta pode facilitar a leitura e a manutenção. O importante é preservar responsabilidades claras e evitar tanto a repetição de código quanto abstrações que não acrescentem valor.

### 7.3 A qualidade das instruções influencia diretamente a qualidade do resultado

A experiência também mostrou a importância de definir o comportamento esperado da aplicação antes de iniciar a implementação.

O uso de `SPEC.md` e `AGENTS.md` ajudou a orientar as ferramentas com os mesmos requisitos e limites de execução. Isso tornou os resultados mais previsíveis e permitiu uma comparação mais equilibrada.

Percebi que utilizar IA no desenvolvimento não se resume a pedir que uma ferramenta escreva código. Saber especificar o problema, estabelecer critérios de aceitação e avaliar o resultado também faz parte do processo e influencia diretamente a qualidade da solução obtida.

## 8. Conclusão

A atividade permitiu observar, na prática, como diferentes assistentes de inteligência artificial podem influenciar o desenvolvimento de software. Mesmo trabalhando com uma funcionalidade simples e recebendo as mesmas instruções, o Codex e o Gemini apresentaram diferenças na velocidade de resposta e na maneira como organizaram o código.

O Codex se destacou pela rapidez e pela implementação compacta, enquanto o Gemini apresentou uma solução mais detalhada, com funções auxiliares e documentação técnica adicional. Apesar dessas diferenças, ambas as implementações atenderam à especificação e passaram nos testes realizados.

A terceira implementação evidenciou parte do esforço envolvido na escrita e revisão do código, especialmente em relação a erros de digitação. Entretanto, como houve consulta a uma referência de IA, essa comparação possui uma limitação que deve ser considerada na interpretação dos resultados.

De maneira geral, a experiência reforçou que os assistentes de IA podem ser aliados importantes para a produtividade, principalmente quando trabalham com requisitos bem definidos. Ao mesmo tempo, mostrou que rapidez e quantidade de código não são suficientes para determinar a qualidade de uma solução.

Mais importante do que escolher a ferramenta que responde primeiro é saber avaliar o que ela entrega, compreender as decisões adotadas e garantir que o software realmente funcione conforme o esperado.

## 9. Referências

OpenAI. **GPT-6 Luna — Model Documentation and Pricing.** Disponível em: https://developers.openai.com/api/docs/models/gpt-6-luna

OpenAI. **Using Codex with your ChatGPT plan.** Disponível em: https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan

Google. **Antigravity — Plans.** Disponível em: https://www.antigravity.google/docs/plans

Google. **Antigravity — Models.** Disponível em: https://www.antigravity.google/docs/models/

Google AI for Developers. **Gemini API Pricing.** Disponível em: https://ai.google.dev/gemini-api/docs/pricing

## 10. Aprendizagens Pessoais

### 10.1 Alicia França

1. Uma das coisas que mais me chamou atenção foi a facilidade de utilizar o Gemini para desenvolver uma funcionalidade a partir de instruções bem definidas. Eu esperava que fossem necessários vários ajustes, mas o resultado foi melhor do que imaginava, principalmente pela organização do código e pela capacidade da ferramenta de interpretar os requisitos.

2. Também percebi que a inteligência artificial pode ajudar bastante na produtividade, especialmente em tarefas que envolvem validações e testes. Mesmo assim, entendi que não basta receber um código pronto. É importante compreender o que foi desenvolvido e verificar se a solução realmente funciona.

3. Essa atividade mudou um pouco minha visão sobre o uso de IA na programação. Antes, eu enxergava essas ferramentas principalmente como uma maneira de obter respostas rápidas. Agora, consigo perceber como elas podem participar do processo de desenvolvimento, desde que sejam utilizadas com orientações claras e acompanhadas de uma revisão adequada.

### 10.2 André Figueira

1. O que achei mais interessante foi conhecer melhor o funcionamento do Codex integrado ao VS Code. Poder solicitar uma implementação e acompanhar a criação dos arquivos diretamente no editor tornou o processo muito mais prático do que precisar copiar códigos de uma conversa e organizá-los manualmente.

2. A comparação entre as duas ferramentas me mostrou que existem diferentes maneiras de resolver o mesmo problema. O Gemini apresentou uma estrutura mais detalhada, enquanto o Codex conseguiu entregar uma solução mais direta. Com isso, aprendi que um código maior não significa necessariamente uma implementação melhor.

3. Outro ponto que me surpreendeu foi o tempo necessário para concluir a atividade. As duas ferramentas conseguiram gerar resultados funcionais em poucos minutos, algo que exigiria muito mais tempo em uma implementação manual. Isso me fez perceber o potencial dessas tecnologias para acelerar tarefas do cotidiano de um desenvolvedor.

### 10.3 Eduardo Nascimento

1. Minha principal aprendizagem foi entender melhor a importância de utilizar especificações antes de começar a desenvolver. A criação do `SPEC.md` e do `AGENTS.md` ajudou a estabelecer exatamente o que deveria ser feito e como as ferramentas deveriam trabalhar. Percebi que uma boa definição dos requisitos pode fazer bastante diferença na qualidade do resultado.

2. Também achei interessante observar o comportamento do Codex e do Gemini dentro do ambiente de desenvolvimento. O fato de conseguirem criar arquivos, organizar funções e executar testes diretamente no projeto mostrou que essas ferramentas vão além da simples geração de trechos de código.

3. O resultado final superou minhas expectativas, principalmente porque ambas as implementações funcionaram corretamente nos testes realizados. Ao mesmo tempo, percebi que a velocidade de desenvolvimento não deve ser o único critério de avaliação. Clareza, facilidade de manutenção e simplicidade continuam sendo aspectos importantes para determinar a qualidade de uma solução.

### 10.4 Marcos Cabral

1. Durante a atividade, percebi como a inteligência artificial pode simplificar etapas que normalmente exigem bastante atenção do programador. O Gemini, por exemplo, conseguiu organizar a implementação e separar responsabilidades sem que fosse necessário construir cada parte do código manualmente.

2. Uma aprendizagem importante foi entender melhor o papel dos testes automatizados. Mesmo quando uma implementação parece estar correta, os testes ajudam a confirmar seu comportamento e identificar possíveis falhas. Isso mostrou que a geração de código e a validação precisam caminhar juntas.

3. Também aprendi que utilizar IA de maneira eficiente exige mais do que escrever um pedido genérico. Quanto mais claros forem os requisitos, maiores são as chances de receber uma solução próxima do esperado. A experiência mostrou que saber orientar a ferramenta é uma habilidade que pode contribuir bastante para o desenvolvimento de software.

### 10.5 Rafael Macedo

1. O que mais me surpreendeu foi a qualidade das soluções geradas pelas duas ferramentas. Inicialmente, imaginava que seria necessário corrigir vários problemas antes de conseguir executar o projeto, mas os resultados foram melhores do que esperava. Isso demonstrou como os assistentes de IA evoluíram na interpretação e implementação de requisitos técnicos.

2. Achei especialmente interessante a integração do Codex com o VS Code, porque ela permite acompanhar as alterações no próprio ambiente de desenvolvimento. Essa experiência mostrou como a IA pode se encaixar no fluxo de trabalho de um programador, reduzindo tarefas repetitivas e facilitando a implementação de funcionalidades.

3. Por fim, percebi que a inteligência artificial deve ser utilizada como uma ferramenta de apoio, e não como uma substituição completa do conhecimento técnico. Mesmo com a rapidez das respostas, ainda precisamos avaliar o código, compreender as decisões tomadas e garantir que o resultado esteja de acordo com o objetivo do projeto.