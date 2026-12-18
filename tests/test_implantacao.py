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
