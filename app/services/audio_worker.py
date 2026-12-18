import logging
import os
import threading
import uuid
from datetime import datetime, timezone

from app.config import settings
from app.database import SessionLocal
from app.services.resumo import resumir_externamente

logger = logging.getLogger("sonarize.worker")

# O modelo Whisper é carregado sob demanda (uma vez) e roda localmente.
_modelo_whisper = None
_lock_modelo = threading.Lock()

# Limita quantas transcrições rodam ao mesmo tempo neste processo
_vagas = threading.BoundedSemaphore(settings.MAX_TRABALHOS_SIMULTANEOS)


class ErroPublico(Exception):
    """Erro cuja mensagem pode ser mostrada ao usuário (sem dados sensíveis)."""


def mensagem_erro_publica(ref: str) -> str:
    return f"Falha no processamento do áudio. Referência de suporte: {ref}"


def _carregar_whisper():
    global _modelo_whisper
    with _lock_modelo:
        if _modelo_whisper is None:
            import whisper  # importação tardia: evita carregar torch ao importar a API

            _modelo_whisper = whisper.load_model(settings.WHISPER_MODELO)
    return _modelo_whisper


def transcrever(caminho_arquivo: str) -> tuple[str, float]:
    """Transcreve localmente com Whisper. Devolve (texto, duração em segundos)."""
    import whisper

    audio = whisper.load_audio(caminho_arquivo)
    duracao = len(audio) / whisper.audio.SAMPLE_RATE
    if duracao > settings.MAX_DURACAO_MINUTOS * 60:
        raise ErroPublico(f"Áudio excede a duração máxima de {settings.MAX_DURACAO_MINUTOS} minutos.")
    resultado = _carregar_whisper().transcribe(audio)
    return resultado["text"], duracao


def _remover_arquivo(caminho_arquivo: str) -> None:
    try:
        if caminho_arquivo and os.path.exists(caminho_arquivo):
            os.remove(caminho_arquivo)
    except OSError as e:
        logger.error("Não foi possível remover arquivo temporário (tipo=%s).", type(e).__name__)


def processar_audio(transcricao_id: int, caminho_arquivo: str, resumo_externo: bool = False):
    """
    Worker que abre sua própria sessão de banco.
    NÃO recebe db como parâmetro — evita sessão fechada após a request.

    `resumo_externo=True` só é passado quando o envio ao provedor foi
    autorizado (configuração do servidor + escolha do cliente). Caso
    contrário, nenhuma chamada externa é feita.

    Logs e mensagens de erro nunca incluem o texto transcrito nem a mensagem
    bruta da exceção; usam uma referência de suporte.
    """
    from app.models.transcricao import Transcricao  # evita import circular

    db = SessionLocal()
    try:
        transcricao = db.get(Transcricao, transcricao_id)
        if not transcricao:
            return

        transcricao.status = "processando"
        db.commit()

        with _vagas:
            # 1. Transcrição local com Whisper
            texto, duracao = transcrever(caminho_arquivo)

            # 2. Resumo externo: só com envio autorizado
            resumo = resumir_externamente(texto) if resumo_externo else None

        # Atualização condicional: se a transcrição foi excluída durante o
        # processamento, nada é recriado.
        atualizadas = db.query(Transcricao).filter(Transcricao.id == transcricao_id).update(
            {
                "transcricao": texto,
                "resumo": resumo,
                "duracao_s": duracao,
                "status": "concluido",
                "erro_msg": None,
                "concluido_em": datetime.now(timezone.utc),
            },
            synchronize_session=False,
        )
        db.commit()
        if not atualizadas:
            logger.info("Transcrição id=%s excluída durante o processamento; resultado descartado.", transcricao_id)

    except Exception as e:
        ref = uuid.uuid4().hex[:12]
        publica = str(e)[:500] if isinstance(e, ErroPublico) else mensagem_erro_publica(ref)
        logger.error("Falha na transcrição id=%s ref=%s tipo=%s", transcricao_id, ref, type(e).__name__)
        try:
            db.rollback()
        except Exception as e_rb:
            logger.error("Falha no rollback ref=%s tipo=%s", ref, type(e_rb).__name__)
        try:
            db.query(Transcricao).filter(Transcricao.id == transcricao_id).update(
                {"status": "erro", "erro_msg": publica}, synchronize_session=False
            )
            db.commit()
        except Exception as e_db:
            logger.error("Falha ao registrar erro ref=%s tipo=%s", ref, type(e_db).__name__)
            try:
                db.rollback()
            except Exception:
                pass

    finally:
        try:
            db.close()
        except Exception as e_close:
            logger.error("Falha ao fechar sessão (tipo=%s).", type(e_close).__name__)
        # Remoção do arquivo é independente do sucesso do banco
        _remover_arquivo(caminho_arquivo)
