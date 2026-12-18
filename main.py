import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.database import engine, Base, SessionLocal
from app.routes import auth, transcricoes
from app.services.retencao import expurgar_transcricoes

# Importa models para o SQLAlchemy registrar as tabelas
import app.models.usuario
import app.models.transcricao

logger = logging.getLogger("sonarize")


def inicializar_banco():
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
