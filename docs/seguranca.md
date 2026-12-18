# 🔐 Segurança, privacidade e operação do Sonarize (API)

**Última atualização:** dezembro/2026 — branch `seguranca/auditoria-2026-12`

Este documento descreve a configuração segura da API (FastAPI + MySQL), o modo
de privacidade padrão, a migração necessária e os procedimentos de troca de
credenciais. Todos os valores de exemplo são fictícios.

---

## 1. Modo local por padrão (privacidade)

- **Padrão (`RESUMO_PROVEDOR=nenhum`)**: o áudio é transcrito **localmente** com
  Whisper. Nenhum texto sai do servidor e nenhum resumo externo é gerado
  (`resumo` vem `null`).
- **Resumo com Gemini (`RESUMO_PROVEDOR=gemini`)**: o **texto integral da
  transcrição** é enviado ao Google Gemini. Exige `GEMINI_API_KEY` (a aplicação
  não inicia sem ela). Mesmo habilitado, o envio só acontece quando:
  - o cliente manda `resumo_externo=true` no upload (campo de formulário
    opcional), ou
  - o cliente não informa o campo e `RESUMO_EXTERNO_PADRAO=true`.
  `resumo_externo=false` sempre impede o envio.
- A resposta do `POST /transcricoes` traz `aviso_privacidade` com o destino e o
  conteúdo enviado. Antes de habilitar o Gemini, avalie a base legal (LGPD), os
  termos do provedor e informe os usuários.
- Logs e mensagens de erro **não** contêm o texto transcrito nem a mensagem bruta
  das exceções: o usuário vê uma *referência de suporte*, que aparece no log
  junto com o id da transcrição e o tipo do erro.

### Retenção e exclusão

- `DELETE /transcricoes/{id}` exclui definitivamente texto, resumo e metadados
  (somente o dono; outros usuários recebem 404).
- `RETENCAO_TRANSCRICOES_DIAS=N` exclui transcrições criadas há mais de N dias,
  na inicialização da API e com `python -m app.services.retencao` (agende em
  cron). **Padrão 0 (desativado)** para não apagar dados existentes sem uma
  decisão do responsável. Recomendado: 30.
- O arquivo de áudio é apagado logo após o processamento (sucesso ou erro).

## 2. Variáveis de ambiente

| Variável | Padrão | Descrição |
|---|---|---|
| `AMBIENTE` | `desenvolvimento` (`producao` no compose) | Em `producao` a API recusa `SECRET_KEY` fraca/de exemplo, banco com `root`, senha fraca ou SQLite |
| `DATABASE_URL` | — (obrigatória) | No compose é montada a partir de `MYSQL_USER`/`MYSQL_PASSWORD` |
| `SECRET_KEY` | — (obrigatória) | 32+ caracteres aleatórios |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | 30 | Validade do access token |
| `REFRESH_TOKEN_EXPIRE_DAYS` | 7 | Validade do token de renovação (agora aplicada) |
| `MYSQL_ROOT_PASSWORD` | — (obrigatória no compose) | Só o container do banco recebe |
| `MYSQL_USER` / `MYSQL_PASSWORD` | — (obrigatórias no compose) | Usuário de aplicação (não pode ser `root`; senha diferente da do root) |
| `MYSQL_DATABASE` | `sonarize_pro` | Nome do banco |
| `API_BIND` / `API_PORTA` | `127.0.0.1` / `8000` | Onde a API é publicada no host |
| `RESUMO_PROVEDOR` | `nenhum` | `nenhum` ou `gemini` |
| `RESUMO_EXTERNO_PADRAO` | `false` | Envio quando o cliente não informa `resumo_externo` |
| `GEMINI_API_KEY` | vazio | Só com `RESUMO_PROVEDOR=gemini` |
| `GEMINI_MODELO` | `gemini-pro` | Modelo usado no resumo |
| `WHISPER_MODELO` | `base` | Modelo local do Whisper |
| `RETENCAO_TRANSCRICOES_DIAS` | 0 | 0 = sem exclusão automática |
| `CADASTRO_ABERTO` | `true` | `false` desativa `/auth/register` (403) |
| `TAMANHO_MAX_MB` | 50 | Tamanho máximo do upload (acima: 413) |
| `MAX_DURACAO_MINUTOS` | 120 | Duração máxima do áudio |
| `MAX_TRABALHOS_ATIVOS_POR_USUARIO` | 2 | Trabalhos pendentes/processando por usuário (acima: 429) |
| `MAX_UPLOADS_POR_HORA` | 20 | Envios por usuário por hora (acima: 429; contador em memória) |
| `MAX_TRABALHOS_SIMULTANEOS` | 1 | Transcrições ao mesmo tempo no processo |
| `DIRETORIO_UPLOADS` | `uploads` | Pasta temporária (criada com permissão 700) |

## 3. Docker

- `docker compose up -d --build` exige `MYSQL_ROOT_PASSWORD`, `MYSQL_USER`,
  `MYSQL_PASSWORD` e `SECRET_KEY` (no `.env` ou no ambiente). Sem elas o compose
  recusa subir com uma mensagem clara.
- O MySQL **não publica porta no host** e fica só na rede interna `banco`. A API
  acessa `db:3306` com o usuário de aplicação, cujos privilégios são reduzidos
  (SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX, REFERENCES no banco do
  Sonarize) pelo script `docker/mysql-init/01-privilegios-app.sh`.
- Para usar um cliente SQL no desenvolvimento:
  `docker compose -f docker-compose.yml -f docker-compose.dev.yml up`
  (publica o banco só em `127.0.0.1`). Não use esse override em produção.
- A imagem contém apenas `requirements.txt`, `main.py` e `app/` e roda como o
  usuário sem privilégios `sonarize`. O `.dockerignore` bloqueia `.env*`,
  bancos locais, uploads, mídia, notebooks e caches.
- A API assume **um único processo** (padrão do Dockerfile): na inicialização,
  trabalhos que ficaram pendentes/processando são marcados como erro e os
  uploads órfãos são apagados. Não use `--workers` > 1 sem antes adotar uma fila
  persistente.

## 4. Migração (versão anterior → esta versão)

### 4.1 Sessões (obrigatória)

A tabela `refresh_tokens` mudou: o token bruto deu lugar ao seu SHA-256, com
expiração e revogação em UTC. A API **se recusa a iniciar** se encontrar a
tabela no formato antigo.

Ordem de implantação:

1. Faça backup do banco.
2. Pare a API: `docker compose stop api`.
3. Como administrador, rode a migração:
   ```bash
   docker compose exec -T db sh -c 'exec mysql -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"' \
     < migracoes/2026-12-sessoes-refresh-token.sql
   ```
4. Suba a nova versão: `docker compose up -d --build api`.

Impacto: **todas as sessões são invalidadas** e cada usuário precisa fazer login
de novo. Access tokens já emitidos valem até expirar (padrão 30 min). Usuários,
senhas e transcrições não são alterados.

Reversão: pare a API, rode o mesmo script (a versão antiga recria a tabela no
formato dela) e suba a versão anterior. Também invalida as sessões.

### 4.2 Mudanças visíveis para clientes

- `POST /transcricoes`: campo opcional `resumo_externo`; resposta ganha
  `aviso_privacidade`; arquivo acima do limite responde **413** (antes 400);
  conteúdo que não corresponde à extensão responde 400; limites por usuário
  respondem 429.
- Com a configuração padrão, `resumo` vem `null` (modo local).
- Novo `DELETE /transcricoes/{id}` (204).
- `GET /transcricoes`: `page >= 1` e `1 <= limit <= 100` (fora disso: 422).
- `/auth/register`: senha de até 72 bytes e tamanhos de nome/e-mail limitados
  (422); 403 quando `CADASTRO_ABERTO=false`.
- Mensagens de erro de processamento são genéricas, com referência de suporte.

### 4.3 Banco existente e usuário de aplicação

O script de init só roda em volume novo. Para um volume existente que usava
`root`, crie o usuário de aplicação manualmente (troque os valores):

```sql
CREATE USER 'sonarize_app'@'%' IDENTIFIED BY '<senha-forte-do-app>';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX, REFERENCES
  ON `sonarize_pro`.* TO 'sonarize_app'@'%';
FLUSH PRIVILEGES;
```

e defina `MYSQL_USER`/`MYSQL_PASSWORD` no `.env` com esses valores.

## 5. Troca de credenciais

> Alterar `MYSQL_ROOT_PASSWORD` ou `MYSQL_PASSWORD` no `.env` **não** muda a
> senha de um volume já criado: a imagem do MySQL só usa essas variáveis na
> primeira inicialização. Troque a senha no banco e depois no `.env`.

**Senha do root** (recomendado trocar a antiga `senha123` em qualquer
implantação que a tenha usado):

```bash
docker compose exec db mysql -uroot -p
# no prompt do MySQL:
ALTER USER 'root'@'localhost' IDENTIFIED BY '<nova-senha-forte-do-root>';
-- se existir root remoto da configuração antiga, remova-o:
DROP USER IF EXISTS 'root'@'%';
FLUSH PRIVILEGES;
```

Atualize `MYSQL_ROOT_PASSWORD` no `.env`.

**Senha do usuário de aplicação:**

```sql
ALTER USER 'sonarize_app'@'%' IDENTIFIED BY '<nova-senha-forte-do-app>';
```

Atualize `MYSQL_PASSWORD` no `.env` e recrie a API: `docker compose up -d api`.

**`SECRET_KEY`:** troque no `.env` e reinicie a API. Todos os access tokens
emitidos deixam de valer (os usuários renovam com o refresh token ou fazem
login).

**`GEMINI_API_KEY`:** revogue a chave antiga no Google AI Studio, gere outra,
atualize o `.env` e reinicie a API.

Se a porta 3306 chegou a ficar exposta com a senha antiga, considere também
revisar os logs do MySQL e a integridade dos dados.

## 6. Desenvolvimento e testes

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

Os testes usam SQLite temporário, Whisper e Gemini simulados (nenhuma chamada
externa) e dados fictícios. Os testes de `docker compose config` são pulados se
o Docker Compose não estiver instalado.

## 7. Decisões que dependem do responsável

- **Fila persistente:** os trabalhos rodam em `BackgroundTasks` no processo da
  API. Reinícios marcam trabalhos em andamento como erro (o usuário reenvia).
  Para escalar ou retomar trabalhos, adote uma fila persistente (ex.: Redis +
  RQ/Celery) e rode o Whisper em worker separado.
- **Limite de taxa** em memória vale por processo; atrás de vários processos ou
  réplicas, use um limitador compartilhado (proxy reverso ou Redis).
- **Cadastro aberto** e **retenção** (valores de `CADASTRO_ABERTO` e
  `RETENCAO_TRANSCRICOES_DIAS`).
- **Histórico do Git:** versões antigas do repositório contêm um arquivo de áudio
  e um notebook com saídas de células. Removê-los do histórico exige reescrita
  (ex.: `git filter-repo`), *force push* e pedido de limpeza de cache ao GitHub;
  veja <https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository>.
