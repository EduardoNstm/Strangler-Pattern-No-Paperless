# Ticket Formatter

O Ticket Formatter é uma aplicação desenvolvida em JavaScript com Node.js que permite formatar informações de ingressos para eventos. A função recebe o nome de um evento e uma data, valida os valores informados e retorna uma mensagem padronizada.

## Requisitos

Para utilizar o projeto, é necessário ter o **Node.js 20 ou superior** instalado. Não é necessário instalar dependências adicionais.

## Como utilizar

Abra o terminal na pasta principal do repositório e acesse o diretório do projeto:

```bash
cd manual
```

A função `formatTicket()` recebe dois parâmetros:

- **Nome do evento:** texto informado pelo usuário, como `Festival de Música`.
- **Data do evento:** uma data válida no formato `AAAA-MM-DD`, como `2026-11-20`.

Para utilizar a função, execute o comando abaixo no terminal, substituindo o nome e a data pelos valores desejados:

```bash
node -e "const { formatTicket } = require('./src/ticket'); console.log(formatTicket(process.argv[1], process.argv[2]))" "NOME DO EVENTO" "AAAA-MM-DD"
```

Os dois últimos valores são personalizáveis. Mantenha o nome do evento entre aspas, especialmente quando houver espaços, e informe a data no formato indicado.

### Exemplo de utilização

Para gerar um ingresso de um festival de música em 20 de novembro de 2026, execute:

```bash
node -e "const { formatTicket } = require('./src/ticket'); console.log(formatTicket(process.argv[1], process.argv[2]))" "Festival de Música" "2026-11-20"
```

O terminal exibirá:

```text
Ticket: Festival de Música | Date: 2026-11-20
```

Você pode repetir o comando com outros nomes e datas, sem precisar alterar os arquivos do projeto.

Caso algum valor seja inválido, a função retornará um erro informando o problema encontrado.

## Executando os testes

Para verificar o funcionamento da aplicação, abra o terminal na pasta `manual` e execute:

```bash
npm test
```

O comando executa dois testes automatizados: um verifica a formatação de um ingresso válido e outro verifica o tratamento de uma data inválida.

Ao finalizar, o terminal apresenta os resultados dos testes, permitindo identificar se foram aprovados ou se ocorreu alguma falha.