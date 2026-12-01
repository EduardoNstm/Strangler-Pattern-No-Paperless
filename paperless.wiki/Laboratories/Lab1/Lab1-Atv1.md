# Atividade #1 - Análise Inicial do Sistema Legado e Setup de Ambiente

## 1. Deploy local do Paperless-ngx
Para executar o sistema localmente utilizamos Docker e Docker Compose. Optamos pela configuração com PostgreSQL disponibilizada no próprio projeto.

Os arquivos utilizados para o ambiente foram:

- `docker-compose.postgres.yml`
- `docker-compose.env`
- `.env`

O arquivo `docker-compose.postgres.yml` foi utilizado como `docker-compose.yml`.

### 2.1 Comandos utilizados

No diretório `docker/compose`, foram executados os seguintes comandos:

![Pasted_image_20261001215800](uploads/274b249a65686fc791fb38a5ccaa4975/Pasted_image_20261001215800.png){width=900 height=483}

O comando cd .\docker\compose\ foi utilizado para acessar a pasta onde estão os arquivos de configuração do Docker Compose do Paperless-ngx.

O comando python3 -c "import secrets; print(secrets.token_urlsafe(64))" gerou uma chave secreta aleatória necessária para a configuração segura do Paperless-ngx.

O comando cp docker-compose.env .env foi usado para criar o arquivo `.env` a partir do arquivo de configuração `docker-compose.env`.

O comando docker compose -f docker-compose.postgres.yml up -d foi para iniciar os serviços do Paperless-ngx com PostgreSQL em segundo plano.

O comando docker compose -f docker-compose.postgres.yml logs -f webserver foi utilizado para acompanhar em tempo real os logs do webserver e verificar a inicialização do sistema.

![Pasted_image_20261001215641](uploads/a772525cdbff136a2e33bc545e6a46f2/Pasted_image_20261001215641.png){width=778 height=463}

Após a inicialização dos containers, acessamos a interface Web do Paperless-ngx pela porta 8000.

![Pasted_image_20261001220017](uploads/7fb9ef00a92a80e60a344f02cbef3e05/Pasted_image_20261001220017.png){width=900 height=509}

![Pasted_image_20261001220317](uploads/c8034a58673a4275216a4aca5e48d415/Pasted_image_20261001220317.png){width=900 height=510}

Com isso, foi possível confirmar que o sistema legado estava funcionando corretamente no ambiente local.

## 3. Identificação das principais funcionalidades

Durante a navegação na aplicação foram observadas funcionalidades relacionadas a gerenciamento de documentos, OCR, busca e controle de usuários. O OCR não funciona como uma página isolada do sistema. Ele faz parte do fluxo de processamento dos documentos enviados ao Paperless-ngx. Após um documento ser recebido, o sistema pode realizar reconhecimento de texto e utilizar o conteúdo extraído posteriormente na pesquisa. As configurações relacionadas ao OCR podem ser visualizadas na área de configuração da aplicação.

![image](uploads/4be051dd9b42ea8e89c5c268edd567ee/image.png){width=900 height=517}

A funcionalidade de busca pode ser acessada principalmente pela página de documentos, utilizando a barra de pesquisa.

![Pasted_image_20261002171546](uploads/4ccf63397116ea1c178c0c1b1bc92f63/Pasted_image_20261002171546.png){width=900 height=505}

# 4. Mapeamento dos Fluxos Principais

## 4.1 Upload de documento

O primeiro fluxo analisado foi o upload de documentos. O usuário autenticado pode enviar um arquivo através da interface Web. Para o teste foi utilizado um documento contendo texto visível, mas salvo como imagem sem texto selecionável, permitindo também observar o processamento por OCR.

O fluxo observado foi:

Usuário → Upload do arquivo → Processamento em segundo plano → Armazenamento → Documento disponível na aplicação.

Após o envio, o documento passa a ser processado pelo sistema antes de aparecer normalmente na lista de documentos.

## 4.2 OCR

O OCR é disparado durante o processamento do documento quando é necessário reconhecer o texto presente no arquivo. Para facilitar o teste, foi enviado um documento baseado em imagem, sem texto selecionável. Dessa forma, o sistema precisou extrair seu conteúdo textual. O processamento acontece em segundo plano e pode ser acompanhado pela página de tarefas da aplicação.

![Pasted_image_20261002163928](uploads/60270fe2ac8558a26538331e3255d87b/Pasted_image_20261002163928.png){width=900 height=523}

Depois que o processamento termina, o documento pode ser aberto pela página Documents. O resultado textual extraído pode ser visualizado no conteúdo do documento.

![Pasted_image_20261001221102](uploads/0a09f6e8035dbac8aec1b295cd8cc2af/Pasted_image_20261001221102.png){width=900 height=512}

![Pasted_image_20261002171339](uploads/3d4ee3116283ee983d8f0f4be75ec756/Pasted_image_20261002171339.png){width=900 height=514}

No teste realizado foi possível observar que o texto presente na imagem passou a existir como conteúdo textual dentro do Paperless-ngx. Esse conteúdo também pode ser utilizado pelo mecanismo de busca.

## 4.3 Busca de documentos

O Paperless-ngx possui busca integrada à interface de documentos. Para testar esse fluxo, pesquisamos uma palavra presente no conteúdo do documento utilizado no teste de OCR.

Termo utilizado no teste:

software

O fluxo observado foi:

Usuário informa termo → Sistema consulta documentos indexados → Resultados compatíveis são retornados → Usuário acessa o documento.

![Pasted_image_20261002171546](uploads/390bb98f749c3c551aec07f82e18f769/Pasted_image_20261002171546.png){width=900 height=505}

O teste também permitiu observar a relação entre OCR e Search, pois o texto reconhecido durante o processamento pode posteriormente ser encontrado através da busca.

## 4.4 Autenticação e permissões - IAM

O Paperless-ngx possui mecanismos de autenticação e autorização integrados ao sistema. A autenticação acontece por meio da tela de login. O usuário precisa informar suas credenciais antes de acessar as funcionalidades protegidas da aplicação.

![Pasted_image_20261002172026](uploads/ab16e48dea2e95e08ff987e64ec6ded2/Pasted_image_20261002172026.png){width=900 height=524}

Depois do login, o acesso às funcionalidades depende das permissões associadas ao usuário. O gerenciamento de usuários e grupos pode ser encontrado na área administrativa.

![Pasted_image_20261002172749](uploads/4c2d9f19943e31e641a50a2d632892cd/Pasted_image_20261002172749.png){width=900 height=506}

O sistema trabalha com usuários, grupos e permissões. Dessa forma, diferentes usuários podem possuir níveis diferentes de acesso à aplicação. Além das permissões gerais, documentos também podem possuir permissões específicas.

![Pasted_image_20261002172940](uploads/63b8cf8b2321b0ebef5011fa41c309c0/Pasted_image_20261002172940.png){width=900 height=514}

Assim, observamos que o IAM do sistema legado não está limitado somente ao login. Ele também controla quais recursos e documentos um usuário pode visualizar ou modificar.

# 5. Fluxograma dos processos

[![](https://mermaid.ink/img/pako:eNptk8mS2jAQhl9FpTMQGwwz-JDUsMzOUpOQQwQHldWAKrZEaZlxoHiYqRxyyjGXXP1ikUXwQNX4JHV__Xf_srTDiWSAY7xM5UuypsqgL4O5mgvkvisy07Z4VVwuUL3-EfXIo1xxsTjmez7a3_UVMBAJp1yj5-I15YzqT_uSOpJ9R6Jx8VMedM7Cn3nmowNyJwyoJU0AMYmmdAMqBa3rYpUvTsUGHh-S2SaVlCFW4onNQBhZjTb0zDWZKpk4DeqzCDKkYWWFk9-kVLzh1x6_2Q2OQkhAWccNRZP-07mZm9Opb8kwh8QeuMUZUvm9IzPDU76lyEBejpFzbVwXOLN169l70pcuU_x1M5a0pWmlencgTovufeiBXKmMbkFQBIgLBjl950wePPtI3kwyrjdSFL-fIX3nhEekZ3VCq_qRj47LAbVNnePkOOmHQ8_il3Nc4WOPT8hXUHzJk0MWuauB3I_NuNbFH9AVPfH0lDyB12byP2Z4uaQS2eNVxDW8Upzh2CgLNZw5ipZbvCuV5tisIYM5jt3S3Uub1xlV3-uJTKWa47nYu_oNFd-kzI4SStrVGsdLmmq3sxtGDQw4XSmaVVEFzqLqSysMjsMw8CI43uEcx61m1Agu251Ou9uKomYnrOEfOK5Hl40gaF90W62o242aUdje1_DW9w0bQdgJO91m1Ay6QeciaNcwMG6kGh2eo3-V-3-ZAy47?type=png)](https://mermaid.live/edit#pako:eNptk8ty2jAUhl9FozWk5g5etBMuSUjCZdLSRQULjXUATW2J0SVxYXiYTBddddlNt36xyqJ2YCZeSf_5zn_OkaUDjiQDHOJ1LF-iLVUGfRku1VIg912ThbbZq-JyharVj6hPHuWGi1UR73t1cBgoYCAiTrlGz9lrzBnVn445VZADR6Jp9lOefC7kzzzx6pCMhQG1phEgJtGc7kDFoHVVbNLVudnQ4yOy2MWSMsRyPLIJCCPL1kaeuSFzJSPnQX0UQYI0bKxw9ruYijf8xuO3h2FhhATkedxQNBs8XQ5ze971HRmlENkTt7pAynnHZGF4zPcUGUjzNlKujasCF2PdefaeDKSLZH9djzltaVy6jk_EedK9lx7ItUroHgRFgLhgkNJ3zuTBs4_kbUjG9U6K7PczxO-c8IT0rY5omT_x6jRvUNvYTRwVnX441cx-uYlLfOrxGfkKiq95dIoidzWQ-7EJ1zr7A7qkZ56ekyfw3kz-xwzPl1QiW1xFXMEbxRkOjbJQwYmjaL7Fh9xpic0WElji0C3dvbRplVH1vRrJWKolXoqjy99R8U3KpLBQ0m62OFzTWLud3TFqYMjpRtGkVBW4EdVAWmFw2Gt5DxwecIrDRrtzFXRb7U63W280W41OBf_AYbUWODlodYOg3mo2et1G51jBe1-2dhXU2rV2r96sB72g3QmcHzBupJqcXqN_lMd_dqEuFg)

O fluxograma mostra que upload, OCR, Search e IAM possuem relação entre si. O documento é recebido, processado e indexado. Posteriormente, o conteúdo pode ser pesquisado, respeitando as permissões do usuário autenticado.

## Fluxogramas detalhados

### Upload de documento
![Pasted_image_20261002192948](uploads/aad1669951d03b28b1b8347aabefdee8/Pasted_image_20261002192948.png){width=114 height=600}

### OCR (como é disparado? como visualizar o resultado?)
![Pasted_image_20261002193020](uploads/c5290ba62ddb344c636a6fa1ec9c2433/Pasted_image_20261002193020.png){width=219 height=600}

### Busca por documentos
![Pasted_image_20261002193036](uploads/9a3381471e77939aa49f9e3416822266/Pasted_image_20261002193036.png){width=109 height=600}

### Autenticação e permissões (IAM)
![Pasted_image_20261002193052](uploads/c2d01fe3e3a98eabeeded7842e9a3a16/Pasted_image_20261002193052.png){width=195 height=600}

# 6. Análise inicial

A partir dos testes foi possível perceber que OCR e Search são partes importantes do fluxo principal do Paperless-ngx. O OCR participa do processamento dos documentos e gera conteúdo textual que pode ser armazenado e posteriormente utilizado pela busca. O Search depende dos documentos e de seus conteúdos indexados para retornar os resultados. Também observamos que autenticação e permissões precisam ser consideradas durante uma futura extração desses módulos, pois os resultados e documentos apresentados pela aplicação dependem do usuário que está autenticado e de suas permissões. Essa análise inicial ajuda a entender alguns dos pontos de integração que deverão ser mantidos quando OCR e Search forem separados do sistema legado.