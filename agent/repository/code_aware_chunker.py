import re
import ast
from bisect import bisect_right
from collections import defaultdict
from typing import Callable, Dict, Iterator, List, Optional, Set, Tuple
from langchain_text_splitters import Language, RecursiveCharacterTextSplitter
from agent.repository.models import CodeChunk, RepositoryFile
from agent.repository.file_hash import generate_file_hash, generate_chunk_hash


# Files with <= this many lines get a whole-file chunk in addition to structural chunks
WHOLE_FILE_THRESHOLD = 80

# Repositories are untrusted, and the server indexes them for everyone: no file may take long or much memory to split.
MAX_FILE_CHARS = 400_000     # a larger file is data, not code to ask about: kept in the repository, not indexed
MAX_PIECE_CHARS = 4_000      # a longer function or section is cut up; the embedding model reads only about this much
MAX_OVERLAP = 8              # nested sections repeat their text; past this many times the file's size, cut it plainly

# Languages the splitter knows where to cut (class, function, ...). The rest are cut at blank lines, then lines.
SPLITTER_LANGUAGES = {language.value for language in Language}


def is_generated(path: str) -> bool:
    """Lock files and minified code: large, and no help in answering a question. Kept in the repository, not indexed."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name in ("package-lock.json", "pnpm-lock.yaml") or name.endswith((".min.js", ".min.css"))


class _TooRepetitive(Exception):
    """The pieces repeat the file's text more than MAX_OVERLAP times."""


class _Pieces(list):
    """The pieces of one file. Adding refuses as soon as they hold too much text in total."""

    def __init__(self, content: str):
        super().__init__()
        self.left = MAX_OVERLAP * len(content) + 10_000

    def append(self, chunk: CodeChunk) -> None:
        self.left -= len(chunk.content)
        if self.left < 0:
            raise _TooRepetitive
        super().append(chunk)


def _line_counter(content: str) -> Callable[[int], int]:
    """A function giving the line (from 0) of a position in `content`."""
    newlines = [match.start() for match in re.finditer("\n", content)]
    return lambda position: bisect_right(newlines, position - 1)


_CSS_AT_RULE = re.compile(r"@\w")
_CSS_RULE = re.compile(r"[^{}@]")


def _css_blocks(content: str, start: re.Pattern) -> Iterator[Tuple[int, int, int]]:
    """(start, position of "{", end) of each `selector { ... }` whose selector begins with `start`. One pass: a single
    pattern for the whole block tried every position again when a brace was missing, and froze the server on 100 KB."""
    match = start.search(content)
    while match:
        opening = content.find("{", match.end())
        closing = content.find("}", opening + 1) if opening != -1 else -1
        if closing == -1:
            return
        yield match.start(), opening, closing + 1
        match = start.search(content, closing + 1)


class CodeAwareChunker:
    """Code-aware chunking for different programming languages."""

    def __init__(self, chunk_size: int = 1500, chunk_overlap: int = 200):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.fallback_splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        self.part_splitter = RecursiveCharacterTextSplitter(chunk_size=MAX_PIECE_CHARS, chunk_overlap=chunk_overlap)

    def chunk_file(self, file: RepositoryFile) -> List[CodeChunk]:
        """Chunk a file based on its language using code-aware strategies."""
        if is_generated(file.path) or len(file.content) > MAX_FILE_CHARS:
            return []
        try:
            chunks = self._chunk_by_language(file)
        except (_TooRepetitive, RecursionError, MemoryError):   # the last two: nested too deeply for Python's parsers
            chunks = self._chunk_generic(file)

        # For small files, always add a whole-file chunk so nothing slips through
        line_count = file.content.count("\n") + 1
        if line_count <= WHOLE_FILE_THRESHOLD:
            file_hash = generate_file_hash(file.content)
            whole_chunk = CodeChunk(
                chunk_id=f"{file.path}:whole_file",
                file_path=file.path,
                language=file.language,
                chunk_type="whole_file",
                start_line=1,
                end_line=line_count,
                content=file.content,
                file_hash=file_hash,
                chunk_hash=generate_chunk_hash(file.content),
            )
            # Prepend so it's retrieved first
            chunks = [whole_chunk] + chunks

        # Deduplicate by chunk_id while preserving order. Blank chunks (an empty __init__.py) are dropped: the
        # embeddings API rejects empty text, which used to make indexing the whole repository fail.
        seen: Set[str] = set()
        unique_chunks = []
        for chunk in chunks:
            if chunk.chunk_id not in seen and chunk.content.strip():
                seen.add(chunk.chunk_id)
                unique_chunks.extend(self._parts(chunk))

        return unique_chunks

    def _chunk_by_language(self, file: RepositoryFile) -> List[CodeChunk]:
        split = {
            "python": self._chunk_python, "javascript": self._chunk_js_ts, "typescript": self._chunk_js_ts,
            "markdown": self._chunk_markdown, "html": self._chunk_html, "css": self._chunk_css, "json": self._chunk_json,
        }.get(file.language.lower(), self._chunk_generic)
        return split(file)

    def _parts(self, chunk: CodeChunk) -> List[CodeChunk]:
        """The chunk itself, or its parts if it is too long to be found and read as one."""
        if len(chunk.content) <= MAX_PIECE_CHARS:
            return [chunk]
        return [
            chunk.model_copy(update={"chunk_id": f"{chunk.chunk_id}:part{n}", "content": part, "chunk_hash": generate_chunk_hash(part)})
            for n, part in enumerate(self.part_splitter.split_text(chunk.content)) if part.strip()
        ]

    # ─── Python ────────────────────────────────────────────────────────────────

    def _chunk_python(self, file: RepositoryFile) -> List[CodeChunk]:
        """Python-specific chunking using AST parsing."""
        chunks = _Pieces(file.content)
        lines = file.content.splitlines()
        file_hash = generate_file_hash(file.content)

        try:
            tree = ast.parse(file.content)
        except (SyntaxError, ValueError):
            return self._chunk_generic(file)

        # 1. Imports — collect all import nodes and emit a single chunk
        import_lines: List[str] = []
        import_start: Optional[int] = None
        import_end: int = 0
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                s = node.lineno - 1
                e = (node.end_lineno or node.lineno) - 1
                if import_start is None:
                    import_start = s
                import_end = e
                import_lines.extend(lines[s : e + 1])

        if import_lines and import_start is not None:
            chunks.append(
                CodeChunk(
                    chunk_id=f"{file.path}:imports",
                    file_path=file.path,
                    language=file.language,
                    chunk_type="import",
                    start_line=import_start + 1,
                    end_line=import_end + 1,
                    content="\n".join(import_lines),
                    file_hash=file_hash,
                    chunk_hash=generate_chunk_hash("\n".join(import_lines)),
                )
            )

        # Determine which lines belong to class/function bodies (to find module-level code)
        class_and_func_line_ranges: List[tuple] = []

        # 2. Top-level classes (full body as one chunk)
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                start = node.lineno - 1
                end = (node.end_lineno or node.lineno) - 1
                class_and_func_line_ranges.append((start, end))
                chunks.append(
                    CodeChunk(
                        chunk_id=f"{file.path}:class:{node.name}",
                        file_path=file.path,
                        language=file.language,
                        chunk_type="class",
                        start_line=node.lineno,
                        end_line=node.end_lineno or node.lineno,
                        content="\n".join(lines[start : end + 1]),
                        class_name=node.name,
                        file_hash=file_hash,
                        chunk_hash=generate_chunk_hash("\n".join(lines[start : end + 1])),
                    )
                )

        # 3. Top-level functions only (not methods inside classes)
        top_level_class_names = {
            n.name for n in tree.body if isinstance(n, ast.ClassDef)
        }
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start = node.lineno - 1
                end = (node.end_lineno or node.lineno) - 1
                class_and_func_line_ranges.append((start, end))
                chunks.append(
                    CodeChunk(
                        chunk_id=f"{file.path}:function:{node.name}",
                        file_path=file.path,
                        language=file.language,
                        chunk_type="function",
                        start_line=node.lineno,
                        end_line=node.end_lineno or node.lineno,
                        content="\n".join(lines[start : end + 1]),
                        function_name=node.name,
                        file_hash=file_hash,
                        chunk_hash=generate_chunk_hash("\n".join(lines[start : end + 1])),
                    )
                )

        # 4. Module-level constants / assignments (e.g. CONFIG = {...}, X = 42)
        module_level_lines: List[str] = []
        module_start: Optional[int] = None
        module_end: int = 0

        covered = set()
        for s, e in class_and_func_line_ranges:
            for i in range(s, e + 1):
                covered.add(i)

        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                s = node.lineno - 1
                e = (node.end_lineno or node.lineno) - 1
                if s not in covered:
                    if module_start is None:
                        module_start = s
                    module_end = e
                    module_level_lines.extend(lines[s : e + 1])

        if module_level_lines and module_start is not None:
            chunks.append(
                CodeChunk(
                    chunk_id=f"{file.path}:module_constants",
                    file_path=file.path,
                    language=file.language,
                    chunk_type="module",
                    start_line=module_start + 1,
                    end_line=module_end + 1,
                    content="\n".join(module_level_lines),
                    file_hash=file_hash,
                    chunk_hash=generate_chunk_hash("\n".join(module_level_lines)),
                )
            )

        return chunks if chunks else self._chunk_generic(file)

    # ─── JavaScript / TypeScript ────────────────────────────────────────────────

    def _chunk_js_ts(self, file: RepositoryFile) -> List[CodeChunk]:
        """JavaScript/TypeScript chunking with full body extraction via brace matching."""
        chunks = _Pieces(file.content)
        lines = file.content.splitlines()
        file_hash = generate_file_hash(file.content)

        line_of = _line_counter(file.content)

        # 1. Imports (ES6 and CommonJS)
        import_lines: List[str] = []
        import_start: Optional[int] = None
        import_pattern = re.compile(
            r"^(import\s.+?from\s+[\"']|import\s*[\"']|const\s+\w+\s*=\s*require\s*\(|"
            r"const\s*\{[^}]+\}\s*=\s*require\s*\()",
            re.MULTILINE,
        )
        for i, line in enumerate(lines):
            if import_pattern.match(line.strip()):
                if import_start is None:
                    import_start = i
                import_lines.append(line)

        if import_lines and import_start is not None:
            chunks.append(
                CodeChunk(
                    chunk_id=f"{file.path}:imports",
                    file_path=file.path,
                    language=file.language,
                    chunk_type="import",
                    start_line=import_start + 1,
                    end_line=import_start + len(import_lines),
                    content="\n".join(import_lines),
                    file_hash=file_hash,
                    chunk_hash=generate_chunk_hash("\n".join(import_lines)),
                )
            )

        # 2. Module-level constants/variables (not inside functions/classes)
        const_pattern = re.compile(
            # The repeats are bounded: unbounded ones retried every split of a long run of spaces
            r"^(?:const|let|var)\s+(\w+)\s*=\s{0,40}(?!(?:async\s{0,40})?\(?[\w,\s]{0,400}\)?\s{0,40}=>|function)",
            re.MULTILINE,
        )
        for match in const_pattern.finditer(file.content):
            line_no = line_of(match.start())
            # Only include if line doesn't look like an arrow function or class
            line_content = lines[line_no] if line_no < len(lines) else ""
            # Collect the whole statement until semicolon or next blank line
            stmt_lines = self._collect_statement_lines(lines, line_no)
            var_name = match.group(1)
            chunks.append(
                CodeChunk(
                    chunk_id=f"{file.path}:const:{var_name}",
                    file_path=file.path,
                    language=file.language,
                    chunk_type="constant",
                    start_line=line_no + 1,
                    end_line=line_no + len(stmt_lines),
                    content="\n".join(stmt_lines),
                    function_name=var_name,
                    file_hash=file_hash,
                    chunk_hash=generate_chunk_hash("\n".join(stmt_lines)),
                )
            )

        # 3. Named functions (function keyword)
        func_decl_pattern = re.compile(
            r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+(\w+)\s*\(",
            re.MULTILINE,
        )
        for match in func_decl_pattern.finditer(file.content):
            func_name = match.group(1)
            line_no = line_of(match.start())
            body_lines, end_line_no = self._extract_js_block(lines, line_no)
            if body_lines:
                chunks.append(
                    CodeChunk(
                        chunk_id=f"{file.path}:function:{func_name}",
                        file_path=file.path,
                        language=file.language,
                        chunk_type="function",
                        start_line=line_no + 1,
                        end_line=end_line_no + 1,
                        content="\n".join(body_lines),
                        function_name=func_name,
                        file_hash=file_hash,
                        chunk_hash=generate_chunk_hash("\n".join(body_lines)),
                    )
                )

        # 4. Arrow functions assigned to const/let/var  (const foo = () => {...})
        arrow_pattern = re.compile(
            r"^(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?\(",
            re.MULTILINE,
        )
        for match in arrow_pattern.finditer(file.content):
            func_name = match.group(1)
            line_no = line_of(match.start())
            body_lines, end_line_no = self._extract_js_block(lines, line_no)
            if body_lines:
                chunks.append(
                    CodeChunk(
                        chunk_id=f"{file.path}:arrow:{func_name}",
                        file_path=file.path,
                        language=file.language,
                        chunk_type="function",
                        start_line=line_no + 1,
                        end_line=end_line_no + 1,
                        content="\n".join(body_lines),
                        function_name=func_name,
                        file_hash=file_hash,
                        chunk_hash=generate_chunk_hash("\n".join(body_lines)),
                    )
                )

        # 5. Classes
        class_pattern = re.compile(
            r"^(?:export\s+(?:default\s+)?)?class\s+(\w+)", re.MULTILINE
        )
        for match in class_pattern.finditer(file.content):
            class_name = match.group(1)
            line_no = line_of(match.start())
            body_lines, end_line_no = self._extract_js_block(lines, line_no)
            if body_lines:
                chunks.append(
                    CodeChunk(
                        chunk_id=f"{file.path}:class:{class_name}",
                        file_path=file.path,
                        language=file.language,
                        chunk_type="class",
                        start_line=line_no + 1,
                        end_line=end_line_no + 1,
                        content="\n".join(body_lines),
                        class_name=class_name,
                        file_hash=file_hash,
                        chunk_hash=generate_chunk_hash("\n".join(body_lines)),
                    )
                )

        return chunks if chunks else self._chunk_generic(file)

    def _extract_js_block(
        self, lines: List[str], start_line: int
    ) -> tuple[List[str], int]:
        """Extract a JS block starting at start_line by matching braces.
        Returns (lines_of_block, end_line_index).
        """
        depth = 0
        found_open = False
        result_lines = []

        for i in range(start_line, len(lines)):
            line = lines[i]
            result_lines.append(line)
            for ch in line:
                if ch == "{":
                    depth += 1
                    found_open = True
                elif ch == "}":
                    depth -= 1
            if found_open and depth == 0:
                return result_lines, i

        # No balanced block found — return everything from start_line to EOF
        return lines[start_line:], len(lines) - 1

    def _collect_statement_lines(
        self, lines: List[str], start: int, max_lines: int = 5
    ) -> List[str]:
        """Collect lines of a simple statement until ';' or blank line."""
        result = []
        for i in range(start, min(start + max_lines, len(lines))):
            result.append(lines[i])
            if lines[i].rstrip().endswith(";") or (i > start and not lines[i].strip()):
                break
        return result

    # ─── HTML ──────────────────────────────────────────────────────────────────

    def _chunk_html(self, file: RepositoryFile) -> List[CodeChunk]:
        """HTML chunking: head section, body sections, script/style blocks."""
        chunks = _Pieces(file.content)
        file_hash = generate_file_hash(file.content)
        lines = file.content.splitlines()

        # Extract major sections: <head>, <body>, <script>, <style>
        section_pattern = re.compile(
            r"<(head|body|script|style|header|main|footer|section|article|nav)[\s>]",
            re.IGNORECASE,
        )
        close_pattern = re.compile(
            r"</(head|body|script|style|header|main|footer|section|article|nav)>",
            re.IGNORECASE,
        )

        open_lines: Dict[str, List[int]] = defaultdict(list)   # tag -> lines where it was opened and not yet closed

        for i, line in enumerate(lines):
            for m in section_pattern.finditer(line):
                open_lines[m.group(1).lower()].append(i)

            for m in close_pattern.finditer(line):
                tag = m.group(1).lower()
                if not open_lines[tag]:
                    continue
                start_line = open_lines[tag].pop()
                block = "\n".join(lines[start_line : i + 1])
                if block.strip():
                    chunks.append(
                        CodeChunk(
                            chunk_id=f"{file.path}:html:{tag}:{start_line}",
                            file_path=file.path,
                            language=file.language,
                            chunk_type=tag,
                            start_line=start_line + 1,
                            end_line=i + 1,
                            content=block,
                            file_hash=file_hash,
                            chunk_hash=generate_chunk_hash(block),
                        )
                    )

        return chunks if chunks else self._chunk_generic(file)

    # ─── CSS ───────────────────────────────────────────────────────────────────

    def _chunk_css(self, file: RepositoryFile) -> List[CodeChunk]:
        """CSS chunking: each rule block as a chunk."""
        chunks = _Pieces(file.content)
        file_hash = generate_file_hash(file.content)
        lines = file.content.splitlines()

        line_of = _line_counter(file.content)

        for pattern, chunk_type in ((_CSS_AT_RULE, "at_rule"), (_CSS_RULE, "css_rule")):
            for start, opening, end in _css_blocks(file.content, pattern):
                selector = file.content[start:opening].strip()
                if not selector:
                    continue
                block = file.content[start:end].strip()
                safe_selector = re.sub(r"[^\w\s-]", "_", selector)[:40]
                chunks.append(
                    CodeChunk(
                        chunk_id=f"{file.path}:{chunk_type}:{safe_selector}:{line_of(start)}",
                        file_path=file.path,
                        language=file.language,
                        chunk_type=chunk_type,
                        start_line=line_of(start) + 1,
                        end_line=line_of(end) + 1,
                        content=block,
                        function_name=selector,
                        file_hash=file_hash,
                        chunk_hash=generate_chunk_hash(block),
                    )
                )

        return chunks if chunks else self._chunk_generic(file)

    # ─── JSON ──────────────────────────────────────────────────────────────────

    def _chunk_json(self, file: RepositoryFile) -> List[CodeChunk]:
        """JSON chunking: top-level keys as separate chunks."""
        import json

        chunks = _Pieces(file.content)
        file_hash = generate_file_hash(file.content)

        try:
            data = json.loads(file.content)
        except json.JSONDecodeError:
            return self._chunk_generic(file)

        if not isinstance(data, dict):
            return self._chunk_generic(file)

        for key, value in data.items():
            content = f'"{key}": {json.dumps(value, indent=2)}'
            chunks.append(
                CodeChunk(
                    chunk_id=f"{file.path}:json:{key}",
                    file_path=file.path,
                    language=file.language,
                    chunk_type="json_key",
                    start_line=1,
                    end_line=1,
                    content=content,
                    function_name=key,
                    file_hash=file_hash,
                    chunk_hash=generate_chunk_hash(content),
                )
            )

        return chunks if chunks else self._chunk_generic(file)

    # ─── Markdown ──────────────────────────────────────────────────────────────

    def _chunk_markdown(self, file: RepositoryFile) -> List[CodeChunk]:
        """Markdown chunking based on headings."""
        chunks = _Pieces(file.content)
        file_hash = generate_file_hash(file.content)
        lines = file.content.splitlines()

        current_chunk: List[str] = []
        current_heading = "Introduction"
        start_line = 1

        for i, line in enumerate(lines, 1):
            if line.startswith("#"):
                if current_chunk:
                    chunks.append(
                        CodeChunk(
                            chunk_id=f"{file.path}:heading:{current_heading}",
                            file_path=file.path,
                            language=file.language,
                            chunk_type="heading",
                            start_line=start_line,
                            end_line=i - 1,
                            content="\n".join(current_chunk),
                            function_name=current_heading,
                            file_hash=file_hash,
                            chunk_hash=generate_chunk_hash("\n".join(current_chunk)),
                        )
                    )
                current_heading = line.lstrip("#").strip()
                current_chunk = [line]
                start_line = i
            else:
                current_chunk.append(line)

        if current_chunk:
            chunks.append(
                CodeChunk(
                    chunk_id=f"{file.path}:heading:{current_heading}",
                    file_path=file.path,
                    language=file.language,
                    chunk_type="heading",
                    start_line=start_line,
                    end_line=len(lines),
                    content="\n".join(current_chunk),
                    function_name=current_heading,
                    file_hash=file_hash,
                    chunk_hash=generate_chunk_hash("\n".join(current_chunk)),
                )
            )

        return chunks if chunks else self._chunk_generic(file)

    # ─── Generic fallback ──────────────────────────────────────────────────────

    def _chunk_generic(self, file: RepositoryFile) -> List[CodeChunk]:
        """Fallback generic chunking using RecursiveCharacterTextSplitter."""
        file_hash = generate_file_hash(file.content)
        splitter = self.fallback_splitter
        if file.language in SPLITTER_LANGUAGES:
            splitter = RecursiveCharacterTextSplitter.from_language(
                Language(file.language), chunk_size=self.chunk_size, chunk_overlap=self.chunk_overlap)
        text_chunks = splitter.split_text(file.content)

        return [
            CodeChunk(
                chunk_id=f"{file.path}:generic:{idx}",
                file_path=file.path,
                language=file.language,
                chunk_type="generic",
                start_line=0,
                end_line=0,
                content=chunk,
                file_hash=file_hash,
                chunk_hash=generate_chunk_hash(chunk),
            )
            for idx, chunk in enumerate(text_chunks)
        ]


def chunk_repository(files: List[RepositoryFile]) -> List[CodeChunk]:
    """Chunk multiple files using code-aware chunking."""
    chunker = CodeAwareChunker()
    all_chunks: List[CodeChunk] = []

    for file in files:
        all_chunks.extend(chunker.chunk_file(file))

    return all_chunks
