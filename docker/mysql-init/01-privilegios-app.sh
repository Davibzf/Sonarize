#!/bin/bash
# Executado pela imagem oficial do MySQL apenas na PRIMEIRA inicialização do
# volume (docker-entrypoint-initdb.d). Arquivo sem bit de execução: a imagem o
# carrega com "source", o que disponibiliza a função docker_process_sql.
#
# A imagem concede ALL PRIVILEGES ao MYSQL_USER no MYSQL_DATABASE. Aqui
# reduzimos ao necessário para a aplicação (CRUD + criação de tabelas/índices
# pelo SQLAlchemy). Migrações que removem/alteram tabelas devem ser rodadas por
# um administrador, não pelo usuário da aplicação.
set -euo pipefail

if [ -z "${MYSQL_USER:-}" ] || [ "${MYSQL_USER}" = "root" ]; then
    echo "[sonarize] MYSQL_USER deve ser um usuário de aplicação diferente de root." >&2
    exit 1
fi
if [ "${MYSQL_PASSWORD:-}" = "${MYSQL_ROOT_PASSWORD:-}" ]; then
    echo "[sonarize] MYSQL_PASSWORD deve ser diferente de MYSQL_ROOT_PASSWORD." >&2
    exit 1
fi

docker_process_sql --database=mysql <<-EOSQL
    REVOKE ALL PRIVILEGES ON \`${MYSQL_DATABASE}\`.* FROM '${MYSQL_USER}'@'%';
    GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX, REFERENCES
        ON \`${MYSQL_DATABASE}\`.* TO '${MYSQL_USER}'@'%';
    FLUSH PRIVILEGES;
EOSQL
echo "[sonarize] Privilégios do usuário de aplicação restringidos."
