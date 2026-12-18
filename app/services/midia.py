"""Validação do conteúdo dos arquivos de mídia pela assinatura (magic bytes)."""

FORMATOS_PERMITIDOS = {".mp3", ".mp4", ".wav", ".m4a", ".ogg"}

# Bytes necessários no início do arquivo para identificar o formato
BYTES_ASSINATURA = 12


def _mp3(b: bytes) -> bool:
    return b.startswith(b"ID3") or (len(b) >= 2 and b[0] == 0xFF and (b[1] & 0xE0) == 0xE0)


def _wav(b: bytes) -> bool:
    return b[:4] == b"RIFF" and b[8:12] == b"WAVE"


def _ogg(b: bytes) -> bool:
    return b[:4] == b"OggS"


def _mp4(b: bytes) -> bool:
    return b[4:8] == b"ftyp"


_VALIDADORES = {".mp3": _mp3, ".wav": _wav, ".ogg": _ogg, ".mp4": _mp4, ".m4a": _mp4}


def assinatura_valida(extensao: str, inicio: bytes) -> bool:
    """Confere se o início do arquivo corresponde ao formato da extensão."""
    validador = _VALIDADORES.get(extensao.lower())
    return bool(validador and len(inicio) >= 4 and validador(inicio))
