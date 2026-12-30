from agent.repository.models import SearchResult, DEFAULT_RETRIEVAL_K
from agent.repository.embeddings import embed_text
from agent.repository.vector_store import search


def retrieve(query: str, k: int = DEFAULT_RETRIEVAL_K, collection_name: str = None, **embedding) -> list[SearchResult]:
    query_embedding = embed_text(query, task_type="RETRIEVAL_QUERY", **embedding)

    results = search(query_embedding, collection_name=collection_name, limit=k)

    search_results = []

    for result in results:
        payload = result["payload"]
        search_results.append(
            SearchResult(
                chunk_id=payload["chunk_id"],
                file_path=payload["file_path"],
                language=payload["language"],
                content=payload["content"],
                score=result["score"],
            )
        )

    return search_results
