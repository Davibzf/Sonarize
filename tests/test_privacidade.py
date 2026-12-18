"""S-03: modo local por padrão, envio externo só autorizado, retenção e exclusão."""
import io
import logging
import sys
import types
from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from app.models.transcricao import Transcricao
from app.services import audio_worker, resumo
from app.services.retencao import expurgar_transcricoes
from tests.conftest import TEXTO_FICTICIO, TestingSession

MP3_FICTICIO = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 2048


def headers(tokens):
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def enviar(client, tokens, dados=None, nome="audio.mp3", conteudo=MP3_FICTICIO):
    return client.post(
        "/transcricoes",
        files={"arquivo": (nome, io.BytesIO(conteudo), "audio/mpeg")},
        data=dados or {},
        headers=headers(tokens),
    )


class GeminiSimulado(types.ModuleType):
    """Substitui google.generativeai; registra chamadas sem acessar a rede."""

    def __init__(self, falhar=False):
        super().__init__("google.generativeai")
        self.falhar = falhar
        self.textos_enviados = []
        self.configurado = False

    def configure(self, api_key=None):
        if self.falhar:
            raise AssertionError("o provedor externo não deveria ser chamado")
        self.configurado = True

    def GenerativeModel(self, nome):
        simulado = self

        class _Modelo:
            def generate_content(self, prompt):
                simulado.textos_enviados.append(prompt)
                return types.SimpleNamespace(text="Resumo fictício gerado pelo provedor simulado.")

        return _Modelo()


@pytest.fixture
def gemini(monkeypatch):
    def _instalar(falhar=False):
        modulo = GeminiSimulado(falhar=falhar)
        pacote = types.ModuleType("google")
        pacote.generativeai = modulo
        monkeypatch.setitem(sys.modules, "google", pacote)
        monkeypatch.setitem(sys.modules, "google.generativeai", modulo)
        return modulo
    return _instalar


@pytest.fixture
def provedor_autorizado(monkeypatch):
    monkeypatch.setattr(settings, "RESUMO_PROVEDOR", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "chave-ficticia-nao-real")


# ── Modo local (padrão) ───────────────────────────────────────────────────────

def test_padrao_e_modo_local():
    assert Settings.model_fields["RESUMO_PROVEDOR"].default == "nenhum"
    assert Settings.model_fields["RESUMO_EXTERNO_PADRAO"].default is False


@pytest.mark.parametrize("dados", [{}, {"resumo_externo": "true"}])
def test_modo_local_nunca_chama_provedor(client, usuario_autenticado, gemini, dados):
    falso = gemini(falhar=True)
    r = enviar(client, usuario_autenticado, dados)
    assert r.status_code == 202
    aviso = r.json()["aviso_privacidade"]
    assert aviso["resumo_externo"] is False and aviso["destino"] is None
    assert not falso.configurado

    job = r.json()["job_id"]
    res = client.get(f"/transcricoes/{job}/resumo", headers=headers(usuario_autenticado))
    assert res.status_code == 200
    assert res.json()["transcricao"] == TEXTO_FICTICIO
    assert res.json()["resumo"] is None


def test_worker_local_nao_chama_resumo(monkeypatch):
    def explode(_):
        raise AssertionError("resumo externo chamado no modo local")
    monkeypatch.setattr(audio_worker, "resumir_externamente", explode)
    db = TestingSession()
    t = Transcricao(usuario_id=1, nome_arquivo="a.mp3", status="pendente")
    db.add(t)
    db.commit()
    audio_worker.processar_audio(t.id, "inexistente.mp3", resumo_externo=False)
    db.expire_all()
    assert db.get(Transcricao, t.id).status == "concluido"
    db.close()


def test_resumir_externamente_recusa_sem_provedor():
    with pytest.raises(resumo.ResumoExternoDesativado):
        resumo.resumir_externamente("texto")


# ── Modo autorizado (provedor simulado) ──────────────────────────────────────

def test_modo_autorizado_envia_com_aviso(client, usuario_autenticado, gemini, provedor_autorizado):
    simulado = gemini()
    r = enviar(client, usuario_autenticado, {"resumo_externo": "true"})
    assert r.status_code == 202
    aviso = r.json()["aviso_privacidade"]
    assert aviso["resumo_externo"] is True
    assert "Gemini" in aviso["destino"]
    assert aviso["conteudo_enviado"] == "texto integral da transcrição"

    assert len(simulado.textos_enviados) == 1
    assert TEXTO_FICTICIO in simulado.textos_enviados[0]
    res = client.get(f"/transcricoes/{r.json()['job_id']}/resumo", headers=headers(usuario_autenticado))
    assert res.json()["resumo"] == "Resumo fictício gerado pelo provedor simulado."


def test_modo_autorizado_respeita_recusa_do_cliente(client, usuario_autenticado, gemini, provedor_autorizado):
    simulado = gemini(falhar=True)
    for dados in ({}, {"resumo_externo": "false"}):  # padrão do servidor: não enviar
        r = enviar(client, usuario_autenticado, dados)
        assert r.json()["aviso_privacidade"]["resumo_externo"] is False
    assert simulado.textos_enviados == []


def test_padrao_do_servidor_pode_habilitar_envio(client, usuario_autenticado, gemini, provedor_autorizado, monkeypatch):
    monkeypatch.setattr(settings, "RESUMO_EXTERNO_PADRAO", True)
    simulado = gemini()
    r = enviar(client, usuario_autenticado)
    assert r.json()["aviso_privacidade"]["resumo_externo"] is True
    assert len(simulado.textos_enviados) == 1


def test_gemini_sem_chave_e_recusado():
    with pytest.raises(ValidationError):
        Settings(DATABASE_URL="sqlite://", SECRET_KEY="x", RESUMO_PROVEDOR="gemini", GEMINI_API_KEY=None)


# ── Erros sem texto sensível ──────────────────────────────────────────────────

def test_erro_do_provedor_nao_vaza_texto(client, usuario_autenticado, provedor_autorizado, monkeypatch, caplog):
    def falha(texto):
        raise RuntimeError(f"erro do provedor contendo o texto: {texto}")
    monkeypatch.setattr(audio_worker, "resumir_externamente", falha)
    caplog.set_level(logging.DEBUG)

    r = enviar(client, usuario_autenticado, {"resumo_externo": "true"})
    job = r.json()["job_id"]
    st = client.get(f"/transcricoes/{job}/status", headers=headers(usuario_autenticado)).json()
    assert st["status"] == "erro"
    assert TEXTO_FICTICIO not in (st["erro"] or "")
    assert "Referência de suporte" in st["erro"]
    assert TEXTO_FICTICIO not in caplog.text
    # o texto parcial não é persistido em caso de erro
    db = TestingSession()
    assert db.get(Transcricao, job).transcricao is None
    db.close()


# ── Exclusão e retenção ───────────────────────────────────────────────────────

def test_exclusao_remove_dados_persistidos(client, usuario_autenticado, outro_usuario):
    job = enviar(client, usuario_autenticado).json()["job_id"]

    # outro usuário não consegue excluir
    assert client.delete(f"/transcricoes/{job}", headers=headers(outro_usuario)).status_code == 404

    assert client.delete(f"/transcricoes/{job}", headers=headers(usuario_autenticado)).status_code == 204
    db = TestingSession()
    assert db.get(Transcricao, job) is None
    db.close()
    assert client.get(f"/transcricoes/{job}/status", headers=headers(usuario_autenticado)).status_code == 404


def test_resultado_descartado_se_excluida_durante_processamento(monkeypatch):
    db = TestingSession()
    t = Transcricao(usuario_id=1, nome_arquivo="a.mp3", status="pendente")
    db.add(t)
    db.commit()
    tid = t.id

    def transcreve_e_exclui(caminho):
        outra = TestingSession()
        outra.query(Transcricao).filter(Transcricao.id == tid).delete()
        outra.commit()
        outra.close()
        return TEXTO_FICTICIO, 1.0

    monkeypatch.setattr(audio_worker, "transcrever", transcreve_e_exclui)
    audio_worker.processar_audio(tid, "inexistente.mp3")
    db.expire_all()
    assert db.get(Transcricao, tid) is None
    db.close()


def test_retencao_exclui_apenas_antigas():
    db = TestingSession()
    agora = datetime(2026, 12, 1, 12, 0, 0)
    antiga = Transcricao(usuario_id=1, nome_arquivo="a.mp3", transcricao="x", criado_em=agora - timedelta(days=31))
    recente = Transcricao(usuario_id=1, nome_arquivo="b.mp3", transcricao="y", criado_em=agora - timedelta(days=1))
    db.add_all([antiga, recente])
    db.commit()

    assert expurgar_transcricoes(db, dias=0, agora=agora) == 0  # desativado
    assert expurgar_transcricoes(db, dias=30, agora=agora) == 1
    restantes = [t.nome_arquivo for t in db.query(Transcricao).all()]
    assert restantes == ["b.mp3"]
    db.close()
