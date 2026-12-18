import os
import tempfile

_DIR_TESTE = tempfile.mkdtemp(prefix="sonarize-testes-")
SQLALCHEMY_TEST_URL = f"sqlite:///{_DIR_TESTE}/test.db"

# Configuração fictícia para os testes (antes de importar a aplicação).
os.environ.setdefault("AMBIENTE", "teste")
os.environ.setdefault("DATABASE_URL", SQLALCHEMY_TEST_URL)
os.environ.setdefault("SECRET_KEY", "chave-ficticia-somente-para-testes-0123456789")
os.environ.setdefault("RESUMO_PROVEDOR", "nenhum")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.database import Base, get_db  # noqa: E402
from app.services import audio_worker  # noqa: E402
from main import app  # noqa: E402

engine_test = create_engine(
    SQLALCHEMY_TEST_URL,
    connect_args={"check_same_thread": False}
)
TestingSession = sessionmaker(bind=engine_test, autocommit=False, autoflush=False)


def override_get_db():
    db = TestingSession()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db

TEXTO_FICTICIO = "Texto fictício de teste: reunião sobre o orçamento de exemplo."


@pytest.fixture(autouse=True)
def setup_db():
    Base.metadata.create_all(bind=engine_test)
    yield
    Base.metadata.drop_all(bind=engine_test)


@pytest.fixture(autouse=True)
def worker_simulado(monkeypatch):
    """O worker usa o banco de teste e um Whisper simulado (nada é baixado)."""
    monkeypatch.setattr(audio_worker, "SessionLocal", TestingSession)
    monkeypatch.setattr(audio_worker, "transcrever", lambda caminho: (TEXTO_FICTICIO, 3.0))


@pytest.fixture(autouse=True)
def limites_zerados():
    from app.security.limites import limitador_uploads
    limitador_uploads.limpar()
    yield
    limitador_uploads.limpar()


@pytest.fixture(autouse=True)
def diretorio_trabalho(tmp_path, monkeypatch):
    """Cada teste roda numa pasta temporária própria (uploads isolados)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "uploads").mkdir()
    return tmp_path


@pytest.fixture
def client():
    return TestClient(app)


def _registrar_e_logar(client, nome, email, senha="senha-ficticia-123"):
    client.post("/auth/register", json={"nome": nome, "email": email, "senha": senha})
    resp = client.post("/auth/login", json={"email": email, "senha": senha})
    return resp.json()


@pytest.fixture
def usuario_autenticado(client):
    return _registrar_e_logar(client, "Usuária Teste", "usuaria@exemplo.com")


@pytest.fixture
def outro_usuario(client):
    return _registrar_e_logar(client, "Outro Usuário", "outro@exemplo.com")
