"""
Testes da configuração de implantação (docker-compose e imagem).

Não sobem containers: leem os arquivos com PyYAML e, quando o Docker Compose
estiver instalado, usam `docker compose config` (que só renderiza o arquivo,
sem precisar do daemon). Todos os valores usados são fictícios.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parent.parent

ENV_FICTICIO = {
    "MYSQL_USER": "app_ficticio",
    "MYSQL_PASSWORD": "senha-ficticia-app-0123456789",
    "MYSQL_ROOT_PASSWORD": "senha-ficticia-root-0123456789",
    "SECRET_KEY": "chave-ficticia-de-teste-0123456789abcdef",
}


def _compose_disponivel() -> bool:
    if not shutil.which("docker"):
        return False
    r = subprocess.run(["docker", "compose", "version"], capture_output=True)
    return r.returncode == 0


def _renderizar(env: dict, *arquivos: str):
    cmd = ["docker", "compose"]
    for a in arquivos:
        cmd += ["-f", str(RAIZ / a)]
    cmd += ["config", "--format", "json"]
    ambiente = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "/tmp"), **env}
    return subprocess.run(cmd, capture_output=True, text=True, env=ambiente, cwd=RAIZ)


def _compose_bruto() -> dict:
    return yaml.safe_load((RAIZ / "docker-compose.yml").read_text(encoding="utf-8"))


# ── S-01: banco ───────────────────────────────────────────────────────────────

def test_banco_sem_porta_publicada_e_em_rede_interna():
    compose = _compose_bruto()
    db = compose["services"]["db"]
    assert "ports" not in db
    assert db["networks"] == ["banco"]
    assert compose["networks"]["banco"]["internal"] is True
    assert "banco" in compose["services"]["api"]["networks"]


def test_sem_senha_fixa_nem_root_para_a_aplicacao():
    texto = (RAIZ / "docker-compose.yml").read_text(encoding="utf-8")
    assert "senha123" not in texto
    compose = _compose_bruto()
    env_db = compose["services"]["db"]["environment"]
    for var in ("MYSQL_ROOT_PASSWORD", "MYSQL_USER", "MYSQL_PASSWORD"):
        assert ":?" in env_db[var], f"{var} deve ser obrigatório e sem valor padrão"
    url = compose["services"]["api"]["environment"]["DATABASE_URL"]
    assert url.startswith("mysql+pymysql://${MYSQL_USER:?")
    assert "@db:" in url
    # A API não recebe a senha do root nem o .env inteiro
    assert "env_file" not in compose["services"]["api"]
    assert "MYSQL_ROOT_PASSWORD" not in compose["services"]["api"]["environment"]


@pytest.mark.skipif(not _compose_disponivel(), reason="docker compose indisponível")
def test_compose_renderizado_sem_bind_do_banco():
    r = _renderizar(ENV_FICTICIO, "docker-compose.yml")
    assert r.returncode == 0, r.stderr
    cfg = json.loads(r.stdout)
    assert not cfg["services"]["db"].get("ports")
    for porta in cfg["services"]["api"].get("ports", []):
        assert porta["target"] != 3306
        assert porta.get("host_ip") == "127.0.0.1"
    assert cfg["networks"]["banco"]["internal"] is True
    assert "@db:3306/" in cfg["services"]["api"]["environment"]["DATABASE_URL"]


@pytest.mark.skipif(not _compose_disponivel(), reason="docker compose indisponível")
@pytest.mark.parametrize("faltando", ["MYSQL_ROOT_PASSWORD", "MYSQL_USER", "MYSQL_PASSWORD", "SECRET_KEY"])
def test_compose_recusa_configuracao_sem_segredo(faltando):
    env = {k: v for k, v in ENV_FICTICIO.items() if k != faltando}
    r = _renderizar(env, "docker-compose.yml")
    assert r.returncode != 0
    assert faltando in r.stderr


@pytest.mark.skipif(not _compose_disponivel(), reason="docker compose indisponível")
def test_override_de_dev_publica_so_no_loopback():
    r = _renderizar(ENV_FICTICIO, "docker-compose.yml", "docker-compose.dev.yml")
    assert r.returncode == 0, r.stderr
    portas = json.loads(r.stdout)["services"]["db"]["ports"]
    assert all(p["host_ip"] == "127.0.0.1" for p in portas)


def test_script_init_mysql_restringe_privilegios():
    script = (RAIZ / "docker" / "mysql-init" / "01-privilegios-app.sh").read_text(encoding="utf-8")
    assert "REVOKE ALL PRIVILEGES" in script
    assert "GRANT SELECT, INSERT, UPDATE, DELETE" in script
    assert "DROP" not in script.split("GRANT", 1)[1].split("EOSQL", 1)[0]


# ── S-02: contexto de build e imagem ──────────────────────────────────────────

def _padrao_para_regex(padrao: str) -> str:
    """Converte um padrão do .dockerignore em regex (mesma semântica do moby/patternmatcher)."""
    import re as _re
    r, i = "", 0
    while i < len(padrao):
        c = padrao[i]
        if c == "*":
            if padrao[i:i + 2] == "**":
                i += 1
                if padrao[i + 1:i + 2] == "/":
                    i += 1
                    r += "(.*/)?"
                else:
                    r += ".*"
            else:
                r += "[^/]*"
        elif c == "?":
            r += "[^/]"
        elif c == "[":
            fim = padrao.index("]", i)
            r += padrao[i:fim + 1]
            i = fim
        else:
            r += _re.escape(c)
        i += 1
    return "^" + r + "$"


def _carregar_dockerignore():
    import posixpath
    import re as _re
    regras = []
    for linha in (RAIZ / ".dockerignore").read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#"):
            continue
        negado = linha.startswith("!")
        if negado:
            linha = linha[1:].strip()
        linha = posixpath.normpath(linha).lstrip("/")
        regras.append((negado, _re.compile(_padrao_para_regex(linha))))
    return regras


def _ignorado(caminho: str, regras) -> bool:
    partes = caminho.split("/")
    candidatos = ["/".join(partes[:n]) for n in range(1, len(partes) + 1)]
    ignorado = False
    for negado, rx in regras:
        if any(rx.match(c) for c in candidatos):
            ignorado = not negado
    return ignorado


def test_dockerignore_bloqueia_arquivos_sentinela(tmp_path):
    """Arquivos fictícios sensíveis nunca entram no contexto de build."""
    regras = _carregar_dockerignore()
    sentinelas = [
        ".env", ".env.producao", "app/.env", "app/.env.local",
        "uploads/gravacao.mp3", "app/uploads/x.wav", "reuniao.m4a", "app/services/audio.ogg",
        "test.db", "app/dados.sqlite3", "chave.pem",
        ".git/config", "venv/lib/x.py", "tests/test_auth.py", "Sonarize.ipynb",
        "app/__pycache__/config.cpython-311.pyc", "transcricao.txt",
    ]
    for s in sentinelas:
        arq = tmp_path / s
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text("conteudo ficticio")
        assert _ignorado(s, regras), f"{s} entraria no contexto de build"

    for necessario in ("main.py", "requirements.txt", "app/config.py", "app/routes/auth.py"):
        assert not _ignorado(necessario, regras), f"{necessario} deveria entrar no build"


def test_contexto_real_so_tem_codigo_da_aplicacao():
    regras = _carregar_dockerignore()
    enviados = []
    for p in RAIZ.rglob("*"):
        if p.is_file():
            rel = p.relative_to(RAIZ).as_posix()
            if not _ignorado(rel, regras):
                enviados.append(rel)
    assert enviados, "o contexto não pode ficar vazio"
    for rel in enviados:
        assert rel in ("main.py", "requirements.txt") or (rel.startswith("app/") and rel.endswith(".py")), rel


def test_dockerfile_copia_explicita_e_usuario_sem_privilegio():
    linhas = [l.strip() for l in (RAIZ / "Dockerfile").read_text(encoding="utf-8").splitlines()]
    copias = [l for l in linhas if l.upper().startswith("COPY")]
    assert copias, "Dockerfile sem COPY"
    for c in copias:
        origem = c.split()[1:-1]
        assert "." not in origem, f"cópia do contexto inteiro: {c}"
        for o in origem:
            assert o in ("requirements.txt", "main.py", "app/"), c
    users = [l for l in linhas if l.upper().startswith("USER ")]
    assert users and users[-1].split()[1] not in ("root", "0")
    assert any("chmod 700 /app/uploads" in l for l in linhas)
