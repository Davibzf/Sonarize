"""Limites de uso: tamanho do corpo da requisição e taxa de envios por usuário."""
import json
import threading
import time
from collections import defaultdict, deque
from typing import Callable, Iterable


class _CorpoExcedido(Exception):
    pass


async def _responder_413(send, mensagem: str):
    corpo = json.dumps({"detail": mensagem}, ensure_ascii=False).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": 413,
        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(corpo)).encode())],
    })
    await send({"type": "http.response.body", "body": corpo})


class LimiteCorpoMiddleware:
    """
    Recusa com 413 requisições POST cujo corpo passe do limite, em fluxo:
    pelo Content-Length (antes de ler) ou contando os bytes recebidos (envio
    em partes), sem esperar o arquivo inteiro chegar.
    """

    def __init__(self, app, caminhos: Iterable[str], limite_bytes: Callable[[], int], mensagem: Callable[[], str]):
        self.app = app
        self.caminhos = {c.rstrip("/") for c in caminhos}
        self.limite_bytes = limite_bytes
        self.mensagem = mensagem

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or scope.get("method") != "POST"
                or scope.get("path", "").rstrip("/") not in self.caminhos):
            return await self.app(scope, receive, send)

        limite = self.limite_bytes()
        for nome, valor in scope.get("headers", []):
            if nome == b"content-length":
                try:
                    if int(valor) > limite:
                        return await _responder_413(send, self.mensagem())
                except ValueError:
                    return await _responder_413(send, self.mensagem())

        estado = {"recebido": 0, "excedeu": False, "iniciado": False}

        async def receive_limitado():
            msg = await receive()
            if msg["type"] == "http.request":
                estado["recebido"] += len(msg.get("body", b""))
                if estado["recebido"] > limite:
                    estado["excedeu"] = True
                    raise _CorpoExcedido()
            return msg

        async def send_controlado(msg):
            if estado["excedeu"]:
                # Substitui qualquer resposta gerada após o estouro por 413
                if msg["type"] == "http.response.start" and not estado["iniciado"]:
                    estado["iniciado"] = True
                    await _responder_413(send, self.mensagem())
                return
            if msg["type"] == "http.response.start":
                estado["iniciado"] = True
            await send(msg)

        try:
            await self.app(scope, receive_limitado, send_controlado)
        except _CorpoExcedido:
            if not estado["iniciado"]:
                await _responder_413(send, self.mensagem())


class LimitadorTaxa:
    """Janela deslizante em memória (por processo) de eventos por chave."""

    def __init__(self, janela_s: float = 3600.0, relogio: Callable[[], float] = time.monotonic):
        self.janela_s = janela_s
        self.relogio = relogio
        self._eventos = defaultdict(deque)
        self._lock = threading.Lock()

    def permitir(self, chave, maximo: int) -> bool:
        agora = self.relogio()
        with self._lock:
            fila = self._eventos[chave]
            while fila and agora - fila[0] >= self.janela_s:
                fila.popleft()
            if len(fila) >= maximo:
                return False
            fila.append(agora)
            return True

    def limpar(self):
        with self._lock:
            self._eventos.clear()


limitador_uploads = LimitadorTaxa()
