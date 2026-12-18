import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import inspect

from app.database import engine, Base, SessionLocal
from app.routes import auth, transcricoes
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


@asynccontextmanager
async def lifespan(_: FastAPI):
    inicializar_banco()
    aplicar_retencao()
    yield


app = FastAPI(
    title="Sonarize Pro",
    description="API de transcrição local de áudio com Whisper e resumo opcional com Gemini",
    version="1.0.0",
    lifespan=lifespan,
)

app.include_router(auth.router)
app.include_router(transcricoes.router)


@app.get("/")
def root():
    return {"status": "ok", "versao": "1.0.0", "docs": "/docs"}
