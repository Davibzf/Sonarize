"""
Resumo externo das transcrições.

Por padrão (RESUMO_PROVEDOR=nenhum) nada é enviado para fora do servidor.
Com RESUMO_PROVEDOR=gemini, o texto integral da transcrição é enviado ao
Google Gemini — só para os trabalhos em que o envio foi autorizado.
"""
from typing import Optional

from app.config import settings

PROMPT_RESUMO = "Faça um resumo claro e objetivo do seguinte texto transcrito de áudio:\n\n"

DESTINOS = {"gemini": "Google Gemini (API externa do Google)"}


class ResumoExternoDesativado(RuntimeError):
    pass


def resumo_externo_permitido(solicitado: Optional[bool]) -> bool:
    """Decide se um trabalho pode enviar a transcrição ao provedor externo."""
    if settings.RESUMO_PROVEDOR == "nenhum":
        return False
    if solicitado is None:
        return settings.RESUMO_EXTERNO_PADRAO
    return bool(solicitado)


def aviso_privacidade(ativo: bool) -> dict:
    """Aviso devolvido ao cliente sobre o destino do conteúdo."""
    if ativo:
        return {
            "resumo_externo": True,
            "destino": DESTINOS[settings.RESUMO_PROVEDOR],
            "conteudo_enviado": "texto integral da transcrição",
            "mensagem": "A transcrição será enviada ao provedor externo indicado para gerar o resumo.",
        }
    return {
        "resumo_externo": False,
        "destino": None,
        "conteudo_enviado": None,
        "mensagem": "Processamento local: a transcrição não sai do servidor e nenhum resumo externo é gerado.",
    }


def resumir_externamente(texto: str) -> str:
    """Envia o texto ao provedor configurado. Só chame com envio autorizado."""
    if settings.RESUMO_PROVEDOR != "gemini":
        raise ResumoExternoDesativado("Resumo externo desativado")
    import google.generativeai as genai  # importação tardia: só no modo autorizado

    genai.configure(api_key=settings.GEMINI_API_KEY)
    modelo = genai.GenerativeModel(settings.GEMINI_MODELO)
    resposta = modelo.generate_content(PROMPT_RESUMO + texto)
    return resposta.text
