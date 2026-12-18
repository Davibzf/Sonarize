"""S-06: erros genéricos, rollback/limpeza independentes, paginação e cadastro."""
import logging

import pytest

from app.config import settings
from app.models.transcricao import Transcricao
from app.services import audio_worker
from tests.conftest import TEXTO_FICTICIO, TestingSession


def h(tokens):
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def _trabalho(tmp_path):
    db = TestingSession()
    t = Transcricao(usuario_id=1, nome_arquivo="a.mp3", status="pendente")
    db.add(t)
    db.commit()
    tid = t.id
    db.close()
    arq = tmp_path / "temporario.mp3"
    arq.write_bytes(b"ID3" + b"\x00" * 16)
    return tid, arq


class SessaoQueFalhaNoCommit:
    """Sessão real cujo commit do resultado falha (simula queda do banco)."""

    def __init__(self, falhas):
        self._s = TestingSession()
        self._commits = 0
        self._falhas = falhas
        self.rollbacks = 0

    def commit(self):
        self._commits += 1
        if self._commits in self._falhas:
            raise RuntimeError(f"falha simulada do banco: {TEXTO_FICTICIO}")
        return self._s.commit()

    def rollback(self):
        self.rollbacks += 1
        return self._s.rollback()

    def __getattr__(self, nome):
        return getattr(self._s, nome)


def test_falha_de_banco_ao_gravar_resultado(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    tid, arq = _trabalho(tmp_path)
    sessao = SessaoQueFalhaNoCommit(falhas={2})  # 1º commit: "processando"; 2º: resultado
    monkeypatch.setattr(audio_worker, "SessionLocal", lambda: sessao)

    audio_worker.processar_audio(tid, str(arq))

    assert sessao.rollbacks >= 1
    assert not arq.exists()  # temporário descartado mesmo com falha do banco
    db = TestingSession()
    t = db.get(Transcricao, tid)
    assert t.status == "erro" and "Referência de suporte" in t.erro_msg
    assert t.transcricao is None
    db.close()
    assert TEXTO_FICTICIO not in caplog.text


def test_falha_total_do_banco_nao_impede_limpeza(monkeypatch, tmp_path):
    tid, arq = _trabalho(tmp_path)
    sessao = SessaoQueFalhaNoCommit(falhas={2, 3})  # nem o registro do erro consegue gravar
    monkeypatch.setattr(audio_worker, "SessionLocal", lambda: sessao)
    audio_worker.processar_audio(tid, str(arq))  # não propaga exceção
    assert not arq.exists()


def test_falha_ao_remover_temporario_nao_propaga(monkeypatch, tmp_path, caplog):
    tid, arq = _trabalho(tmp_path)

    def remove_falho(_):
        raise PermissionError(f"sem permissão em {arq}")
    monkeypatch.setattr(audio_worker.os, "remove", remove_falho)
    caplog.set_level(logging.DEBUG)
    audio_worker.processar_audio(tid, str(arq))
    assert "PermissionError" in caplog.text
    assert str(arq) not in caplog.text


# ── Paginação ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("params", ["limit=0", "limit=101", "page=0", "page=-1", "limit=abc"])
def test_paginacao_fora_dos_limites(client, usuario_autenticado, params):
    r = client.get(f"/transcricoes?{params}", headers=h(usuario_autenticado))
    assert r.status_code == 422


def test_paginacao_valida(client, usuario_autenticado):
    db = TestingSession()
    db.add_all([Transcricao(usuario_id=1, nome_arquivo=f"{i}.mp3", status="concluido") for i in range(5)])
    db.commit()
    db.close()
    r = client.get("/transcricoes?page=2&limit=2", headers=h(usuario_autenticado)).json()
    assert r["total"] == 5 and r["pages"] == 3 and len(r["items"]) == 2
    assert client.get("/transcricoes?limit=100", headers=h(usuario_autenticado)).status_code == 200


# ── Cadastro e entrada ───────────────────────────────────────────────────────

def test_cadastro_fechado(client, monkeypatch):
    monkeypatch.setattr(settings, "CADASTRO_ABERTO", False)
    r = client.post("/auth/register", json={"nome": "X", "email": "x@exemplo.com", "senha": "senha-ficticia"})
    assert r.status_code == 403


def test_senha_acima_do_limite_do_bcrypt(client):
    r = client.post("/auth/register", json={"nome": "X", "email": "x@exemplo.com", "senha": "a" * 73})
    assert r.status_code == 422
    r = client.post("/auth/login", json={"email": "x@exemplo.com", "senha": "a" * 73})
    assert r.status_code == 401


def test_nome_longo_recusado(client):
    r = client.post("/auth/register", json={"nome": "n" * 101, "email": "x@exemplo.com", "senha": "s"})
    assert r.status_code == 422
