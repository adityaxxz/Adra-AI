from pathlib import Path
from typing import Optional
from agent.repository.models import RepositoryFile
from agent.repository.file_hash import generate_file_hash


SUPPORTED_EXTENSIONS = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".jsx": "javascript",
    ".html": "html",
    ".css": "css",
    ".md": "markdown",
    ".json": "json",
    # No parser of their own: split by code_aware_chunker._chunk_generic, between functions and classes where it can
    ".mjs": "javascript", ".cjs": "javascript",
    ".go": "go", ".java": "java", ".kt": "kotlin", ".scala": "scala", ".swift": "swift", ".cs": "csharp",
    ".c": "c", ".h": "cpp", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hpp": "cpp",
    ".rs": "rust", ".rb": "ruby", ".php": "php", ".lua": "lua", ".dart": "dart",
    ".sh": "shell", ".sql": "sql", ".proto": "proto",
    ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".scss": "scss", ".vue": "vue", ".svelte": "svelte",
}
SUPPORTED_FILENAMES = {"dockerfile": "dockerfile", "makefile": "makefile", "requirements.txt": "text"}

IGNORE_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    ".next",
    "target",           # Java and Rust build output
    "obj",              # C# build output
    "vendor",           # Go and PHP dependencies
    "site-packages",    # Python dependencies, whatever the virtual environment is called
}


def language_of(filename: str) -> Optional[str]:
    """The language a file is indexed as, or None if it isn't indexed."""
    return SUPPORTED_FILENAMES.get(filename.lower()) or SUPPORTED_EXTENSIONS.get(Path(filename).suffix.lower())


def is_own_file(path: Path, root: Path) -> bool:
    """Whether `path` is a real file inside `root`: not a link, and not reached through one. Repositories are
    untrusted, and a link named notes.md can point at the server's own files (/proc/self/environ holds every key)."""
    return path.is_file() and not path.is_symlink() and root.resolve() in path.resolve().parents


def scan_repository(repo_path: str) -> list[RepositoryFile]:
    files: list[RepositoryFile] = []

    root = Path(repo_path)

    for file_path in root.rglob("*"):

        if not is_own_file(file_path, root):
            continue

        if any(part in IGNORE_DIRS for part in file_path.relative_to(root).parts):
            continue

        language = language_of(file_path.name)

        if language is None:
            continue

        try:
            content = file_path.read_text(
                encoding="utf-8",
                errors="ignore",
            )

        except Exception:
            continue

        file_hash = generate_file_hash(content)

        files.append(
            RepositoryFile(
                path=str(file_path.relative_to(root)),
                language=language,
                content=content,
                file_hash=file_hash,
            )
        )

    return files


# if __name__ == "__main__":

#     files = scan_repository(
#         r"A:\AI-LLM\Adra-AI\projects using integrator node\generated_project_blog_api_using_fastapi_and_sqlite"
#     )

#     print(f"Found {len(files)} files")

#     for file in files[:5]:
#         print(file.path)
