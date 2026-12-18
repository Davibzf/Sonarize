FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# FFmpeg é necessário para o Whisper decodificar o áudio
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Usuário dedicado, sem privilégios e sem shell de login
RUN groupadd --system sonarize \
    && useradd --system --gid sonarize --create-home --home-dir /home/sonarize \
       --shell /usr/sbin/nologin sonarize

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

# Cópia explícita: só o código da aplicação entra na imagem
# (o .dockerignore também bloqueia .env, bancos locais, mídia e caches)
COPY main.py .
COPY app/ app/

# Pasta temporária de uploads: só o usuário da aplicação lê/escreve
RUN mkdir -p /app/uploads \
    && chown sonarize:sonarize /app/uploads \
    && chmod 700 /app/uploads

USER sonarize

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
