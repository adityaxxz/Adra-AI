"""The classes, functions and headings of a file with their lines, so that a reader can pick the part to read."""
import ast
from typing import Optional

from agent.repository.code_aware_chunker import MAX_FILE_CHARS, CodeAwareChunker, _TooRepetitive
from agent.repository.models import RepositoryFile
from agent.repository.scanner import language_of


def _python(content: str) -> list[tuple[int, int, str]]:
    found = []

    def visit(body, inside: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                found.append((node.lineno, node.end_lineno, f"class {inside}{node.name}"))
                visit(node.body, f"{inside}{node.name}.")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.append((node.lineno, node.end_lineno, f"def {inside}{node.name}"))

    visit(ast.parse(content).body, "")
    return found


def outline(path: str, content: str) -> Optional[list[tuple[int, int, str]]]:
    """[(first line, last line, what it is)], in the file's order. None if this kind of file has no outline."""
    language = language_of(path.rsplit("/", 1)[-1])
    if language not in ("python", "javascript", "typescript", "markdown") or len(content) > MAX_FILE_CHARS:
        return None
    try:
        if language == "python":
            return _python(content)
        # The same pieces the search index is made of
        file = RepositoryFile(path=path, language=language, content=content, file_hash="")
        pieces = CodeAwareChunker()._chunk_by_language(file)
    except (SyntaxError, ValueError, RecursionError, MemoryError, _TooRepetitive):
        return None
    return sorted((p.start_line, p.end_line, f"{p.chunk_type} {p.class_name or p.function_name}")
                  for p in pieces if p.chunk_type in ("class", "function", "heading"))
