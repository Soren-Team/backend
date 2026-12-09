"""Base global v1: os textos de `global_base/` (escritos pela equipe, sem copiar documentação
proprietária) viram documentos e Fragmentos da Base global. Roda como job de plataforma no
deploy (`python -m soren_knowledge.global_seed`); refaz o documento cujo texto mudou ou que ainda
não tem os embeddings do provedor padrão, e apaga o que saiu de `global_base/`. Sem credencial,
grava só o texto (a busca usa só o texto) e a próxima rodada com credencial completa os vetores;
com o provedor fora, a rodada falha e nada fica gravado pela metade."""

import asyncio
import hashlib
import json
import os
from importlib import resources

from soren_db import platform_role, supavisor_engine
from soren_diagnosis_engine.llm.base import LLMProvider
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from soren_knowledge.chunking import chunk_text
from soren_knowledge.index import embed_chunks
from soren_knowledge.store import vector_literal


def documents() -> list[tuple[str, str, str]]:
    """(slug, título, texto) de cada arquivo da Base global."""
    found = []
    for item in sorted(resources.files("soren_knowledge.global_base").iterdir(), key=str):
        if item.name.endswith(".md"):
            body = item.read_text(encoding="utf-8")
            title = body.splitlines()[0].lstrip("# ").strip()
            found.append((item.name.removesuffix(".md"), title, body))
    return found


async def sync(engine: AsyncEngine, provider: LLMProvider | None = None) -> int:
    """Devolve quantos documentos foram (re)gravados ou apagados."""
    changed = 0
    for slug, title, body in documents():
        version = hashlib.sha256(body.encode()).hexdigest()[:16]
        chunks = chunk_text(body)
        vectors: list[list[float] | None] = [None] * len(chunks)
        model: str | None = None
        wanted = provider.embedding_model if provider is not None else None
        async with engine.begin() as connection:
            await platform_role(connection)
            current = (
                await connection.execute(
                    text(
                        "select d.version, (select min(c.embedding_model)"
                        " from soren.global_knowledge_chunks c where c.document_id = d.id)"
                        " from soren.global_knowledge_documents d where d.slug = :s"
                    ),
                    {"s": slug},
                )
            ).first()
        if (
            current is not None
            and current[0] == version
            and (wanted is None or current[1] == wanted)
        ):
            continue
        if provider is not None:
            # Erro do provedor sobe: a versão não é gravada sem os vetores e a próxima rodada refaz.
            indexed = await embed_chunks(provider, chunks)
            vectors = [item.embedding for item in indexed]
            model = provider.embedding_model
        async with engine.begin() as connection:
            await platform_role(connection)
            document_id = await connection.scalar(
                text(
                    "insert into soren.global_knowledge_documents (slug, title, version,"
                    " chunk_count) values (:s, :t, :v, :n) on conflict (slug) do update set"
                    " title = excluded.title, version = excluded.version,"
                    " chunk_count = excluded.chunk_count returning id::text"
                ),
                {"s": slug, "t": title, "v": version, "n": len(chunks)},
            )
            await connection.execute(
                text(
                    "delete from soren.global_knowledge_chunks where document_id = cast(:d as uuid)"
                ),
                {"d": document_id},
            )
            await connection.execute(
                text(
                    "insert into soren.global_knowledge_chunks (document_id, ordinal, content,"
                    " tokens, heading, embedding, embedding_model, metadata) values"
                    " (cast(:d as uuid), :o, :c, :k, :h, cast(:e as extensions.vector), :m,"
                    " cast(:meta as jsonb))"
                ),
                [
                    {
                        "d": document_id,
                        "o": chunk.ordinal,
                        "c": chunk.content,
                        "k": chunk.tokens,
                        "h": chunk.heading,
                        "e": vector_literal(vector) if vector is not None else None,
                        "m": model if vector is not None else None,
                        "meta": json.dumps({"slug": slug}),
                    }
                    for chunk, vector in zip(chunks, vectors, strict=True)
                ],
            )
        changed += 1
    slugs = [slug for slug, _, _ in documents()]
    async with engine.begin() as connection:
        await platform_role(connection)
        removed = await connection.execute(
            text("delete from soren.global_knowledge_documents where slug <> all(:slugs)"),
            {"slugs": slugs},
        )
    return changed + (removed.rowcount or 0)


def main() -> None:
    from soren_diagnosis_engine.llm.registry import provider_for

    engine = supavisor_engine(os.environ["SUPABASE_DB_URL"])
    provider = provider_for("anthropic") if os.environ.get("VOYAGE_API_KEY") else None
    print(f"Base global: {asyncio.run(sync(engine, provider))} documento(s) atualizados.")  # noqa: T201


if __name__ == "__main__":
    main()
