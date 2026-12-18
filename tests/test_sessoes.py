"""S-04: renovação de sessão com digest, expiração, revogação e rotação atômica."""
import logging
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, text

from app.models.usuario import RefreshToken, Usuario
from app.security import sessoes
from main import EsquemaDesatualizado, verificar_esquema
from tests.conftest import TestingSession


def _refresh(client, token):
    return client.post("/auth/refresh", json={"refresh_token": token})


def test_renovacao_valida_rotaciona(client, usuario_autenticado):
    antigo = usuario_autenticado["refresh_token"]
    r = _refresh(client, antigo)
    assert r.status_code == 200
    novo = r.json()["refresh_token"]
    assert novo != antigo
    # o token anterior não pode ser reutilizado
    assert _refresh(client, antigo).status_code == 401
    # o novo funciona e o access token emitido é aceito
    assert _refresh(client, novo).status_code == 200
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get("/transcricoes", headers=h).status_code == 200


def test_renovacao_expirada(client, usuario_autenticado):
    db = TestingSession()
    rt = db.query(RefreshToken).one()
    rt.expira_em = sessoes.agora_utc() - timedelta(seconds=1)
    db.commit()
    db.close()
    assert _refresh(client, usuario_autenticado["refresh_token"]).status_code == 401


def test_expiracao_usa_prazo_configurado(client, usuario_autenticado):
    from app.config import settings
    db = TestingSession()
    rt = db.query(RefreshToken).one()
    prazo = rt.expira_em - rt.criado_em
    db.close()
    assert abs(prazo - timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)) < timedelta(seconds=5)


def test_renovacao_revogada_e_logout(client, usuario_autenticado):
    token = usuario_autenticado["refresh_token"]
    assert client.post("/auth/logout", json={"refresh_token": token}).status_code == 200
    assert _refresh(client, token).status_code == 401
    db = TestingSession()
    assert db.query(RefreshToken).one().revogado_em is not None
    db.close()


def test_conta_desativada_recusada_no_login_e_na_renovacao(client, usuario_autenticado):
    db = TestingSession()
    u = db.query(Usuario).one()
    u.ativo = False
    db.commit()
    db.close()

    assert _refresh(client, usuario_autenticado["refresh_token"]).status_code == 401
    r = client.post("/auth/login", json={"email": "usuaria@exemplo.com", "senha": "senha-ficticia-123"})
    assert r.status_code == 401
    # as sessões da conta foram revogadas
    db = TestingSession()
    assert all(t.revogado_em is not None for t in db.query(RefreshToken).all())
    db.close()


def test_renovacoes_concorrentes_no_maximo_uma_aceita(client, usuario_autenticado):
    """
    Intercala duas renovações do mesmo token: a sessão A já leu e validou o
    token; antes do UPDATE de A, a sessão B conclui a rotação. O UPDATE
    condicional de A não encontra mais o token ativo e é recusado.
    """
    token = usuario_autenticado["refresh_token"]
    sessao_a, sessao_b = TestingSession(), TestingSession()
    resultado_b = {}
    execute_original = sessao_a.execute

    def execute_intercalado(stmt, *args, **kwargs):
        if getattr(stmt, "is_update", False) and not resultado_b:
            resultado_b["r"] = sessoes.rotacionar(sessao_b, token)
        return execute_original(stmt, *args, **kwargs)

    sessao_a.execute = execute_intercalado
    resultado_a = sessoes.rotacionar(sessao_a, token)
    sessao_a.close()
    sessao_b.close()

    aceitas = [r for r in (resultado_a, resultado_b["r"]) if r]
    assert len(aceitas) == 1
    db = TestingSession()
    ativos = db.query(RefreshToken).filter(RefreshToken.revogado_em.is_(None)).count()
    db.close()
    assert ativos == 1


def test_token_bruto_ausente_do_banco_e_dos_logs(client, caplog):
    caplog.set_level(logging.DEBUG)
    client.post("/auth/register", json={"nome": "Teste", "email": "t@exemplo.com", "senha": "senha-ficticia-123"})
    tokens = client.post("/auth/login", json={"email": "t@exemplo.com", "senha": "senha-ficticia-123"}).json()
    novo = _refresh(client, tokens["refresh_token"]).json()["refresh_token"]

    db = TestingSession()
    linhas = db.execute(text("SELECT * FROM refresh_tokens")).fetchall()
    db.close()
    despejo = repr(linhas)
    for bruto in (tokens["refresh_token"], novo):
        assert bruto not in despejo
        assert bruto not in caplog.text
    assert sessoes.digest_token(novo) in despejo


def test_refresh_token_nao_serve_como_access(client, usuario_autenticado):
    h = {"Authorization": f"Bearer {usuario_autenticado['refresh_token']}"}
    assert client.get("/transcricoes", headers=h).status_code == 401


def test_inicializacao_recusa_tabela_antiga(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path}/antigo.db")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE refresh_tokens (id INTEGER PRIMARY KEY, token VARCHAR(500), "
                       "usuario_id INTEGER, expirado BOOLEAN, criado_em DATETIME)"))
    with pytest.raises(EsquemaDesatualizado):
        verificar_esquema(eng)
    with eng.begin() as c:
        c.execute(text("DROP TABLE refresh_tokens"))
    verificar_esquema(eng)  # banco novo: ok
