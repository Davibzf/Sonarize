"""
Retenção de transcrições.

Uso manual / agendado (cron):
    python -m app.services.retencao
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.config import settings
from app.models.transcricao import Transcricao

logger = logging.getLogger("sonarize.retencao")


def agora_utc() -> datetime:
    """UTC sem fuso (o MySQL DATETIME não guarda fuso)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def expurgar_transcricoes(db: Session, dias: Optional[int] = None, agora: Optional[datetime] = None) -> int:
    """Exclui transcrições criadas há mais de `dias` dias. Devolve a quantidade."""
    dias = settings.RETENCAO_TRANSCRICOES_DIAS if dias is None else dias
    if dias <= 0:
        return 0
    limite = (agora or agora_utc()) - timedelta(days=dias)
    n = db.query(Transcricao).filter(Transcricao.criado_em < limite).delete(synchronize_session=False)
    db.commit()
    if n:
        logger.info("Retenção: %s transcrição(ões) excluída(s) (mais de %s dias).", n, dias)
    return n


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    import app.models.usuario  # noqa: F401  (registra relacionamentos)
    from app.database import SessionLocal

    sessao = SessionLocal()
    try:
        print(f"{expurgar_transcricoes(sessao)} transcrição(ões) excluída(s).")
    finally:
        sessao.close()
