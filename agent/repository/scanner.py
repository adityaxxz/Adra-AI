from pathlib import Path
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
    ".go": "go"
}

IGNORE_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    ".next",
    "lib",
}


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

        if any(part in IGNORE_DIRS for part in file_path.parts):
            continue

        suffix = file_path.suffix.lower()

        if suffix not in SUPPORTED_EXTENSIONS:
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
                language=SUPPORTED_EXTENSIONS[suffix],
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
