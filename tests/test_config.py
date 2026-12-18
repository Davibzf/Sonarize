"""Configuração segura por padrão: produção recusa segredos fracos ou ausentes."""
import pytest
from pydantic import ValidationError

from app.config import Settings

BASE_PROD = {
    "AMBIENTE": "producao",
    "DATABASE_URL": "mysql+pymysql://sonarize_app:Senha-Ficticia-Forte-0123@db:3306/sonarize_pro",
    "SECRET_KEY": "k" * 16 + "chave-ficticia-forte-0123456789",
}


def test_producao_valida_aceita():
    Settings(_env_file=None, **BASE_PROD)


@pytest.mark.parametrize("campo,valor", [
    ("SECRET_KEY", "curta"),
    ("SECRET_KEY", "coloca_uma_chave_longa_e_aleatoria_aqui_minimo_32_caracteres"),
    ("DATABASE_URL", "mysql+pymysql://root:Senha-Ficticia-Forte-0123@db/sonarize_pro"),
    ("DATABASE_URL", "mysql+pymysql://sonarize_app:senha123@db/sonarize_pro"),
    ("DATABASE_URL", "sqlite:///./x.db"),
])
def test_producao_recusa_configuracao_insegura(campo, valor):
    with pytest.raises(ValidationError) as e:
        Settings(_env_file=None, **{**BASE_PROD, campo: valor})
    # a mensagem de erro não ecoa segredos
    assert "Senha-Ficticia-Forte-0123" not in str(e.value)
    assert "chave-ficticia-forte" not in str(e.value)
    assert valor not in str(e.value)


@pytest.mark.parametrize("faltando", ["DATABASE_URL", "SECRET_KEY"])
def test_segredo_obrigatorio_ausente(faltando, monkeypatch):
    monkeypatch.delenv(faltando, raising=False)
    dados = {k: v for k, v in BASE_PROD.items() if k != faltando}
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **dados)


def test_desenvolvimento_continua_flexivel():
    Settings(_env_file=None, AMBIENTE="desenvolvimento", DATABASE_URL="sqlite://", SECRET_KEY="dev")
