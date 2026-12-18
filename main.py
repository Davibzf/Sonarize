import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import inspect

from app.config import settings
from app.database import engine, Base, SessionLocal
from app.models.transcricao import Transcricao
from app.routes import auth, transcricoes
from app.security.limites import LimiteCorpoMiddleware
from app.services.retencao import expurgar_transcricoes

# Importa models para o SQLAlchemy registrar as tabelas
import app.models.usuario
import app.models.transcricao

logger = logging.getLogger("sonarize")


class EsquemaDesatualizado(RuntimeError):
    pass


def verificar_esquema(eng=engine):
    """Recusa iniciar com a tabela refresh_tokens no formato antigo (token bruto)."""
    insp = inspect(eng)
    if "refresh_tokens" in insp.get_table_names():
        colunas = {c["name"] for c in insp.get_columns("refresh_tokens")}
        if "token_hash" not in colunas:
            raise EsquemaDesatualizado(
                "Tabela refresh_tokens no formato antigo. Rode a migração "
                "migracoes/2026-12-sessoes-refresh-token.sql (invalida as sessões "
                "existentes) antes de iniciar esta versão. Veja docs/seguranca.md."
            )


def inicializar_banco():
    verificar_esquema()
    # Cria tabelas ausentes no banco (não altera tabelas existentes)
    Base.metadata.create_all(bind=engine)


def aplicar_retencao():
    db = SessionLocal()
    try:
        expurgar_transcricoes(db)
    finally:
        db.close()


def recuperar_trabalhos_interrompidos(sessao_factory=SessionLocal, diretorio=None):
    """
    Não há fila persistente: trabalhos pendentes/processando de uma execução
    anterior não serão retomados. Marca-os como erro (o usuário reenvia) e
    descarta os arquivos temporários órfãos.

    Pressupõe um único processo da API (padrão do Dockerfile). Com vários
    workers, um processo novo marcaria como erro trabalhos de outro processo.
    """
    db = sessao_factory()
    try:
        n = db.query(Transcricao).filter(Transcricao.status.in_(("pendente", "processando"))).update(
            {"status": "erro",
             "erro_msg": "Processamento interrompido (o servidor foi reiniciado). Envie o arquivo novamente."},
            synchronize_session=False,
        )
        db.commit()
        if n:
            logger.warning("%s trabalho(s) interrompido(s) marcado(s) como erro.", n)
    finally:
        db.close()

    diretorio = diretorio or settings.DIRETORIO_UPLOADS
    os.makedirs(diretorio, mode=0o700, exist_ok=True)
    for nome in os.listdir(diretorio):
        caminho = os.path.join(diretorio, nome)
        if os.path.isfile(caminho):
            try:
                os.remove(caminho)
            except OSError as e:
                logger.error("Falha ao remover upload órfão (tipo=%s).", type(e).__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    inicializar_banco()
    aplicar_retencao()
    recuperar_trabalhos_interrompidos()
    yield


app = FastAPI(
    title="Sonarize Pro",
    description="API de transcrição local de áudio com Whisper e resumo opcional com Gemini",
    version="1.0.0",
    lifespan=lifespan,
)

# Recusa uploads acima do limite enquanto chegam (margem de 1 MiB p/ o multipart)
app.add_middleware(
    LimiteCorpoMiddleware,
    caminhos=["/transcricoes"],
    limite_bytes=lambda: transcricoes.tamanho_max_bytes() + 1024 * 1024,
    mensagem=transcricoes.mensagem_tamanho,
)

app.include_router(auth.router)
app.include_router(transcricoes.router)


@app.get("/")
def root():
    return {"status": "ok", "versao": "1.0.0", "docs": "/docs"}
