"""S-05: upload em fluxo com limite, assinatura de mídia, limites por usuário e limpeza."""
import asyncio
import io
import sys
import types

import pytest

from app.config import settings
from app.models.transcricao import Transcricao
from app.routes import transcricoes as rotas
from app.security.limites import LimiteCorpoMiddleware, LimitadorTaxa
from app.services import audio_worker
from app.services.midia import assinatura_valida
from main import recuperar_trabalhos_interrompidos
from tests.conftest import TestingSession

# função real (o conftest troca audio_worker.transcrever por um simulado)
TRANSCREVER_REAL = audio_worker.transcrever

MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 1024
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 64
OGG = b"OggS" + b"\x00" * 64
M4A = b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 64


def h(tokens):
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def enviar(client, tokens, nome="audio.mp3", conteudo=MP3):
    return client.post("/transcricoes", files={"arquivo": (nome, io.BytesIO(conteudo), "audio/mpeg")},
                       headers=h(tokens))


def arquivos_upload(diretorio):
    d = diretorio / "uploads"
    return list(d.iterdir()) if d.exists() else []


@pytest.fixture
def sem_processamento(monkeypatch):
    """Mantém o trabalho 'pendente' (worker não executa)."""
    monkeypatch.setattr(rotas, "processar_audio", lambda *a, **k: None)


# ── Assinatura ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("ext,conteudo", [(".mp3", MP3), (".mp3", b"\xff\xfb\x90\x00"), (".wav", WAV),
                                          (".ogg", OGG), (".m4a", M4A), (".mp4", M4A)])
def test_assinaturas_validas(ext, conteudo):
    assert assinatura_valida(ext, conteudo[:12])


@pytest.mark.parametrize("ext,conteudo", [(".mp3", b"<html><script>"), (".wav", OGG), (".ogg", MP3),
                                          (".m4a", b"MZ\x90\x00" + b"\x00" * 8), (".mp3", b"")])
def test_assinaturas_invalidas(ext, conteudo):
    assert not assinatura_valida(ext, conteudo[:12])


def test_upload_conteudo_invalido_e_descartado(client, usuario_autenticado, diretorio_trabalho):
    r = enviar(client, usuario_autenticado, "falso.mp3", b"#!/bin/sh\necho conteudo ficticio\n")
    assert r.status_code == 400
    assert arquivos_upload(diretorio_trabalho) == []
    db = TestingSession()
    assert db.query(Transcricao).count() == 0
    db.close()


def test_upload_valido(client, usuario_autenticado, diretorio_trabalho):
    r = enviar(client, usuario_autenticado, "c:\\pasta\\reuniao.wav", WAV)
    assert r.status_code == 202
    db = TestingSession()
    t = db.get(Transcricao, r.json()["job_id"])
    assert t.nome_arquivo == "reuniao.wav" and t.status == "concluido"
    db.close()
    assert arquivos_upload(diretorio_trabalho) == []  # temporário removido após processar


# ── Tamanho ───────────────────────────────────────────────────────────────────

def test_upload_acima_do_limite(client, usuario_autenticado, diretorio_trabalho, monkeypatch):
    monkeypatch.setattr(settings, "TAMANHO_MAX_MB", 1)
    grande = MP3 + b"\x00" * (1024 * 1024)
    r = enviar(client, usuario_autenticado, conteudo=grande)
    assert r.status_code == 413
    assert arquivos_upload(diretorio_trabalho) == []
    db = TestingSession()
    assert db.query(Transcricao).count() == 0
    db.close()


def test_corpo_acima_do_limite_recusado_pelo_content_length(client, usuario_autenticado, monkeypatch):
    monkeypatch.setattr(settings, "TAMANHO_MAX_MB", 1)
    grande = MP3 + b"\x00" * (3 * 1024 * 1024)
    r = enviar(client, usuario_autenticado, conteudo=grande)
    assert r.status_code == 413
    assert "Máximo: 1MB" in r.json()["detail"]


def test_middleware_interrompe_corpo_em_partes_sem_content_length():
    """Envio em partes (sem Content-Length): para de ler assim que passa do limite."""
    lidos = []

    async def app_que_le_tudo(scope, receive, send):
        while True:
            msg = await receive()
            lidos.append(len(msg.get("body", b"")))
            if not msg.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 202, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    mw = LimiteCorpoMiddleware(app_que_le_tudo, ["/transcricoes"], lambda: 1000, lambda: "grande")
    partes = [{"type": "http.request", "body": b"x" * 400, "more_body": True} for _ in range(10)]
    enviados = []

    async def receive():
        return partes.pop(0)

    async def send(msg):
        enviados.append(msg)

    scope = {"type": "http", "method": "POST", "path": "/transcricoes", "headers": []}
    asyncio.run(mw(scope, receive, send))
    assert enviados[0]["status"] == 413
    assert sum(lidos) <= 1000  # não consumiu o corpo inteiro
    assert len(partes) == 7


# ── Limites por usuário ───────────────────────────────────────────────────────

def test_fila_cheia_por_usuario(client, usuario_autenticado, outro_usuario, sem_processamento, monkeypatch):
    monkeypatch.setattr(settings, "MAX_TRABALHOS_ATIVOS_POR_USUARIO", 2)
    assert enviar(client, usuario_autenticado).status_code == 202
    assert enviar(client, usuario_autenticado).status_code == 202
    r = enviar(client, usuario_autenticado)
    assert r.status_code == 429
    # o limite é por usuário
    assert enviar(client, outro_usuario).status_code == 202


def test_limite_de_envios_por_hora(client, usuario_autenticado, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOADS_POR_HORA", 2)
    assert enviar(client, usuario_autenticado).status_code == 202
    assert enviar(client, usuario_autenticado).status_code == 202
    assert enviar(client, usuario_autenticado).status_code == 429


def test_limitador_janela_deslizante():
    agora = [0.0]
    lim = LimitadorTaxa(janela_s=60, relogio=lambda: agora[0])
    assert lim.permitir(1, 1)
    assert not lim.permitir(1, 1)
    agora[0] = 61
    assert lim.permitir(1, 1)


# ── Limpeza após erro e recursos ──────────────────────────────────────────────

def test_limpeza_quando_banco_falha_no_upload(client, usuario_autenticado, diretorio_trabalho, monkeypatch):
    from sqlalchemy.orm import Session
    commit_original = Session.commit

    def commit_falho(self):
        if any(isinstance(o, Transcricao) for o in self.new):
            raise RuntimeError("falha simulada do banco")
        return commit_original(self)

    monkeypatch.setattr(Session, "commit", commit_falho)
    with pytest.raises(RuntimeError):
        enviar(client, usuario_autenticado)
    assert arquivos_upload(diretorio_trabalho) == []


def test_limpeza_quando_worker_falha(client, usuario_autenticado, diretorio_trabalho, monkeypatch):
    def falha(caminho):
        raise RuntimeError("falha simulada do whisper")
    monkeypatch.setattr(audio_worker, "transcrever", falha)
    r = enviar(client, usuario_autenticado)
    st = client.get(f"/transcricoes/{r.json()['job_id']}/status", headers=h(usuario_autenticado)).json()
    assert st["status"] == "erro"
    assert "falha simulada" not in st["erro"]
    assert arquivos_upload(diretorio_trabalho) == []


def test_duracao_maxima(monkeypatch, tmp_path):
    whisper_falso = types.ModuleType("whisper")
    whisper_falso.audio = types.SimpleNamespace(SAMPLE_RATE=10)
    whisper_falso.load_audio = lambda caminho: [0.0] * (10 * 61)  # 61 s

    def nao_carregar(_):
        raise AssertionError("modelo não deveria ser carregado")
    whisper_falso.load_model = nao_carregar
    monkeypatch.setitem(sys.modules, "whisper", whisper_falso)
    monkeypatch.setattr(settings, "MAX_DURACAO_MINUTOS", 1)
    with pytest.raises(audio_worker.ErroPublico):
        TRANSCREVER_REAL(str(tmp_path / "x.mp3"))


def test_recuperacao_de_trabalhos_interrompidos(tmp_path):
    db = TestingSession()
    db.add_all([Transcricao(usuario_id=1, nome_arquivo="a.mp3", status="processando"),
                Transcricao(usuario_id=1, nome_arquivo="b.mp3", status="concluido")])
    db.commit()
    db.close()
    pasta = tmp_path / "uploads_orfaos"
    pasta.mkdir()
    (pasta / "orfao.mp3").write_bytes(MP3)

    recuperar_trabalhos_interrompidos(TestingSession, str(pasta))

    db = TestingSession()
    status = {t.nome_arquivo: t.status for t in db.query(Transcricao).all()}
    db.close()
    assert status == {"a.mp3": "erro", "b.mp3": "concluido"}
    assert list(pasta.iterdir()) == []


# ── Propriedade ───────────────────────────────────────────────────────────────

def test_usuario_nao_le_resultado_de_outro(client, usuario_autenticado, outro_usuario):
    job = enviar(client, usuario_autenticado).json()["job_id"]
    for rota in (f"/transcricoes/{job}/status", f"/transcricoes/{job}/resumo"):
        assert client.get(rota, headers=h(outro_usuario)).status_code == 404
        assert client.get(rota, headers=h(usuario_autenticado)).status_code == 200
    assert client.get("/transcricoes", headers=h(outro_usuario)).json()["total"] == 0
