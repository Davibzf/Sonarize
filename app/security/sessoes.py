"""
Sessões (tokens de renovação).

- O token entregue ao cliente é aleatório (secrets.token_urlsafe) e só o seu
  SHA-256 é gravado no banco.
- Cada token expira em REFRESH_TOKEN_EXPIRE_DAYS (UTC) e pode ser revogado.
- A rotação invalida o token anterior com UPDATE condicional
  (WHERE revogado_em IS NULL AND expira_em > agora): entre renovações
  concorrentes do mesmo token, no máximo uma é aceita.
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import settings
from app.models.usuario import RefreshToken, Usuario


def agora_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def digest_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def emitir_refresh_token(db: Session, usuario_id: int) -> str:
    """Cria um token novo (não faz commit) e devolve o valor bruto."""
    bruto = secrets.token_urlsafe(32)
    db.add(RefreshToken(
        token_hash=digest_token(bruto),
        usuario_id=usuario_id,
        expira_em=agora_utc() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
    ))
    return bruto


def revogar_todos(db: Session, usuario_id: int) -> int:
    agora = agora_utc()
    r = db.execute(
        update(RefreshToken)
        .where(RefreshToken.usuario_id == usuario_id, RefreshToken.revogado_em.is_(None))
        .values(revogado_em=agora)
    )
    return r.rowcount


def rotacionar(db: Session, token_bruto: str) -> Optional[tuple[int, str]]:
    """
    Valida e rotaciona o token. Devolve (usuario_id, novo_token) ou None se o
    token for inválido, expirado, revogado, já usado ou de conta desativada.
    """
    agora = agora_utc()
    h = digest_token(token_bruto)
    rt = db.query(RefreshToken).filter(RefreshToken.token_hash == h).first()
    if not rt or rt.revogado_em is not None or rt.expira_em <= agora:
        return None

    usuario = db.get(Usuario, rt.usuario_id)
    if not usuario or not usuario.ativo:
        revogar_todos(db, rt.usuario_id)
        db.commit()
        return None

    # Invalidação atômica do token anterior
    resultado = db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.id == rt.id,
            RefreshToken.revogado_em.is_(None),
            RefreshToken.expira_em > agora,
        )
        .values(revogado_em=agora)
        .execution_options(synchronize_session=False)
    )
    if resultado.rowcount != 1:
        db.rollback()
        return None

    novo = emitir_refresh_token(db, rt.usuario_id)
    db.commit()
    return rt.usuario_id, novo


def revogar(db: Session, token_bruto: str) -> None:
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.token_hash == digest_token(token_bruto), RefreshToken.revogado_em.is_(None))
        .values(revogado_em=agora_utc())
        .execution_options(synchronize_session=False)
    )
    db.commit()
