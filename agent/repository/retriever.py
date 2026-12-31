import logging

from agent.repository.exact_names import code_names, holds, names_first
from agent.repository.models import SearchResult, DEFAULT_RETRIEVAL_K
from agent.repository.embeddings import embed_text
from agent.repository.vector_store import search, search_holding

logger = logging.getLogger(__name__)


def _as_results(found: list[dict]) -> list[SearchResult]:
    return [
        SearchResult(
            chunk_id=r["payload"]["chunk_id"],
            file_path=r["payload"]["file_path"],
            language=r["payload"]["language"],
            content=r["payload"]["content"],
            score=r["score"],
        )
        for r in found
    ]


def retrieve(query: str, k: int = DEFAULT_RETRIEVAL_K, collection_name: str = None, **embedding) -> list[SearchResult]:
    query_embedding = embed_text(query, task_type="RETRIEVAL_QUERY", **embedding)

    by_meaning = _as_results(search(query_embedding, collection_name=collection_name, limit=k))

    exact = []
    for name in code_names(query):
        try:
            found = _as_results(search_holding(name, query_embedding, collection_name=collection_name))
            exact += [r for r in found if holds(r.content, name)]
        except Exception as e:   # noqa: BLE001 - the ordinary search has already answered
            logger.warning(f"could not search for the exact name {name!r}: {type(e).__name__}: {str(e)[:200]}")

    return names_first(exact, by_meaning, k)
