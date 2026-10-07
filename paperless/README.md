# Paperless-ngx - Capstone SD6

## Objetivo

Analisar e modernizar partes do sistema legado Paperless-ngx. O foco do projeto será compreender e posteriormente separar os módulos de OCR e Search do monólito, permitindo que essas funcionalidades evoluam para serviços independentes e containerizados, mantendo a integração com o sistema legado.

## Sistema legado

O sistema analisado é o Paperless-ngx, uma aplicação open source para gerenciamento digital de documentos.

Principais funcionalidades analisadas inicialmente:

- Upload de documentos;
- Processamento OCR;
- Indexação e busca;
- Autenticação;
- Gerenciamento de usuários e permissões.

## Documentação

Documentação oficial do Paperless-ngx:

https://docs.paperless-ngx.com/

## Setup local

O ambiente foi executado utilizando Docker Compose com PostgreSQL.

Comandos utilizados:

```powershell
cd .\docker\compose\ 
python3 -c "import secrets; print(secrets.token_urlsafe(64))" 
cp docker-compose.env .env 
docker compose -f docker-compose.postgres.yml up -d 
docker compose -f docker-compose.postgres.yml logs -f webserver
```

## Tarefas iniciais concluídas

- [x] Análise inicial do Paperless-ngx;
- [x] Configuração do ambiente local;
- [x] Deploy utilizando Docker Compose;
- [x] Acesso à interface Web;
- [x] Teste de upload de documento;
- [x] Identificação do fluxo de OCR;
- [x] Visualização do conteúdo extraído pelo OCR;
- [x] Teste da busca de documentos;
- [x] Análise inicial da autenticação;
- [x] Análise inicial de usuários e permissões;
- [x] Criação do fluxograma dos processos principais.

## Funções dos membros

| Aluno   | Função          |
| ------- | --------------- |
| Allisia | Fullstack/scrum |
| André   | Fullstack       |
| Eduardo | Fullstack       |
| Marcus  | Fullstack       |
| Rafael  | Fullstack       |
