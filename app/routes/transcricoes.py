import logging
import os
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, BackgroundTasks, Query, Response
from sqlalchemy.orm import Session
from app.config import settings
from app.database import get_db
from app.models.transcricao import Transcricao
from app.models.usuario import Usuario
from app.security.dependencias import usuario_atual
from app.security.limites import limitador_uploads
from app.services.audio_worker import processar_audio
from app.services.midia import BYTES_ASSINATURA, FORMATOS_PERMITIDOS, assinatura_valida
from app.services.resumo import aviso_privacidade, resumo_externo_permitido

logger = logging.getLogger("sonarize.uploads")

router = APIRouter(prefix="/transcricoes", tags=["transcrições"])

TAMANHO_BLOCO = 1024 * 1024  # leitura em blocos de 1 MiB
STATUS_ATIVOS = ("pendente", "processando")
LIMITE_MAX_PAGINA = 100


def tamanho_max_bytes() -> int:
    return settings.TAMANHO_MAX_MB * 1024 * 1024


def mensagem_tamanho() -> str:
    return f"Arquivo muito grande. Máximo: {settings.TAMANHO_MAX_MB}MB"


def diretorio_uploads() -> str:
    os.makedirs(settings.DIRETORIO_UPLOADS, mode=0o700, exist_ok=True)
    return settings.DIRETORIO_UPLOADS


def _remover(caminho: Optional[str]) -> None:
    if caminho:
        try:
            os.remove(caminho)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.error("Falha ao remover upload temporário (tipo=%s).", type(e).__name__)


async def _salvar_com_limite(arquivo: UploadFile, ext: str) -> str:
    """Copia o upload em blocos, validando assinatura e tamanho; apaga se falhar."""
    caminho = os.path.join(diretorio_uploads(), f"{uuid.uuid4()}{ext}")
    fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    total = 0
    try:
        with os.fdopen(fd, "wb") as destino:
            inicio = await arquivo.read(BYTES_ASSINATURA)
            if not assinatura_valida(ext, inicio):
                raise HTTPException(400, "O conteúdo do arquivo não corresponde a um formato de áudio suportado")
            destino.write(inicio)
            total = len(inicio)
            while True:
                bloco = await arquivo.read(TAMANHO_BLOCO)
                if not bloco:
                    break
                total += len(bloco)
                if total > tamanho_max_bytes():
                    raise HTTPException(413, mensagem_tamanho())
                destino.write(bloco)
    except BaseException:
        _remover(caminho)
        raise
    return caminho


@router.post("", status_code=202)
async def criar_transcricao(
    background_tasks: BackgroundTasks,
    arquivo: UploadFile = File(...),
    # Opcional: pede (true) ou recusa (false) o resumo por provedor externo.
    # Só tem efeito se o servidor tiver um provedor habilitado.
    resumo_externo: Optional[bool] = Form(None),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(usuario_atual)
):
    # Valida nome e extensão
    nome_original = os.path.basename((arquivo.filename or "").replace("\\", "/"))[:255]
    ext = os.path.splitext(nome_original)[1].lower()
    if not nome_original or ext not in FORMATOS_PERMITIDOS:
        raise HTTPException(400, f"Formato não suportado. Use: {sorted(FORMATOS_PERMITIDOS)}")

    # Limites por usuário: taxa de envios e trabalhos em andamento
    ativos = db.query(Transcricao).filter(
        Transcricao.usuario_id == usuario.id,
        Transcricao.status.in_(STATUS_ATIVOS)
    ).count()
    if ativos >= settings.MAX_TRABALHOS_ATIVOS_POR_USUARIO:
        raise HTTPException(429, "Você já tem transcrições em andamento. Aguarde a conclusão.")
    if not limitador_uploads.permitir(usuario.id, settings.MAX_UPLOADS_POR_HORA):
        raise HTTPException(429, "Limite de envios por hora atingido. Tente mais tarde.")

    # Salva em fluxo, validando assinatura e tamanho
    caminho = await _salvar_com_limite(arquivo, ext)

    # Cria registro no banco (se falhar, o arquivo é descartado)
    try:
        transcricao = Transcricao(
            usuario_id=usuario.id,
            nome_arquivo=nome_original,
            status="pendente"
        )
        db.add(transcricao)
        db.commit()
        db.refresh(transcricao)
    except Exception:
        db.rollback()
        _remover(caminho)
        raise

    envio_externo = resumo_externo_permitido(resumo_externo)

    # CORRIGIDO: worker abre sua própria sessão — não passa db
    background_tasks.add_task(processar_audio, transcricao.id, caminho, envio_externo)

    return {
        "job_id": transcricao.id,
        "status": "pendente",
        "aviso_privacidade": aviso_privacidade(envio_externo),
    }


@router.get("/{id}/status")
def status_transcricao(
    id: int,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(usuario_atual)
):
    t = db.query(Transcricao).filter(
        Transcricao.id == id,
        Transcricao.usuario_id == usuario.id
    ).first()
    if not t:
        raise HTTPException(404, "Transcrição não encontrada")
    return {"id": t.id, "status": t.status, "erro": t.erro_msg}


@router.delete("/{id}", status_code=204)
def excluir_transcricao(
    id: int,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(usuario_atual)
):
    """Exclui definitivamente a transcrição (texto, resumo e metadados)."""
    apagadas = db.query(Transcricao).filter(
        Transcricao.id == id,
        Transcricao.usuario_id == usuario.id
    ).delete(synchronize_session=False)
    if not apagadas:
        raise HTTPException(404, "Transcrição não encontrada")
    db.commit()
    return Response(status_code=204)


@router.get("/{id}/resumo")
def ver_resumo(
    id: int,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(usuario_atual)
):
    t = db.query(Transcricao).filter(
        Transcricao.id == id,
        Transcricao.usuario_id == usuario.id
    ).first()
    if not t:
        raise HTTPException(404, "Não encontrada")
    if t.status != "concluido":
        raise HTTPException(400, f"Status atual: {t.status}. Aguarde o processamento.")
    return {
        "id": t.id,
        "arquivo": t.nome_arquivo,
        "transcricao": t.transcricao,
        "resumo": t.resumo,
        "concluido_em": t.concluido_em
    }


@router.get("")
def listar_transcricoes(
    page: int = Query(1, ge=1, le=100_000),
    limit: int = Query(10, ge=1, le=LIMITE_MAX_PAGINA),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(usuario_atual)
):
    offset = (page - 1) * limit
    total  = db.query(Transcricao).filter(Transcricao.usuario_id == usuario.id).count()
    items  = db.query(Transcricao).filter(
        Transcricao.usuario_id == usuario.id
    ).order_by(Transcricao.criado_em.desc()).offset(offset).limit(limit).all()

    return {
        "total": total,
        "page": page,
        "pages": -(-total // limit),
        "items": [
            {
                "id": t.id,
                "arquivo": t.nome_arquivo,
                "status": t.status,
                "criado_em": t.criado_em
            }
            for t in items
        ]
    }
