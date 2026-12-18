from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel, EmailStr, Field, field_validator
from app.config import settings
from app.database import get_db
from app.models.usuario import Usuario, RefreshToken
from app.security.hashing import hash_senha, verificar_senha
from app.security.jwt_handler import criar_access_token
from app.security import sessoes

router = APIRouter(prefix="/auth", tags=["auth"])

# Hash fictício usado quando o e-mail não existe, para o tempo de resposta do
# login não revelar quais e-mails estão cadastrados.
_HASH_FICTICIO = hash_senha("senha-ficticia-para-tempo-constante")


class RegisterInput(BaseModel):
    nome: str = Field(min_length=1, max_length=100)
    email: EmailStr = Field(max_length=150)
    senha: str = Field(min_length=1)

    @field_validator("senha")
    @classmethod
    def _senha_cabe_no_bcrypt(cls, v: str) -> str:
        # O bcrypt só aceita até 72 bytes; acima disso a biblioteca falha
        if len(v.encode("utf-8")) > 72:
            raise ValueError("A senha deve ter no máximo 72 bytes")
        return v


class LoginInput(BaseModel):
    email: EmailStr
    senha: str


class RefreshInput(BaseModel):
    refresh_token: str


@router.post("/register", status_code=201)
def register(data: RegisterInput, db: Session = Depends(get_db)):
    if not settings.CADASTRO_ABERTO:
        raise HTTPException(403, "Cadastro desativado")
    if db.query(Usuario).filter(Usuario.email == data.email).first():
        raise HTTPException(400, "Email já cadastrado")

    usuario = Usuario(
        nome=data.nome,
        email=data.email,
        senha_hash=hash_senha(data.senha)
    )
    db.add(usuario)
    db.commit()
    db.refresh(usuario)
    return {"mensagem": "Usuário criado", "id": usuario.id}


@router.post("/login")
def login(data: LoginInput, db: Session = Depends(get_db)):
    usuario = db.query(Usuario).filter(Usuario.email == data.email).first()
    try:
        senha_ok = verificar_senha(data.senha, usuario.senha_hash if usuario else _HASH_FICTICIO)
    except ValueError:  # senha acima de 72 bytes
        senha_ok = False
    # Conta desativada recebe a mesma resposta de credenciais inválidas
    if not usuario or not senha_ok or not usuario.ativo:
        raise HTTPException(401, "Credenciais inválidas")

    access_token  = criar_access_token(usuario.id)
    refresh_token = sessoes.emitir_refresh_token(db, usuario.id)
    db.commit()

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer"
    }


@router.post("/refresh")
def refresh(data: RefreshInput, db: Session = Depends(get_db)):
    # Rotativo: o token atual é invalidado atomicamente e um novo par é emitido
    resultado = sessoes.rotacionar(db, data.refresh_token)
    if not resultado:
        raise HTTPException(401, "Refresh token inválido ou expirado")
    usuario_id, novo_refresh = resultado

    return {
        "access_token": criar_access_token(usuario_id),
        "refresh_token": novo_refresh
    }


@router.post("/logout")
def logout(data: RefreshInput, db: Session = Depends(get_db)):
    sessoes.revogar(db, data.refresh_token)
    return {"mensagem": "Logout realizado"}
