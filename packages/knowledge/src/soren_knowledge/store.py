"""Gravação e busca dos Fragmentos. A busca junta, por RRF, quatro listas: vetor e texto da
Organização, vetor e texto da Base global. O vetor só compara Fragmentos do mesmo modelo de
embedding (e o índice HNSW é por modelo); sem embedding da pergunta, fica só o texto. A
Organização entra na consulta explicitamente, além do RLS: o RAG nunca cruza tenants."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from soren_knowledge.index import IndexedChunk
from soren_knowledge.search import rrf

# Dimensão de cada modelo de embedding conhecido (o índice HNSW parcial é por modelo).
DIMENSIONS = {"voyage-3": 1024, "text-embedding-005": 768, "fake": 8}
CANDIDATES = 20


@dataclass(frozen=True)
class Hit:
    origin: Literal["tenant", "global"]
    chunk_id: str
    document_id: str
    title: str
    heading: str | None
    content: str


def vector_usable(embedding: Sequence[float] | None, model: str | None) -> bool:
    """O vetor da pergunta só entra na busca se o modelo é conhecido e a dimensão bate."""
    dim = DIMENSIONS.get(model or "")
    return embedding is not None and dim is not None and len(embedding) == dim


def vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(f"{value:.7g}" for value in values) + "]"


def _vector_sql(table: str, documents: str, scope: str, dim: int) -> str:
    return (
        f"select c.id::text from soren.{table} c join soren.{documents} d on d.id = c.document_id"  # noqa: S608
        f" where c.embedding_model = :model{scope}"
        f" order by (c.embedding::extensions.vector({dim}))"
        f" operator(extensions.<=>) cast(:vector as extensions.vector({dim})) limit :n"
    )


# Qualquer termo da pergunta conta (OR), e o ranking decide: uma pergunta em linguagem natural
# raramente tem todas as palavras no mesmo Fragmento.
TSQUERY = "replace(plainto_tsquery('portuguese', :q)::text, ' & ', ' | ')::tsquery"


def _text_sql(table: str, documents: str, scope: str) -> str:
    return (
        f"select c.id::text from soren.{table} c join soren.{documents} d on d.id = c.document_id"  # noqa: S608
        f" where c.search_text @@ {TSQUERY}{scope}"
        f" order by ts_rank_cd(c.search_text, {TSQUERY}) desc"
        " limit :n"
    )


async def search(
    connection: AsyncConnection,
    tenant_id: str,
    query: str,
    *,
    embedding: Sequence[float] | None,
    model: str | None,
    k: int = 5,
    previous: Sequence[tuple[Sequence[float], str]] = (),
) -> list[Hit]:
    """`previous`: vetores da pergunta nos índices antigos da Organização (perfil de IA trocado e
    reindex em andamento, ADR-0018); entram como mais listas do RRF até o reindex terminar."""
    tenant_scope = " and c.tenant_id = cast(:t as uuid) and d.status = 'ready'"
    params: dict[str, Any] = {"t": tenant_id, "q": query, "n": CANDIDATES}
    rankings: list[list[tuple[str, str]]] = []
    lists = [
        ("tenant", _text_sql("knowledge_chunks", "knowledge_documents", tenant_scope)),
        ("global", _text_sql("global_knowledge_chunks", "global_knowledge_documents", "")),
    ]
    if embedding is not None and vector_usable(embedding, model):
        dim = DIMENSIONS[model or ""]
        # O índice HNSW é de todas as Organizações: sem a varredura iterativa (pgvector 0.8), o
        # filtro de tenant viria depois dos 40 vizinhos mais próximos e a Organização pequena
        # ficaria sem resultado vetorial.
        await connection.execute(text("set local hnsw.iterative_scan = relaxed_order"))
        params.update({"model": model, "vector": vector_literal(embedding)})
        lists += [
            ("tenant", _vector_sql("knowledge_chunks", "knowledge_documents", tenant_scope, dim)),
            (
                "global",
                _vector_sql("global_knowledge_chunks", "global_knowledge_documents", "", dim),
            ),
        ]
    for origin, sql in lists:
        found = await connection.execute(text(sql), params)
        rankings.append([(origin, row[0]) for row in found])
    for vector, old_model in previous:
        if not vector_usable(vector, old_model) or old_model == model:
            continue
        await connection.execute(text("set local hnsw.iterative_scan = relaxed_order"))
        dim = DIMENSIONS[old_model]
        found = await connection.execute(
            text(_vector_sql("knowledge_chunks", "knowledge_documents", tenant_scope, dim)),
            {**params, "model": old_model, "vector": vector_literal(vector)},
        )
        rankings.append([("tenant", row[0]) for row in found])
    chosen = rrf(rankings)[:k]
    return await _hits(connection, tenant_id, chosen)


async def _hits(
    connection: AsyncConnection, tenant_id: str, chosen: Sequence[tuple[str, str]]
) -> list[Hit]:
    tenant_ids = [chunk for origin, chunk in chosen if origin == "tenant"]
    global_ids = [chunk for origin, chunk in chosen if origin == "global"]
    rows: dict[tuple[str, str], Hit] = {}
    if tenant_ids:
        for row in await connection.execute(
            text(
                "select c.id::text, c.document_id::text, d.title, c.heading, c.content"
                " from soren.knowledge_chunks c join soren.knowledge_documents d"
                " on d.tenant_id = c.tenant_id and d.id = c.document_id"
                " where c.tenant_id = cast(:t as uuid) and c.id = any(cast(:ids as uuid[]))"
            ),
            {"t": tenant_id, "ids": tenant_ids},
        ):
            rows[("tenant", row[0])] = Hit("tenant", *row)
    if global_ids:
        for row in await connection.execute(
            text(
                "select c.id::text, c.document_id::text, d.title, c.heading, c.content"
                " from soren.global_knowledge_chunks c join soren.global_knowledge_documents d"
                " on d.id = c.document_id where c.id = any(cast(:ids as uuid[]))"
            ),
            {"ids": global_ids},
        ):
            rows[("global", row[0])] = Hit("global", *row)
    return [rows[item] for item in chosen if item in rows]


async def store_chunks(
    connection: AsyncConnection,
    tenant_id: str,
    document_id: str,
    indexed: Sequence[IndexedChunk],
    model: str | None,
    report: dict[str, int],
) -> None:
    """Troca os Fragmentos do documento pelos novos (reindexar é refazer, sem misturar)."""
    await connection.execute(
        text(
            "delete from soren.knowledge_chunks"
            " where tenant_id = cast(:t as uuid) and document_id = cast(:d as uuid)"
        ),
        {"t": tenant_id, "d": document_id},
    )
    if indexed:
        await connection.execute(
            text(
                "insert into soren.knowledge_chunks (tenant_id, document_id, ordinal, content,"
                " tokens, heading, embedding, embedding_model, metadata) values (cast(:t as uuid),"
                " cast(:d as uuid), :o, :c, :k, :h, cast(:e as extensions.vector), :m,"
                " cast(:meta as jsonb))"
            ),
            [
                {
                    "t": tenant_id,
                    "d": document_id,
                    "o": item.chunk.ordinal,
                    "c": item.chunk.content,
                    "k": item.chunk.tokens,
                    "h": item.chunk.heading,
                    "e": vector_literal(item.embedding) if item.embedding is not None else None,
                    "m": model if item.embedding is not None else None,
                    "meta": json.dumps({"sanitization": report}),
                }
                for item in indexed
            ],
        )


async def previous_models(
    connection: AsyncConnection, tenant_id: str, current: str | None
) -> list[str]:
    """Modelos de embedding de documentos prontos da Organização que ainda não foram
    reindexados para o modelo atual."""
    found = await connection.execute(
        text(
            "select distinct embedding_model from soren.knowledge_documents"
            " where tenant_id = cast(:t as uuid) and status = 'ready'"
            " and embedding_model is not null and embedding_model is distinct from :m"
        ),
        {"t": tenant_id, "m": current},
    )
    return sorted(str(row[0]) for row in found)
