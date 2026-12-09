"""Interface de publicação do relay.

O broker é o RabbitMQ do Railway (`soren_relay.rabbit.RabbitPublisher`, ADR-0024). A interface
(`Publisher`), a mensagem (`Message`) e o erro (`PublishError`) são o contrato que o relay
(`soren_relay.relay`) usa e que os testes simulam.
"""

from collections.abc import Mapping, Sequence
from typing import Protocol

import httpx

# O broker aceita lotes; o relay manda no máximo um lote (100) por chamada.
Message = tuple[bytes, Mapping[str, str]]


class PublishError(RuntimeError):
    """`rejected=True`: o broker recusou estas mensagens (tópico sem fila, pedido inválido), e elas
    contam uma tentativa. `False`: o problema é do relay ou do broker (rede, 5xx); a rodada para
    sem gastar tentativa de ninguém."""

    def __init__(self, detail: str, *, rejected: bool, failed: set[int] | None = None) -> None:
        super().__init__(detail)
        self.rejected = rejected
        # Recusa parcial: só estas posições do lote foram recusadas; as outras foram aceitas.
        self.failed = failed


class Publisher(Protocol):
    """O que o relay usa: o RabbitMQ do Railway (`soren_relay.rabbit`)."""

    async def publish(
        self, client: httpx.AsyncClient, topic: str, messages: Sequence[Message]
    ) -> None: ...
