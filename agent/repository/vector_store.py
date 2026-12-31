import logging
import os
import uuid
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams, PointStruct, Filter, FieldCondition, MatchText, MatchValue, PayloadSchemaType, TextIndexParams, TokenizerType
from agent.repository.models import CodeChunk
from agent.repository.embeddings import embed_text

logger = logging.getLogger(__name__)

client = QdrantClient(
    url=os.getenv("QDRANT_URL"),
    api_key=os.getenv("QDRANT_API_KEY"),
)
_active_collection_name = "repo_chunks"


def _point_id(chunk_id: str) -> str:
    """Map an arbitrary chunk_id string to a deterministic Qdrant point ID (UUID)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, chunk_id))


def set_active_collection(collection_name: str) -> None:
    """Set the active collection name for repository-specific indexing."""
    global _active_collection_name
    _active_collection_name = collection_name


def get_active_collection() -> str:
    """Get the currently active collection name."""
    return _active_collection_name


def _ensure_collection(collection_name: str, vector_size: int) -> None:
    """Ensure a collection exists, creating it if missing (idempotent)."""
    try:
        client.get_collection(collection_name)
    except Exception:
        client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(size=vector_size, distance=Distance.COSINE),
        )
        # Qdrant Cloud requires an explicit payload index before a field can be
        # used in a scroll/delete filter (e.g. delete_file_chunks, below).
        client.create_payload_index(
            collection_name=collection_name,
            field_name="file_path",
            field_schema=PayloadSchemaType.KEYWORD,
        )


def get_collection(collection_name: str = None) -> str:
    """Get or create a collection by name. Uses active collection if not specified.

    Returns the collection name, not a client object; query it via `search()`
    rather than using the return value directly.
    """
    name = collection_name or _active_collection_name
    try:
        client.get_collection(name)
    except Exception:
        # Vector size isn't known without an embedding; defer creation to index_chunks.
        pass
    return name


def index_chunks(chunks: list[CodeChunk], collection_name: str = None) -> None:
    """Index chunks into a specific collection. Uses active collection if not specified."""
    name = collection_name or _active_collection_name

    if not chunks:
        return

    points = []
    vector_size = None
    for chunk in chunks:
        vector = embed_text(chunk.content, task_type="RETRIEVAL_DOCUMENT")
        if vector_size is None:
            vector_size = len(vector)
        points.append(
            PointStruct(
                id=_point_id(chunk.chunk_id),
                vector=vector,
                payload={
                    "chunk_id": chunk.chunk_id,
                    "file_path": chunk.file_path,
                    "language": chunk.language,
                    "start_line": chunk.start_line,
                    "end_line": chunk.end_line,
                    "chunk_type": chunk.chunk_type,
                    "class_name": chunk.class_name or "",
                    "function_name": chunk.function_name or "",
                    "file_hash": chunk.file_hash,
                    "chunk_hash": chunk.chunk_hash,
                    "content": chunk.content,
                },
            )
        )

    _ensure_collection(name, vector_size)
    client.upsert(collection_name=name, points=points)


def delete_chunk_by_id(chunk_id: str, collection_name: str = None) -> None:
    """Delete a single chunk by its chunk_id. Used for chunk-level incremental updates."""
    name = collection_name or _active_collection_name
    try:
        client.delete(
            collection_name=name,
            points_selector=Filter(
                must=[FieldCondition(key="chunk_id", match=MatchValue(value=chunk_id))]
            ),
        )
    except Exception as e:
        logger.warning(f"delete_chunk_by_id failed for {chunk_id!r} in {name!r}: {e}")


def set_file_hash(chunk_ids: list[str], file_hash: str, collection_name: str = None) -> None:
    """Stamp the current file hash on chunks that were kept (content unchanged, no re-embedding), so every chunk of a
    file carries the same file_hash after a partial update."""
    name = collection_name or _active_collection_name
    if not chunk_ids:
        return
    try:
        client.set_payload(collection_name=name, payload={"file_hash": file_hash},
                           points=[_point_id(c) for c in chunk_ids])
    except Exception as e:
        logger.warning(f"set_file_hash failed for {len(chunk_ids)} chunk(s) in {name!r}: {e}")


def delete_index(collection_name: str) -> None:
    """Delete a repository's index. Fine if there is none; raises if the search database can't be reached."""
    client.delete_collection(collection_name)


def clear_collection(collection_name: str = None) -> None:
    """Clear a specific collection. Uses active collection if not specified."""
    name = collection_name or _active_collection_name
    try:
        client.delete_collection(name)
    except Exception:
        # Collection doesn't exist, which is fine
        pass


def get_file_hashes(collection_name: str = None) -> dict[str, str]:
    """Get all file hashes from the collection for incremental indexing."""
    name = collection_name or _active_collection_name
    try:
        result = client.scroll(collection_name=name, limit=10000, with_payload=True)

        seen: dict[str, set] = {}
        for point in result[0]:
            file_path = point.payload.get("file_path")
            file_hash = point.payload.get("file_hash")
            if file_path and file_hash:
                seen.setdefault(file_path, set()).add(file_hash)

        # A file whose chunks disagree (left by an older partial update) reports "" so it is always diffed: picking
        # one chunk's hash at random could match the file on disk while another chunk still holds stale content.
        return {path: next(iter(hashes)) if len(hashes) == 1 else "" for path, hashes in seen.items()}
    except Exception as e:
        logger.warning(f"get_file_hashes failed for collection {name!r}, treating as empty: {e}")
        return {}


def get_chunk_hashes_for_file(file_path: str, collection_name: str = None) -> dict[str, str]:
    """Get stored chunk hashes for a single file, keyed by chunk_id.

    Used by chunk-level incremental indexing: when a file's file_hash has
    changed we diff at the chunk level and only re-embed chunks whose
    chunk_hash differs.

    Returns: {chunk_id: chunk_hash}
    """
    name = collection_name or _active_collection_name
    try:
        result = client.scroll(
            collection_name=name,
            limit=10000,
            with_payload=True,
            scroll_filter=Filter(
                must=[FieldCondition(key="file_path", match=MatchValue(value=file_path))]
            ),
        )
        return {
            point.payload["chunk_id"]: point.payload.get("chunk_hash", "")
            for point in result[0]
            if point.payload.get("chunk_id")
        }
    except Exception as e:
        logger.warning(
            f"get_chunk_hashes_for_file failed for {file_path!r} in {name!r}: {e}"
        )
        return {}


def delete_file_chunks(file_path: str, collection_name: str = None) -> int:
    """Delete all chunks for a specific file. Returns number of chunks deleted."""
    name = collection_name or _active_collection_name
    try:
        result = client.scroll(
            collection_name=name,
            limit=10000,
            with_payload=False,
            scroll_filter=Filter(
                must=[FieldCondition(key="file_path", match=MatchValue(value=file_path))]
            ),
        )

        count = len(result[0])

        if count > 0:
            client.delete(
                collection_name=name,
                points_selector=Filter(
                    must=[FieldCondition(key="file_path", match=MatchValue(value=file_path))]
                ),
            )

        return count
    except Exception as e:
        logger.warning(f"delete_file_chunks failed for {file_path!r} in collection {name!r}: {e}")
        return 0


def get_files_in_collection(collection_name: str = None) -> set[str]:
    """Get all file paths currently in the collection."""
    name = collection_name or _active_collection_name
    try:
        result = client.scroll(collection_name=name, limit=10000, with_payload=True)

        files = set()
        for point in result[0]:
            file_path = point.payload.get("file_path")
            if file_path:
                files.add(file_path)

        return files
    except Exception as e:
        logger.warning(f"get_files_in_collection failed for collection {name!r}, treating as empty: {e}")
        return set()


def count_chunks(collection_name: str = None) -> int | None:
    """Exact number of chunks stored in the collection, or None if it can't be read.

    Incremental indexing only reports how many chunks a *run* embedded, so the
    collection itself is the source of truth for the repo's total.
    """
    name = collection_name or _active_collection_name
    try:
        return client.count(collection_name=name, exact=True).count
    except Exception as e:
        logger.warning(f"count_chunks failed for collection {name!r}: {e}")
        return None


def search(query_embedding: list[float], collection_name: str = None, limit: int = 5) -> list[dict]:
    """Search for similar chunks. Returns a list of {id, score, payload} dicts. Raises if the search fails."""
    name = collection_name or _active_collection_name
    response = client.query_points(
        collection_name=name,
        query=query_embedding,
        limit=limit,
        with_payload=True,
    )

    return [
        {"id": point.id, "score": point.score, "payload": point.payload}
        for point in response.points
    ]


def search_holding(text: str, query_embedding: list[float], collection_name: str = None, limit: int = 50) -> list[dict]:
    """The same search, only among the chunks that hold the words of `text`. They may be apart, or part of longer words: the
    caller checks. Raises if the search fails."""
    name = collection_name or _active_collection_name

    def ask():
        return client.query_points(
            collection_name=name,
            query=query_embedding,
            query_filter=Filter(must=[FieldCondition(key="content", match=MatchText(text=text))]),
            limit=limit,
            with_payload=True,
        )
    try:
        response = ask()
    except Exception:
        # Qdrant Cloud only filters on a field that has an index, and collections made before this search have none
        client.create_payload_index(collection_name=name, field_name="content", wait=True,
                                    field_schema=TextIndexParams(type="text", tokenizer=TokenizerType.WORD, lowercase=True))
        response = ask()
    return [{"id": point.id, "score": point.score, "payload": point.payload} for point in response.points]
