from sqlalchemy import Column, Integer, String, DateTime, Boolean, ForeignKey
from sqlalchemy.orm import relationship
from datetime import datetime, timezone
from app.database import Base


class Usuario(Base):
    __tablename__ = "usuarios"

    id         = Column(Integer, primary_key=True)
    nome       = Column(String(100), nullable=False)
    email      = Column(String(150), unique=True, nullable=False)
    senha_hash = Column(String(255), nullable=False)
    ativo      = Column(Boolean, default=True)
    criado_em  = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    transcricoes   = relationship("Transcricao", back_populates="usuario")
    refresh_tokens = relationship("RefreshToken", back_populates="usuario")


def _agora_utc():
    # UTC sem fuso: o DATETIME do MySQL não guarda fuso horário
    return datetime.now(timezone.utc).replace(tzinfo=None)


class RefreshToken(Base):
    """
    Token de renovação. O valor bruto NUNCA é gravado: guarda-se apenas o
    SHA-256 (hex). Expiração e revogação em UTC.
    """
    __tablename__ = "refresh_tokens"

    id          = Column(Integer, primary_key=True)
    token_hash  = Column(String(64), unique=True, nullable=False)
    usuario_id  = Column(Integer, ForeignKey("usuarios.id"), nullable=False, index=True)
    expira_em   = Column(DateTime, nullable=False)
    revogado_em = Column(DateTime, nullable=True)
    criado_em   = Column(DateTime, default=_agora_utc, nullable=False)

    usuario = relationship("Usuario", back_populates="refresh_tokens")
