from typing import Literal, Optional

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

# Valores de exemplo/fracos que nunca podem ir para produção
_SEGREDOS_DE_EXEMPLO = ("troque", "coloca_uma_chave", "sua_chave", "suasenha", "senha123", "changeme")


class Settings(BaseSettings):
    # hide_input_in_errors: erros de validação não ecoam segredos nos logs
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    # desenvolvimento | teste | producao
    AMBIENTE: Literal["desenvolvimento", "teste", "producao"] = "desenvolvimento"

    DATABASE_URL: str
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # ── Resumo externo (privacidade) ─────────────────────────────────────────
    # Padrão seguro: "nenhum" → só transcrição local com Whisper, nada sai do
    # servidor. Com "gemini", o TEXTO INTEGRAL da transcrição é enviado ao
    # Google Gemini para gerar o resumo.
    RESUMO_PROVEDOR: Literal["nenhum", "gemini"] = "nenhum"
    # Quando o provedor está habilitado e o cliente não informa
    # "resumo_externo" no upload, este valor decide. Padrão: não enviar.
    RESUMO_EXTERNO_PADRAO: bool = False
    GEMINI_API_KEY: Optional[str] = None
    GEMINI_MODELO: str = "gemini-pro"

    # ── Transcrição e retenção ───────────────────────────────────────────────
    WHISPER_MODELO: str = "base"
    # Transcrições (texto, resumo e metadados) mais antigas que N dias são
    # excluídas na inicialização e pelo comando `python -m app.services.retencao`.
    # 0 = desativado (padrão, para não apagar dados existentes sem decisão).
    RETENCAO_TRANSCRICOES_DIAS: int = 0

    # Cadastro público em /auth/register. Desative (false) se as contas forem
    # criadas apenas por um administrador.
    CADASTRO_ABERTO: bool = True

    # ── Upload e recursos ────────────────────────────────────────────────────
    DIRETORIO_UPLOADS: str = "uploads"
    TAMANHO_MAX_MB: int = 50
    # Áudios mais longos são recusados antes da transcrição
    MAX_DURACAO_MINUTOS: int = 120
    # Trabalhos pendentes/processando por usuário
    MAX_TRABALHOS_ATIVOS_POR_USUARIO: int = 2
    # Envios por usuário na última hora (contador em memória, por processo)
    MAX_UPLOADS_POR_HORA: int = 20
    # Transcrições executadas ao mesmo tempo no processo (Whisper usa muita CPU/RAM)
    MAX_TRABALHOS_SIMULTANEOS: int = 1

    @model_validator(mode="after")
    def _validar(self):
        if self.RESUMO_PROVEDOR == "gemini" and not self.GEMINI_API_KEY:
            raise ValueError("RESUMO_PROVEDOR=gemini exige GEMINI_API_KEY definida.")
        for campo in ("TAMANHO_MAX_MB", "MAX_DURACAO_MINUTOS", "MAX_TRABALHOS_ATIVOS_POR_USUARIO",
                      "MAX_UPLOADS_POR_HORA", "MAX_TRABALHOS_SIMULTANEOS"):
            if getattr(self, campo) < 1:
                raise ValueError(f"{campo} deve ser maior ou igual a 1.")
        if self.RETENCAO_TRANSCRICOES_DIAS < 0:
            raise ValueError("RETENCAO_TRANSCRICOES_DIAS não pode ser negativo.")
        if self.AMBIENTE == "producao":
            self._validar_producao()
        return self

    def _validar_producao(self):
        problemas = []
        chave = self.SECRET_KEY or ""
        if len(chave) < 32 or any(e in chave.lower() for e in _SEGREDOS_DE_EXEMPLO):
            problemas.append("SECRET_KEY deve ter ao menos 32 caracteres aleatórios (não use o exemplo)")
        try:
            url = make_url(self.DATABASE_URL)
        except Exception:
            problemas.append("DATABASE_URL inválida")
        else:
            if url.get_backend_name() == "sqlite":
                problemas.append("DATABASE_URL não pode usar SQLite em produção")
            else:
                if (url.username or "").lower() == "root":
                    problemas.append("DATABASE_URL deve usar o usuário de aplicação, não root")
                senha = url.password or ""
                if len(senha) < 12 or any(e in senha.lower() for e in _SEGREDOS_DE_EXEMPLO):
                    problemas.append("a senha do banco deve ser forte (12+ caracteres) e não pode ser a de exemplo")
        if problemas:
            raise ValueError("Configuração recusada em produção: " + "; ".join(problemas) + ".")


settings = Settings()
